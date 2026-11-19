"""Live 4 checks: budget forecast and Wordstat report (create → poll → read → delete). No money is spent.

Findings 19.11.2026: CreateNewForecast works (ready in ~10 s); Common.Min/Max/PremiumMin are monthly budgets.
CreateNewWordstatReport and GetClientsUnits return error 509 "method unavailable" on both v4 and live/v4.
"""

import time

from ._common import EKATERINBURG, dump, live4, show

PHRASES = ["маникюр", "маникюр с покрытием", "маникюр цена", "педикюр", "наращивание ногтей"]


def wait_ready(list_method: str, report_id: int) -> bool:
    for _ in range(30):
        reports = live4(list_method).get("data", [])
        status = next(
            (
                r.get("StatusForecast") or r.get("StatusReport")
                for r in reports
                if report_id in (r.get("ForecastID"), r.get("ReportID"))
            ),
            None,
        )
        if status == "Done":
            return True
        if status == "Failed":
            return False
        time.sleep(5)
    return False


units = live4("GetClientsUnits", [])
show("GetClientsUnits", units)

# --- forecast ---
created = live4("CreateNewForecast", {"Phrases": PHRASES, "GeoID": [EKATERINBURG], "Currency": "RUB"})
show("CreateNewForecast", created)
if "data" in created:
    fid = created["data"]
    if wait_ready("GetForecastList", fid):
        forecast = live4("GetForecast", fid)
        dump("live4_forecast", forecast)
        show(
            "GetForecast: Common + first phrase",
            {
                "Common": forecast.get("data", {}).get("Common"),
                "Phrase0": (forecast.get("data", {}).get("Phrases") or [None])[0],
            },
            3000,
        )
    else:
        print("forecast not ready / failed")
    live4("DeleteForecastReport", fid)

# --- wordstat report (10 units per phrase) ---
created = live4("CreateNewWordstatReport", {"Phrases": PHRASES[:2], "GeoID": [EKATERINBURG]})
show("CreateNewWordstatReport", created)
if "data" in created:
    rid = created["data"]
    if wait_ready("GetWordstatReportList", rid):
        report = live4("GetWordstatReport", rid)
        dump("live4_wordstat", report)
        first = (report.get("data") or [{}])[0]
        show(
            "GetWordstatReport: first phrase",
            {
                "Phrase": first.get("Phrase"),
                "SearchedWith_top5": (first.get("SearchedWith") or [])[:5],
                "SearchedAlso_top5": (first.get("SearchedAlso") or [])[:5],
            },
            2000,
        )
    else:
        print("wordstat report not ready / failed")
    live4("DeleteWordstatReport", rid)
