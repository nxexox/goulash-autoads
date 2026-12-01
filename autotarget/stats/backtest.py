"""Backtest: our real code (executor, statistics sync, budget guard, daily loop) against the Direct simulator.

Everything runs in one process inside a transaction that is rolled back: the business is taken as it is in the
database, its Direct objects and statistics are hidden for the run, nothing is kept. Every HTTP call of the
service goes to the simulator (the transport is forced for all clients), the clock is virtual, the query judge
is an oracle over the simulator's truth with a set error rate — so a run costs nothing and takes seconds.

    python manage.py sim_backtest --business 8 --days 14 --budget 7000 --seed 1
"""

import contextlib
import logging
import math
import random
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest import mock

import httpx
from django.db import transaction
from django.db.models import Sum

from autotarget.businesses.models import Business
from autotarget.campaigns.models import Plan
from autotarget.pipeline import plan as plans
from autotarget.pipeline import semantics
from simulator import MSK, Account, Intent, Scenario, SimTransport
from simulator.api import truth
from simulator.words import blocked, lemmas

log = logging.getLogger(__name__)
GOAL_ID = 313866938  # the simulator's default goal
LABEL_CR = {"relevant": 0.05, "partial": 0.02}


# --- scenario from a real business ----------------------------------------------------------------------------


def scenario_from_business(
    business: Business, seed: int = 1, label_noise: float = 0.1, cr_spread: float = 0.0
) -> Scenario:
    """The business's own demand: Wordstat phrases with their monthly counts, the forecast's click price per group.
    The truth «junk» follows our judge's labels with `label_noise` of them flipped — the market must not agree
    with us by construction. `cr_spread` — services convert differently (lognormal σ of a hidden per-group factor,
    the mean kept): the optimiser does not see it and has to learn it from requests."""
    from autotarget.stats.auction import FORECAST_TO_AUCTION

    rng = random.Random(seed)
    auction = (business.ad_settings.get("auction") or {}).get("prices") or {}  # live, per phrase, when in Direct
    prices = {}
    for c in business.clusters.all():
        f = c.forecast or {}
        clicks, budget = f.get("clicks") or 0, float(f.get("budget") or 0)
        live = sorted(auction[k] for k in c.keywords or [] if k in auction)
        if live:
            prices[c.pk] = live[len(live) // 2]
        elif clicks and budget:
            prices[c.pk] = budget / clicks * FORECAST_TO_AUCTION
    default_cpc = sorted(prices.values())[len(prices) // 2] if prices else 30.0 * FORECAST_TO_AUCTION
    intents = []
    for q in business.queries.exclude(frequency=0):
        junk = q.label == "irrelevant" or (q.label == "partial" and rng.random() < 0.5)
        if rng.random() < label_noise:
            junk = not junk
        cpc = auction.get(q.phrase) or prices.get(q.cluster_id, default_cpc)  # the entry; autotargeting pays more
        cr = 0.0 if junk else LABEL_CR.get(q.label, 0.03) * _cr_factor(seed, q.cluster_id, cr_spread)
        intents.append(Intent(q.phrase, float(q.frequency), junk, round(cpc, 2), round(cr, 5)))
    return Scenario(name=f"business-{business.pk}", seed=seed, intents=intents)


def _cr_factor(seed: int, cluster_id, spread: float) -> float:
    if not spread:
        return 1.0
    rng = random.Random(f"cr-{seed}-{cluster_id}")  # its own stream: the rest of the scenario stays the same
    return math.exp(rng.gauss(0, spread) - spread**2 / 2)


# --- the run --------------------------------------------------------------------------------------------------


@dataclass
class Options:
    days: int = 14
    budget: Decimal = Decimal(7000)
    loop: bool = True  # the daily loop (negatives, new phrases, excluded sites)
    hourly_loop: bool = True  # the optimiser every hour, as live since 27.11.2026; False — once a day at 7:00
    guard: bool = True
    guard_every: int = 60  # minutes; the live test ran every 10
    judge_error: float = 0.1  # the oracle mislabels this share of queries
    network: bool | None = None  # None — as the business has it
    goal: bool = False  # «максимум конверсий» by a Metrika goal instead of «максимум кликов»
    direct_budget: Decimal | None = None  # Direct's own limit above ours, as in the live guard test
    report_goal: bool = False  # a Metrika goal counted in reports while the strategy stays by clicks


@dataclass
class Result:
    name: str
    limit: float
    spent: float  # what Direct really charged, refunds deducted
    reported: float  # what our statistics saw at the end
    stopped_at: str | None
    clicks: int
    conversions: int
    junk_cost: float
    fraud_cost: float
    negatives: int
    negative_words: list[str]
    good_blocked: list[str]  # real customers' queries our negatives cut off
    junk_blocked: int
    sites: int
    sites_fraud: int
    keywords_added: int
    search_cost: float = 0.0
    network_cost: float = 0.0
    good_blocked_share: float = 0.0  # of the customers' monthly searches
    keywords_good: int = 0  # added phrases that are really customers'
    expected_conversions: float = 0.0  # what the clicks are worth on average: comparisons without the dice
    errors: list[str] = field(default_factory=list)
    days: list[dict] = field(default_factory=list)

    @property
    def cpa(self) -> float | None:
        return round(self.spent / self.conversions, 1) if self.conversions else None


_REAL_HTTP = httpx.Client


def _jpeg(url: str) -> bytes:
    """The photo the executor downloads: the real one (the market scores how it fits the ad, simulator/vision.py),
    cached on disk so reruns do not fetch again; a plain picture when it cannot be had."""
    import hashlib
    import io
    from pathlib import Path

    from django.conf import settings
    from PIL import Image

    cache = Path(settings.MEDIA_ROOT) / "sim-photos" / hashlib.md5(url.encode()).hexdigest()
    if cache.exists() and getattr(settings, "SIM_REAL_PHOTOS", True):
        return cache.read_bytes()
    data = None
    if not getattr(settings, "SIM_REAL_PHOTOS", True):
        pass
    elif url.startswith(settings.MEDIA_URL):
        local = Path(settings.MEDIA_ROOT) / url.removeprefix(settings.MEDIA_URL)
        data = local.read_bytes() if local.is_file() else None
    elif url.startswith("http"):
        try:  # the real client: inside the virtual world httpx.Client is the simulator
            with _REAL_HTTP(timeout=20, follow_redirects=True) as http:
                response = http.get(url)
            data = response.content if response.status_code == 200 else None
        except Exception:  # noqa: BLE001 — a gone photo is a plain one
            data = None
    if data:
        try:
            image = Image.open(io.BytesIO(data)).convert("RGB")
            image.thumbnail((1200, 1200))  # what Direct takes; keeps CLIP and memory light
            buf = io.BytesIO()
            image.save(buf, "JPEG", quality=85)
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(buf.getvalue())
            return buf.getvalue()
        except Exception:  # not an image after all
            pass
    buf = io.BytesIO()
    Image.new("RGB", (1200, 800), (200, 180, 160)).save(buf, "JPEG")
    return buf.getvalue()


class _Crawler:
    fetch_bytes = staticmethod(_jpeg)


@contextmanager
def _virtual_world(account: Account):
    """Django's clock is the simulator's; every HTTP client of the service talks to the simulator."""
    real_client = httpx.Client

    def client(*args, **kwargs):
        kwargs["transport"] = SimTransport(account)
        return real_client(*args, **kwargs)

    def now():
        return account.now

    with ExitStack() as stack:
        stack.enter_context(mock.patch("autotarget.core.http.httpx.Client", client))
        stack.enter_context(mock.patch("django.utils.timezone.now", now))
        stack.enter_context(mock.patch("autotarget.accounts.services.access_token", lambda *a, **k: "sim-token"))
        stack.enter_context(mock.patch("autotarget.clients.site_crawler", _Crawler))
        stack.enter_context(mock.patch("autotarget.accounts.services.refresh_balance", lambda *a, **k: None))
        from autotarget.integrations.direct import ReportsClient

        def reports(*a, **k):  # polls 201 → 200 without waiting the real retryIn
            return ReportsClient(*a, **{**k, "sleep": lambda s: None})

        stack.enter_context(mock.patch("autotarget.stats.tasks.ReportsClient", reports))
        yield


def _oracle(account: Account, error: float):
    junk = {i.query for i in account.universe if i.junk}
    rng = random.Random(f"judge:{account.scenario.seed}")

    def judge(rows, known, profile, llm, model):
        out, seen = [], set()
        for row in rows:
            phrase = semantics.normalize(row.query)
            if not phrase or phrase in known or phrase in seen:
                continue
            seen.add(phrase)
            bad = row.query in junk
            if rng.random() < error:
                bad = not bad
            out.append((row, semantics.Judged(phrase, row.clicks, "irrelevant" if bad else "relevant", None)))
        return out

    return judge


def _prepare(business: Business, opts: Options, today: date) -> Plan:
    """The business as a fresh campaign starting today: no Direct objects, no statistics, our settings."""
    business.platform_objects.all().delete()
    business.stats.all().delete()
    business.changes.all().delete()
    settings = dict(business.ad_settings)
    settings.update(start=today.isoformat(), end=(today + timedelta(days=opts.days - 1)).isoformat())
    settings["budget"] = str(opts.direct_budget or opts.budget)  # Direct gets its limit; ours is set after creation
    if opts.goal:
        settings["goal"] = {"counter_id": 1, "goal_id": GOAL_ID, "name": "Заявка"}
    else:
        settings["goal"] = None
    if opts.network is not None:
        settings["placements"] = {**settings.get("placements", {}), "network": opts.network}
    business.ad_settings = settings
    business.stage = Business.Stage.CREATING
    business.save()
    snapshot = plans.build(business)
    version = (business.plans.order_by("-version").values_list("version", flat=True).first() or 0) + 1
    return Plan.objects.create(
        business=business,
        version=version,
        snapshot=snapshot,
        summary="backtest",
        budget_limit=opts.direct_budget or opts.budget,
        period_start=today,
        period_end=today + timedelta(days=opts.days - 1),
    )


class _Rollback(Exception):
    pass


# controlled experiments: each variant changes one thing of the optimiser; "base" is the code as it is
VARIANTS = {
    "base": {},
    "neg2": {"NEGATIVE_MIN_PHRASES": 2},  # a negative word needs two junk queries, not one
    "phrases": {"NEW_PHRASE_MIN_CLICKS": 0, "NEW_PHRASE_MIN_IMPRESSIONS": 3, "MAX_NEW_KEYWORDS_PER_GROUP": 20},
    "sites3": {"SUSPICIOUS_CLICKS": 3},  # fraud apps excluded after 3 clicks, not 5
    "nogroups": {"GROUP_STOPLOSS": False},  # without the service stop-loss (on since round 3)
    "groups15": {"GROUP_CPA_RATIO": 1.5},  # the same, «dearer» from 1.5× the campaign's
}
VARIANTS["all"] = {k: v for name in ("neg2", "phrases", "sites3") for k, v in VARIANTS[name].items()}


def run(
    business_id: int,
    scenario: Scenario,
    opts: Options,
    name: str = "service",
    *,
    variant: str = "base",
    keep: bool = False,
    past: bool = False,
    pace: float = 0.0,
    sim_run=None,
    isolate: bool = False,
    start_day: date | None = None,
    on_progress=None,
) -> Result:
    """`keep` — the run stays in the database on a copy of the business (marked simulated, skipped by the real
    tasks) to be seen in the cabinet; `past` — the campaign ran the last `days` days up to now; `pace` — real
    seconds per virtual step, written to the database as it goes (with `keep`), to watch it live in the cabinet."""
    from autotarget.campaigns import tasks as campaign_tasks
    from autotarget.engine import loop as loop_module
    from autotarget.stats import tasks as stats_tasks

    first = start_day or (date.today() - timedelta(days=opts.days) if past else date.today() + timedelta(days=1))
    start = datetime.combine(first, time(8), MSK)
    account = Account(scenario, now=start)
    account.balance = float(max(opts.budget, opts.direct_budget or 0)) * 1.5  # money is never what stops a backtest
    result = None
    try:
        live = keep and pace > 0
        with _virtual_world(account), contextlib.nullcontext() if live else transaction.atomic(), ExitStack() as knobs:
            for attr, value in VARIANTS[variant].items():
                knobs.enter_context(mock.patch.object(loop_module, attr, value))
            business = Business.objects.select_related("ad_account").get(pk=business_id)
            if isolate and not keep:  # a throwaway copy: the real campaign is never locked or touched
                business = clone(business, business.name)
            if keep and sim_run is not None:  # requested from the cabinet: the run already exists
                stale = sim_run.business_id  # a retry after a worker restart: the first attempt's half-made copy
                business = clone(business, business.name)
                sim_run.business = business
                sim_run.save(update_fields=["business"])
                if stale and stale not in (business_id, sim_run.source_id, sim_run.base_id):
                    Business.objects.filter(pk=stale, ad_settings__simulated=True).delete()
            elif keep:
                from autotarget.stats.models import SimRun

                business = clone(business, business.name)  # the object becomes the copy
                sim_run = SimRun.objects.create(
                    business=business, source_id=business_id, variant=variant, days=opts.days, pace=pace,
                    virtual_now=start,
                )  # fmt: skip
                SimRun.objects.filter(pk=sim_run.pk).update(started_at=datetime.now(MSK))  # real time, for the ETA
                sim_run.refresh_from_db()
            plan = _prepare(business, opts, start.date())
            with mock.patch.object(loop_module, "judge_queries", _oracle(account, opts.judge_error)):
                try:
                    result = _simulate(
                        account, business, plan, opts, name, campaign_tasks, stats_tasks, pace if live else 0, sim_run,
                        on_progress=on_progress,
                    )  # fmt: skip
                except Exception as exc:
                    if sim_run and live:
                        sim_run.status, sim_run.error = "failed", str(exc)[:1000]
                        sim_run.finished_at = datetime.now(MSK)
                        sim_run.save()
                    raise
            if keep:
                sim_run.refresh_from_db(fields=["stop_requested"])
                more = getattr(sim_run, "scale", 1.0) < 1  # the cabinet's task still computes the range
                sim_run.status = "stopped" if sim_run.stop_requested else ("running" if more else "done")
                if sim_run.status == "done":
                    sim_run.progress = getattr(sim_run, "scale", 1.0)
                sim_run.finished_at = datetime.now(MSK)
                sim_run.result = _brief(result)
                sim_run.save()
            if keep:
                business.ad_settings = {**business.ad_settings, "simulated": True, "sim_variant": variant}
                business.stage = Business.Stage.LAUNCHED
                business.save(update_fields=["ad_settings", "stage"])
                result.name = f"{name} · business {business.pk}"
                return result
            raise _Rollback
    except _Rollback:
        pass
    return result


def _brief(r: Result) -> dict:
    """What the cabinet shows of a run: totals without the per-query lists."""
    from dataclasses import asdict

    data = asdict(r)
    for key in ("good_blocked", "negative_words"):
        data[key] = len(data[key])
    data["cpa"] = r.cpa
    return data


def clone(business: Business, name: str) -> Business:
    """A copy with everything the plan needs: profile, groups, ads, queries, negative words."""
    from autotarget.campaigns.models import AdDraft
    from autotarget.semantics.models import NegativeKeyword

    profiles, clusters = list(business.profiles.all()), list(business.clusters.all())
    queries, negatives = list(business.queries.all()), list(NegativeKeyword.objects.filter(business=business))
    business.pk, business.id, business.name = None, None, name
    business.ad_settings = {**business.ad_settings, "simulated": True}
    business.save()
    for p in profiles:
        p.pk, p.business = None, business
        p.save()
    by_old = {}
    for c in clusters:
        drafts = list(AdDraft.objects.filter(cluster=c))
        old = c.pk
        c.pk, c.business = None, business
        c.save()
        by_old[old] = c
        for d in drafts:
            d.pk, d.cluster = None, c
            d.save()
    for q in queries:
        q.pk, q.business, q.cluster = None, business, by_old.get(q.cluster_id)
    business.queries.model.objects.bulk_create(queries, batch_size=1000)
    for n in negatives:
        n.pk, n.business = None, business
    NegativeKeyword.objects.bulk_create(negatives)
    return business


def _simulate(
    account, business, plan, opts, name, campaign_tasks, stats_tasks, pace: float = 0, sim_run=None, on_progress=None
) -> Result:
    errors: list[str] = []
    campaign_tasks.create_campaign(business_id=business.pk, plan_id=plan.pk)
    campaign_tasks.campaign_action(business_id=business.pk, action="launch", params={})
    business.refresh_from_db()
    # requests are counted (the cabinet, experiments by requests); the strategy stays by clicks
    if (sim_run or opts.report_goal) and not business.ad_settings.get("goal"):
        business.ad_settings = {**business.ad_settings, "goal": {"counter_id": 1, "goal_id": GOAL_ID, "name": "Заявка"}}
        business.save(update_fields=["ad_settings"])
    campaign = account.campaigns[int(business.platform_objects.get(kind="campaign").platform_id)]
    if opts.direct_budget:  # only the budget guard stands between our limit and Direct's
        business.ad_settings = {**business.ad_settings, "budget": str(opts.budget)}
        business.save(update_fields=["ad_settings"])
    limit = float(opts.budget)
    end = datetime.combine(campaign.end + timedelta(days=1), time(4), MSK)  # late statistics of the last day
    step = timedelta(minutes=opts.guard_every)
    t = account.now
    stopped_at = None
    days: dict[str, dict] = {}
    first, ticks = t, 0
    while t < end:
        t += step
        account.advance(t)
        ticks += 1
        if on_progress is not None and ticks % 24 == 0:  # a background run (the range): the bar keeps moving
            on_progress(min((t - first) / (end - first), 1.0) if end > first else 1.0)
        if sim_run is not None:
            first_t = getattr(sim_run, "_first", None) or t
            sim_run._first = first_t
            share = min((t - first_t) / (end - first_t), 1.0) if end > first_t else 1.0
            scale = getattr(sim_run, "scale", 1.0)  # the cabinet's run leaves the rest of the bar to the range
            sim_run.progress = scale * share
            sim_run.virtual_now = t
            sim_run.save(update_fields=["progress", "virtual_now"])
            if pace:
                if sim_run.__class__.objects.filter(pk=sim_run.pk, stop_requested=True).exists():
                    from autotarget.campaigns.journal import log_change

                    log_change(business, "sim_stop", reason_code="sim_stopped", actor="user")
                    break
                import time as clock

                clock.sleep(pace)
        business.refresh_from_db()
        try:
            if opts.guard:
                stats_tasks.sync_and_guard(business)
            else:
                campaign_tasks.sync_status(business)
            if opts.loop and t.minute < opts.guard_every:
                full = t.hour == 7 and t.date() > campaign.start
                if full or opts.hourly_loop:  # as live: every hour, in full once a day
                    stats_tasks.daily_loop(business, hourly=not full)
        except Exception as exc:  # noqa: BLE001 — a failure is a finding, the run goes on
            errors.append(f"{t:%d.%m %H:%M} {type(exc).__name__}: {exc}"[:300])
            log.exception("backtest step failed")
        if stopped_at is None and campaign.suspended:
            stopped_at = t.strftime("%d.%m %H:%M")
        day = days.setdefault(t.date().isoformat(), {})
        day["spent"] = round(campaign.spent_by_day.get(t.date(), 0.0), 2)
    return _score(account, business, campaign, name, stopped_at, errors, days, limit)


def _score(account, business, campaign, name, stopped_at, errors, days, limit) -> Result:
    tr = truth(account)
    universe = account.universe
    good = [i.query for i in universe if not i.junk and blocked(campaign.negatives, lemmas(i.query))]
    junk_blocked = sum(1 for i in universe if i.junk and blocked(campaign.negatives, lemmas(i.query)))
    fraud = set(tr["fraud_placements"])
    buckets = [b for b in account.buckets.values() if b.campaign_id == campaign.id]
    reported = business.stats.aggregate(total=Sum("cost"))["total"] or 0
    junk_set = {i.query for i in universe if i.junk}
    for b in buckets:
        d = days.setdefault(b.hour.date().isoformat(), {})
        d["clicks"] = d.get("clicks", 0) + b.clicks
        d["conversions"] = d.get("conversions", 0) + len(b.conversions)
        cost = b.cost - b.refund * b.refunded
        d["cost"] = round(d.get("cost", 0) + cost, 2)
        if b.network == "AD_NETWORK":
            d["network"] = round(d.get("network", 0) + cost, 2)
            if b.key in fraud:
                d["fraud"] = round(d.get("fraud", 0) + cost, 2)
        else:
            d["search"] = round(d.get("search", 0) + cost, 2)
            if b.key in junk_set:
                d["junk"] = round(d.get("junk", 0) + cost, 2)
    for change in business.changes.order_by("created_at"):  # what the service did, by virtual day
        d = days.setdefault(change.created_at.astimezone(MSK).date().isoformat(), {})
        after = change.after or {}
        items = after.get("words") or after.get("sites") or after.get("phrases") or []
        if change.action == "pause_group":
            items = [change.reason_params.get("name", "")]
        d.setdefault("actions", []).append(
            {
                "action": change.action,
                "actor": change.actor,
                "count": len(items),
                "examples": items[:6],
                "params": change.reason_params,
            }  # fmt: skip
        )
    phrases = [p for c in business.changes.filter(action="keywords") for p in c.after.get("phrases", [])]
    added = len(phrases)
    junk_queries = {semantics.normalize(i.query) for i in universe if i.junk}
    good_volume = sum(i.monthly for i in universe if not i.junk) or 1
    blocked_volume = sum(i.monthly for i in universe if not i.junk and i.query in set(good))
    refund = {id(b): b.refund * b.refunded for b in buckets}
    return Result(
        name=name,
        limit=limit,
        spent=round(tr["cost"], 2),
        reported=float(reported),
        stopped_at=stopped_at,
        clicks=sum(b.clicks for b in buckets),
        conversions=sum(len(b.conversions) for b in buckets),
        junk_cost=tr["junk_cost"],
        fraud_cost=tr["fraud_cost"],
        negatives=len(campaign.negatives),
        negative_words=list(campaign.negatives),
        good_blocked=good,
        junk_blocked=junk_blocked,
        sites=len(campaign.excluded_sites),
        sites_fraud=sum(1 for s in campaign.excluded_sites if s in fraud),
        keywords_added=added,
        search_cost=round(sum(b.cost for b in buckets if b.network == "SEARCH"), 2),
        network_cost=round(sum(b.cost - refund[id(b)] for b in buckets if b.network == "AD_NETWORK"), 2),
        good_blocked_share=round(blocked_volume / good_volume, 4),
        expected_conversions=round(sum(b.expected for b in buckets), 2),
        keywords_good=sum(1 for p in phrases if semantics.normalize(p) not in junk_queries),
        errors=errors,
        days=[{"date": k, **v} for k, v in sorted(days.items())],
    )
