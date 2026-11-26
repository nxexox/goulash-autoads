"""Frozen plan → Direct API v501 request bodies. Pure functions, shapes verified on a live account (probes).

Money goes to Direct in micros; dates are ISO strings; the campaign starts as a draft and shows nothing until
its ads pass moderation (Ads.moderate) and the account has money.
"""

from datetime import date
from decimal import Decimal

from autotarget.core.money import to_micros

DAYS = range(1, 8)


def campaign(plan: dict, name: str, today: date) -> dict:
    c = plan["campaign"]
    period = {
        "SpendLimit": to_micros(_decimal(c["budget"])),
        "StartDate": max(date.fromisoformat(c["start"]), today).isoformat(),
        "EndDate": c["end"],
        "AutoContinue": "NO",  # the owner decides whether to continue after the period
    }
    goal = c.get("goal")
    if goal:
        search = {
            "BiddingStrategyType": "WB_MAXIMUM_CONVERSION_RATE",
            "WbMaximumConversionRate": {"GoalId": goal["goal_id"], "CustomPeriodBudget": period},
        }
    else:
        search = {"BiddingStrategyType": "WB_MAXIMUM_CLICKS", "WbMaximumClicks": {"CustomPeriodBudget": period}}
    search["PlacementTypes"] = {
        "SearchResults": "YES",
        "ProductGallery": "NO",
        "Maps": "YES" if c["placements"].get("maps") else "NO",
        "SearchOrganizationList": "NO",
    }
    item = {
        "Name": name[:255],
        "StartDate": period["StartDate"],
        "NegativeKeywords": {"Items": _negatives(c["negative_keywords"])},
        "UnifiedCampaign": {
            "Settings": [
                {"Option": "ALTERNATIVE_TEXTS_ENABLED", "Value": "NO"},  # preview must match what is shown
                {"Option": "ADD_METRICA_TAG", "Value": "YES"},
            ],
            "BiddingStrategy": {
                "Search": search,
                "Network": {
                    "BiddingStrategyType": "NETWORK_DEFAULT" if c["placements"].get("network") else "SERVING_OFF"
                },
            },
        },
    }
    if c.get("counter_ids"):
        item["UnifiedCampaign"]["CounterIds"] = {"Items": c["counter_ids"]}
    if c["schedule"]["mode"] == "hours":
        item["TimeTargeting"] = time_targeting(c["schedule"]["from"], c["schedule"]["to"])
    return item


def time_targeting(hour_from: int, hour_to: int) -> dict:
    hours = [100 if hour_from <= h < hour_to else 0 for h in range(24)]
    return {
        "Schedule": {"Items": [",".join(map(str, [day, *hours])) for day in DAYS]},
        "ConsiderWorkingWeekends": "YES",
        "HolidaysSchedule": {"SuspendOnHolidays": "NO", "StartHour": hour_from, "EndHour": hour_to},
    }


def ad_group(group: dict, campaign_id: int, regions: list[int]) -> dict:
    return {"Name": group["name"][:255], "CampaignId": campaign_id, "RegionIds": regions}


def keywords(group: dict, ad_group_id: int) -> list[dict]:
    items = [{"AdGroupId": ad_group_id, "Keyword": k} for k in group["keywords"]]
    a = group["autotargeting"]
    items.append(
        {
            "AdGroupId": ad_group_id,
            "Keyword": "---autotargeting",
            "AutotargetingSettings": {
                "Categories": {
                    "Exact": _yes(a.get("exact")),
                    "Narrow": _yes(a.get("narrow")),
                    "Alternative": _yes(a.get("alternative")),
                    "Accessory": _yes(a.get("accessory")),
                    "Broader": _yes(a.get("broader")),
                },
                "BrandOptions": {"WithoutBrands": "YES", "WithAdvertiserBrand": "YES", "WithCompetitorsBrand": "NO"},
            },
        }
    )
    return items


def ad(
    group: dict,
    ad_group_id: int,
    sitelinks_id: int | None,
    callout_ids: list[int],
    image_hashes: list[str],
    business_id: int | None = None,
) -> dict:
    responsive = {"Titles": group["titles"][:7], "Texts": group["texts"][:3], "Href": group["landing_url"]}
    if business_id:  # the Yandex directory card: address, hours and rating next to the ad
        responsive["BusinessId"] = business_id
    if sitelinks_id:
        responsive["SitelinkSetId"] = sitelinks_id
    if callout_ids:
        responsive["AdExtensionIds"] = callout_ids[:50]
    if image_hashes:
        responsive["AdImageHashes"] = image_hashes[:5]
    return {"AdGroupId": ad_group_id, "ResponsiveAd": responsive}


def sitelinks(items: list[dict]) -> dict:
    links = []
    for s in items[:8]:
        link = {"Title": s["title"], "Href": s["url"]}
        if s.get("description"):
            link["Description"] = s["description"]
        links.append(link)
    return {"Sitelinks": links}


def search_strategy(current: dict, placements: dict, goal: dict | None) -> dict:
    """The Search strategy with new placements and goal; the period budget is carried over unchanged.
    A goal switches to «максимум конверсий» by that goal, no goal — to «максимум кликов»."""
    period = next(
        v["CustomPeriodBudget"] for v in current.values() if isinstance(v, dict) and "CustomPeriodBudget" in v
    )
    if goal:
        strategy = {
            "BiddingStrategyType": "WB_MAXIMUM_CONVERSION_RATE",
            "WbMaximumConversionRate": {"GoalId": goal["goal_id"], "CustomPeriodBudget": period},
        }
    else:
        strategy = {"BiddingStrategyType": "WB_MAXIMUM_CLICKS", "WbMaximumClicks": {"CustomPeriodBudget": period}}
    strategy["PlacementTypes"] = {
        "SearchResults": "YES",
        "ProductGallery": "NO",
        "Maps": _yes(placements.get("maps")),
        "SearchOrganizationList": "NO",
    }
    return strategy


def network_strategy(placements: dict) -> dict:
    return {"BiddingStrategyType": "NETWORK_DEFAULT" if placements.get("network") else "SERVING_OFF"}


ALL_DAY = (0, 24)


def budget_update(campaign_id: int, strategy: dict, budget, start: str, end: str, *, move_start: bool = False) -> dict:
    """Changes only the period budget; the strategy type and its goal stay as they are in Direct. `move_start`
    also moves the campaign start — only for a campaign that has not started yet."""
    kind = strategy["BiddingStrategyType"]
    key = "WbMaximumConversionRate" if kind == "WB_MAXIMUM_CONVERSION_RATE" else "WbMaximumClicks"
    params = {k: v for k, v in strategy.get(key, {}).items() if k in ("GoalId",)}
    params["CustomPeriodBudget"] = {
        "SpendLimit": to_micros(_decimal(budget)),
        "StartDate": start,
        "EndDate": end,
        "AutoContinue": "NO",
    }
    item = {
        "Id": campaign_id,
        "UnifiedCampaign": {"BiddingStrategy": {"Search": {"BiddingStrategyType": kind, key: params}}},
    }
    if move_start:
        item["StartDate"] = start
    return item


def merge_negatives(current: list[str], new: list[str]) -> list[str]:
    """Existing first (the owner's and earlier decisions are never pushed out), then new, within Direct's limit."""
    return _negatives(list(dict.fromkeys(current + new)))


def _negatives(words: list[str]) -> list[str]:
    """Direct limit: 20 000 characters in total for campaign negative keywords."""
    result, size = [], 0
    for w in words:
        if size + len(w) > 19_000:
            break
        result.append(w)
        size += len(w) + 1
    return result


def _decimal(value) -> Decimal:
    return Decimal(str(value))


def _yes(flag) -> str:
    return "YES" if flag else "NO"
