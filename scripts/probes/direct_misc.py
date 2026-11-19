"""Read-only Direct checks: reports for UnifiedCampaign, KeywordsResearch, marking data, dictionaries, businesses."""

import time

from ._common import ENV, client, direct, dump, show

GOAL_ID = 313866938


def report(name: str, definition: dict) -> tuple[int, str]:
    headers = {
        "Authorization": f"Bearer {ENV['DIRECT_TOKEN']}",
        "Accept-Language": "ru",
        "processingMode": "auto",
        "returnMoneyInMicros": "false",
        "skipReportHeader": "true",
        "skipReportSummary": "true",
    }
    body = {
        "params": {
            "SelectionCriteria": {},
            "ReportName": f"probe-{name}-{int(time.time())}",
            "Format": "TSV",
            "IncludeVAT": "YES",
            **definition,
        }
    }
    for _ in range(20):
        try:
            resp = client.post("https://api.direct.yandex.com/json/v5/reports", headers=headers, json=body, timeout=300)
        except Exception as exc:  # online mode may hang; the service will use offline mode with polling
            return -2, repr(exc)
        if resp.status_code in (201, 202):
            time.sleep(int(resp.headers.get("retryIn", 5)))
            continue
        return resp.status_code, resp.text
    return -1, "timeout"


REPORTS = {
    "custom_placements": {
        "ReportType": "CUSTOM_REPORT",
        "DateRangeType": "LAST_30_DAYS",
        "FieldNames": [
            "Date",
            "CampaignId",
            "AdGroupId",
            "AdNetworkType",
            "Placement",
            "Impressions",
            "Clicks",
            "Cost",
            "Conversions",
        ],
        "Goals": [GOAL_ID],
        "AttributionModels": ["AUTO"],
    },
    "search_queries": {
        "ReportType": "SEARCH_QUERY_PERFORMANCE_REPORT",
        "DateRangeType": "LAST_30_DAYS",
        "FieldNames": [
            "AdGroupId",
            "Query",
            "CriterionType",
            "Criterion",
            "Impressions",
            "Clicks",
            "Cost",
            "Conversions",
        ],
        "Goals": [GOAL_ID],
        "AttributionModels": ["AUTO"],
    },
    "criteria_autotargeting": {
        "ReportType": "CRITERIA_PERFORMANCE_REPORT",
        "DateRangeType": "LAST_30_DAYS",
        "FieldNames": ["AdGroupId", "CriterionType", "Criterion", "Impressions", "Clicks", "Cost"],
    },
    "today_spend": {
        "ReportType": "CAMPAIGN_PERFORMANCE_REPORT",
        "DateRangeType": "TODAY",
        "FieldNames": ["CampaignId", "Cost", "Clicks"],
    },
}
for name, definition in REPORTS.items():
    status, text = report(name, definition)
    dump(f"report_{name}", {"status": status, "body": text})
    show(f"Reports {name}: HTTP {status}", text[:600], 800)

dedup = direct(
    "keywordsresearch",
    "deduplicate",
    {
        "Keywords": [
            {"Keyword": "маникюр"},
            {"Keyword": "маникюр цена"},
            {"Keyword": "цена маникюр"},
            {"Keyword": "маникюр с покрытием"},
        ]
    },
    version="v501",
)
dump("kw_deduplicate", dedup)
show("KeywordsResearch.deduplicate", dedup, 1500)

volume = direct(
    "keywordsresearch",
    "hasSearchVolume",
    {
        "SelectionCriteria": {"Keywords": ["маникюр", "маникюр янтарный кот на луне"], "RegionIds": [54]},
        "FieldNames": ["Keyword", "AllDevices"],
    },
    version="v501",
)
dump("kw_hassearchvolume", volume)
show("KeywordsResearch.hasSearchVolume", volume, 800)

marking = direct(
    "clients",
    "get",
    {
        "FieldNames": ["Login", "Type"],
        "TinInfoFieldNames": ["TinType", "Tin"],
        "OrganizationFieldNames": ["Name", "Kpp", "RegNumber"],
    },
)
dump("clients_marking", marking)
show("Clients.get marking fields (TinInfo / ErirAttributes)", marking, 1200)

regions = direct("dictionaries", "get", {"DictionaryNames": ["GeoRegions", "Currencies"]})
geo = regions.get("result", {}).get("GeoRegions", [])
dump("dict_georegions", regions)
ekb_children = [r for r in geo if r.get("ParentId") == 54]
show(
    "Dictionaries.get",
    {
        "GeoRegions_total": len(geo),
        "types": sorted({r.get("GeoRegionType") for r in geo}),
        "Ekaterinburg_children": ekb_children[:15],
        "RUB": next((c for c in regions.get("result", {}).get("Currencies", []) if c.get("Currency") == "RUB"), None),
    },
    3000,
)

businesses = direct(
    "businesses", "get", {"SelectionCriteria": {}, "FieldNames": ["Id", "Name", "Address", "IsPublished"]}
)
dump("businesses_get", businesses)
show("Businesses.get (organizations for BusinessId)", businesses, 800)
