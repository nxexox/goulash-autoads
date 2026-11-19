"""Second half of the radius probe: wait for a pending geo segment, find it among Direct goals, attach it to a
draft EPK group, clean up. Segment id comes from out/audience_pending_segment.txt (created by a manual run).

Run explicitly: python -m scripts.probes.audience_geo_finish
"""

import datetime as dt
import time

from ._common import ENV, OUT, client, direct, dump, live4, show

AUDIENCE = "https://api-audience.yandex.ru/v1/management"
H = {"Authorization": f"OAuth {ENV['AUDIENCE_TOKEN']}"}
sid = int((OUT / "audience_pending_segment.txt").read_text())
start = (dt.date.today() + dt.timedelta(days=1)).isoformat()
end = (dt.date.today() + dt.timedelta(days=11)).isoformat()

t0, status = time.time(), None
while time.time() - t0 < 3 * 3600:
    segs = client.get(f"{AUDIENCE}/segments", headers=H).json().get("segments", [])
    status = next((s.get("status") for s in segs if s["id"] == sid), None)
    if status not in ("is_processed", "uploaded"):
        break
    time.sleep(120)
print(f"segment {sid}: status {status} after {int(time.time() - t0)} s")

goals = live4("GetRetargetingGoals", {"Logins": [ENV["DIRECT_LOGIN"]]}).get("data", [])
dump("live4_retargeting_goals_after", goals)
match = [g for g in goals if g.get("Type") != "goal" or str(sid) in str(g.get("GoalID"))]
show("non-Metrika goals visible to Direct", match, 2000)

campaign_id = rl_id = None
try:
    for external_id in [g["GoalID"] for g in match] or [sid, 2_000_000_000 + sid]:
        rl = direct(
            "retargetinglists",
            "add",
            {
                "RetargetingLists": [
                    {
                        "Type": "AUDIENCE",
                        "Name": f"autoads-probe radius {external_id}",
                        "Rules": [{"Operator": "ANY", "Arguments": [{"ExternalId": external_id}]}],
                    }
                ]
            },
        )
        show(f"RetargetingLists.add ExternalId={external_id}", rl, 800)
        rl_id = (rl.get("result", {}).get("AddResults") or [{}])[0].get("Id")
        if rl_id:
            break
    if rl_id:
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
                                            "EndDate": end,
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
        target = direct("audiencetargets", "add", {"AudienceTargets": [{"AdGroupId": gid, "RetargetingListId": rl_id}]})
        dump("audiencetarget_add", target)
        show("AudienceTargets.add to EPK group", target, 1200)
finally:
    if campaign_id:
        show("cleanup campaign", direct("campaigns", "delete", {"SelectionCriteria": {"Ids": [campaign_id]}}), 300)
    if rl_id:
        show("cleanup list", direct("retargetinglists", "delete", {"SelectionCriteria": {"Ids": [rl_id]}}), 300)
    show("cleanup segment", client.delete(f"{AUDIENCE}/segment/{sid}", headers=H).text, 300)
