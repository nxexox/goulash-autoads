"""Shared helpers for live API probes: .env loading, raw response dumps, thin API calls."""

import json
import os
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent / "out"

DIRECT_V5 = "https://api.direct.yandex.com/json/v5"
DIRECT_V501 = "https://api.direct.yandex.com/json/v501"
DIRECT_LIVE4 = "https://api.direct.yandex.ru/live/v4/json/"
WORDSTAT = "https://searchapi.api.cloud.yandex.net/v2/wordstat"

EKATERINBURG = 54  # Yandex region id, used as a sample geo


def load_env() -> dict[str, str]:
    env = {}
    for line in (ROOT / ".env").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    return {**env, **{k: v for k, v in os.environ.items() if k in env}}


ENV = load_env()
client = httpx.Client(timeout=60)


def dump(name: str, data) -> None:
    """Raw responses go to out/ (gitignored): they may contain account data."""
    OUT.mkdir(exist_ok=True)
    (OUT / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))


def show(title: str, data, limit: int = 1500) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=1)
    print(f"\n=== {title} ===\n{text[:limit]}{' …' if len(text) > limit else ''}")


def direct(service: str, method: str, params: dict, version: str = "v5") -> dict:
    base = DIRECT_V501 if version == "v501" else DIRECT_V5
    resp = client.post(
        f"{base}/{service}",
        headers={"Authorization": f"Bearer {ENV['DIRECT_TOKEN']}", "Accept-Language": "ru"},
        json={"method": method, "params": params},
    )
    body = resp.json()
    body["_units"] = resp.headers.get("Units")  # spent/rest/daily limit
    return body


def live4(method: str, param=None) -> dict:
    payload = {"method": method, "token": ENV["DIRECT_TOKEN"], "locale": "ru"}
    if param is not None:
        payload["param"] = param
    return client.post(DIRECT_LIVE4, json=payload).json()


def ai_headers() -> dict:
    return {"Authorization": f"Api-Key {ENV['AI_STUDIO_API_KEY']}", "x-folder-id": ENV["AI_STUDIO_FOLDER_ID"]}
