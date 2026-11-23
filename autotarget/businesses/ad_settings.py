"""The owner's advertising choices (business.ad_settings): defaults from the profile, form parsing, validation.

Stored shape:
{"regions": [{"id", "name"}], "region_options": [...], "placements": {"network": bool, "maps": bool},
 "schedule": {"mode": "always" | "hours", "from": 9, "to": 21},
 "goal": {"counter_id", "goal_id", "name"} | None, "budget": "30000", "start": "2026-11-21", "end": "2026-12-20",
 "excluded_groups": [...]}
"""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

MIN_PERIOD_BUDGET = Decimal(300)  # Direct: custom period budget is at least 300 ₽ and 50 ₽ per day
MIN_DAILY_BUDGET = Decimal(50)
MIN_DAYS = 2  # Direct: a period budget lasts at least a day, so the end must be after the start
MAX_DAYS = 90
DEFAULT_DAYS = 30
MIN_PHOTOS_FOR_NETWORK = 3

# which Metrika goal types match the actions the profile suggests, in order of preference
GOAL_TYPES = {
    "booking": ["form", "url", "action"],
    "form": ["form", "action"],
    "call": ["phone", "call"],
    "messenger": ["messenger"],
    "purchase": ["payment_system", "action", "url"],
    "visit": ["url"],
}


def defaults(
    profile: dict, region_options: list[dict], metrika: list[dict], site_url: str, recommended: Decimal, today: date
) -> dict:
    start = today + timedelta(days=1)
    return {
        "regions": region_options[:1],
        "region_options": region_options,
        "placements": {
            "network": len(profile.get("photos") or []) >= MIN_PHOTOS_FOR_NETWORK,
            "maps": bool(profile.get("address")),
        },
        "schedule": {"mode": "always", "from": 9, "to": 21},
        "goal": pick_goal(metrika, site_url, profile.get("suggested_goals") or []),
        "budget": str(max(recommended, MIN_PERIOD_BUDGET)),
        "start": start.isoformat(),
        "end": (start + timedelta(days=DEFAULT_DAYS - 1)).isoformat(),
        "excluded_groups": [],
    }


def pick_goal(metrika: list[dict], site_url: str, suggested: list[str]) -> dict | None:
    """The counter of this site and its goal that best matches what the profile expects clients to do."""
    counter = next(iter(site_counters(metrika, site_url)), None)
    if counter is None or not counter.get("goals"):
        return None
    for action in suggested:
        for goal_type in GOAL_TYPES.get(action, []):
            goal = next((g for g in counter["goals"] if g["type"] == goal_type), None)
            if goal:
                return {"counter_id": counter["id"], "goal_id": goal["id"], "name": goal["name"]}
    goal = counter["goals"][0]
    return {"counter_id": counter["id"], "goal_id": goal["id"], "name": goal["name"]}


def goal_label(name: str) -> str:
    """Metrika prefixes automatic goals with «Автоцель:» — noise for the owner."""
    return name.removeprefix("Автоцель:").strip().capitalize() if name else name


def site_counters(metrika: list[dict], site_url: str) -> list[dict]:
    """Counters installed on this business's site; goals of other sites mean nothing for its campaign."""
    host = urlparse(site_url).netloc.lower().removeprefix("www.")
    return [c for c in metrika if (c.get("site") or "").lower().removeprefix("www.") == host]


def goal_choices(metrika: list[dict], site_url: str) -> list[tuple[str, str]]:
    return [
        (f"{c['id']}:{g['id']}", goal_label(g["name"]))
        for c in site_counters(metrika, site_url)
        for g in c.get("goals", [])
    ]


def days(settings: dict) -> int:
    return (date.fromisoformat(settings["end"]) - date.fromisoformat(settings["start"])).days + 1


def parse(post, current: dict, metrika: list[dict], groups: dict[int, str], today: date) -> tuple[dict, list[str]]:
    """Form → new settings and a list of problems in plain language."""
    errors = []
    new = dict(current)
    options = {str(r["id"]): r for r in current.get("region_options", [])}
    region = options.get(post.get("region", ""))
    new["regions"] = [region] if region else current.get("regions", [])
    new["placements"] = {"network": post.get("network") == "on", "maps": post.get("maps") == "on"}
    mode = "hours" if post.get("schedule") == "hours" else "always"
    hour_from, hour_to = _int(post.get("hour_from"), 9), _int(post.get("hour_to"), 21)
    if mode == "hours" and not 0 <= hour_from < hour_to <= 24:
        errors.append("Проверьте часы показа: начало должно быть раньше конца.")
    new["schedule"] = {"mode": mode, "from": hour_from, "to": hour_to}

    goal_key = post.get("goal", "")
    goals = {
        f"{c['id']}:{g['id']}": {"counter_id": c["id"], "goal_id": g["id"], "name": g["name"]}
        for c in metrika
        for g in c.get("goals", [])
    }  # validated against all counters; the form shows site ones
    new["goal"] = goals.get(goal_key)

    try:
        budget = Decimal(post.get("budget", "").replace(" ", "").replace(",", "."))
    except InvalidOperation:
        budget = Decimal(0)
    try:
        end = date.fromisoformat(post.get("end", ""))
    except ValueError:
        end = date.fromisoformat(current["end"])
    start = max(date.fromisoformat(current["start"]), today + timedelta(days=1))
    period = (end - start).days + 1
    if not MIN_DAYS <= period <= MAX_DAYS:
        errors.append(f"Срок рекламы — от {MIN_DAYS} до {MAX_DAYS} дней, начиная с {start:%d.%m}.")
    elif budget < max(MIN_PERIOD_BUDGET, MIN_DAILY_BUDGET * period):
        errors.append(
            f"Минимальный бюджет на этот срок — {max(MIN_PERIOD_BUDGET, MIN_DAILY_BUDGET * period):.0f} ₽ "
            "(требование Яндекса: от 50 ₽ в день)."
        )
    new.update(budget=str(budget.quantize(Decimal(1))), start=start.isoformat(), end=end.isoformat())
    new["excluded_groups"] = [name for pk, name in groups.items() if post.get(f"group-{pk}") != "on"]
    return new, errors


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


GOAL_WORDS = {
    "call": "звонят",
    "form": "оставляют заявку",
    "booking": "записываются онлайн",
    "messenger": "пишут в мессенджер",
    "purchase": "покупают на сайте",
    "visit": "заходят на сайт",
}


def why(settings: dict, profile: dict) -> dict[str, str]:
    """Why the service chose what is still at its default — one plain sentence per block (owner's changes: none)."""
    reasons = {}
    city = (profile.get("city") or {}).get("text", "")
    options, region = settings.get("region_options", []), (settings.get("regions") or [{}])[0]
    if options and region.get("id") == options[0]["id"]:
        if city and region.get("name", "").lower().startswith(city.lower()[:4]):
            reasons["region"] = f"На сайте указан город {city} — показываем там, где вас могут найти и прийти."
        elif city:
            reasons["region"] = f"Город «{city}» не нашли в справочнике Яндекса — показываем шире."
        else:
            area = (profile.get("service_area") or {}).get("text", "")
            reasons["region"] = (
                "Город на сайте не указан"
                + (f", а работаете вы так: {area}" if area else "")
                + (" — показываем по всей России.")
            )
    photos = len(profile.get("photos") or [])
    if settings.get("placements", {}).get("network") == (photos >= MIN_PHOTOS_FOR_NETWORK):
        reasons["network"] = (
            f"Включили: на сайте нашли {photos} фото, а на сайтах и в приложениях объявления показываются с картинкой."
            if photos >= MIN_PHOTOS_FOR_NETWORK
            else f"Выключили: на сайте нашли {photos} фото, а нужно хотя бы {MIN_PHOTOS_FOR_NETWORK} — "
            "без картинок там не показывают."
        )
    has_address = bool(profile.get("address"))
    if settings.get("placements", {}).get("maps") == has_address:
        reasons["maps"] = (
            "Включили: на сайте есть адрес — Карты приводят людей, которые рядом."
            if has_address
            else "Выключили: адреса на сайте нет, на Картах вас не найти."
        )
    if settings.get("schedule", {}).get("mode") != "hours":
        reasons["schedule"] = (
            "Круглосуточно по умолчанию: ночью клики дешевле. Если звонки берёте только днём — поставьте часы."
        )
    goal, suggested = settings.get("goal"), profile.get("suggested_goals") or []
    if goal and suggested:
        reasons["goal"] = (
            f"По описанию бизнеса клиенты обычно {GOAL_WORDS.get(suggested[0], 'обращаются')} — "
            f"поэтому взяли цель «{goal_label(goal['name'])}»."
        )
    return reasons
