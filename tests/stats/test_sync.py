from datetime import date
from decimal import Decimal

import pytest

from autotarget.accounts.models import User
from autotarget.businesses.models import Business
from autotarget.stats import sync

pytestmark = pytest.mark.django_db


class FakeReports:
    def __init__(self, rows):
        self.rows, self.definitions = rows, []

    def fetch(self, definition):
        self.definitions.append(definition)
        return self.rows


@pytest.fixture
def business():
    return Business.objects.create(
        user=User.objects.create(username="o"),
        site_url="https://x.ru/",
        ad_settings={
            "start": "2026-11-01",
            "end": "2026-11-30",
            "budget": "500",
            "goal": {"counter_id": 1, "goal_id": 77, "name": "Мессенджер"},
        },
    )


def test_sync_stores_rows_with_goal_conversions(business, monkeypatch):
    monkeypatch.setattr(sync.timezone, "localdate", lambda: date(2026, 11, 3))
    reports = FakeReports(
        [
            {
                "Date": "2026-11-02",
                "CampaignId": "9",
                "AdGroupId": "5",
                "AdNetworkType": "SEARCH",
                "Impressions": "120",
                "Clicks": "7",
                "Cost": "152.40",
                "Conversions_77_AUTO": "2",
            },
            {
                "Date": "2026-11-03",
                "CampaignId": "9",
                "AdGroupId": "5",
                "AdNetworkType": "AD_NETWORK",
                "Impressions": "300",
                "Clicks": "3",
                "Cost": "40.10",
                "Conversions_77_AUTO": "--",
            },
        ]
    )
    assert sync.sync(business, reports, 9) == 2
    definition = reports.definitions[0]
    assert definition["Goals"] == [77] and definition["AttributionModels"] == ["AUTO"]
    assert definition["SelectionCriteria"]["DateTo"] == "2026-11-03"
    rows = {r.date.day: r for r in business.stats.all()}
    assert rows[2].conversions == {"77": 2} and rows[2].cost == Decimal("152.40") and not rows[2].is_partial
    assert rows[3].conversions == {"77": 0} and rows[3].is_partial  # today is incomplete

    sync.sync(business, FakeReports([]), 9)  # a re-sync replaces, never doubles
    assert business.stats.count() == 0


def test_without_goal_no_conversion_columns(business):
    business.ad_settings = {**business.ad_settings, "goal": None}
    definition = sync.report_definition(9, date(2026, 11, 1), date(2026, 11, 2), None)
    assert "Goals" not in definition and "Conversions" not in definition["FieldNames"]
