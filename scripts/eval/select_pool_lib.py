"""Shared by the ad pick experiments: facts the checker sees, LanguageTool error count."""

from variants import ads_v4

LT_URL = "http://localhost:8010/v2/check"
LT_SKIP = {"TYPOGRAPHY", "PUNCTUATION", "CASING"}


def facts_of(t: dict, profiles: dict) -> list[str]:
    profile = profiles[t["business"]]
    contacts = profile.get("contacts") or {}
    ways = [
        n
        for n, k in (("онлайн-запись", "booking"), ("телефон", "phones"), ("мессенджеры", "messengers"))
        if contacts.get(k)
    ]
    every = [a["text"] for a in profile.get("advantages") or [] if a.get("text")]
    return (
        [f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}"]
        + ads_v4.facts(t, profile)
        + [f"Другое преимущество бизнеса (только для услуг, к которым относится): {a}" for a in every]
        + ([f"Способы связи: {', '.join(ways)}"] if ways else [])
    )


def lt_errors(lines: list[str]) -> int:
    import httpx

    n = 0
    for line in lines:
        try:
            matches = httpx.post(LT_URL, data={"language": "ru-RU", "text": line}, timeout=20).json()["matches"]
        except Exception:  # noqa: BLE001
            return 0
        n += sum(m["rule"]["category"]["id"] not in LT_SKIP for m in matches)
    return n
