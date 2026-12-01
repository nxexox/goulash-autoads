"""The price of a search click for the simulator. For a campaign already in Direct — the live auction per phrase
(KeywordBids.get: traffic volume → the price actually paid, read-only, no money); before Direct — the forecast's
price with a correction measured on live campaigns: the forecast prices the top of the page, the max-clicks strategy
buys cheaper traffic."""

import logging
from datetime import date

log = logging.getLogger(__name__)

VOLUME = 65  # traffic volume we price at: the guaranteed entry, what the max-clicks strategy buys about
# auction price at VOLUME ÷ the forecast's price of a click. Sendonate 27.11.2026: 13 phrases, 20–45 ₽ against the
# forecast's 113 ₽ → 0.29. One campaign so far: refine with every live one (docs/SIMULATOR.md)
FORECAST_TO_AUCTION = 0.3
# What search actually costs ÷ the entry price above — Sendonate 27.11.2026, report by phrase (docs/SIMULATOR.md):
# our phrases, 15 clicks: about the entry price (0.79–1.40, together 0.9); autotargeting, 32 of 47 clicks: 56 ₽ against
# the phrases' median entry of 32 ₽ → 1.75. One campaign: refine with every live one.
KEYWORD_PAID_OVER_ENTRY = 0.9
AUTOTARGETING_PAID_OVER_ENTRY = 1.75
AUTOTARGETING_CLICK_SHARE = 0.68
PAID_OVER_ENTRY = round(  # the forecast's blend: 1.48
    KEYWORD_PAID_OVER_ENTRY * (1 - AUTOTARGETING_CLICK_SHARE)
    + AUTOTARGETING_PAID_OVER_ENTRY * AUTOTARGETING_CLICK_SHARE,
    2,
)


def prices(business) -> dict[str, float]:
    """Phrase → price of a click from Direct's auction; empty when the campaign is not in Direct."""
    from autotarget.campaigns.tasks import executor_for

    campaign = business.platform_objects.filter(kind="campaign").first()
    if campaign is None or business.ad_settings.get("simulated"):
        return {}
    direct = executor_for(business).direct
    selection = {"SelectionCriteria": {"CampaignIds": [int(campaign.platform_id)]}}
    keywords = direct.call("keywords", "get", {**selection, "FieldNames": ["Id", "Keyword"]}, version="v501")
    phrase = {k["Id"]: k["Keyword"].split(" -")[0].strip() for k in keywords.result.get("Keywords", [])}
    bids = direct.call(
        "keywordbids",
        "get",
        {**selection, "FieldNames": ["KeywordId"], "SearchFieldNames": ["AuctionBids"]},
        version="v501",
    ).result.get("KeywordBids", [])
    out = {}
    for bid in bids:
        items = ((bid.get("Search") or {}).get("AuctionBids") or {}).get("AuctionBidItems") or []
        if items and bid["KeywordId"] in phrase:
            near = min(items, key=lambda i: abs(i["TrafficVolume"] - VOLUME))
            out[phrase[bid["KeywordId"]]] = round(near["Price"] / 1_000_000, 2)
    return out


def refresh(business) -> dict:
    """Today's auction prices kept on the campaign (once a day); a failure keeps the old ones."""
    kept = business.ad_settings.get("auction") or {}
    if kept.get("at") == date.today().isoformat():
        return kept
    try:
        found = prices(business)
    except Exception:  # noqa: BLE001 — the simulation goes on with the forecast's prices
        log.exception("auction prices failed for %s", business.pk)
        return kept
    if not found:
        return kept
    kept = {"at": date.today().isoformat(), "prices": found}
    business.ad_settings = {**business.ad_settings, "auction": kept}
    business.save(update_fields=["ad_settings"])
    return kept
