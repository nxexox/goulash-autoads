"""In-memory Direct for executor tests: keeps campaigns, groups, keywords, ads and their statuses.

`lose_response_on=("campaigns", "add")` applies the write and then raises a transport error — the case where
the request reached Direct but the answer was lost.
"""

import itertools
from collections import defaultdict

from autotarget.core.http import ApiError
from autotarget.integrations.direct import DirectResponse, Units


class FakeDirect:
    def __init__(self, *, lose_response_on: tuple[str, str] | None = None, reject_keywords: set[str] = frozenset()):
        self.ids = itertools.count(1000)
        self.store: dict[str, dict[int, dict]] = defaultdict(dict)
        self.calls: list[tuple[str, str]] = []
        self.lose_response_on = lose_response_on
        self.reject_keywords = reject_keywords

    def call(self, service: str, method: str, params: dict, version: str = "v5") -> DirectResponse:
        self.calls.append((service, method))
        result = getattr(self, f"_{service}_{method}")(params)
        if self.lose_response_on == (service, method):
            self.lose_response_on = None
            raise ApiError("direct", "transport error: ReadTimeout", retryable=True)
        return DirectResponse(result, Units(10, 1000, 160000), "req")

    def added(self, service: str) -> list[dict]:
        return list(self.store[service].values())

    # --- writes -----------------------------------------------------------------------------------------------

    def _add(self, service: str, items: list[dict], *, id_key: str = "Id") -> dict:
        results = []
        for item in items:
            new_id = next(self.ids)
            self.store[service][new_id] = {**item, "Id": new_id, "Status": "DRAFT", "State": "OFF"}
            results.append({id_key: new_id if id_key == "Id" else f"hash{new_id}", "Errors": []})
        return {"AddResults": results}

    def _campaigns_add(self, p):
        return self._add("campaigns", p["Campaigns"])

    def _adgroups_add(self, p):
        return self._add("adgroups", p["AdGroups"])

    def _keywords_add(self, p):
        accepted = [k for k in p["Keywords"] if k["Keyword"] not in self.reject_keywords]
        result = self._add("keywords", accepted)["AddResults"]
        answers = iter(result)
        return {
            "AddResults": [
                next(answers)
                if k["Keyword"] not in self.reject_keywords
                else {"Errors": [{"Code": 5002, "Message": "Недопустимые символы"}]}
                for k in p["Keywords"]
            ]
        }

    def _ads_add(self, p):
        return self._add("ads", p["Ads"])

    def _sitelinks_add(self, p):
        return self._add("sitelinks", p["SitelinksSets"])

    def _adextensions_add(self, p):
        return self._add("adextensions", p["AdExtensions"])

    def _adimages_add(self, p):
        return self._add("adimages", p["AdImages"], id_key="AdImageHash")

    def _ads_moderate(self, p):
        for ad_id in p["SelectionCriteria"]["Ids"]:
            self.store["ads"][ad_id]["Status"] = "MODERATION"
        return {"ModerateResults": [{"Id": i} for i in p["SelectionCriteria"]["Ids"]]}

    def _campaigns_suspend(self, p):
        return self._set_state(p, "SUSPENDED", "SuspendResults")

    def _campaigns_resume(self, p):
        return self._set_state(p, "ON", "ResumeResults")

    def _set_state(self, p, state, key):
        for campaign_id in p["SelectionCriteria"]["Ids"]:
            if self.store["campaigns"][campaign_id]["Status"] == "DRAFT":
                return {key: [{"Errors": [{"Code": 8300, "Message": "Неверный статус у объекта"}]}]}
            self.store["campaigns"][campaign_id]["State"] = state
        return {key: [{"Id": i} for i in p["SelectionCriteria"]["Ids"]]}

    def _campaigns_update(self, p):
        for item in p["Campaigns"]:
            campaign = self.store["campaigns"][item["Id"]]
            if "UnifiedCampaign" in item:
                unified = item["UnifiedCampaign"]
                campaign["UnifiedCampaign"]["BiddingStrategy"].update(unified["BiddingStrategy"])
                if "CounterIds" in unified:
                    campaign["UnifiedCampaign"]["CounterIds"] = unified["CounterIds"]
            for field in ("NegativeKeywords", "ExcludedSites", "TimeTargeting"):
                if field in item:
                    campaign[field] = item[field]
        return {"UpdateResults": [{"Id": i["Id"]} for i in p["Campaigns"]]}

    def _adgroups_update(self, p):
        for item in p["AdGroups"]:
            self.store["adgroups"][item["Id"]].update(item)
        return {"UpdateResults": [{"Id": i["Id"]} for i in p["AdGroups"]]}

    def _ads_update(self, p):
        for item in p["Ads"]:
            ad = self.store["ads"][item["Id"]]
            ad["ResponsiveAd"].update(item["ResponsiveAd"])
            ad["Status"] = "DRAFT"  # an edited ad needs moderation again
        return {"UpdateResults": [{"Id": i["Id"]} for i in p["Ads"]]}

    def _clients_update(self, p):
        self.store["client"][0] = {**self.store["client"].get(0, {}), **p["Clients"][0]}
        return {"UpdateResults": [{"ClientId": 1}]}

    def _clients_get(self, p):
        return {"Clients": [{"Login": "o", **self.store["client"].get(0, {})}]}

    # --- reads ------------------------------------------------------------------------------------------------

    def _campaigns_get(self, p):
        ids = p["SelectionCriteria"].get("Ids")
        return {"Campaigns": [c for i, c in self.store["campaigns"].items() if not ids or i in ids]}

    def _adgroups_get(self, p):
        campaigns = p["SelectionCriteria"]["CampaignIds"]
        return {"AdGroups": [g for g in self.store["adgroups"].values() if g["CampaignId"] in campaigns]}

    def _keywords_get(self, p):
        groups = p["SelectionCriteria"]["AdGroupIds"]
        return {"Keywords": [k for k in self.store["keywords"].values() if k["AdGroupId"] in groups]}

    def _ads_get(self, p):
        criteria = p["SelectionCriteria"]
        return {
            "Ads": [
                a
                for a in self.store["ads"].values()
                if a["Id"] in criteria.get("Ids", []) or a["AdGroupId"] in criteria.get("AdGroupIds", [])
            ]
        }
