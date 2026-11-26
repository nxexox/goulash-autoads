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
# Direct's forecast prices a click at the entry price of the ad block (manual bids); an autostrategy buys below it.
# Our estimate of the real price as a share of the forecast's — to be replaced by the campaign's own after 1–2 weeks.
AUTOSTRATEGY_PRICE = (Decimal("0.45"), Decimal("0.7"))


@dataclass
class Forecast:
    days: int
    budget: Decimal
    spendable: Decimal  # what the chosen services can absorb in the period at the lowest positions
    recommended: Decimal  # every service with demand in full
    learn_budget: Decimal  # enough clicks for the strategy to learn
    shows: int
    clicks: tuple[int, int]
    click_price: tuple[int, int]  # our estimate
    yandex_click_price: tuple[int, int]  # Direct's forecast: the upper bound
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


def build(clusters, settings: dict) -> Forecast | None:
    """`clusters` with a Direct forecast; None when there is nothing to forecast yet."""
    clusters = [c for c in clusters if c.forecast and c.forecast.get("clicks")]
    if not clusters or not settings.get("budget"):
        return None
    from autotarget.semantics.services import selection as group_selection

    selection = group_selection(clusters, settings)
    days = ad_settings.days(settings)
    scale = Decimal(days) / Decimal(30)
    budget = Decimal(settings["budget"])
    shows = clicks_low = clicks_high = 0
    spent = spendable = Decimal(0)
    for c in clusters:
        if c.name not in selection.selected:
            continue
        f = c.forecast
        need = Decimal(f["budget"]) * scale
        share = selection.allocation.get(c.name, Decimal(0))
        ratio = min(share / need, Decimal(1)) if need else Decimal(0)
        month_clicks = Decimal(f["clicks"])
        shows += _round(Decimal(f["shows"]) * scale * ratio)
        clicks_high += _round(month_clicks * scale * ratio)  # at the lowest positions' price
        top = Decimal(f.get("budget_max") or f["budget"])
        clicks_low += _round(share / (top / month_clicks)) if top else 0  # at the top positions' price
        spent += share
        spendable += need
    clicks_low = min(clicks_low, clicks_high)
    yandex_price = (_round(spent / clicks_high) if clicks_high else 0, _round(spent / clicks_low) if clicks_low else 0)
    yandex_clicks = (clicks_low, clicks_high)
    # our estimate: the same money at the autostrategy's lower price
    price = (_round(yandex_price[0] * AUTOSTRATEGY_PRICE[0]), _round(yandex_price[1] * AUTOSTRATEGY_PRICE[1]))
    clicks_low = _round(spent / price[1]) if price[1] else clicks_low
    clicks_high = _round(spent / price[0]) if price[0] else clicks_high
    requests = (int(clicks_low * REQUEST_RATE[0]), int(clicks_high * REQUEST_RATE[1]))
    request_price = (_round(spent / requests[1]), _round(spent / requests[0])) if requests[0] else None
    learn = semantics.round_budget(Decimal(semantics.MIN_LEARN_CLICKS) * Decimal(price[1] or 0))
    shows = _round(Decimal(shows) * Decimal(clicks_high) / Decimal(max(yandex_clicks[1], 1)))
    network = bool(settings.get("placements", {}).get("network"))
    notes = []
    if budget > spendable * Decimal("1.1") and spendable:
        notes.append(
            f"Больше ≈{_round(spendable):,} ₽ за срок выбранные услуги не наберут: запросов мало. "
            "Остаток не потратится — его можно не закладывать или добавить услуги.".replace(",", " ")
        )
    if clicks_high < semantics.MIN_LEARN_CLICKS:
        notes.append(
            f"За срок наберётся меньше {semantics.MIN_LEARN_CLICKS} переходов — Яндексу мало данных, чтобы научиться "
            f"приводить клиентов. Для обучения нужно от ≈{_round(learn):,} ₽.".replace(",", " ")
        )
    return Forecast(
        days=days,
        budget=budget,
        spendable=spendable.quantize(Decimal(1)),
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
