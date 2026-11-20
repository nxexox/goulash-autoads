from datetime import date
from decimal import Decimal

import pytest

from autotarget import clients
from autotarget.businesses.models import Business
from autotarget.campaigns import tasks as campaign_tasks
from autotarget.campaigns.models import ChangeLog
from autotarget.stats import sync, tasks
from autotarget.stats.models import StatsDaily
from tests.engine.test_executor import business, plan  # noqa: F401 — fixtures
from tests.fakes.direct import FakeDirect

pytestmark = pytest.mark.django_db


def launched(biz, plan_, direct, monkeypatch):
    monkeypatch.setattr(clients, "direct_client", lambda token: direct)
    biz.stage = Business.Stage.CREATING
    biz.save()
    campaign_tasks.create_campaign(business_id=biz.pk, plan_id=plan_.pk)
    campaign_tasks.campaign_action(business_id=biz.pk, action="launch", params={})
    campaign_id = biz.platform_objects.get(kind="campaign").platform_id
    direct.store["campaigns"][int(campaign_id)]["Status"] = "ACCEPTED"


def test_guard_pauses_when_spend_reaches_the_limit(business, plan, monkeypatch):  # noqa: F811
    direct = FakeDirect()
    launched(business, plan, direct, monkeypatch)
    rows = [
        {
            "Date": "2030-01-01",
            "CampaignId": "1",
            "AdGroupId": "1",
            "AdNetworkType": "SEARCH",
            "Impressions": "10",
            "Clicks": "1",
            "Cost": "29990",
            "Conversions_11_AUTO": "1",
        }
    ]
    monkeypatch.setattr(sync, "sync", lambda business, reports, campaign_id: _store(business, rows))

    tasks.sync_and_guard(Business.objects.get(pk=business.pk))

    campaign = next(iter(direct.store["campaigns"].values()))
    assert campaign["State"] == "SUSPENDED"
    entry = ChangeLog.objects.get(reason_code="budget_guard")
    assert entry.actor == "system" and entry.reason_params == {"spent": "29990", "limit": "30000"}


def test_guard_leaves_a_healthy_campaign_alone(business, plan, monkeypatch):  # noqa: F811
    direct = FakeDirect()
    launched(business, plan, direct, monkeypatch)
    monkeypatch.setattr(sync, "sync", lambda business, reports, campaign_id: 0)
    tasks.sync_and_guard(Business.objects.get(pk=business.pk))
    assert not ChangeLog.objects.filter(reason_code="budget_guard").exists()


def _store(biz, rows):
    for r in rows:
        StatsDaily.objects.create(
            business=biz, date=date.fromisoformat(r["Date"]), campaign_id=1, cost=Decimal(r["Cost"])
        )
    return len(rows)
