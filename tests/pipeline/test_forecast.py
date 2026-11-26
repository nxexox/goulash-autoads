from decimal import Decimal
from types import SimpleNamespace

from autotarget.pipeline import forecast

SETTINGS = {"budget": "8400", "start": "2026-12-01", "end": "2026-12-14", "placements": {"network": True}}


def cluster(name, shows, clicks, budget, budget_max):
    return SimpleNamespace(name=name, forecast={"shows": shows, "clicks": clicks, "budget": budget,
                                                "budget_max": budget_max, "phrases": 5, "service": name})  # fmt: skip


def test_ranges_and_sources_come_from_the_direct_forecast():
    f = forecast.build([cluster("маникюр", 30000, 600, "18000", "30000")], SETTINGS)
    assert f.services == 1 and f.days == 14
    assert f.yandex_clicks[1] == 280  # Direct: 600 a month × 14/30 at the lowest positions' price
    low, high = f.clicks
    assert low < high and low > f.yandex_clicks[0]  # the autostrategy buys below the forecast's price
    assert f.click_price[0] <= f.click_price[1] <= f.yandex_click_price[1]
    assert f.requests == (int(low * Decimal("0.02")), int(high * Decimal("0.06")))
    assert f.network and not f.notes


def test_too_big_a_budget_and_too_few_clicks_are_said_plainly():
    f = forecast.build([cluster("ремонт", 300, 20, "1500", "2000")], {**SETTINGS, "budget": "50000"})
    assert any("не наберут" in n for n in f.notes) and any("меньше 30 переходов" in n for n in f.notes)


def test_nothing_to_forecast():
    assert forecast.build([], SETTINGS) is None
