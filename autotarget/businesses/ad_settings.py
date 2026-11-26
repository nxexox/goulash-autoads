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
RUSSIA = {"id": 225, "name": "Вся Россия"}  # no city, or a city Direct does not know: show everywhere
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
    region_options = region_options or [RUSSIA]
    settings = {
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
    return remember_suggestion(settings)


def current_region(settings: dict) -> dict:
    """The region shown in the picker; never empty: an online service or an unknown city means all of Russia."""
    return next(iter(settings.get("regions") or []), None) or next(iter(settings.get("region_options") or []), RUSSIA)


def owner_region(settings: dict) -> dict | None:
    """The region the owner picked himself (differs from what the service suggested); None while it is the default."""
    chosen = (settings.get("regions") or [None])[0]
    suggested = (settings.get("suggested") or {}).get("region")
    return chosen if chosen and suggested and str(chosen["id"]) != str(suggested) else None


def remember_suggestion(settings: dict) -> dict:
    """What the service suggested, so the page can tell «as we suggest» from «you changed it» later."""
    goal = settings.get("goal")
    settings["suggested"] = {
        "region": str(settings["regions"][0]["id"]) if settings.get("regions") else "",
        "network": "on" if settings["placements"].get("network") else "",
        "maps": "on" if settings["placements"].get("maps") else "",
        "schedule": settings["schedule"]["mode"],
        "goal": f"{goal['counter_id']}:{goal['goal_id']}" if goal else "",
        "goal_name": goal["name"] if goal else "",
    }
    return settings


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


def why(settings: dict, profile: dict) -> dict[str, dict]:
    """Per setting the service chose: the value it suggests and two plain sentences — while the setting is as
    suggested («Реклама на Картах выключена: …») and after the owner changed it («Вы включили … Мы советовали …»).
    The page shows one of them and switches as the owner edits the form."""
    reasons: dict[str, dict] = {}
    suggested_values = settings.get("suggested") or {}
    city = (profile.get("city") or {}).get("text", "")
    area = (profile.get("service_area") or {}).get("text", "")
    options = settings.get("region_options") or [RUSSIA]
    if options:
        first = options[0]
        if city and first["name"].lower().startswith(city.lower()[:4]):
            because = f"на сайте указан город {city}, а клиенты ищут рядом с собой"
        elif city:
            because = f"город «{city}» не нашёлся в справочнике Яндекса, поэтому берём шире"
        else:
            because = (
                "город не указан, а онлайн-сервису он и не нужен" if "онлайн" in area.lower() else "город не указан"
            ) + ". Работаете в одном городе — укажите его в описании бизнеса или выберите здесь"
        reasons["region"] = {
            "field": "region",
            "default": suggested_values.get("region") or str(first["id"]),
            "label": first["name"],
            "auto": f"Показываем рекламу в регионе «{first['name']}»: {because}.",
            "changed": f"Вы выбрали другой регион. Мы советовали «{first['name']}»: {because}.",
        }
    photos = len(profile.get("photos") or [])
    enough = photos >= MIN_PHOTOS_FOR_NETWORK
    reasons["network"] = {
        "field": "network",
        "default": "on" if enough else "",
        "auto": f"Реклама на сайтах и в приложениях включена: на сайте нашли {photos} фото, а там объявление "
        "показывается с картинкой."
        if enough
        else f"Реклама на сайтах и в приложениях выключена: на сайте нашли {photos} фото, а без картинок там "
        "не показывают.",
        "changed": "Вы выключили рекламу на сайтах и в приложениях — она будет только в поиске. Мы советовали "
        f"включить: на сайте есть {photos} фото."
        if enough
        else "Вы включили рекламу на сайтах и в приложениях. Мы советовали выключить: на сайте мало фото "
        f"({photos}, нужно от {MIN_PHOTOS_FOR_NETWORK}) — добавьте их, иначе показов там не будет.",
    }
    address = (profile.get("address") or {}).get("text", "")
    reasons["maps"] = {
        "field": "maps",
        "default": "on" if address else "",
        "auto": f"Реклама на Яндекс Картах включена: на сайте есть адрес ({address}) — Карты приведут тех, кто рядом."
        if address
        else "Реклама на Яндекс Картах выключена: на сайте не нашли адрес, а на Картах реклама привязана к "
        "точке на карте.",
        "changed": "Вы выключили рекламу на Картах — люди рядом её не увидят. Мы советовали включить: на сайте "
        "есть адрес."
        if address
        else "Вы включили рекламу на Картах. Мы советовали выключить: на сайте нет адреса — для показа нужна "
        "организация с адресом в Яндекс Бизнесе.",
    }
    reasons["schedule"] = {
        "field": "schedule",
        "default": "always",
        "auto": "Реклама показывается круглосуточно: так советуем по умолчанию — ночью клики дешевле. Если "
        "звонки принимаете только днём, выберите часы.",
        "changed": "Вы выбрали часы показа: ночью реклама показываться не будет. Это правильно, если ночью "
        "клиентам некому ответить.",
    }
    goal, suggested = settings.get("goal"), profile.get("suggested_goals") or []
    if goal and suggested:
        action = GOAL_WORDS.get(suggested[0], "обращаются")
        label = goal_label(suggested_values.get("goal_name") or goal["name"])
        reasons["goal"] = {
            "field": "goal",
            "default": suggested_values.get("goal") or f"{goal['counter_id']}:{goal['goal_id']}",
            "auto": f"Результатом считаем «{label}»: по описанию бизнеса клиенты обычно {action}.",
            "changed": f"Вы выбрали другую цель. Мы советовали «{label}»: по описанию бизнеса клиенты обычно {action}.",
        }
    return reasons
