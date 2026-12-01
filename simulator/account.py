"""One advertiser account in the simulator: objects, their statuses, money, the virtual clock and the event log.

API handlers live in `api.py`, the market in `market.py`, reports in `reports.py`; this module only keeps state.
"""

import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .scenario import Scenario
from .words import Keyword

MSK = ZoneInfo("Europe/Moscow")
TICK = timedelta(minutes=10)


@dataclass
class Bucket:
    """Traffic of one hour for one (group, network, query or placement): what reports aggregate."""

    hour: datetime
    campaign_id: int
    ad_group_id: int
    network: str  # SEARCH | AD_NETWORK
    key: str  # the search query or the placement
    criterion: str  # the phrase that matched, or ---autotargeting
    criterion_type: str  # KEYWORD | AUTOTARGETING
    visible_at: datetime
    impressions: int = 0
    clicks: int = 0
    cost: float = 0.0
    conversions: list[datetime] = field(default_factory=list)  # when each goal reached Metrika
    refund: float = 0.0  # invalid clicks written off later
    refund_at: datetime | None = None
    refunded: bool = False
    expected: float = 0.0  # goals the clicks are worth on average: the noise-free measure for experiments


@dataclass
class Campaign:
    id: int
    name: str
    start: date
    end: date
    limit: float  # rubles, the period budget
    search: dict  # BiddingStrategy.Search as Direct stores it
    network: dict
    negatives: list[str] = field(default_factory=list)
    excluded_sites: list[str] = field(default_factory=list)
    schedule: list[list[int]] | None = None  # 7 × 24 percent, None = all day
    counter_ids: list[int] = field(default_factory=list)
    raw: dict = field(default_factory=dict)  # everything else the add/update sent
    suspended: bool = False
    archived: bool = False
    ever_shown: bool = False
    spent: float = 0.0  # in the current period
    spent_by_day: dict[date, float] = field(default_factory=dict)
    day_target: dict[date, float] = field(default_factory=dict)
    bid: float = 1.0  # the autostrategy's bid factor, its pacing controller
    net_bid: float = 1.0
    learning_until: datetime | None = None
    new_keywords: dict[date, int] = field(default_factory=dict)


@dataclass
class AdGroup:
    id: int
    campaign_id: int
    name: str
    regions: list[int]


@dataclass
class KeywordItem:
    id: int
    ad_group_id: int
    text: str
    autotargeting: dict | None = None
    parsed: Keyword | None = None
    state: str = "ON"


@dataclass
class Ad:
    id: int
    ad_group_id: int
    campaign_id: int
    body: dict  # ResponsiveAd
    status: str = "DRAFT"  # DRAFT | MODERATION | ACCEPTED | REJECTED
    clarification: str = "Черновик."
    decide_at: datetime | None = None
    served_version: dict | None = None  # what is shown while a new version is moderated
    quality: float = 1.0
    suspended: bool = False  # Ads.suspend: the group stops serving once all its ads are suspended


class Account:
    def __init__(self, scenario: Scenario, now: datetime | None = None, realtime: bool = False):
        self.scenario = scenario
        self.rng = random.Random(scenario.seed)  # the API: moderation lags, faults
        self.market_rng = random.Random(scenario.seed)  # re-seeded every tick: same demand whatever we decide
        self.realtime = realtime
        self.now = (now or datetime.now(MSK)).astimezone(MSK)
        self.simulated_to = self.now
        self.balance = scenario.balance
        self.campaigns: dict[int, Campaign] = {}
        self.groups: dict[int, AdGroup] = {}
        self.keywords: dict[int, KeywordItem] = {}
        self.ads: dict[int, Ad] = {}
        self.sitelinks: dict[int, dict] = {}
        self.callouts: dict[int, str] = {}
        self.images: dict[str, dict] = {}
        self.client = {"Login": "sim-login", "TinInfo": None, "Organization": None}
        self.buckets: dict[tuple, Bucket] = {}
        self.reports: dict[str, int] = {}  # ReportName → polls left before the data
        self.forecasts: dict[int, list[str]] = {}
        self.units_spent = 0
        self.cache: dict = {}  # matching results; cleared by every write
        self.calls: list[dict] = []  # every API call: service, method, error — for the backtest summary
        self._next = 700_000_000
        self.universe = scenario.universe()
        from .market import placements

        self.placements = placements(scenario, self.rng)

    # --- ids and clock ----------------------------------------------------------------------------------------

    def new_id(self) -> int:
        self._next += self.rng.randint(1, 9)
        return self._next

    def demand(self):
        """(universe, cumulative monthly volumes, total) for drawing searches; fixed for the account's life."""
        if not hasattr(self, "_demand"):
            from itertools import accumulate

            cumulative = list(accumulate(i.monthly for i in self.universe))
            self._demand = (self.universe, cumulative, cumulative[-1] if cumulative else 0.0)
        return self._demand

    def advance(self, to: datetime) -> None:
        """Runs the market tick by tick up to `to`; the clock never goes back."""
        from .market import apply_refunds, tick

        to = to.astimezone(MSK)
        while self.simulated_to + TICK <= to:
            self.now = max(self.now, self.simulated_to)
            self._moderate()
            self.market_rng.seed(f"{self.scenario.seed}:{self.simulated_to.isoformat()}")
            tick(self, self.simulated_to)
            if self.simulated_to.minute == 0:
                apply_refunds(self)
            self.simulated_to += TICK
        self.now = max(self.now, to)
        self._moderate()
        apply_refunds(self)

    def sync_clock(self) -> None:
        if self.realtime:
            self.advance(datetime.now(MSK))

    def _moderate(self) -> None:
        from .market import moderation_verdict

        for ad in self.ads.values():
            if ad.status == "MODERATION" and ad.decide_at and ad.decide_at <= self.now:
                reason = moderation_verdict(ad.body, self.rng, self.scenario.faults.reject_rate)
                if reason:
                    ad.status, ad.clarification = "REJECTED", f"Отклонено. {reason}"
                else:
                    ad.status, ad.clarification, ad.served_version = "ACCEPTED", "Принято модерацией.", ad.body
                ad.decide_at = None
                self.cache.clear()  # what is served changed: matching and the ads' look are recomputed

    # --- derived state ----------------------------------------------------------------------------------------

    def campaign_ads(self, campaign_id: int) -> list[Ad]:
        return [a for a in self.ads.values() if a.campaign_id == campaign_id]

    def campaign_status(self, c: Campaign) -> tuple[str, str, str]:
        """(State, Status, StatusClarification) in Direct's words."""
        ads = self.campaign_ads(c.id)
        if c.archived:
            return "ARCHIVED", "ACCEPTED", "Кампания перенесена в архив."
        statuses = {a.status for a in ads} | {"ACCEPTED" for a in ads if a.served_version}
        if "ACCEPTED" not in statuses:
            if "MODERATION" in statuses:
                return "OFF", "MODERATION", "Идёт модерация."
            if statuses and statuses <= {"REJECTED"}:
                return "OFF", "REJECTED", "Объявления отклонены модерацией."
            return "OFF", "DRAFT", "Черновик."
        if c.suspended:
            return "SUSPENDED", "ACCEPTED", "Остановлена."
        today = self.now.date()
        if today > c.end:
            return "ENDED", "ACCEPTED", "Кампания завершена."
        if self.balance <= 0:
            return "OFF", "ACCEPTED", "Нет денег на счёте."
        if today < c.start:
            return "OFF", "ACCEPTED", f"Показы начнутся {c.start:%d.%m.%Y}."
        if c.spent >= c.limit - 0.01:
            return "ON", "ACCEPTED", "Бюджет на период исчерпан."
        return "ON", "ACCEPTED", f"Активна. Дата окончания кампании {c.end:%d.%m.%Y}"

    def serving_ads(self, ad_group_id: int) -> list[Ad]:
        return [a for a in self.ads.values() if a.ad_group_id == ad_group_id and a.served_version and not a.suspended]

    def group_keywords(self, ad_group_id: int) -> list[KeywordItem]:
        return [k for k in self.keywords.values() if k.ad_group_id == ad_group_id and k.state == "ON"]

    def bucket(self, hour, campaign_id, group_id, network, key, criterion, ctype) -> Bucket:
        k = (hour, campaign_id, group_id, network, key, criterion)
        b = self.buckets.get(k)
        if b is None:
            delay = self.market_rng.uniform(*self.scenario.delays.stats_min)
            b = Bucket(
                hour, campaign_id, group_id, network, key, criterion, ctype, hour + timedelta(minutes=60 + delay)
            )
            self.buckets[k] = b
        return b
