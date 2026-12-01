"""What the owner can expect from the campaign: budget, shows, clicks, click price, requests — and where each number
comes from. Yandex's numbers (search counts, Direct's budget forecast) are shown as Yandex's; our own estimates
(the share of visitors who leave a request) are labelled as ours, with the reason.

Direct's forecast prices clicks at two levels: the lowest positions (`budget`) and the top ones (`budget_max`);
the real price falls between, so clicks and request prices are ranges, never one falsely precise number.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from autotarget.businesses import ad_settings
from autotarget.pipeline import semantics

# share of site visitors who leave a request (form, call, booking) for local services; our estimate until
# Metrika has the business's own numbers after a week or two of the campaign
REQUEST_RATE = (Decimal("0.02"), Decimal("0.06"))
# Around the typical click price: phrases, hours and positions differ (live sendonate 27.11: 15–100 ₽ per phrase)
PRICE_SPREAD = (Decimal("0.7"), Decimal("1.3"))
# Clicks against Direct's forecast of them: autotargeting and broad match bring queries the forecast does not count
# (sendonate 27.11.2026: 3 clicks by 11:00 against the forecast's 1–2 for two days; the simulator — 7)
DEMAND_SPREAD = (Decimal("1"), Decimal("3"))
NETWORK_CPC = (Decimal("1.5"), Decimal("3"))  # sendonate live: 1.28 ₽ at the usual bid, 2.9 ₽ a full day pushing


@dataclass
class Forecast:
    days: int
    budget: Decimal
    spendable: Decimal  # what the chosen services can absorb in the period at the lowest positions
    recommended: Decimal  # every service with demand in full
    learn_budget: Decimal  # enough clicks for the strategy to learn
    shows: int
    clicks: tuple[int, int]
    click_price: tuple[int, int]  # our estimate: Direct's auction, or the forecast's price with the measured correction
    yandex_click_price: tuple[int, int]  # Direct's forecast: the upper bound
    search_spend: tuple[int, int]  # what search spends: clicks the demand gives × their price
    prices_from: str  # "auction" | "forecast"
    network_left: int  # the rest of the budget the strategy can push to the network (0 when it is off)
    network_clicks: tuple[int, int]  # what that rest buys at NETWORK_CPC: cheap, with many accidental taps
    total_clicks: tuple[int, int]  # search and network
    average_price: tuple[int, int]  # the whole budget over all clicks — what the owner sees in Direct
    yandex_clicks: tuple[int, int]
    requests: tuple[int, int]
    request_price: tuple[int, int] | None
    per_day: tuple[int, int]
    services: int
    services_total: int
    network: bool
    notes: list[str] = field(default_factory=list)


def _round(value: Decimal) -> int:
    return int(value.quantize(Decimal(1)))


def _n(value) -> str:
    return f"{_round(Decimal(value)):,}".replace(",", " ")


def build(clusters, settings: dict) -> Forecast | None:
    """`clusters` with a Direct forecast; None when there is nothing to forecast yet."""
    clusters = [c for c in clusters if c.forecast and c.forecast.get("clicks")]
    if not clusters or not settings.get("budget"):
        return None
    from autotarget.semantics.services import selection as group_selection
    from autotarget.stats.auction import FORECAST_TO_AUCTION, PAID_OVER_ENTRY

    selection = group_selection(clusters, settings)
    days = ad_settings.days(settings)
    scale = Decimal(days) / Decimal(30)
    budget = Decimal(settings["budget"])
    auction = (settings.get("auction") or {}).get("prices") or {}
    shows = demand = clicks_low = clicks_high = 0
    spend_low = spend_high = spendable = paid_low = paid_high = Decimal(0)
    forecast_spent = forecast_low = forecast_high = Decimal(0)
    priced_by_auction = False
    for c in clusters:
        if c.name not in selection.selected:
            continue
        f = c.forecast
        month_clicks = Decimal(f["clicks"])
        floor_price = Decimal(f["budget"]) / month_clicks  # the forecast's price at the lowest positions
        live = sorted(Decimal(str(auction[k])) for k in (getattr(c, "keywords", None) or []) if k in auction)
        entry = live[len(live) // 2] if live else floor_price * Decimal(str(FORECAST_TO_AUCTION))
        typical = entry * Decimal(str(PAID_OVER_ENTRY))
        priced_by_auction |= bool(live)
        low_price, high_price = typical * PRICE_SPREAD[0], typical * PRICE_SPREAD[1]
        share = selection.allocation.get(c.name, Decimal(0))
        most = month_clicks * scale  # what the demand gives in the period
        hi = min(most * DEMAND_SPREAD[1], share / low_price if low_price else most)
        lo = min(most * DEMAND_SPREAD[0], share / high_price if high_price else most)
        clicks_high += _round(hi)
        clicks_low += _round(lo)
        spend_low += min(lo * low_price, share)
        spend_high += min(hi * high_price, share)  # never above the service's share of the budget
        paid_low += lo * low_price  # the click price, before the cap
        paid_high += hi * high_price
        spendable += most * high_price
        demand += _round(most)
        shows += _round(Decimal(f["shows"]) * scale)
        # Direct's own numbers, shown as Yandex's
        need = Decimal(f["budget"]) * scale
        forecast_spent += min(share, need)
        forecast_high += min(most, share / floor_price)
        top = Decimal(f.get("budget_max") or f["budget"]) / month_clicks
        forecast_low += min(most, share / top)
    clicks_low = min(clicks_low, clicks_high)
    yandex_clicks = (_round(forecast_low), _round(forecast_high))
    yandex_price = (
        _round(forecast_spent / forecast_high) if forecast_high else 0,
        _round(forecast_spent / forecast_low) if forecast_low else 0,
    )
    price = (
        _round(paid_low / clicks_low) if clicks_low else 0,
        _round(paid_high / clicks_high) if clicks_high else 0,
    )
    price = (min(price), max(price))
    requests = (int(clicks_low * REQUEST_RATE[0]), int(clicks_high * REQUEST_RATE[1]))
    request_price = (_round(spend_low / requests[1]), _round(spend_high / requests[0])) if requests[0] else None
    learn = semantics.round_budget(Decimal(semantics.MIN_LEARN_CLICKS) * Decimal(price[1] or 0))
    shows = _round(Decimal(shows) * Decimal(clicks_high) / Decimal(max(demand, 1)))
    network = bool(settings.get("placements", {}).get("network"))
    network_left = _round(max(budget - spend_high, Decimal(0))) if network else 0
    # the network takes what search leaves: little search demand → more of the budget, at 1.5–3 ₽ a click
    combos = []
    for search_spend, search_clicks in ((spend_low, clicks_low), (spend_high, clicks_high)):
        rest = max(budget - search_spend, Decimal(0)) if network else Decimal(0)
        for net_cpc in NETWORK_CPC:
            net_clicks = int(rest / net_cpc)
            total = search_clicks + net_clicks
            combos.append((net_clicks, total, (search_spend + rest) / total if total else Decimal(0)))
    network_clicks = (min(c[0] for c in combos), max(c[0] for c in combos))
    total_clicks = (min(c[1] for c in combos), max(c[1] for c in combos))
    average_price = (_round(min(c[2] for c in combos)), _round(max(c[2] for c in combos)))
    notes = []
    if network and network_left > budget * Decimal("0.2"):
        notes.append(
            f"Поиск потратит ≈{_n(spend_low)}–{_n(spend_high)} ₽: запросов мало. Остальное, до ≈{_n(network_left)} ₽, "
            "автостратегия отдаст в рекламную сеть Яндекса — сайты и приложения: это "
            f"≈{_n(network_clicks[0])}–{_n(network_clicks[1])} переходов по "
            f"{str(NETWORK_CPC[0]).replace('.', ',')}–{NETWORK_CPC[1]} ₽, но в приложениях много случайных нажатий. "
            "Оптимизатор каждый час "
            "отключает такие площадки, а если мусора больше половины — выключает сеть до следующего дня."
        )
    elif budget > spend_high * Decimal("1.1") and spend_high:
        off = ", а реклама в сети Яндекса выключена" if not network else ""
        notes.append(
            f"Поиск потратит ≈{_n(spend_low)}–{_n(spend_high)} ₽ из {_n(budget)} ₽: запросов мало{off}. "
            "Остаток не потратится — его можно не закладывать или добавить услуги."
        )
    if clicks_high < semantics.MIN_LEARN_CLICKS:
        notes.append(
            f"За срок наберётся меньше {semantics.MIN_LEARN_CLICKS} переходов с поиска — Яндексу мало данных, чтобы "
            f"научиться приводить клиентов. Для обучения нужно от ≈{_n(learn)} ₽."
        )
    return Forecast(
        days=days,
        budget=budget,
        spendable=spendable.quantize(Decimal(1)),
        search_spend=(_round(spend_low), _round(spend_high)),
        prices_from="auction" if priced_by_auction else "forecast",
        network_left=network_left,
        network_clicks=network_clicks,
        total_clicks=total_clicks,
        average_price=average_price,
        recommended=semantics.round_budget(selection.recommended),
        learn_budget=learn,
        shows=shows,
        clicks=(clicks_low, clicks_high),
        click_price=price,
        yandex_click_price=yandex_price,
        yandex_clicks=yandex_clicks,
        requests=requests,
        request_price=request_price,
        per_day=(clicks_low // max(days, 1), -(-clicks_high // max(days, 1))),
        services=len(selection.selected),
        services_total=len(clusters),
        network=network,
        notes=notes,
    )
