"""Where each business is in the wizard, in the owner's words: the step, its links and the one next action."""

from dataclasses import dataclass
from datetime import date

from django.db.models import Sum
from django.urls import reverse

from .models import Business

S = Business.Stage
STEP_OF_STAGE = {
    S.COLLECTING: 1,
    S.PROFILE: 1,
    S.SEMANTICS: 2,
    S.PARAMETERS: 2,
    S.ADS: 3,
    S.PREVIEW: 3,
    S.CREATING: 3,
    S.CREATED: 4,
    S.LAUNCHED: 4,
}
CREATED = (S.CREATED, S.LAUNCHED)


@dataclass(frozen=True)
class Step:
    number: int
    title: str
    url: str | None  # None: not reachable from here


def steps(business: Business | None, current: int) -> list[Step]:
    """Back to any finished step before the campaign exists; after that, everything lives on the campaign screen."""
    titles = ["О бизнесе", "Реклама и бюджет", "Проверка и запуск", "Результаты"]
    if business is None:
        return [Step(i, t, None) for i, t in enumerate(titles, 1)]
    if business.stage in CREATED:
        campaign = reverse("business_campaign", args=[business.pk])
        results = reverse("business_results", args=[business.pk])
        return [
            Step(1, titles[0], None),
            Step(2, titles[1], None),
            Step(3, titles[2], campaign),
            Step(4, titles[3], results),
        ]
    reached = STEP_OF_STAGE.get(business.stage, 1)
    urls = {
        1: reverse("business_profile", args=[business.pk]) if business.profiles.exists() else None,
        2: reverse("business_params", args=[business.pk]) if business.ad_settings.get("region_options") else None,
        3: reverse("business_preview", args=[business.pk]) if business.stage == S.PREVIEW else None,
    }
    return [Step(i, t, urls.get(i) if i <= reached and i != current else None) for i, t in enumerate(titles, 1)]


@dataclass(frozen=True)
class Card:
    business: Business
    status: str
    action: str
    url: str
    spent: object


def card(business: Business) -> Card:
    detail = reverse("business_detail", args=[business.pk])
    campaign = business.platform_objects.filter(kind="campaign").first()
    state = campaign.last_state if campaign else {}
    spent = None
    if business.stage in CREATED and business.ad_settings.get("start"):
        period = (date.fromisoformat(business.ad_settings["start"]), date.fromisoformat(business.ad_settings["end"]))
        spent = business.stats.filter(date__range=period).aggregate(total=Sum("cost"))["total"] or 0
    if business.stage == S.LAUNCHED:
        if state.get("State") == "SUSPENDED":
            status = "на паузе"
        elif state.get("Status") == "MODERATION":
            status = "Яндекс проверяет объявления"
        elif state.get("Status") == "REJECTED":
            status = "есть отклонённые объявления"
        else:
            status = "реклама работает"
        return Card(business, status, "Результаты", reverse("business_results", args=[business.pk]), spent)
    if business.stage == S.CREATED:
        return Card(business, "создано, ещё не запущено", "Запустить", detail, spent)
    texts = {
        S.COLLECTING: ("изучаем сайт", "Посмотреть"),
        S.PROFILE: ("ждёт проверки описания", "Проверить описание"),
        S.SEMANTICS: ("подбираем запросы", "Посмотреть"),
        S.PARAMETERS: ("ждёт бюджета", "Указать бюджет"),
        S.ADS: ("готовим объявления", "Посмотреть"),
        S.PREVIEW: ("готово к созданию", "Проверить и создать"),
        S.CREATING: ("создаём в Директе", "Посмотреть"),
    }
    status, action = texts.get(business.stage, ("", "Открыть"))
    return Card(business, status, action, detail, spent)
