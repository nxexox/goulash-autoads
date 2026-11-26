"""Checks the LLM profile against the very text the model read, with plain string rules (no LLM).

An address goes straight into the ad's contact card, so one that is not in the sources is removed; a city not in
the sources stays (it is usually right) but is marked as an assumption for the owner.

Measured against blind grades of 66 profiles (scripts/eval/fact_check_eval.py), other rules were dropped:
- prices: the wrong ones are a neighbour line's price, which is in the sources too — caught 2 of 19 errors and
  removed 13 right prices;
- numbers in advantages: sites word them too differently («15-летний», «2012 — …») — caught 1 of 5;
- «does not do» guesses mentioned on the site: removed 4 of 5 guesses, 41% of them right.
"""

import re

from .schemas import BusinessProfile

STOP_ADDRESS = ("улиц", "проспе", "шоссе", "переул", "бульв", "площа", "дом", "офис", "этаж", "корп", "строе", "город")


def norm(text: str) -> str:
    text = re.sub(r"\s+", " ", text.lower().replace("ё", "е").replace(" ", " ").replace(" ", " "))
    return re.sub(r"(?<=\d) (?=\d{3}(?!\d))", "", text)  # «1 500» → «1500»


def address_ok(address: str, src: str) -> bool:
    """Every number of the address and one of its words are in the sources («ул. Малышева, 51»)."""
    text = norm(address)
    numbers = re.findall(r"\d+", text)
    stems = [w[:5] for w in re.findall(r"[а-яa-z]{4,}", text) if not w.startswith(STOP_ADDRESS)]
    has = all(re.search(rf"(?<!\d){n}(?!\d)", src) for n in numbers)
    return bool(numbers or stems) and has and (not stems or any(s in src for s in stems))


def city_ok(city: str, src: str) -> bool:
    words = [w[:-1] for w in re.findall(r"[а-яa-z]{3,}", norm(city))]  # «Казань» ~ «Казани»
    return any(w in src for w in words)


def check(profile: BusinessProfile, sources: str) -> tuple[BusinessProfile, list[str]]:
    """The profile with an address not found in the sources removed and such a city marked, plus a note each."""
    src = norm(sources)
    data = profile.model_dump()
    notes: list[str] = []
    if data.get("address") and data["address"].get("text"):
        parts = [p.strip() for p in data["address"]["text"].split(";") if p.strip()]
        kept = [p for p in parts if address_ok(p, src)]
        notes += [f"адрес «{p}» не найден в источниках — убран" for p in parts if p not in kept]
        data["address"] = {**data["address"], "text": "; ".join(kept)} if kept else None
    city = data.get("city")
    if city and city.get("text") and city.get("source") and not city_ok(city["text"], src):
        data["city"] = {**city, "source": None}
        notes.append(f"город «{city['text']}» не найден в источниках — нужна проверка")
    return BusinessProfile.model_validate(data), notes
