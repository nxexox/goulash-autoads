"""Scenario: the market a campaign meets. Plain JSON, every number tunable; defaults are calibrated where we have
live data (docs/SIMULATOR.md, «Калибровка»).

The hidden truth lives here too: which queries are junk for the business and which network placements are fraud.
The service never sees it; backtests score our decisions against it.
"""

import json
import random
from dataclasses import asdict, dataclass, field

# Russian search demand by hour (Moscow) and weekday, Mon..Sun; relative, normalised where used
HOURS = [0.25, 0.15, 0.1, 0.08, 0.08, 0.12, 0.3, 0.55, 0.8, 1.0, 1.1, 1.15,
         1.15, 1.15, 1.1, 1.1, 1.1, 1.1, 1.1, 1.15, 1.2, 1.1, 0.85, 0.5]  # fmt: skip
WEEKDAYS = [1.05, 1.05, 1.05, 1.05, 1.0, 0.85, 0.9]

# words that turn a commercial query into junk for almost any local business
JUNK_MODIFIERS = [
    "бесплатно", "своими руками", "вакансии", "работа", "отзывы сотрудников", "скачать", "что такое",
    "как сделать самому", "обучение", "курсы", "реферат", "видео", "фото", "игра", "авито", "б у",
]  # fmt: skip


# words that keep a query commercial: people Wordstat lists under other phrasings
GOOD_MODIFIERS = ["цена", "недорого", "рядом", "онлайн", "заказать", "стоимость", "записаться", "срочно", "где",
                  "лучше", "сколько стоит", "услуги"]  # fmt: skip


@dataclass
class Intent:
    query: str
    monthly: float  # searches a month in the campaign's regions
    junk: bool = False  # the truth: no customer behind it
    cpc: float = 30.0  # competitors' price of a click on the first page, rubles
    cr: float = 0.04  # clicks → goal conversions, when not junk


@dataclass
class Search:
    ctr: float = 0.05  # CTR at a good position for a matching title
    relevance_boost: float = 1.4  # all query words in a title
    autotargeting_share: float = 0.35  # of related queries autotargeting catches
    autotargeting_cpc: float = 1.75  # its click ÷ the phrases' entry price (sendonate live, 32 clicks at 56 ₽ vs 32 ₽)
    volume_scale: float = 0.5  # Wordstat counts overlap (a phrase includes its longer forms)
    # reach grows with the bid: with budget left the autostrategy goes up the page and autotargeting/broad match
    # catch more queries. Sendonate 27.11.2026, search only, 5 000 ₽ a day: 186 shows, 17 clicks, 884 ₽ a day —
    # ≈3.7× what the fixed demand gave (50 shows, 1–6 clicks)
    reach_elasticity: float = 2.0  # searches matched ∝ bid ** this (bid ≥ 1)


@dataclass
class Network:
    daily_impressions: float = 4000  # inventory for the audience at the competitors' bid
    # the network has shows for any budget: the autostrategy raises the bid and gets more of them. Sendonate
    # 27.11.2026, 10 000 ₽ for 2 days, search demand tiny: 32 thousand shows, 1 547 clicks, 4 538 ₽ by 11:00
    inventory_elasticity: float = 3.0  # shows ∝ bid ** this
    night_share: float = 0.5  # flat part of the network's day: apps are played at night too (search's curve × the rest)
    placements: int = 300  # sendonate: 1 124 placements in a night, the top 300 took most of the money
    fraud_share: float = 0.35  # of placements: apps and exchanges that click a lot and never convert
    fraud_weight: float = 2.0  # fraud placements get this many times more traffic
    exchange_share: float = 0.3  # of fraud placements: ad exchanges (dsp-*.yandex.ru), the rest mobile games
    ctr_good: float = 0.008
    ctr_fraud: tuple = (0.012, 0.18)  # log-uniform per placement; sendonate 27.11: 1.3% (an exchange) … 17% (mahjong)
    cpc: float = 1.3  # sendonate, live: 1.28 ₽ a click at the usual bid…
    cpc_bid_cap: float = 2.25  # …2.93 ₽ when the strategy pushes the bid to spend (27.11)
    cr_good: float = 0.01
    invalid_clicks: float = 0.25  # of fraud clicks Direct writes off the next day


@dataclass
class Strategy:
    learning_days: float = 3.0  # worse prices and noisier pacing while the strategy learns
    learning_cpc: float = 1.25
    relearn_keywords: int = 30  # more new phrases in a day than this resets the learning
    daily_overspend: float = 1.3  # Direct may spend up to 30% over a day's share of the period budget
    min_daily: float = 50.0  # rubles a day the period budget must allow, and 300 in total
    min_total: float = 300.0


@dataclass
class Delays:
    stats_min: tuple = (40, 180)  # minutes before a click shows in reports
    # lag of a goal after the click: (hours, share arrived by then) knots, the shape of the Criteo attribution
    # dataset (16.5M impressions, docs/SIMULATOR.md) cut at a week; a plain (low, high) pair is the old
    # exponential lag kept for recorded scenarios
    conversion_hours: tuple = ((0.02, 0.0), (1, 0.37), (4, 0.43), (12, 0.47), (24, 0.55), (30, 0.59), (72, 0.75),
                               (168, 1.0))  # fmt: skip
    moderation_hours: tuple = (0.3, 6.0)
    report_polls: int = 1  # offline reports answer 201 this many times before the data


@dataclass
class Faults:
    error_rate: float = 0.0  # 1000 «Сервис временно недоступен» on any call
    lost_write_rate: float = 0.0  # a write applied, its response lost (HTTP 502): tests idempotency
    reject_rate: float = 0.05  # ads rejected at moderation without a visible reason


@dataclass
class Scenario:
    name: str = "default"
    seed: int = 1
    region: str = "Москва"
    balance: float = 10_000.0
    goal_id: int = 313866938
    intents: list[Intent] = field(default_factory=list)
    junk_tail: float = 0.6  # junk searches per real one, built from JUNK_MODIFIERS
    good_tail: float = 0.25  # customers' searches the business's list does not have, per real one
    search: Search = field(default_factory=Search)
    network: Network = field(default_factory=Network)
    strategy: Strategy = field(default_factory=Strategy)
    delays: Delays = field(default_factory=Delays)
    faults: Faults = field(default_factory=Faults)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=1)

    @classmethod
    def from_dict(cls, data: dict) -> "Scenario":
        parts = {"search": Search, "network": Network, "strategy": Strategy, "delays": Delays, "faults": Faults}
        kwargs = {k: v for k, v in data.items() if k not in parts and k != "intents"}
        for key, kind in parts.items():
            if key in data:
                kwargs[key] = kind(**{k: tuple(v) if isinstance(v, list) else v for k, v in data[key].items()})
        kwargs["intents"] = [Intent(**i) for i in data.get("intents", [])]
        return cls(**kwargs)

    @classmethod
    def load(cls, path: str) -> "Scenario":
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    def universe(self) -> list[Intent]:
        """Real intents plus the junk tail: each modifier glued to a real query, volumes split from the tail."""
        rng = random.Random(self.seed)
        real = [i for i in self.intents if i.monthly > 0]
        out = list(real)
        if not real or self.junk_tail <= 0:
            return out
        total = sum(i.monthly for i in real) * self.junk_tail
        picks = []
        for intent in real:
            for mod in rng.sample(JUNK_MODIFIERS, k=min(3, len(JUNK_MODIFIERS))):
                picks.append((intent, mod, rng.random() + 0.2))
        weight = sum(w for _, _, w in picks)
        seen = {i.query for i in out}
        for intent, mod, w in picks:
            query = f"{intent.query} {mod}" if rng.random() < 0.6 else f"{mod} {intent.query}"
            if query in seen:
                continue
            seen.add(query)
            out.append(Intent(query, total * w / weight, junk=True, cpc=intent.cpc * 0.6, cr=0.0))
        good = [i for i in real if not i.junk]
        if good and self.good_tail > 0:
            volume = sum(i.monthly for i in good) * self.good_tail
            extra = []
            for intent in good:
                for mod in rng.sample(GOOD_MODIFIERS, k=2):
                    query = f"{intent.query} {mod}"
                    if query not in seen:
                        seen.add(query)
                        extra.append((intent, query, rng.random() + 0.2))
            weight = sum(w for _, _, w in extra) or 1
            for intent, query, w in extra:
                out.append(Intent(query, volume * w / weight, junk=False, cpc=intent.cpc, cr=intent.cr * 0.8))
        return out
