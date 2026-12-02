import contextlib
import logging
import multiprocessing
import queue
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.accounts import services as accounts
from autotarget.accounts.models import AdAccount
from autotarget.businesses import ad_settings
from autotarget.businesses.models import Business
from autotarget.campaigns.journal import log_change
from autotarget.campaigns.tasks import executor_for, sync_status
from autotarget.core import jobs
from autotarget.engine import guard, loop
from autotarget.integrations.direct import ReportsClient
from autotarget.pipeline.runner import step
from autotarget.semantics.models import NegativeKeyword, Query

from . import side_runs, sync

log = logging.getLogger(__name__)


@app.periodic(cron=settings.STATS_CRON)
@app.task(queue="sync")
def hourly(timestamp: int) -> None:
    """A job per launched campaign (statistics, the budget guard, the optimiser), so campaigns run in parallel
    and each one's jobs stay one at a time; then the money left on the accounts."""
    for business in _launched():
        if not _finished_long_ago(business):
            jobs.defer(guard_one, business.pk, f"guard-{business.pk}", business_id=business.pk)
    for account in AdAccount.objects.filter(needs_reconnect=False):  # money left, for the menu and campaign screen
        accounts.refresh_balance(account)


@app.task(queue="sync")
def guard_one(business_id: int) -> None:
    """One campaign's hour: statistics and the budget guard, then the optimiser."""
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    sync_and_guard(business)
    business.refresh_from_db()  # the optimiser every hour: a night of junk must not wait for the morning (27.11.2026)
    if business.stage == Business.Stage.LAUNCHED and not _stopped(business):
        daily_loop(business, hourly=True)


# Direct's campaign states that will not show by themselves: paused (by us or in Direct), ended, archived.
# OFF is not among them: moderation, no money or a later start — shows may begin any moment, the guard keeps watching.
STOPPED = {"SUSPENDED", "ENDED", "ARCHIVED"}


# Direct and Metrika count late conversions and charges for a few days after the end; then the numbers are final.
TAIL_DAYS = 7


def _finished_long_ago(business: Business) -> bool:
    """Ended or archived in Direct and its period is over for more than a week: no more hourly requests."""
    campaign = business.platform_objects.filter(kind="campaign").first()
    if not campaign or (campaign.last_state or {}).get("State") not in ("ENDED", "ARCHIVED"):
        return False
    end = business.ad_settings.get("end")
    return bool(end) and date.fromisoformat(end) + timedelta(days=TAIL_DAYS) < timezone.localdate()


def _stopped(business: Business) -> bool:
    campaign = business.platform_objects.filter(kind="campaign").first()
    return bool(campaign and (campaign.last_state or {}).get("State") in STOPPED)


def _launched():
    return (
        Business.objects.filter(stage=Business.Stage.LAUNCHED)
        .exclude(ad_settings__contains={"simulated": True})  # a missing key must not exclude
        .select_related("ad_account")
    )


@app.task(queue="sync", queueing_lock="stats")
def sync_one(business_id: int) -> None:
    """The owner's «Обновить» button."""
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    if not business.ad_settings.get("simulated"):  # a simulator run kept for the cabinet has no campaign in Direct
        sync_and_guard(business)


def sync_and_guard(business: Business) -> None:
    executor = executor_for(business)
    token = accounts.access_token(business.ad_account, clients.oauth_client())
    with step(business, "guard", {"at": timezone.now().isoformat()}) as run:  # every check is kept: a timeline
        rows = sync.sync(business, ReportsClient(token, base_url=settings.DIRECT_REPORTS_URL), executor.campaign_id())
        verdict = guard.check(business, recent_rate=_recent_rate(business))
        state = business.platform_objects.get(kind="campaign").last_state
        stopped = verdict.must_stop and state.get("State") not in STOPPED
        if stopped:
            executor.pause(
                actor="system",
                reason_code="budget_guard",
                reason_params={"spent": f"{verdict.spent:.0f}", "limit": f"{verdict.limit:.0f}"},
            )
            log.warning("budget guard paused business %s: %s", business.pk, verdict)
        run.result = {
            "rows": rows,
            "spent": str(verdict.spent),
            "limit": str(verdict.limit),
            "reserve": str(verdict.next_hour_max),
            "stopped": stopped,
        }
    sync_status(business)


def _recent_rate(business: Business):
    """Rubles an hour over the last ~3 hours of guard checks (same limit), None without history."""
    from datetime import timedelta
    from decimal import Decimal

    now = timezone.now()
    past = (
        business.step_runs.filter(step="guard", status="done", started_at__gte=now - timedelta(hours=3))
        .order_by("started_at")
        .first()
    )
    if not past or "spent" not in (past.result or {}):
        return None
    hours = Decimal((now - past.started_at).total_seconds() / 3600)
    if hours < Decimal("0.4") or past.result.get("limit") != str(business.ad_settings.get("budget")):
        return None
    spent = sum(business.stats.values_list("cost", flat=True), Decimal(0))
    return max((spent - Decimal(past.result["spent"])) / hours, Decimal(0))


@app.periodic(cron="0 7 * * *")
@app.task(queue="sync")
def daily_loop_all(timestamp: int) -> None:
    for business in _launched():
        jobs.defer(daily_one, business.pk, f"daily-{business.pk}", business_id=business.pk)


@app.task(queue="sync")
def daily_one(business_id: int) -> None:
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    site_signals(business)
    if not _stopped(business):  # nothing to optimise without shows; statistics still come every hour
        daily_loop(business)


SITE_RECHECK_DAYS = 7
QUIET_DAYS = 3  # full days with clicks and not a single request…
QUIET_MIN_CLICKS = 30  # …and at least this many clicks: worth looking at the site and the goal


def site_signals(business: Business) -> str:
    """After launch «Сайт и заявки» is checked again once a week, and at once when money goes and requests do not
    come — then it is the site or the goal to look at, not the ads. Returns why a check was queued, or «»."""
    from datetime import timedelta

    from autotarget.businesses.tasks import queue_site_check

    last = business.ad_settings.get("site_check") or {}
    at = timezone.datetime.fromisoformat(last["at"]) if last.get("at") else None
    why = ""
    if at is None or timezone.now() - at > timedelta(days=SITE_RECHECK_DAYS):
        why = "weekly"
    goal = business.ad_settings.get("goal")
    if not why and goal and not last.get("tracking_broken") and timezone.now() - at > timedelta(days=QUIET_DAYS):
        since = timezone.localdate() - timedelta(days=QUIET_DAYS)
        days = business.stats.filter(date__gte=since, date__lt=timezone.localdate(), is_partial=False)
        clicks = sum(days.values_list("clicks", flat=True))
        requests = sum(int((c or {}).get(str(goal["goal_id"]), 0)) for c in days.values_list("conversions", flat=True))
        if clicks >= QUIET_MIN_CLICKS and requests == 0:
            why = "quiet"
            log_change(business, "site_check", reason_code="site_quiet", actor="system",
                       reason_params={"days": QUIET_DAYS, "clicks": clicks})  # fmt: skip
    if why:
        queue_site_check(business)
    return why


def daily_loop(business: Business, hourly: bool = False) -> loop.Decisions:
    """Search queries → negatives and new phrases; network placements without requests → excluded; the network's
    breaker. Every hour (`hourly`) and in full once a day: services by the price of a request and the day's review
    line need the whole day."""
    executor = executor_for(business)
    token = accounts.access_token(business.ad_account, clients.oauth_client())
    reports = ReportsClient(token, base_url=settings.DIRECT_REPORTS_URL)
    campaign_id = executor.campaign_id()
    goal = business.ad_settings.get("goal")
    goal_id = goal["goal_id"] if goal else None
    # Metrika does not fire on the ad pages («Сайт и заявки»): «no requests» means nothing, so nothing is cut by it
    counted = goal_id is not None and not (business.ad_settings.get("site_check") or {}).get("tracking_broken")
    decisions = loop.Decisions()

    rows = [
        loop.QueryRow(
            r["Query"],
            sync.integer(r["AdGroupId"]),
            sync.integer(r["Clicks"]),
            sync.money(r["Cost"]),
            sync.conversions(r, goal_id),
            sync.integer(r.get("Impressions")),
        )
        for r in reports.fetch(sync.search_queries_definition(campaign_id, goal_id))
    ]
    known = set(business.queries.values_list("phrase", flat=True))
    profile = ad_settings.local_profile(business.profiles.first().data, business.ad_settings)  # owner's places
    judged = loop.judge_queries(rows, known, profile, clients.llm_client(business, "daily"), settings.LLM_MODEL_FAST)
    Query.objects.bulk_create(
        [
            Query(business=business, phrase=j.phrase[:512], frequency=row.clicks, source="search_report", label=j.label)
            for row, j in judged
        ],
        ignore_conflicts=True,
    )
    kept = list(business.queries.filter(label="relevant").values_list("phrase", flat=True))
    existing = set(business.negative_keywords.values_list("phrase", flat=True))
    low = {g for g, p in _group_priorities(business).items() if p == "low"}
    loop.decide_queries(judged, kept, existing, decisions, no_new_phrases=low)
    decisions.checked_queries = len(judged)
    decisions.junk_queries = sum(1 for _, j in judged if j.label == "irrelevant")
    decisions.junk_cost = sum((row.cost for row, j in judged if j.label == "irrelevant"), loop.Decimal(0))
    if decisions.negatives:
        titles = semantics_categories()
        details = []
        for word in decisions.negatives[:8]:
            category, examples = decisions.negatives_details.get(word, ("other", []))
            what = titles.get(category, "")
            details.append(f"«{word}»" + (f" ({what.lower()}: {', '.join(examples[:2])})" if examples else ""))
        executor.add_negatives(
            decisions.negatives,
            reason_params={
                "examples": "», «".join(decisions.negatives_examples[:3]),
                "cost": f"{decisions.negatives_cost:.0f}",
                "count": len(decisions.negatives),
                "details": "; ".join(details) + ("…" if len(decisions.negatives) > 8 else ""),
            },
            reason_code="loop_negatives_v2",
        )
        NegativeKeyword.objects.bulk_create(
            [
                NegativeKeyword(
                    business=business,
                    phrase=w,
                    source="loop",
                    category=decisions.negatives_details.get(w, ("other", []))[0],
                    reason="; ".join(decisions.negatives_details.get(w, ("", []))[1]),
                )
                for w in decisions.negatives
            ],
            ignore_conflicts=True,
        )
    added = _keywords_added_today(business)
    for ad_group_id, phrases in decisions.keywords.items():
        room = loop.MAX_NEW_KEYWORDS_PER_GROUP - added.get(ad_group_id, 0)  # the cap is a day's, not an hour's
        if room > 0:
            executor.add_keywords(ad_group_id, phrases[:room], reason_params={})

    pause = business.ad_settings.get("network_pause") or {}
    network_on = business.ad_settings.get("placements", {}).get("network")
    if not network_on and pause.get("until") and pause["until"] <= timezone.localdate().isoformat():
        excluded = executor.excluded_sites()
        executor.set_network(True, reason_code="loop_network_on", reason_params={"count": len(excluded)})
        business.ad_settings = {**business.ad_settings, "network_pause": {**pause, "until": None}}
        business.save(update_fields=["ad_settings"])
        decisions.network = "on"
        network_on = True
    if network_on:
        today = timezone.localdate().isoformat()
        placements = [
            {
                "placement": r["Placement"],
                "date": r.get("Date", ""),
                "cost": sync.money(r["Cost"]),
                "conversions": sync.conversions(r, goal_id),
                "clicks": sync.integer(r.get("Clicks")),
                "impressions": sync.integer(r.get("Impressions")),
            }
            for r in reports.fetch(sync.placements_definition(campaign_id, goal_id))
        ]
        loop.decide_sites(placements, set(executor.excluded_sites()), decisions, has_goal=counted)
        if decisions.sites:
            executor.exclude_sites(
                decisions.sites,
                reason_params={
                    "count": len(decisions.sites),
                    "examples": ", ".join(decisions.sites[:3]),
                    "cost": f"{decisions.sites_cost:.0f}",
                    "details": "; ".join(f"{p} — {decisions.sites_why.get(p, '')}" for p in decisions.sites[:5])
                    + ("…" if len(decisions.sites) > 5 else ""),
                },
                reason_code="loop_sites_v2",
            )
        tripped = decisions.network != "on" and loop.decide_network(
            [p for p in placements if p["date"] == today], _day_budget(business), has_goal=counted
        )
        if tripped:
            trips = int(pause.get("trips") or 0)
            days = loop.NETWORK_PAUSE_DAYS[min(trips, len(loop.NETWORK_PAUSE_DAYS) - 1)]
            until = timezone.localdate() + timedelta(days=days)
            executor.set_network(False, reason_code="loop_network_off", reason_params={**tripped,
                                 "until": f"{until:%d.%m}"})  # fmt: skip
            business.ad_settings = {
                **business.ad_settings,
                "network_pause": {"until": until.isoformat(), "trips": trips + 1},
            }
            business.save(update_fields=["ad_settings"])
            decisions.network = "off"
    if hourly:
        return decisions
    if loop.GROUP_STOPLOSS and counted:
        _stop_dear_group(business, executor, rows, decisions)
    _log_review(business, decisions)
    return decisions


def _keywords_added_today(business: Business) -> dict[int, int]:
    out: dict[int, int] = {}
    for after in business.changes.filter(action="keywords", created_at__date=timezone.localdate()).values_list(
        "after", flat=True
    ):
        g = (after or {}).get("ad_group_id")
        out[g] = out.get(g, 0) + len((after or {}).get("phrases") or [])
    return out


def _day_budget(business: Business) -> Decimal:
    """The period's budget spread evenly over its days: what «a fair share of today» is measured against."""
    from datetime import date

    s = business.ad_settings
    try:
        days = (date.fromisoformat(s["end"]) - date.fromisoformat(s["start"])).days + 1
        return Decimal(str(s.get("budget") or 0)) / max(days, 1)
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return Decimal(0)


def _budget_limited(business: Business) -> bool:
    """Spent to date ≥ the share of the plan: the budget, not demand, holds the campaign back."""
    from datetime import date

    from django.db.models import Sum

    s = business.ad_settings
    try:
        start, end = date.fromisoformat(s["start"]), date.fromisoformat(s["end"])
    except (KeyError, TypeError, ValueError):
        return False
    today = timezone.localdate()
    elapsed, total = (today - start).days, (end - start).days + 1
    if elapsed < 1 or total < 1:
        return False
    spent = business.stats.filter(date__lt=today).aggregate(s=Sum("cost"))["s"] or 0
    return float(spent) >= float(s.get("budget") or 0) * elapsed / total * loop.BUDGET_LIMITED_SHARE


def _group_priorities(business: Business) -> dict[int, str]:
    """Direct ad group id → the owner's priority of its service («high»/«low»; normal ones are left out)."""
    from autotarget.campaigns.models import PlatformObject
    from autotarget.semantics.models import Cluster

    priorities = business.ad_settings.get("priorities") or {}
    if not priorities:
        return {}
    keys = {f"group-{c.pk}": priorities.get(c.name, "") for c in Cluster.objects.filter(business=business)}
    return {
        int(o.platform_id): keys[o.local_key]
        for o in business.platform_objects.filter(kind=PlatformObject.Kind.AD_GROUP)
        if keys.get(o.local_key)
    }


def _stop_dear_group(business: Business, executor, rows, decisions: loop.Decisions) -> None:
    from autotarget.campaigns.models import PlatformObject
    from autotarget.semantics.models import Cluster

    groups = {
        int(o.platform_id): o.local_key for o in business.platform_objects.filter(kind=PlatformObject.Kind.AD_GROUP)
    }
    paused = {c.after.get("ad_group_id") for c in business.changes.filter(action="pause_group")}
    serving = set(groups) - paused
    loop.decide_groups(rows, serving, _budget_limited(business), decisions, _group_priorities(business))
    names = {f"group-{c.pk}": c.name for c in Cluster.objects.filter(business=business)}
    for g in decisions.paused_groups:
        why = decisions.paused_why[g]
        executor.suspend_group(
            g,
            reason_params={
                "name": names.get(groups[g], "услуга"),
                "cost": why["cost"],
                "conversions": why["conversions"],
                "cpa": f"{why['cpa']} ₽" if why["cpa"] else "дороже бюджета (заявок не было)",
                "campaign_cpa": why["campaign_cpa"],
            },
        )


def semantics_categories() -> dict:
    from autotarget.pipeline import semantics

    return semantics.CATEGORIES


def _log_review(business: Business, d: loop.Decisions) -> None:
    """One line a day even when nothing changed: what the optimiser looked at and why it acted or did not."""
    from autotarget.campaigns.journal import counted, log_change

    done = []
    if d.negatives:
        done.append("добавили " + counted(len(d.negatives), "слово-исключение"))
    if d.keywords:
        done.append("добавили " + counted(sum(len(v) for v in d.keywords.values()), "новый запрос"))
    if d.sites:
        done.append("отключили " + counted(len(d.sites), "площадка"))
    if d.paused_groups:
        done.append("остановили " + counted(len(d.paused_groups), "услуга") + " с дорогими заявками")
    log_change(
        business,
        "review",
        reason_code="loop_review",
        actor="system",
        reason_params={
            "queries": d.checked_queries,
            "junk": d.junk_queries,
            "junk_cost": f"{d.junk_cost:.0f}",
            "good": d.checked_queries - d.junk_queries,
            "sites": d.checked_sites,
            "result": ("Итог: " + ", ".join(done) + ".") if done else "Менять ничего не нужно.",
        },
    )


SIM_EXTRA_SEEDS = (2, 3)  # the range: same campaign on two other draws of demand
MAIN_SHARE = 0.55  # of the progress bar: the run the owner watches; the rest — the range and the run without us


def _cabinet_scenario(business, seed: int):
    """The market for an owner's simulation: no random rejections at moderation — with one ad a 5% reject leaves a
    version blank, and versions are compared on settings, not on luck (moderation is tested in the backtests)."""
    from autotarget.stats import backtest

    scenario = backtest.scenario_from_business(business, seed)
    scenario.faults.reject_rate = 0.0
    return scenario


@app.task(queue="maintenance")
def simulate_campaign(sim_run_id: int) -> None:
    """«Как отработает реклама»: the owner's campaign on the Direct simulator for its whole period, kept as a copy
    marked «Симуляция» (stats, journal, guard checks), plus a range over other demand draws and the same campaign
    without the optimiser. No LLM and no Direct calls: costs nothing."""
    from datetime import date
    from decimal import Decimal

    from autotarget.stats import backtest
    from autotarget.stats.models import SimRun

    run = SimRun.objects.get(pk=sim_run_id)
    source = run.base or run.source  # the version's frozen settings; older runs copied the campaign itself
    live = None
    if run.source is not None:  # a campaign in Direct: the live auction's prices instead of the forecast's
        from autotarget.stats import auction

        live = auction.refresh(run.source)
        if live and source.pk != run.source.pk:
            source.ad_settings = {**source.ad_settings, "auction": live}
            source.save(update_fields=["ad_settings"])
    settings_ = source.ad_settings
    plan = run.result.get("plan") or {}  # what the owner asked for; the campaign's own plan by default
    start = date.fromisoformat(plan.get("start") or settings_["start"])
    end = date.fromisoformat(plan.get("end") or settings_["end"])
    days = max((end - start).days + 1, 1)
    opts = backtest.Options(days=days, budget=Decimal(str(plan.get("budget") or settings_["budget"])))
    SimRun.objects.filter(pk=run.pk).update(days=days)
    # the range and the same campaign without the optimiser: isolated, rolled back; each a slice of the bar
    side = [(n, source.pk, seed, opts, start) for n, seed in enumerate(SIM_EXTRA_SEEDS)]
    side.append((len(side), source.pk, 1, backtest.Options(days=days, budget=opts.budget, loop=False), start))
    slice_ = (1 - MAIN_SHARE) / len(side)
    pool = None
    try:
        if settings.SIM_PROCESSES > 0:  # started first: they count on the other cores while the main run plays
            context = multiprocessing.get_context("spawn")  # a fresh interpreter: the worker's threads are not copied
            progress = context.Queue()
            pool = ProcessPoolExecutor(
                min(settings.SIM_PROCESSES, len(side)), context, side_runs.init, (progress,)
            )  # fmt: skip
            pending = [pool.submit(side_runs.run, job) for job in side]

        # the run the owner watches first: the copy appears in the cabinet at once and fills up live
        scenario = _cabinet_scenario(source, 1)
        run.scale = MAIN_SHARE
        main = backtest.run(source.pk, scenario, opts, keep=True, pace=0.001, sim_run=run, start_day=start)
        copy = run.__class__.objects.get(pk=run.pk).business
        copy.ad_settings = {k: v for k, v in copy.ad_settings.items() if k not in ("sim_base", "sim_draft")}
        copy.save(update_fields=["ad_settings"])  # the result is a simulation, not a version's base
        if run.__class__.objects.filter(pk=run.pk, status="stopped").exists():
            return

        if pool is None:
            results = [side_runs.run(job) for job in side]
        else:  # the side runs report through the queue: their own transactions are never seen outside
            shares, shown = [0.0] * len(side), None
            while not all(p.done() for p in pending):
                with contextlib.suppress(queue.Empty):
                    while True:
                        n, share = progress.get(timeout=2)
                        shares[n] = share
                value = round(MAIN_SHARE + slice_ * sum(shares), 3)
                if value != shown:
                    SimRun.objects.filter(pk=run.pk).update(progress=value)
                    shown = value
            results = [p.result() for p in pending]  # a side run's error (or a dead process) is raised here
        *others, without = results
    except Exception as exc:  # noqa: BLE001 — shown on the preview, the owner can try again
        log.exception("simulation failed for %s", source.pk)
        SimRun.objects.filter(pk=run.pk).update(status="failed", error=str(exc)[:1000], finished_at=timezone.now())
        return
    finally:
        if pool is not None:
            for process in list((pool._processes or {}).values()):  # a stop or an error: no need to finish them
                process.terminate()
            pool.shutdown(wait=False, cancel_futures=True)
    runs = [main, *others]

    def span(values):
        values = [v for v in values if v is not None]
        return [round(min(values)), round(max(values))] if values else None

    run.refresh_from_db()
    run.result = {
        **run.result,
        "prices": "auction" if live else "forecast",  # the block says where the click prices come from
        "range": {
            "spent": span([r.spent for r in runs]),
            "clicks": span([r.clicks for r in runs]),
            "conversions": span([r.conversions for r in runs]),
            "cpa": span([r.cpa for r in runs]),
            "waste": span([(r.junk_cost + r.fraud_cost) / r.spent * 100 if r.spent else 0 for r in runs]),
        },
        "without": {"spent": without.spent, "conversions": without.conversions, "cpa": without.cpa,
                    "waste": round((without.junk_cost + without.fraud_cost) / without.spent * 100) if without.spent else 0},  # noqa: E501
    }  # fmt: skip
    run.status, run.progress, run.finished_at = "done", 1.0, timezone.now()
    run.save(update_fields=["result", "status", "progress", "finished_at"])
