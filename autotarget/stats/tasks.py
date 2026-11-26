import logging

from django.conf import settings
from django.utils import timezone
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.accounts import services as accounts
from autotarget.accounts.models import AdAccount
from autotarget.businesses.models import Business
from autotarget.campaigns.tasks import executor_for, sync_status
from autotarget.engine import guard, loop
from autotarget.integrations.direct import ReportsClient
from autotarget.pipeline.runner import step
from autotarget.semantics.models import NegativeKeyword, Query

from . import sync

log = logging.getLogger(__name__)


@app.periodic(cron=settings.STATS_CRON)
@app.task(queue="sync")
def hourly(timestamp: int) -> None:
    """Statistics, then the budget guard, for every launched campaign. One broken account never stops the rest."""
    for business in (
        Business.objects.filter(stage=Business.Stage.LAUNCHED)
        .exclude(ad_settings__simulated=True)
        .select_related("ad_account")
    ):
        try:
            sync_and_guard(business)
        except Exception:
            log.exception("hourly sync failed for business %s", business.pk)
    for account in AdAccount.objects.filter(needs_reconnect=False):  # money left, for the menu and campaign screen
        accounts.refresh_balance(account)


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
        stopped = verdict.must_stop and state.get("State") != "SUSPENDED"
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
    for business in (
        Business.objects.filter(stage=Business.Stage.LAUNCHED)
        .exclude(ad_settings__simulated=True)
        .select_related("ad_account")
    ):
        try:
            daily_loop(business)
        except Exception:
            log.exception("daily loop failed for business %s", business.pk)


def daily_loop(business: Business) -> loop.Decisions:
    """Search queries → negatives and new phrases; network placements without requests → excluded."""
    executor = executor_for(business)
    token = accounts.access_token(business.ad_account, clients.oauth_client())
    reports = ReportsClient(token, base_url=settings.DIRECT_REPORTS_URL)
    campaign_id = executor.campaign_id()
    goal = business.ad_settings.get("goal")
    goal_id = goal["goal_id"] if goal else None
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
    profile = business.profiles.first().data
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
    loop.decide_queries(judged, kept, existing, decisions)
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
    for ad_group_id, phrases in decisions.keywords.items():
        executor.add_keywords(ad_group_id, phrases, reason_params={})

    if business.ad_settings.get("placements", {}).get("network"):
        placements = [
            {
                "placement": r["Placement"],
                "cost": sync.money(r["Cost"]),
                "conversions": sync.conversions(r, goal_id),
                "clicks": sync.integer(r.get("Clicks")),
                "impressions": sync.integer(r.get("Impressions")),
            }
            for r in reports.fetch(sync.placements_definition(campaign_id, goal_id))
        ]
        loop.decide_sites(placements, set(executor.excluded_sites()), decisions, has_goal=goal_id is not None)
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
    if loop.GROUP_STOPLOSS and goal_id:
        _stop_dear_group(business, executor, rows, decisions)
    _log_review(business, decisions)
    return decisions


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


def _stop_dear_group(business: Business, executor, rows, decisions: loop.Decisions) -> None:
    from autotarget.campaigns.models import PlatformObject
    from autotarget.semantics.models import Cluster

    groups = {
        int(o.platform_id): o.local_key for o in business.platform_objects.filter(kind=PlatformObject.Kind.AD_GROUP)
    }
    paused = {c.after.get("ad_group_id") for c in business.changes.filter(action="pause_group")}
    serving = set(groups) - paused
    loop.decide_groups(rows, serving, _budget_limited(business), decisions)
    names = {f"group-{c.pk}": c.name for c in Cluster.objects.filter(business=business)}
    for g in decisions.paused_groups:
        why = decisions.paused_why[g]
        executor.suspend_group(
            g,
            reason_params={
                "name": names.get(groups[g], "услуга"),
                "cost": why["cost"],
                "conversions": why["conversions"],
                "cpa": f"{why['cpa']} ₽" if why["cpa"] else "дороже бюджета (обращений не было)",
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
        done.append("остановили " + counted(len(d.paused_groups), "услуга") + " с дорогими обращениями")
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


SIMULATIONS_PER_DAY = 5
SIM_EXTRA_SEEDS = (2, 3)  # the range: same campaign on two other draws of demand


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
    source = run.source
    settings_ = source.ad_settings
    plan = run.result.get("plan") or {}  # what the owner asked for; the campaign's own plan by default
    start = date.fromisoformat(plan.get("start") or settings_["start"])
    end = date.fromisoformat(plan.get("end") or settings_["end"])
    days = max((end - start).days + 1, 1)
    opts = backtest.Options(days=days, budget=Decimal(str(plan.get("budget") or settings_["budget"])))
    SimRun.objects.filter(pk=run.pk).update(days=days)
    try:
        # the run the owner watches first: the copy appears in the cabinet at once and fills up live
        scenario = backtest.scenario_from_business(source, 1)
        run.scale = 0.7
        main = backtest.run(source.pk, scenario, opts, keep=True, pace=0.001, sim_run=run, start_day=start)
        if run.__class__.objects.filter(pk=run.pk, status="stopped").exists():
            return
        SimRun.objects.filter(pk=run.pk).update(progress=0.75)
        # then the range and the same campaign without the optimiser: isolated, rolled back
        others = [
            backtest.run(source.pk, backtest.scenario_from_business(source, seed), opts, isolate=True, start_day=start)
            for seed in SIM_EXTRA_SEEDS
        ]
        SimRun.objects.filter(pk=run.pk).update(progress=0.9)
        without = backtest.run(source.pk, scenario, backtest.Options(days=days, budget=opts.budget, loop=False),
                               isolate=True, start_day=start)  # fmt: skip
    except Exception as exc:  # noqa: BLE001 — shown on the preview, the owner can try again
        log.exception("simulation failed for %s", source.pk)
        SimRun.objects.filter(pk=run.pk).update(status="failed", error=str(exc)[:1000], finished_at=timezone.now())
        return
    runs = [main, *others]

    def span(values):
        values = [v for v in values if v is not None]
        return [round(min(values)), round(max(values))] if values else None

    run.refresh_from_db()
    run.result = {
        **run.result,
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
