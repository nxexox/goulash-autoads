"""AI Studio: which models answer, JSON-schema output per model, web_search on a cheap model with low context."""

import json
import time

from ._common import ENV, ai_headers, client, dump, show

folder = ENV["AI_STUDIO_FOLDER_ID"]
BASE = "https://ai.api.cloud.yandex.net/v1"
HEADERS = {**ai_headers(), "OpenAI-Project": folder}
MODELS = [
    "yandexgpt-5-lite",
    "yandexgpt-5.1",
    "aliceai-llm-flash",
    "aliceai-llm",
    "qwen3.6-35b-a3b",
    "deepseek-v4.1-flash",
]

# the "relevance judge" contract: one label per query, used in pipeline step 5
SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "label": {"type": "string", "enum": ["relevant", "partial", "irrelevant"]},
                    "reason": {"type": "string"},
                },
                "required": ["query", "label", "reason"],
            },
        }
    },
    "required": ["items"],
}
PROMPT = (
    "Бизнес: маникюрный салон в Екатеринбурге, услуги: маникюр, педикюр, наращивание. Не обучаем, не выезжаем на дом, "
    "не продаём материалы. Оцени, подходят ли запросы для рекламы этого салона.\nЗапросы: маникюр рядом, "
    "курсы маникюра, маникюр на дому, гель лак купить, педикюр цена екатеринбург, маникюр 2026 идеи"
)

listing = client.get(f"{BASE}/models", headers=HEADERS)
show(f"GET /models HTTP {listing.status_code}", listing.text[:800], 900)

results = {}
for model in MODELS:
    t0 = time.time()
    resp = client.post(
        f"{BASE}/chat/completions",
        headers=HEADERS,
        json={
            "model": f"gpt://{folder}/{model}",
            "temperature": 0,
            "messages": [{"role": "user", "content": PROMPT}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "judge", "schema": SCHEMA}},
        },
        timeout=120,
    )
    data = resp.json()
    content = (data.get("choices") or [{}])[0].get("message", {}).get("content")
    try:
        labels = {i["query"]: i["label"] for i in json.loads(content)["items"]}
    except Exception:
        labels = None
    results[model] = {
        "http": resp.status_code,
        "sec": round(time.time() - t0, 1),
        "usage": data.get("usage"),
        "labels": labels,
        "error": None if resp.status_code == 200 else data,
    }
dump("llm_models_judge", results)
show("relevance judge with JSON schema, per model", results, 8000)

for model in ["aliceai-llm-flash", "yandexgpt-5-lite"]:
    resp = client.post(
        f"{BASE}/responses",
        headers=HEADERS,
        json={
            "model": f"gpt://{folder}/{model}",
            "tools": [{"type": "web_search", "search_context_size": "low", "user_location": {"region": "54"}}],
            "input": "Найди сайт и отзывы маникюрного салона «Пилки» в Екатеринбурге. Кратко: сайт, адрес, рейтинг.",
        },
        timeout=120,
    )
    data = resp.json()
    dump(f"llm_websearch_{model}", data)
    texts = [
        c.get("text")
        for item in data.get("output", [])
        for c in (item.get("content") or [])
        if isinstance(c, dict) and c.get("text")
    ]
    show(
        f"web_search low on {model}: HTTP {resp.status_code}",
        {"text": texts, "usage": data.get("usage"), "error": None if resp.status_code == 200 else data},
        2000,
    )
