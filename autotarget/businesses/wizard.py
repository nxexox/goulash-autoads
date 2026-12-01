"""Where each business is in the wizard, in the owner's words: the step, its links and the one next action."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlparse

from django.urls import reverse
from django.utils import timezone

from autotarget.pipeline.plan import plural

from .ad_settings import site_counters
from .models import Business

S = Business.Stage
STEP_OF_STAGE = {
    S.COLLECTING: 1,
    S.PROFILE: 1,
    S.SEMANTICS: 2,
    S.PARAMETERS: 2,
    S.ADS: 2,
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
    note: str = ""  # «Сайт: 2 проблемы» on «Проверка и запуск»


def steps(business: Business | None, current: int) -> list[Step]:
    """Back to any finished step before the campaign exists; after that, everything lives on the campaign screen."""
    titles = ["О бизнесе", "Реклама и бюджет", "Проверка и запуск", "Результаты"]
    if business is None:
        return [Step(i, t, None) for i, t in enumerate(titles, 1)]
    problems = int((business.ad_settings.get("site_check") or {}).get("problems") or 0)
    note = f"Сайт: {plural(problems, 'проблема', 'проблемы', 'проблем')}" if problems else ""
    if business.stage in CREATED:
        campaign = reverse("business_campaign", args=[business.pk])
        results = reverse("business_results", args=[business.pk])
        return [
            Step(1, titles[0], None),
            Step(2, titles[1], None),
            Step(3, titles[2], campaign, note),
            Step(4, titles[3], results),
        ]
    reached = STEP_OF_STAGE.get(business.stage, 1)
    urls = {
        1: reverse("business_profile", args=[business.pk]) if business.profiles.exists() else None,
        2: reverse("business_params", args=[business.pk]) if business.ad_settings.get("region_options") else None,
        3: reverse("business_preview", args=[business.pk])
        if business.stage == S.PREVIEW and business.ad_settings.get("reviewed")
        else None,
    }
    return [
        Step(i, t, urls.get(i) if i <= reached and i != current else None, note if i == 3 else "")
        for i, t in enumerate(titles, 1)
    ]


# Minutes left to a created campaign, by wizard step — shown on draft rows so the owner knows it is quick.
MINUTES_LEFT = {1: 5, 2: 3, 3: 2}
RUNNING = (S.COLLECTING, S.SEMANTICS, S.ADS, S.CREATING)
NO_SHOWS_AFTER = timedelta(hours=24)
COLORS = ["#6366f1", "#0ea5e9", "#f59e0b", "#10b981", "#ec4899", "#8b5cf6"]
GROUPS = [
    ("all", "Все"),
    ("running", "Работают"),
    ("drafts", "Черновики"),
    ("stopped", "Остановлены"),
    ("sim", "Симуляции"),
]


@dataclass(frozen=True)
class Card:
    business: Business
    status: str
    action: str
    url: str
    spent: object
    tone: str = "idle"  # ok / warn / bad / run / idle — the colour of the status chip
    budget: Decimal | None = None
    requests: int | None = None
    note: str = ""  # one line under the status: steps left, wait time
    step: int = 0  # wizard step for drafts, 0 once created
    todo: "Todo | None" = None  # what the owner has to decide here, if anything
    sim_progress: int | None = None  # a simulator run being computed: percent done
    tracking: str = ""  # why requests are not counted: no_metrika / no_goal; empty — counted or not created yet
    alert: str = ""  # the to-do that needs the owner here (bad/warn, not hidden): a warning sign by the name

    @property
    def host(self) -> str:
        """Domain for the favicon."""
        return (urlparse(self.business.site_url).hostname or "").removeprefix("www.")

    @property
    def group(self) -> str:
        """Which tab of the campaign list the card belongs to; simulator runs only in their own tab."""
        if self.business.ad_settings.get("simulated"):
            return "sim"
        if self.step or self.business.stage == S.CREATED:
            return "drafts"
        return "running" if self.tone in ("ok", "run", "bad") and self.status != "не получилось" else "stopped"

    @property
    def color(self) -> str:
        return COLORS[self.business.pk % len(COLORS)]

    @property
    def site(self) -> str:
        return self.business.site_url.removeprefix("https://").removeprefix("http://").rstrip("/")

    @property
    def spent_share(self) -> int:
        if not self.budget or self.spent is None:
            return 0
        return min(100, int(self.spent * 100 / self.budget))

    @property
    def cost_per_request(self) -> Decimal | None:
        return (self.spent / self.requests).quantize(Decimal(1)) if self.requests and self.spent else None


@dataclass(frozen=True)
class Todo:
    level: str  # bad: shows stopped or money at risk; warn: needs a decision; ok: a step is waiting
    title: str
    text: str
    action: str
    url: str
    key: str = ""  # business + kind of task: what «Скрыть» remembers


def card(business: Business) -> Card:
    detail = reverse("business_detail", args=[business.pk])
    campaign_url = reverse("business_campaign", args=[business.pk])
    campaign = business.platform_objects.filter(kind="campaign").first()
    state = campaign.last_state if campaign else {}
    settings = business.ad_settings
    if business.stage in CREATED and settings.get("start"):
        period = (date.fromisoformat(settings["start"]), date.fromisoformat(settings["end"]))
        rows = list(business.stats.filter(date__range=period))
        spent = sum((r.cost for r in rows), Decimal(0))
        counted = bool(settings.get("goal")) or any(r.conversions for r in rows)
        money = {
            "spent": spent,
            "budget": Decimal(str(settings.get("budget") or 0)) or None,
            # no goal — requests are not counted at all: «0» would be a lie
            "requests": sum(sum(r.conversions.values()) for r in rows) if counted else None,
            "tracking": "" if counted else _tracking_gap(business),
        }
    else:
        period, money = None, {"spent": None}
    name = str(business)

    if settings.get("simulated"):  # a simulator run: while it computes it is «in work», not «ended»
        run = business.sim_runs.first()
        if run and run.status == "running":
            eta = run.eta()
            note = f"{int(run.progress * 100)}%" + (f" · до {timezone.localtime(eta):%H:%M}" if eta else "")
            return Card(business, "идёт симуляция", "Смотреть", campaign_url, tone="run", note=note,
                        sim_progress=int(run.progress * 100), **money)  # fmt: skip
        label = {"stopped": "симуляция остановлена", "failed": "симуляция не удалась"}.get(
            run.status if run else "", "симуляция завершена"
        )
        return Card(business, label, "Смотреть", campaign_url, tone="ok" if label.endswith("завершена") else "idle",
                    **money)  # fmt: skip

    if business.stage == S.LAUNCHED:
        results = reverse("business_results", args=[business.pk])
        last_pause = business.changes.filter(action="pause").first()
        if state.get("State") == "ARCHIVED":
            return Card(business, "в архиве Директа", "Результаты", results, tone="idle", **money)
        if (period and period[1] < date.today()) or state.get("State") == "ENDED":
            todo = Todo(
                "warn",
                f"Срок рекламы «{name}» закончился",
                "Показы остановлены. Укажите новый срок и бюджет, чтобы продолжить.",
                "Продлить",
                campaign_url,
            )
            return Card(business, "срок закончился", "Продлить", campaign_url, tone="idle", todo=todo, **money)
        if state.get("State") == "SUSPENDED":
            if last_pause and last_pause.reason_code == "budget_guard":
                todo = Todo(
                    "warn",
                    f"«{name}» на паузе: бюджет почти израсходован",
                    "Мы остановили показы, чтобы не потратить больше лимита. Увеличьте бюджет, если хотите продолжить.",
                    "Изменить бюджет",
                    campaign_url,
                )
                return Card(
                    business, "пауза: лимит близко", "Изменить бюджет", campaign_url, tone="warn", todo=todo, **money
                )
            return Card(business, "на паузе", "Результаты", results, tone="idle", **money)
        if state.get("Status") == "REJECTED":
            todo = Todo(
                "bad",
                f"Яндекс отклонил объявления «{name}»",
                "Часть объявлений не показывается. Посмотрите причину и поправьте текст.",
                "Исправить",
                campaign_url + "#ads",
            )
            return Card(
                business, "есть отклонённые объявления", "Исправить", campaign_url, tone="bad", todo=todo, **money
            )
        if state.get("Status") == "MODERATION":
            return Card(
                business,
                "Яндекс проверяет объявления",
                "Результаты",
                results,
                tone="run",
                note="обычно до нескольких часов",
                **money,
            )
        if _no_shows(business):
            todo = Todo(
                "bad",
                f"У «{name}» нет показов больше суток",
                "Реклама включена, но Яндекс её не показывает. Частая причина — ограничение в Директе, "
                "например не хватает данных для маркировки. Откройте кампанию в Директе: там видна причина.",
                "Открыть в Директе",
                "https://direct.yandex.ru/dna/grid/campaigns",
            )
            return Card(business, "нет показов", "Результаты", results, tone="bad", todo=todo, **money)
        return Card(business, "реклама работает", "Результаты", results, tone="ok", **money)

    if business.stage == S.CREATED:
        todo = Todo(
            "ok",
            f"Реклама «{name}» создана — осталось запустить",
            "Кампания лежит в Директе черновиком. Показы начнутся после запуска и проверки Яндекса.",
            "Запустить",
            detail,
        )
        return Card(business, "создано, ещё не запущено", "Запустить", detail, tone="idle", todo=todo, **money)

    texts = {
        S.COLLECTING: ("изучаем сайт", "Посмотреть", "около минуты, можно закрыть страницу"),
        S.PROFILE: ("ждёт проверки описания", "Проверить описание", ""),
        S.SEMANTICS: ("подбираем запросы", "Посмотреть", "2–4 минуты, можно закрыть страницу"),
        S.PARAMETERS: ("ждёт бюджета", "Указать бюджет", ""),
        S.ADS: ("готовим объявления", "Посмотреть", "около минуты, можно закрыть страницу"),
        S.PREVIEW: ("готово к созданию", "Проверить и создать", ""),
        S.CREATING: ("создаём в Директе", "Посмотреть", "около минуты"),
    }
    status, action, note = texts.get(business.stage, ("", "Открыть", ""))
    step = STEP_OF_STAGE.get(business.stage, 1)
    todo = None
    if business.stage in RUNNING:
        last = business.step_runs.order_by("-started_at").first()
        if last and last.status == "failed":
            todo = Todo(
                "bad",
                f"Не получилось подготовить «{name}»",
                "Сервис Яндекса не ответил или сайт не открылся. Обычно помогает повторить через минуту.",
                "Посмотреть",
                detail,
            )
            return Card(business, "не получилось", "Посмотреть", detail, None, tone="bad", step=step, todo=todo)
        return Card(business, status, action, detail, None, tone="run", note=note, step=step)
    minutes = MINUTES_LEFT.get(step)
    note = f"осталось {plural(4 - step, 'шаг', 'шага', 'шагов')} — около {minutes} минут" if minutes else ""
    todo_texts = {
        S.PROFILE: (
            "Проверьте описание бизнеса «{}»",
            "Из него получатся объявления и запросы. Пункты с меткой «проверьте» мы предположили.",
        ),
        S.PARAMETERS: ("Укажите бюджет для «{}»", "Настройки подготовлены — осталось решить, сколько потратить."),
        S.PREVIEW: ("Объявления «{}» готовы", "Проверьте тексты и создайте рекламу в Директе."),
    }
    if business.stage in todo_texts:
        title, text = todo_texts[business.stage]
        todo = Todo("warn" if business.stage == S.PROFILE else "ok", title.format(name), text, action, detail)
    return Card(business, status, action, detail, None, tone="idle", note=note, step=step, todo=todo)


def _tracking_gap(business: Business) -> str:
    """No Metrika counter on the site at all, or a counter without a chosen goal."""
    metrika = business.ad_account.metrika if business.ad_account else []
    return "no_goal" if site_counters(metrika or [], business.site_url) else "no_metrika"


def _no_shows(business: Business) -> bool:
    """Launched, on, approved — and still no impressions a day after the last start: Yandex limits it somehow."""
    started = business.changes.filter(action__in=["launch", "resume"]).first()
    if not started or timezone.now() - started.created_at < NO_SHOWS_AFTER:
        return False
    return not business.stats.filter(date__gte=started.created_at.date(), impressions__gt=0).exists()


@dataclass(frozen=True)
class Overview:
    cards: list[Card]
    todos: list[Todo]
    spent: Decimal
    budget: Decimal
    requests: int
    sales: int
    launched: int = 0  # campaigns in the totals: launched ones; drafts in Direct spend nothing
    counted: int = 0  # of them, where requests are counted
    counted_spent: Decimal = Decimal(0)  # spend of those: the price of a request is computed only over them
    gaps: tuple = ()  # tracking gaps of the launched campaigns where requests are not counted
    cost_range: tuple | None = None  # (min, max) price of a request when campaigns differ

    @property
    def spent_share(self) -> int:
        return min(100, int(self.spent * 100 / self.budget)) if self.budget else 0

    @property
    def cost_per_request(self) -> Decimal | None:
        """Total spend ÷ total requests over campaigns that count requests (weighted, not an average of prices)."""
        spent = self.counted_spent or self.spent
        return (spent / self.requests).quantize(Decimal(1)) if self.requests and spent else None

    @property
    def gap(self) -> str:
        """The main reason requests are not counted somewhere: a missing counter outweighs a missing goal."""
        return "no_metrika" if "no_metrika" in self.gaps else ("no_goal" if self.gaps else "")

    @property
    def real(self) -> list:
        return [c for c in self.cards if c.group != "sim"]

    @property
    def simulations(self) -> int:
        return len(self.cards) - len(self.real)

    @property
    def running(self) -> int:
        """Campaigns showing ads in Direct now; simulator runs never count."""
        return sum(1 for c in self.real if c.tone == "ok")


LEVELS = {"bad": 0, "warn": 1, "ok": 2}


def overview(businesses, hidden: set[str] = frozenset()) -> Overview:
    """The home screen: every campaign in owner's words, totals over current periods, decisions — most urgent first.
    Simulator runs are listed (their own tab) but never count in the totals or the to-dos."""
    from dataclasses import replace

    cards = [card(b) for b in businesses]
    real = [c for c in cards if c.group != "sim"]
    # totals: launched campaigns only — a draft in Direct has a budget but spends nothing
    live = [c for c in real if c.spent is not None and c.business.stage == S.LAUNCHED]
    counted = [c for c in live if c.requests is not None]
    sales = 0
    for c in live:
        settings = c.business.ad_settings
        sales += c.business.sales.filter(date__range=(settings["start"], settings["end"])).count()
    todos = [(c.business.pk, replace(c.todo, key=f"{c.business.pk}:{c.todo.title}")) for c in real if c.todo]
    todos = sorted(((pk, t) for pk, t in todos if t.key not in hidden), key=lambda x: LEVELS[x[1].level])
    alerts: dict[int, str] = {}
    for pk, t in todos:
        if t.level in ("bad", "warn"):
            alerts.setdefault(pk, t.title)
    prices = sorted(c.cost_per_request for c in counted if c.cost_per_request)
    return Overview(
        cards=[replace(c, alert=alerts[c.business.pk]) if c.business.pk in alerts else c for c in cards],
        todos=[t for _, t in todos],
        spent=sum((c.spent for c in live), Decimal(0)),
        budget=sum((c.budget or Decimal(0) for c in live), Decimal(0)),
        requests=sum(c.requests for c in counted),
        sales=sales,
        launched=len(live),
        counted=len(counted),
        counted_spent=sum((c.spent for c in counted), Decimal(0)),
        gaps=tuple(c.tracking for c in live if c.requests is None),
        cost_range=(prices[0], prices[-1]) if len(prices) > 1 and prices[0] != prices[-1] else None,
    )
