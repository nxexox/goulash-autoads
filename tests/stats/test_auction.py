"""Click prices from Direct's live auction for the simulator."""

from types import SimpleNamespace
from unittest import mock

import pytest

from autotarget.campaigns.models import PlatformObject
from autotarget.stats import auction

from .test_backtest import business  # noqa: F401 — the fixture

pytestmark = pytest.mark.django_db


class Direct:
    def call(self, service, method, params, version=None):
        if service == "keywords":
            return SimpleNamespace(result={"Keywords": [{"Id": 1, "Keyword": "донаты для стрима -бесплатно"}]})
        items = [{"TrafficVolume": v, "Price": p * 1_000_000} for v, p in [(100, 54), (65, 27), (10, 16)]]
        return SimpleNamespace(
            result={"KeywordBids": [{"KeywordId": 1, "Search": {"AuctionBids": {"AuctionBidItems": items}}}]}
        )


def test_prices_at_the_guaranteed_entry_and_kept_once_a_day(business):  # noqa: F811
    assert auction.refresh(business) == {}  # not in Direct: the forecast's prices
    PlatformObject.objects.create(business=business, kind="campaign", local_key="campaign", platform_id="7")
    with mock.patch("autotarget.campaigns.tasks.executor_for", return_value=SimpleNamespace(direct=Direct())) as ex:
        kept = auction.refresh(business)
        auction.refresh(business)
    assert kept["prices"] == {"донаты для стрима": 27.0} and ex.call_count == 1
    business.refresh_from_db()
    assert business.ad_settings["auction"]["prices"] == {"донаты для стрима": 27.0}
