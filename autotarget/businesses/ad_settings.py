"""The owner's advertising choices (business.ad_settings): defaults from the profile, form parsing, validation.

Stored shape:
{"regions": [{"id", "name"}], "region_options": [...], "placements": {"network": bool, "maps": bool},
 "schedule": {"mode": "always" | "hours", "from": 9, "to": 21},
 "goal": {"counter_id", "goal_id", "name"} | None, "budget": "30000", "start": "2026-11-21", "end": "2026-12-20",
 "excluded_groups": [...], "included_groups": [...]}  # the owner's changes to the service's choice of groups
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
    "booking": ["contact_data_sent", "form", "url", "action"],
    "form": ["contact_data_sent", "form", "action"],
    "call": ["phone", "call"],
    "messenger": ["messenger"],
    "purchase": ["order", "payment_system", "action", "url"],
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
            "maps": maps_fit(profile, region_options),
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


def chosen_regions(settings: dict) -> list[dict]:
    """All regions the ads show in; never empty (see current_region)."""
    return list(settings.get("regions") or []) or [current_region(settings)]


def region_key(regions: list[dict]) -> str:
    """Regions as one comparable value: sorted ids, comma-separated («213,2»); one region — just its id."""
    return ",".join(sorted(str(r["id"]) for r in regions))


def owner_regions(settings: dict) -> list[dict]:
    """The regions the owner picked himself (differ from what the service suggested); [] while they are the default."""
    chosen = settings.get("regions") or []
    suggested = (settings.get("suggested") or {}).get("region")
    return chosen if chosen and suggested and region_key(chosen) != suggested else []


def local_profile(profile: dict, settings: dict) -> dict:
    """The profile as texts and the query judge should see it: when the owner picked other places, «свой город» are
    those places (several — listed; all of Russia — no city), not the one on the site."""
    picked = owner_regions(settings)
    if not picked:
        return profile
    names = [r["name"].split(",")[0].strip() for r in picked if str(r["id"]) != str(RUSSIA["id"])]
    return {**profile, "city": {"text": ", ".join(names), "source": "owner"}}


def remember_suggestion(settings: dict) -> dict:
    """What the service suggested, so the page can tell «as we suggest» from «you changed it» later."""
    goal = settings.get("goal")
    settings["suggested"] = {
        "region": region_key(settings["regions"]) if settings.get("regions") else "",
        "network": "on" if settings["placements"].get("network") else "",
        "maps": "on" if settings["placements"].get("maps") else "",
        "schedule": settings["schedule"]["mode"],
        "goal": f"{goal['counter_id']}:{goal['goal_id']}" if goal else "",
        "goal_name": goal["name"] if goal else "",
        "goal_action": (goal or {}).get("action", ""),
    }
    return settings


def ready(settings: dict) -> bool:
    """The campaign's settings exist (made once queries are picked). Before that the dict may already hold
    «site_check», which runs right after the profile is confirmed."""
    return "placements" in (settings or {})


def pick_goal(metrika: list[dict], site_url: str, suggested: list[str], exclude=()) -> dict | None:
    """The counter of this site and its goal that best matches what the profile expects clients to do. `exclude` —
    goals the site check found to count visits, not requests."""
    counter = next(iter(site_counters(metrika, site_url)), None)
    if counter is not None:
        counter = {**counter, "goals": [g for g in counter.get("goals") or [] if g["id"] not in set(exclude)]}
    if counter is None or not counter.get("goals"):
        return None
    for action in suggested:
        for goal_type in GOAL_TYPES.get(action, []):
            goal = next((g for g in counter["goals"] if _goal_kind(g) == goal_type), None)
            if goal:
                return {"counter_id": counter["id"], "goal_id": goal["id"], "name": goal["name"], "action": action}
    # nothing matched: the first goal that is a request («started filling in», «site search» are not)
    goal = next((g for g in counter["goals"] if g["type"] not in OTHER_GOALS), None)
    if goal is None:
        return None
    return {"counter_id": counter["id"], "goal_id": goal["id"], "name": goal["name"]}


ORDER_WORDS = ("успешный заказ", "покупка", "оплата заказа", "оплатил", "purchase")
HALF_WORDS = ("начало", "корзин", "добавил", "заполнил")


def _goal_kind(goal: dict) -> str:
    """Metrika type, except a JS goal named like a finished order («Успешный заказ») counts as «order»."""
    name = goal.get("name", "").lower()
    if goal["type"] == "action" and any(w in name for w in ORDER_WORDS) and not any(w in name for w in HALF_WORDS):
        return "order"
    return goal["type"]


def refresh_goal(settings: dict, profile: dict, metrika: list[dict], site_url: str) -> bool:
    """Metrika goals appear after the account is connected (the payment goal — after the first payment): while
    the owner keeps our suggestion, suggest again from the current goals. True when the goal changed."""
    goal, suggested = settings.get("goal"), settings.get("suggested") or {}
    current = f"{goal['counter_id']}:{goal['goal_id']}" if goal else ""
    if current != suggested.get("goal", ""):
        return False  # the owner picked the goal himself
    false_goals = (settings.get("site_check") or {}).get("false_goals") or []
    best = pick_goal(metrika, site_url, profile.get("suggested_goals") or [], false_goals)
    if best is None and goal and goal["goal_id"] in false_goals:  # our suggestion counts visits: better no goal
        settings["goal"] = None
        suggested.update(goal="", goal_name="", goal_action="")
        return True
    if best is None or (goal and best["goal_id"] == goal["goal_id"] and goal.get("action") == best.get("action")):
        return False
    settings["goal"] = best
    suggested.update(
        goal=f"{best['counter_id']}:{best['goal_id']}", goal_name=best["name"], goal_action=best.get("action", "")
    )
    return True


ONLINE_WORDS = ("онлайн", "интернет", "международ", "по всему миру", "по всей", "дистанцион", "удалённ", "удаленн")


def works_online(profile: dict) -> bool:
    area = ((profile.get("service_area") or {}).get("text") or "").lower()
    return any(w in area for w in ONLINE_WORDS)


def maps_fit(profile: dict, region_options: list[dict]) -> bool:
    """Maps show an organisation at its address: worth it for a place in a city we found, not for an online
    service or an address abroad (the city is then missing from Yandex regions)."""
    first = next(iter(region_options or []), RUSSIA)
    return bool(profile.get("address")) and not works_online(profile) and str(first["id"]) != str(RUSSIA["id"])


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


# Metrika goal types → what the person did, in plain words; the first set is what a business counts as a request
LEAD_GOALS = {
    "contact_data_sent": "отправил форму с контактами",
    "form": "отправил любую форму на сайте",
    "messenger": "перешёл в мессенджер, чтобы написать",
    "phone": "нажал на номер телефона, чтобы позвонить",
    "email": "нажал на адрес почты",
    "payment_system": "вернулся с сайта оплаты — значит, оплатил",
    "url": "открыл страницу записи или заказа",
    "action": "событие, которое настроили на сайте: заказ, запись, регистрация",
}
OTHER_GOALS = {
    "contact_data": "начал заполнять контакты, но мог не отправить",
    "social": "перешёл в соцсеть",
    "file": "скачал файл",
    "search": "искал по сайту",
}


def goal_groups(metrika: list[dict], site_url: str) -> list[tuple[str, list[tuple[str, str, str]]]]:
    """Goals of the site's counters for the picker: those that are a request first, each with what it means."""
    lead, other = [], []
    for c in site_counters(metrika, site_url):
        for g in c.get("goals", []):
            kind = g.get("type", "")
            hint = LEAD_GOALS.get(kind) or OTHER_GOALS.get(kind) or "действие на сайте"
            (other if kind in OTHER_GOALS else lead).append((f"{c['id']}:{g['id']}", goal_label(g["name"]), hint))
    return [(title, items) for title, items in (("Подходят как заявка", lead), ("Другие действия", other)) if items]


def days(settings: dict) -> int:
    return (date.fromisoformat(settings["end"]) - date.fromisoformat(settings["start"])).days + 1


def parse(post, current: dict, metrika: list[dict], groups: dict[int, str], today: date) -> tuple[dict, list[str]]:
    """Form → new settings and a list of problems in plain language."""
    errors = []
    new = dict(current)
    options = {str(r["id"]): r for r in current.get("region_options", [])}
    picked = [options[i] for i in dict.fromkeys(post.getlist("region")) if i in options]
    if "region" in post and not picked:
        errors.append("Выберите хотя бы один город или регион.")
    new["regions"] = picked or current.get("regions", [])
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
    new["excluded_groups"], new["included_groups"] = _group_choice(post, groups)
    new["priorities"] = _priorities(post, groups, current.get("priorities") or {})
    return new, errors


PRIORITIES = {"high": "Важнее", "": "Обычно", "low": "Меньше"}


def _priorities(post, groups: dict[int, str], current: dict) -> dict[str, str]:
    """Per service (by name): «high» — money goes there first and the stop-loss waits longer; «low» — gets what is
    left, no new phrases. A form without the field keeps what was set."""
    if not groups:  # a form without services (the campaign screen)
        return dict(current)
    result = dict(current)
    for pk, name in groups.items():
        if f"prio-{pk}" in post:
            value = post.get(f"prio-{pk}", "")
            if value in ("high", "low"):
                result[name] = value
            else:
                result.pop(name, None)
    return {k: v for k, v in result.items() if k in groups.values()}


def _group_choice(post, groups: dict[int, str]) -> tuple[list[str], list[str]]:
    """A ticked box is a group in the ads. The form also sends what was on screen (`was-<pk>`: in the ads then,
    `ov-<pk>`: «ex»/«in» — the owner's earlier change), so only what the owner changed is kept: a group the service
    left out for budget stays the service's call and comes back when the budget grows."""
    excluded, included = [], []
    for pk, name in groups.items():
        on, override = post.get(f"group-{pk}") == "on", post.get(f"ov-{pk}", "")
        if f"was-{pk}" not in post:  # an older form: only unticking was possible
            if not on:
                excluded.append(name)
            continue
        was = post.get(f"was-{pk}") == "1"
        if on and (not was or override == "in"):
            included.append(name)
        elif not on and (was or override == "ex"):
            excluded.append(name)
    return excluded, included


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
        if works_online(profile) and str(first["id"]) == str(RUSSIA["id"]):
            because = "вы работаете онлайн, клиенты могут быть в любом городе. Нужны другие страны — выберите здесь"
        elif city and first["name"].lower().startswith(city.lower()[:4]):
            because = f"на сайте указан город {city}, а клиенты ищут рядом с собой"
        elif city:
            because = f"город «{city}» не нашёлся в справочнике Яндекса, поэтому берём шире"
        else:
            because = (
                "город не указан, а онлайн-сервису он и не нужен" if "онлайн" in area.lower() else "город не указан"
            ) + ". Работаете в одном городе — укажите его в описании бизнеса или выберите здесь"
        reasons["region"] = {
            "field": "region_key",
            "default": suggested_values.get("region") or str(first["id"]),
            "label": first["name"],
            "regions": [first],
            "auto": f"Показываем рекламу в регионе «{first['name']}»: {because}.",
            "changed": f"Вы выбрали другие места. Мы советовали «{first['name']}»: {because}. Запросы и прогноз "
            "пересчитаем для выбранных мест.",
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
    fit = maps_fit(profile, options)
    if fit:
        off = ""
    elif not address:
        off = "на сайте не нашли адрес, а на Картах реклама привязана к точке на карте"
    elif works_online(profile):
        off = "вы работаете онлайн — Карты приводят тех, кто рядом с офисом, а к вам приходят не в офис"
    else:
        off = f"адрес ({address}) не в городе, который мы нашли в справочнике Яндекса, — Карты покажут не там"
    reasons["maps"] = {
        "field": "maps",
        "default": "on" if fit else "",
        "auto": f"Реклама на Яндекс Картах включена: на сайте есть адрес ({address}) — Карты приведут тех, кто рядом."
        if fit
        else f"Реклама на Яндекс Картах выключена: {off}.",
        "changed": "Вы выключили рекламу на Картах — люди рядом её не увидят. Мы советовали включить: на сайте "
        "есть адрес."
        if fit
        else f"Вы включили рекламу на Картах. Мы советовали выключить: {off}.",
    }
    goal, suggested = settings.get("goal"), profile.get("suggested_goals") or []
    if goal and suggested:
        # the action the goal was actually found for; older settings don't keep it
        matched = suggested_values.get("goal_action") or goal.get("action") or ""
        label = goal_label(suggested_values.get("goal_name") or goal["name"])
        because = f"по описанию бизнеса клиенты обычно {GOAL_WORDS.get(matched, 'обращаются')}"
        if matched and matched != suggested[0] and suggested[0] in GOAL_WORDS:
            because = (
                f"по описанию бизнеса клиенты обычно {GOAL_WORDS[suggested[0]]}, но такой цели в вашей Метрике "
                f"нет — берём ближайшую: {GOAL_WORDS[matched]}"
            )
        reasons["goal"] = {
            "field": "goal",
            "default": suggested_values.get("goal") or f"{goal['counter_id']}:{goal['goal_id']}",
            "auto": f"Результатом считаем «{label}»: {because}.",
            "changed": f"Вы выбрали другую цель. Мы советовали «{label}»: {because}.",
        }
    return reasons
