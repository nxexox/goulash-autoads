"""Yandex AI Studio LLM client (OpenAI-compatible endpoints).

Two calls, because AI Studio cannot combine a JSON schema with tools in one request:
- `complete_json`: Chat Completions with `response_format: json_schema`, validated into a pydantic model;
- `web_search`: Responses API with the `web_search` tool, returns plain text with sources.
LLM calls have no side effects, so they retry.
"""

import json
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, ValidationError

from autotarget.core.http import SAFE_RETRY, ApiError, HttpClient

DEFAULT_URL = "https://ai.api.cloud.yandex.net/v1"
# a batch of 100 judged phrases takes Flash ~25–60 s; the default 30 s read timeout is too short
DEFAULT_TIMEOUT = httpx.Timeout(120.0, connect=5.0)


class LlmError(ApiError):
    pass


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    tool_tokens: int = 0


@dataclass(frozen=True)
class JsonResult[T: BaseModel]:
    data: T
    usage: Usage


@dataclass(frozen=True)
class SearchResult:
    text: str
    usage: Usage


class LlmClient:
    def __init__(self, api_key: str, folder_id: str, *, base_url: str = DEFAULT_URL, **http_kwargs):
        self._folder_id = folder_id
        headers = {"Authorization": f"Api-Key {api_key}", "OpenAI-Project": folder_id}
        http_kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
        self._http = HttpClient("llm", base_url, headers=headers, **http_kwargs)

    def model_uri(self, model: str) -> str:
        return f"gpt://{self._folder_id}/{model}"

    def complete_json[T: BaseModel](
        self,
        model: str,
        messages: list[dict],
        schema: type[T],
        *,
        temperature: float = 0.0,
        reasoning_effort: str | None = None,
    ) -> JsonResult[T]:
        payload = {
            "model": self.model_uri(model),
            "temperature": temperature,
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "schema": schema.model_json_schema()},
            },
        }
        if reasoning_effort:  # Qwen and DeepSeek think before answering unless told "none" — 10–100× the tokens
            payload["reasoning_effort"] = reasoning_effort
        body = self._http.json(
            "POST",
            "/chat/completions",
            json=payload,
            retry=SAFE_RETRY,
        )
        content = (body.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        try:
            data = schema.model_validate(json.loads(content))
        except (ValueError, ValidationError) as exc:
            # a schema violation is usually fixed by asking again, so let the caller retry
            raise LlmError(
                "llm", f"{model}: answer does not match {schema.__name__}", retryable=True, payload=content[:1000]
            ) from exc
        usage = body.get("usage") or {}
        return JsonResult(data, Usage(usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)))

    def web_search(self, model: str, query: str, *, region: int | None = None, context: str = "low") -> SearchResult:
        tool: dict = {"type": "web_search", "search_context_size": context}
        if region:
            tool["user_location"] = {"region": str(region)}
        body = self._http.json(
            "POST",
            "/responses",
            json={"model": self.model_uri(model), "tools": [tool], "input": query},
            retry=SAFE_RETRY,
        )
        text = "\n".join(
            part["text"]
            for item in body.get("output", [])
            for part in (item.get("content") or [])
            if isinstance(part, dict) and part.get("text")
        )
        usage = body.get("usage") or {}
        return SearchResult(
            text,
            Usage(
                usage.get("input_tokens", 0),
                usage.get("output_tokens", 0),
                (usage.get("input_tokens_details") or {}).get("tool_tokens", 0),
            ),
        )
