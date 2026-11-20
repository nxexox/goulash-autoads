import logging

from django.conf import settings
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.accounts import services as accounts
from autotarget.businesses.models import Business
from autotarget.campaigns.tasks import executor_for, sync_status
from autotarget.engine import guard
from autotarget.integrations.direct import ReportsClient

from . import sync

log = logging.getLogger(__name__)


@app.periodic(cron="5 * * * *")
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
    sync.sync(business, ReportsClient(token, base_url=settings.DIRECT_REPORTS_URL), executor.campaign_id())
    verdict = guard.check(business)
    state = business.platform_objects.get(kind="campaign").last_state
    if verdict.must_stop and state.get("State") != "SUSPENDED":
        executor.pause(
            actor="system",
            reason_code="budget_guard",
            reason_params={"spent": f"{verdict.spent:.0f}", "limit": f"{verdict.limit:.0f}"},
        )
        log.warning("budget guard paused business %s: %s", business.pk, verdict)
    sync_status(business)
