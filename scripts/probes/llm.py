"""AI Studio LLM checks: OpenAI-compatible chat completions (Lite) and Responses API with web_search."""

from ._common import ENV, ai_headers, client, dump, show

folder = ENV["AI_STUDIO_FOLDER_ID"]
LITE = f"gpt://{folder}/yandexgpt-lite/latest"
PRO = f"gpt://{folder}/yandexgpt/latest"

chat = client.post(
    "https://llm.api.cloud.yandex.net/v1/chat/completions",
    headers=ai_headers(),
    json={
        "model": LITE,
        "temperature": 0,
        "messages": [{"role": "user", "content": "Ответь одним словом: столица Свердловской области?"}],
    },
)
data = chat.json()
dump("llm_chat", data)
show(
    f"chat/completions (Lite) HTTP {chat.status_code}",
    {
        "answer": (data.get("choices") or [{}])[0].get("message", {}).get("content"),
        "usage": data.get("usage"),
        "error": data if chat.status_code != 200 else None,
    },
)

resp = client.post(
    "https://rest-assistant.api.cloud.yandex.net/v1/responses",
    headers={**ai_headers(), "OpenAI-Project": folder},
    json={
        "model": PRO,
        "tools": [{"type": "web_search"}],
        "input": "Найди в интернете 3 маникюрных салона в Екатеринбурге и их сайты. Кратко, списком.",
    },
    timeout=120,
)
data = resp.json()
dump("llm_responses_websearch", data)
texts = [
    c.get("text")
    for item in data.get("output", [])
    for c in (item.get("content") or [])
    if isinstance(c, dict) and c.get("text")
]
show(
    f"responses + web_search (Pro) HTTP {resp.status_code}",
    {
        "output_types": [item.get("type") for item in data.get("output", [])],
        "text": texts,
        "usage": data.get("usage"),
        "error": data if resp.status_code != 200 else None,
    },
    3000,
)
