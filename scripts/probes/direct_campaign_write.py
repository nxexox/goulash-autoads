"""Write probe: which UnifiedCampaign strategies accept a custom-period budget, initial State/Status, SpendLimit update.

Creates campaigns WITHOUT ad groups or ads (nothing can be shown or spent), inspects them and deletes them.
Run explicitly: python -m scripts.probes.direct_campaign_write
"""

import datetime as dt

from ._common import direct, dump, show

today = dt.date.today()
start, end = (today + dt.timedelta(days=1)).isoformat(), (today + dt.timedelta(days=11)).isoformat()
RUB = 1_000_000  # Direct money unit: currency × 1 000 000
GOAL_ID = 313866938  # Metrika goal from the developer's draft campaign (counter 95307533)


def period_budget(limit_rub: int) -> dict:
    return {
        "CustomPeriodBudget": {"SpendLimit": limit_rub * RUB, "StartDate": start, "EndDate": end, "AutoContinue": "NO"},
    }


VARIANTS = {
    "max_clicks": {"BiddingStrategyType": "WB_MAXIMUM_CLICKS", "WbMaximumClicks": period_budget(3000)},
    "max_conversions": {
        "BiddingStrategyType": "WB_MAXIMUM_CONVERSION_RATE",
        "WbMaximumConversionRate": {"GoalId": GOAL_ID, **period_budget(3000)},
    },
    "average_cpa": {
        "BiddingStrategyType": "AVERAGE_CPA",
        "AverageCpa": {"AverageCpa": 500 * RUB, "GoalId": GOAL_ID, **period_budget(3000)},
    },
}

created: list[int] = []
for name, search in VARIANTS.items():
    res = direct(
        "campaigns",
        "add",
        {
            "Campaigns": [
                {
                    "Name": f"autoads-probe {name}",
                    "StartDate": start,
                    "UnifiedCampaign": {
                        "CounterIds": {"Items": [95307533]},
                        "BiddingStrategy": {"Search": search, "Network": {"BiddingStrategyType": "NETWORK_DEFAULT"}},
                    },
                }
            ]
        },
        version="v501",
    )
    dump(f"campaign_add_{name}", res)
    item = (res.get("result", {}).get("AddResults") or [{}])[0]
    show(
        f"add {name}",
        {
            "Id": item.get("Id"),
            "Errors": item.get("Errors"),
            "Warnings": item.get("Warnings"),
            "error": res.get("error"),
            "units": res.get("_units"),
        },
        1500,
    )
    if item.get("Id"):
        created.append(item["Id"])

if created:
    got = direct(
        "campaigns",
        "get",
        {
            "SelectionCriteria": {"Ids": created},
            "FieldNames": ["Id", "Name", "State", "Status", "StatusPayment"],
            "UnifiedCampaignFieldNames": ["BiddingStrategy"],
        },
        version="v501",
    )
    dump("campaign_get_created", got)
    show("state right after add", got, 4000)

    # lowering the limit inside the period, as the guard / user would do
    first = got["result"]["Campaigns"][0]
    strategy = first["UnifiedCampaign"]["BiddingStrategy"]["Search"]
    stype = strategy["BiddingStrategyType"]
    key = next(k for k in strategy if k != "BiddingStrategyType" and isinstance(strategy[k], dict))
    upd = direct(
        "campaigns",
        "update",
        {
            "Campaigns": [
                {
                    "Id": first["Id"],
                    "UnifiedCampaign": {
                        "BiddingStrategy": {
                            "Search": {"BiddingStrategyType": stype, key: {**strategy[key], **period_budget(2000)}}
                        }
                    },
                }
            ]
        },
        version="v501",
    )
    dump("campaign_update_spendlimit", upd)
    show("update SpendLimit 3000 → 2000", upd, 1500)

    deleted = direct("campaigns", "delete", {"SelectionCriteria": {"Ids": created}})
    dump("campaign_delete", deleted)
    show("cleanup: delete", deleted, 1000)
