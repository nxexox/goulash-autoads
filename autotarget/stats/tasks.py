import logging

from django.conf import settings
from django.utils import timezone
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.accounts import services as accounts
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
    for business in Business.objects.filter(stage=Business.Stage.LAUNCHED).select_related("ad_account"):
        try:
            sync_and_guard(business)
        except Exception:
            log.exception("hourly sync failed for business %s", business.pk)


@app.task(queue="sync", queueing_lock="stats")
def sync_one(business_id: int) -> None:
    """The owner's «Обновить» button."""
    sync_and_guard(Business.objects.select_related("ad_account").get(pk=business_id))


def sync_and_guard(business: Business) -> None:
    executor = executor_for(business)
    token = accounts.access_token(business.ad_account, clients.oauth_client())
    with step(business, "guard", {"at": timezone.now().isoformat()}) as run:  # every check is kept: a timeline
        rows = sync.sync(business, ReportsClient(token, base_url=settings.DIRECT_REPORTS_URL), executor.campaign_id())
        verdict = guard.check(business)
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


@app.periodic(cron="0 7 * * *")
@app.task(queue="sync")
def daily_loop_all(timestamp: int) -> None:
    for business in Business.objects.filter(stage=Business.Stage.LAUNCHED).select_related("ad_account"):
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
        )
        for r in reports.fetch(sync.search_queries_definition(campaign_id, goal_id))
    ]
    known = set(business.queries.values_list("phrase", flat=True))
    profile = business.profiles.first().data
    judged = loop.judge_queries(rows, known, profile, clients.llm_client(), settings.LLM_MODEL_FAST)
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
    if decisions.negatives:
        executor.add_negatives(
            decisions.negatives,
            reason_params={
                "examples": "», «".join(decisions.negatives_examples[:3]),
                "cost": f"{decisions.negatives_cost:.0f}",
            },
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
            {"placement": r["Placement"], "cost": sync.money(r["Cost"]), "conversions": sync.conversions(r, goal_id)}
            for r in reports.fetch(sync.placements_definition(campaign_id, goal_id))
        ]
        loop.decide_sites(placements, set(executor.excluded_sites()), decisions)
        if decisions.sites:
            executor.exclude_sites(
                decisions.sites,
                reason_params={
                    "count": len(decisions.sites),
                    "examples": ", ".join(decisions.sites[:3]),
                    "cost": f"{decisions.sites_cost:.0f}",
                },
            )
    return decisions
