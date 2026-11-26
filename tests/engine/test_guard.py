from datetime import date, datetime
from decimal import Decimal

import pytest

from autotarget.accounts.models import User
from autotarget.businesses.models import Business
from autotarget.engine import guard
from autotarget.stats.models import StatsDaily

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 11, 25, 12, 0)


@pytest.fixture
def business():
    return Business.objects.create(
        user=User.objects.create(username="o"),
        site_url="https://x.ru/",
        ad_settings={"start": "2026-11-21", "end": "2026-11-30", "budget": "500"},
    )


def spend(business, day: int, cost: str):
    StatsDaily.objects.create(business=business, date=date(2026, 11, day), campaign_id=1, cost=Decimal(cost))


def test_far_from_limit_keeps_running(business):
    spend(business, 21, "50")
    spend(business, 25, "20")
    verdict = guard.check(business, NOW)
    assert verdict.spent == Decimal("70") and not verdict.must_stop


def test_stops_when_next_hour_could_reach_the_limit(business):
    spend(business, 21, "440")
    spend(business, 25, "40")  # 40 ₽ by noon → up to ~6.7 ₽/hour × 2, floor 30 ₽
    verdict = guard.check(business, NOW)
    assert verdict.next_hour_max == Decimal(30) and verdict.must_stop  # 480 + 30 ≥ 500


def test_fast_spending_today_raises_the_margin(business):
    spend(business, 25, "300")  # 25 ₽/hour today
    verdict = guard.check(business, NOW)
    assert verdict.next_hour_max == Decimal(125)  # × (2 + 3 hours the reports lag behind)
    assert verdict.must_stop is False
    spend(business, 24, "80")
    assert guard.check(business, NOW).must_stop  # 380 + 125 ≥ 500


def test_recent_rate_counts_a_busy_afternoon(business):
    spend(business, 25, "60")  # 5 ₽/hour on average since midnight, but 30 ₽/hour lately
    assert guard.check(business, NOW, recent_rate=Decimal(30)).next_hour_max == Decimal(150)


def test_lowering_the_budget_below_spent_stops_at_once(business):
    spend(business, 22, "300")
    business.ad_settings = {**business.ad_settings, "budget": "300"}
    assert guard.check(business, NOW).must_stop


def test_spend_outside_the_period_does_not_count(business):
    spend(business, 20, "1000")
    assert guard.check(business, NOW).spent == 0
