"""Statistics from Direct Reports API into StatsDaily. Same goal and attribution model (AUTO, the campaign default)
as the Direct account, so the numbers match what the owner sees there; nothing is recomputed."""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from autotarget.businesses.models import Business
from autotarget.integrations.direct import ReportsClient

from .models import StatsDaily

ATTRIBUTION = "AUTO"


def report_definition(campaign_id: int, start: date, end: date, goal_id: int | None) -> dict:
    fields = ["Date", "CampaignId", "AdGroupId", "AdNetworkType", "Impressions", "Clicks", "Cost"]
    definition = {
        "SelectionCriteria": {
            "DateFrom": start.isoformat(),
            "DateTo": end.isoformat(),
            "Filter": [{"Field": "CampaignId", "Operator": "EQUALS", "Values": [str(campaign_id)]}],
        },
        "ReportType": "CUSTOM_REPORT",
        "DateRangeType": "CUSTOM_DATE",
        "FieldNames": fields,
    }
    if goal_id:
        definition["FieldNames"] = [*fields, "Conversions"]
        definition["Goals"] = [goal_id]
        definition["AttributionModels"] = [ATTRIBUTION]
    return definition


def sync(business: Business, reports: ReportsClient, campaign_id: int) -> int:
    """Replaces the period's rows with fresh ones; today's rows are marked as incomplete."""
    settings = business.ad_settings
    start = date.fromisoformat(settings["start"])
    today = timezone.localdate()
    end = min(date.fromisoformat(settings["end"]), today)
    if end < start:
        return 0
    goal = settings.get("goal")
    goal_id = goal["goal_id"] if goal else None
    rows = reports.fetch(report_definition(campaign_id, start, end, goal_id))
    conversions_column = f"Conversions_{goal_id}_{ATTRIBUTION}" if goal_id else None
    with transaction.atomic():
        business.stats.filter(date__gte=start, date__lte=end).delete()
        StatsDaily.objects.bulk_create(
            [
                StatsDaily(
                    business=business,
                    date=date.fromisoformat(r["Date"]),
                    campaign_id=int(r["CampaignId"]),
                    ad_group_id=_int(r.get("AdGroupId")) or None,
                    network_type=r.get("AdNetworkType", ""),
                    impressions=_int(r.get("Impressions")),
                    clicks=_int(r.get("Clicks")),
                    cost=_money(r.get("Cost")),
                    conversions={str(goal_id): _int(r.get(conversions_column))} if conversions_column else {},
                    is_partial=r["Date"] == today.isoformat(),
                )
                for r in rows
            ]
        )
    return len(rows)


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):  # Direct writes "--" for "no data"
        return 0


def _money(value) -> Decimal:
    try:
        return Decimal(value)
    except (TypeError, InvalidOperation):
        return Decimal(0)


def search_queries_definition(campaign_id: int, goal_id: int | None) -> dict:
    """Queries Direct actually showed ads for, last 7 days."""
    fields = ["AdGroupId", "Query", "Impressions", "Clicks", "Cost"]
    definition = {
        "SelectionCriteria": {"Filter": [{"Field": "CampaignId", "Operator": "EQUALS", "Values": [str(campaign_id)]}]},
        "ReportType": "SEARCH_QUERY_PERFORMANCE_REPORT",
        "DateRangeType": "LAST_7_DAYS",
        "FieldNames": fields,
    }
    if goal_id:
        definition.update(FieldNames=[*fields, "Conversions"], Goals=[goal_id], AttributionModels=[ATTRIBUTION])
    return definition


def placements_definition(campaign_id: int, goal_id: int | None) -> dict:
    """Sites and apps of the ad network by day, the last 14 days with today: the optimiser runs every hour and
    LAST_14_DAYS ends yesterday — a night's spend would wait a day (sendonate 27.11.2026)."""
    today = timezone.localdate()
    fields = ["Date", "Placement", "Impressions", "Clicks", "Cost"]  # clicks and shows: the CTR rule
    definition = {
        "SelectionCriteria": {
            "DateFrom": (today - timedelta(days=13)).isoformat(),
            "DateTo": today.isoformat(),
            "Filter": [
                {"Field": "CampaignId", "Operator": "EQUALS", "Values": [str(campaign_id)]},
                {"Field": "AdNetworkType", "Operator": "EQUALS", "Values": ["AD_NETWORK"]},
            ],
        },
        "ReportType": "CUSTOM_REPORT",
        "DateRangeType": "CUSTOM_DATE",
        "FieldNames": fields,
    }
    if goal_id:
        definition.update(FieldNames=[*fields, "Conversions"], Goals=[goal_id], AttributionModels=[ATTRIBUTION])
    return definition


def conversions(row: dict, goal_id: int | None) -> int:
    return _int(row.get(f"Conversions_{goal_id}_{ATTRIBUTION}")) if goal_id else 0


def money(value) -> Decimal:
    return _money(value)


def integer(value) -> int:
    return _int(value)
