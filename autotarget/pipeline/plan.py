"""Step 8: the plan — exactly what will be created in Direct, plus its description in plain language.

The plan is built from the current state (profile, settings, groups, ads), shown on the preview screen and
frozen as a Plan version when the owner presses «Создать». The executor works only from a frozen plan.
"""

from datetime import date
from decimal import Decimal

from autotarget.businesses.ad_settings import goal_label
from autotarget.businesses.models import Business

from . import organizations, photos

STRATEGY_CONVERSIONS = "WB_MAXIMUM_CONVERSION_RATE"
STRATEGY_CLICKS = "WB_MAXIMUM_CLICKS"
AUTOTARGETING = {"exact": True, "narrow": True, "alternative": False, "accessory": False, "broader": False}


def build(business: Business) -> dict:
    settings = business.ad_settings
    goal = settings.get("goal")
    if (settings.get("site_check") or {}).get("tracking_broken"):
        goal = None  # Metrika does not fire on the ad pages: «максимум конверсий» would learn from nothing
    network = bool(settings["placements"].get("network"))
    library = settings.get("photos", [])
    clusters = business.clusters.filter(is_selected=True).order_by("-priority").prefetch_related("ad_drafts")
    groups = []
    for cluster in clusters:
        draft = cluster.ad_drafts.filter(is_enabled=True).first()
        if draft is None or not cluster.keywords:
            continue
        groups.append(
            {
                "key": f"group-{cluster.pk}",
                "name": cluster.name,
                "keywords": cluster.keywords,
                "autotargeting": AUTOTARGETING,
                "landing_url": cluster.landing_url or business.site_url,
                "titles": draft.titles,
                "texts": draft.texts,
                "photos": [p["url"] for p in photos.for_group(library, cluster.name)] if network else [],
            }
        )
    return {
        "campaign": {
            "name": f"{business.name or business.site_url} — EasyTarget",
            "start": settings["start"],
            "end": settings["end"],
            "budget": settings["budget"],
            "regions": [r["id"] for r in settings["regions"]],
            "placements": {"search": True, **settings["placements"]},
            "schedule": settings["schedule"],
            "negative_keywords": list(business.negative_keywords.order_by("phrase").values_list("phrase", flat=True)),
            "strategy": STRATEGY_CONVERSIONS if goal else STRATEGY_CLICKS,
            "goal": goal,
            "counter_ids": [goal["counter_id"]] if goal else [],
        },
        "groups": groups,
        "sitelinks": settings.get("sitelinks", []),
        "callouts": settings.get("callouts", []),
        "photos": photos.enabled(library) if network else [],  # uploaded once, each ad gets its own (groups)
        "organization": _organization(business),
    }


def _organization(business: Business) -> dict | None:
    """The main checked point in the Yandex directory: its card (address, hours, rating) is shown with the ads."""
    profile = business.profiles.first()
    point = organizations.main_point((profile.data if profile else {}).get("organizations", []))
    return {"id": point["id"], "name": point["name"], "address": point["address"]} if point else None


def summary(plan: dict) -> list[str]:
    """What the owner reads before launching; every line is something they can check and change."""
    c = plan["campaign"]
    places = ["в поиске Яндекса"]
    if c["placements"].get("network"):
        places.append("на сайтах и в приложениях")
    if c["placements"].get("maps"):
        places.append("на Яндекс Картах")
    hours = (
        "круглосуточно"
        if c["schedule"]["mode"] != "hours"
        else f"с {c['schedule']['from']}:00 до {c['schedule']['to']}:00"
    )
    start, end = date.fromisoformat(c["start"]), date.fromisoformat(c["end"])
    result = (
        goal_label(c["goal"]["name"]).lower() if c["goal"] else "переходы на сайт (в Метрике нет цели для вашего сайта)"
    )
    org = plan.get("organization")
    card = [f"Под объявлениями покажем вашу карточку из Яндекс Карт: {org['name']}, {org['address']}."] if org else []
    return [
        f"Покажем рекламу {', '.join(places)}, {hours}.",
        f"С {start:%d.%m} по {end:%d.%m} потратим не больше {Decimal(c['budget']):,.0f} ₽.".replace(",", " "),
        f"Яндекс будет приводить людей, которые совершат действие: {result}.",
        f"Рекламируем {plural(len(plan['groups']), 'услугу', 'услуги', 'услуг')}: "
        + ", ".join(g["name"] for g in plan["groups"])
        + ".",
        f"Не показываем рекламу по {plural(len(c['negative_keywords']), 'слову', 'словам', 'словам')}, "
        "которые не про ваш бизнес.",
    ] + card


def plural(n: int, one: str, few: str, many: str) -> str:
    """1 услугу, 2 услуги, 5 услуг — Russian number agreement."""
    tail = n % 100
    form = many if 11 <= tail <= 14 else one if n % 10 == 1 else few if 2 <= n % 10 <= 4 else many
    return f"{n} {form}"
