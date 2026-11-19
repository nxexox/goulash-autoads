"""Radius targeting: Audience geo-circle segment → Direct retargeting list → audience target in a draft EPK group.

Needs AUDIENCE_TOKEN from the separate OAuth app with audience:read/write (Yandex allows 3 services per app).
Everything created here is deleted at the end.
Run explicitly: python -m scripts.probes.audience_geo
"""

import datetime as dt
import time

from ._common import ENV, client, direct, dump, show

AUDIENCE = "https://api-audience.yandex.ru/v1/management"
H = {"Authorization": f"OAuth {ENV['AUDIENCE_TOKEN']}"}
AUDIENCE_GOAL_OFFSET = 2_000_000_000  # Audience segments appear in Direct as goals with this offset
POINT = {"latitude": 56.8389, "longitude": 60.6057, "description": "Екатеринбург, центр"}
start = (dt.date.today() + dt.timedelta(days=1)).isoformat()

segment_id = campaign_id = retargeting_id = None
try:
    resp = client.post(
        f"{AUDIENCE}/segments/create_geo",
        headers=H,
        json={
            "segment": {
                "name": "autoads-probe radius 3km",
                "geo_segment_type": "condition",
                "radius": 3000,
                "points": [POINT],
                "times_quantity": 1,
                "period_length": 1,
            }
        },
    )
    body = resp.json()
    dump("audience_create_geo", body)
    show(f"create_geo HTTP {resp.status_code}", body, 1200)
    segment_id = body.get("segment", {}).get("id")

    if segment_id:
        for _ in range(12):  # geo segments are processed asynchronously
            seg = client.get(f"{AUDIENCE}/segments", headers=H).json()
            status = next((s.get("status") for s in seg.get("segments", []) if s.get("id") == segment_id), None)
            print("segment status:", status)
            if status in ("is_processed", "processed", "few_data"):
                break
            time.sleep(10)

        rl = direct(
            "retargetinglists",
            "add",
            {
                "RetargetingLists": [
                    {
                        "Type": "AUDIENCE",
                        "Name": "autoads-probe radius",
                        "Rules": [
                            {"Operator": "ANY", "Arguments": [{"ExternalId": AUDIENCE_GOAL_OFFSET + segment_id}]}
                        ],
                    }
                ]
            },
        )
        dump("retargeting_add", rl)
        show("RetargetingLists.add", rl, 1200)
        retargeting_id = (rl.get("result", {}).get("AddResults") or [{}])[0].get("Id")

    if retargeting_id:
        camp = direct(
            "campaigns",
            "add",
            {
                "Campaigns": [
                    {
                        "Name": "autoads-probe radius",
                        "StartDate": start,
                        "UnifiedCampaign": {
                            "BiddingStrategy": {
                                "Search": {
                                    "BiddingStrategyType": "WB_MAXIMUM_CLICKS",
                                    "WbMaximumClicks": {
                                        "CustomPeriodBudget": {
                                            "SpendLimit": 3000 * 1_000_000,
                                            "StartDate": start,
                                            "EndDate": (dt.date.today() + dt.timedelta(days=11)).isoformat(),
                                            "AutoContinue": "NO",
                                        }
                                    },
                                },
                                "Network": {"BiddingStrategyType": "SERVING_OFF"},
                            }
                        },
                    }
                ]
            },
            version="v501",
        )
        campaign_id = (camp.get("result", {}).get("AddResults") or [{}])[0].get("Id")
        group = direct(
            "adgroups",
            "add",
            {"AdGroups": [{"Name": "radius", "CampaignId": campaign_id, "RegionIds": [54]}]},
            version="v501",
        )
        gid = (group.get("result", {}).get("AddResults") or [{}])[0].get("Id")
        target = direct(
            "audiencetargets", "add", {"AudienceTargets": [{"AdGroupId": gid, "RetargetingListId": retargeting_id}]}
        )
        dump("audiencetarget_add", target)
        show("AudienceTargets.add to EPK group", target, 1200)
finally:
    if campaign_id:
        show("cleanup campaign", direct("campaigns", "delete", {"SelectionCriteria": {"Ids": [campaign_id]}}), 300)
    if retargeting_id:
        show(
            "cleanup retargeting list",
            direct("retargetinglists", "delete", {"SelectionCriteria": {"Ids": [retargeting_id]}}),
            300,
        )
    if segment_id:
        show("cleanup segment", client.delete(f"{AUDIENCE}/segment/{segment_id}", headers=H).text, 300)
