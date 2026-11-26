"""Yandex AI Studio LLM client (OpenAI-compatible endpoints).

Two calls, because AI Studio cannot combine a JSON schema with tools in one request:
- `complete_json`: Chat Completions with `response_format: json_schema`, validated into a pydantic model;
- `web_search`: Responses API with the `web_search` tool, returns plain text with sources.
LLM calls have no side effects, so they retry.
"""

import base64
import json
from collections.abc import Callable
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


# meter(kind, model, usage, units): told about every paid request (autotarget.core.spend.Meter)
Meter = Callable[..., None]
IMAGE_TIMEOUT = httpx.Timeout(240.0, connect=5.0)  # one picture takes 20–90 s


class LlmClient:
    def __init__(
        self, api_key: str, folder_id: str, *, base_url: str = DEFAULT_URL, meter: Meter | None = None, **http_kwargs
    ):
        self._folder_id = folder_id
        self._meter = meter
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
        usage = body.get("usage") or {}
        spent = Usage(usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
        self._metered("llm", model, spent)  # an answer off the schema is paid too
        try:
            data = schema.model_validate(json.loads(content))
        except (ValueError, ValidationError) as exc:
            # a schema violation is usually fixed by asking again, so let the caller retry
            raise LlmError(
                "llm", f"{model}: answer does not match {schema.__name__}", retryable=True, payload=content[:1000]
            ) from exc
        return JsonResult(data, spent)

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
        spent = Usage(
            usage.get("input_tokens", 0),
            usage.get("output_tokens", 0),
            (usage.get("input_tokens_details") or {}).get("tool_tokens", 0),
        )
        self._metered("search", model, spent, units=1)
        return SearchResult(text, spent)

    def generate_image(self, model: str, prompt: str, size: str = "1024x1024") -> bytes:
        """One picture (Images API, synchronous); `size` is 1024x1024, 1536x1024 or 1024x1536. Not retried on a
        timeout: every request is billed, even a repeated identical one."""
        body = self._http.json(
            "POST",
            "/images/generations",
            json={"model": f"art://{self._folder_id}/{model}", "prompt": prompt, "size": size},
            timeout=IMAGE_TIMEOUT,
        )
        self._metered("image", model, Usage(), units=1)
        try:
            return base64.b64decode(body["data"][0]["b64_json"])
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LlmError("llm", f"{model}: no image in the answer", payload=str(body)[:300]) from exc

    def _metered(self, kind: str, model: str, usage: Usage, units: int = 0) -> None:
        if self._meter:
            self._meter(kind, model, usage, units)
