import json
from typing import Literal

import pytest
from pydantic import BaseModel

from autotarget.integrations.llm import LlmClient, LlmError
from tests.conftest import ok


class Verdict(BaseModel):
    query: str
    label: Literal["relevant", "partial", "irrelevant"]


def make(api):
    return LlmClient("key", "folder", base_url="https://llm.test/v1", **api.kwargs)


def chat(content: str) -> dict:
    return {"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 80, "completion_tokens": 20}}


def test_complete_json_sends_schema_and_validates(fake_api):
    api = fake_api(ok(chat(json.dumps({"query": "курсы маникюра", "label": "irrelevant"}))))
    result = make(api).complete_json("aliceai-llm-flash", [{"role": "user", "content": "?"}], Verdict)
    body = api.body()
    assert body["model"] == "gpt://folder/aliceai-llm-flash"
    assert body["response_format"]["json_schema"]["schema"]["properties"]["label"]["enum"]
    assert result.data == Verdict(query="курсы маникюра", label="irrelevant")
    assert result.usage.input_tokens == 80


def test_schema_violation_is_retryable_llm_error(fake_api):
    api = fake_api(ok(chat('{"query": "x", "label": "maybe"}')))
    with pytest.raises(LlmError) as err:
        make(api).complete_json("m", [], Verdict)
    assert err.value.retryable


def test_web_search_collects_text_and_tool_tokens(fake_api):
    api = fake_api(
        ok(
            {
                "output": [{"type": "web_search_call"}, {"type": "message", "content": [{"text": "pilkinail.ru"}]}],
                "usage": {"input_tokens": 281, "output_tokens": 221, "input_tokens_details": {"tool_tokens": 834}},
            }
        )
    )
    result = make(api).web_search("aliceai-llm-flash", "салон Пилки", region=54)
    assert api.body()["tools"] == [
        {"type": "web_search", "search_context_size": "low", "user_location": {"region": "54"}}
    ]
    assert result.text == "pilkinail.ru" and result.usage.tool_tokens == 834
