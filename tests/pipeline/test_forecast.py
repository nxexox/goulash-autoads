from decimal import Decimal
from types import SimpleNamespace

from autotarget.pipeline import forecast

SETTINGS = {"budget": "8400", "start": "2026-12-01", "end": "2026-12-14", "placements": {"network": True}}


def cluster(name, shows, clicks, budget, budget_max):
    return SimpleNamespace(name=name, forecast={"shows": shows, "clicks": clicks, "budget": budget,
                                                "budget_max": budget_max, "phrases": 5, "service": name})  # fmt: skip


def test_clicks_are_capped_by_demand_and_priced_below_the_forecast():
    f = forecast.build([cluster("маникюр", 30000, 600, "18000", "30000")], SETTINGS)
    assert f.services == 1 and f.days == 14 and f.prices_from == "forecast"
    assert f.clicks == (280, 840)  # Direct's 600 a month × 14/30, up to ×3 (autotargeting): demand is the cap
    assert f.click_price == (9, 17)  # the forecast's 30 ₽ × 0.3 × 1.48 (phrases and autotargeting), ±30%
    assert f.search_spend[1] == 8400 and f.network_left == 0 and not f.notes  # demand is enough for the budget
    small = forecast.build([cluster("ремонт", 300, 20, "1500", "2000")], SETTINGS)  # little demand: the rest → network
    assert small.network_left == 8400 - small.search_spend[1] > 0
    assert any("рекламную сеть" in n and "случайных нажатий" in n for n in small.notes)
    # the network's cheap clicks count in the totals: the average price is what the owner sees in Direct
    assert small.total_clicks[0] > small.clicks[1] and small.average_price[1] < small.click_price[0]
    assert f.requests == (int(280 * Decimal("0.02")), int(840 * Decimal("0.06")))


def test_the_auction_prices_a_campaign_already_in_direct():
    c = cluster("маникюр", 30000, 600, "18000", "30000")
    c.keywords = ["маникюр", "маникюр рядом"]
    f = forecast.build([c], {**SETTINGS, "auction": {"prices": {"маникюр": 20, "маникюр рядом": 40}}})
    assert f.prices_from == "auction" and f.click_price == (41, 77)  # the median phrase's 40 ₽ × 1.48 ± 30%


def test_too_big_a_budget_and_too_few_clicks_are_said_plainly():
    off = {**SETTINGS, "budget": "50000", "placements": {"network": False}}
    f = forecast.build([cluster("ремонт", 300, 20, "1500", "2000")], off)
    assert f.network_left == 0
    assert any("не потратится" in n and "выключена" in n for n in f.notes)
    assert any("меньше 30 переходов" in n for n in f.notes)


def test_nothing_to_forecast():
    assert forecast.build([], SETTINGS) is None
