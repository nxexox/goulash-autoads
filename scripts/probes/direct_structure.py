"""Full EPK build without moderation: campaign → group → keywords + autotargeting → sitelinks, callouts, images →
ResponsiveAd; then channel toggle and exclusions via update; then cleanup. Nothing is sent to moderation.

Run explicitly: python -m scripts.probes.direct_structure
"""

import base64
import datetime as dt
import io

from PIL import Image, ImageDraw

from ._common import direct, dump, show

today = dt.date.today()
start, end = (today + dt.timedelta(days=1)).isoformat(), (today + dt.timedelta(days=11)).isoformat()
RUB = 1_000_000
COUNTER, GOAL_FORM, GOAL_SEARCH = 95307533, 681880983, 313866938
HOURS_9_21 = [0] * 9 + [100] * 12 + [0] * 3  # 24 hourly coefficients
SCHEDULE = [",".join(map(str, [day, *HOURS_9_21])) for day in range(1, 8)]

state: dict[str, list] = {"campaigns": [], "sitelinks": [], "callouts": [], "images": []}


def call(title: str, service: str, method: str, params: dict) -> dict:
    res = direct(service, method, params, version="v501")
    dump(f"structure_{title}", res)
    show(title, res, 1500)
    return res


def ids(res: dict, key: str = "AddResults", field: str = "Id") -> list:
    return [r[field] for r in res.get("result", {}).get(key, []) if r.get(field)]


def image(w: int, h: int) -> str:
    img = Image.new("RGB", (w, h), (236, 220, 230))
    ImageDraw.Draw(img).text((40, 40), "autoads probe", fill=(60, 30, 60))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return base64.b64encode(buf.getvalue()).decode()


try:
    camp = call(
        "campaign_add",
        "campaigns",
        "add",
        {
            "Campaigns": [
                {
                    "Name": "autoads-probe structure",
                    "StartDate": start,
                    "NegativeKeywords": {"Items": ["обучение", "курсы", "вакансии", "своими руками"]},
                    "ExcludedSites": {"Items": ["example-game-app.com"]},
                    "TimeTargeting": {
                        "Schedule": {"Items": SCHEDULE},
                        "ConsiderWorkingWeekends": "YES",
                        "HolidaysSchedule": {"SuspendOnHolidays": "NO", "StartHour": 9, "EndHour": 21},
                    },
                    "UnifiedCampaign": {
                        "CounterIds": {"Items": [COUNTER]},
                        "Settings": [
                            {"Option": "ALTERNATIVE_TEXTS_ENABLED", "Value": "NO"},
                            {"Option": "ADD_METRICA_TAG", "Value": "YES"},
                        ],
                        "PriorityGoals": {
                            "Items": [
                                {"GoalId": GOAL_FORM, "Value": 1500 * RUB},
                                {"GoalId": GOAL_SEARCH, "Value": 100 * RUB},
                            ]
                        },
                        "BiddingStrategy": {
                            "Search": {
                                "BiddingStrategyType": "WB_MAXIMUM_CONVERSION_RATE",
                                "WbMaximumConversionRate": {
                                    "GoalId": 13,  # 13 = key goals from PriorityGoals
                                    "CustomPeriodBudget": {
                                        "SpendLimit": 3000 * RUB,
                                        "StartDate": start,
                                        "EndDate": end,
                                        "AutoContinue": "NO",
                                    },
                                },
                                "PlacementTypes": {
                                    "SearchResults": "YES",
                                    "ProductGallery": "NO",
                                    "Maps": "YES",
                                    "SearchOrganizationList": "NO",
                                },
                            },
                            "Network": {"BiddingStrategyType": "SERVING_OFF"},
                        },
                    },
                }
            ]
        },
    )
    state["campaigns"] = ids(camp)
    cid = state["campaigns"][0]

    group = call(
        "adgroup_add",
        "adgroups",
        "add",
        {
            "AdGroups": [
                {
                    "Name": "Маникюр с покрытием",
                    "CampaignId": cid,
                    "RegionIds": [54],
                    "NegativeKeywords": {"Items": ["на дому"]},
                }
            ]
        },
    )
    gid = ids(group)[0]

    call(
        "keywords_add",
        "keywords",
        "add",
        {
            "Keywords": [
                {"AdGroupId": gid, "Keyword": "маникюр с покрытием"},
                {"AdGroupId": gid, "Keyword": "маникюр гель лак екатеринбург"},
                {"AdGroupId": gid, "Keyword": "маникюр цена -курсы"},
                {
                    "AdGroupId": gid,
                    "Keyword": "---autotargeting",
                    "AutotargetingSettings": {
                        "Categories": {
                            "Exact": "YES",
                            "Narrow": "YES",
                            "Alternative": "NO",
                            "Accessory": "NO",
                            "Broader": "NO",
                        },
                        "BrandOptions": {
                            "WithoutBrands": "YES",
                            "WithAdvertiserBrand": "YES",
                            "WithCompetitorsBrand": "NO",
                        },
                    },
                },
            ]
        },
    )

    sl = call(
        "sitelinks_add",
        "sitelinks",
        "add",
        {
            "SitelinksSets": [
                {
                    "Sitelinks": [
                        {"Title": "Цены", "Href": "https://mlup.org/prices", "Description": "Маникюр от 1500 ₽"},
                        {"Title": "Записаться", "Href": "https://mlup.org/booking"},
                        {"Title": "Наши работы", "Href": "https://mlup.org/works"},
                        {"Title": "Контакты", "Href": "https://mlup.org/contacts"},
                    ]
                }
            ]
        },
    )
    state["sitelinks"] = ids(sl)

    co = call(
        "callouts_add",
        "adextensions",
        "add",
        {
            "AdExtensions": [
                {"Callout": {"CalloutText": "Стерильные инструменты"}},
                {"Callout": {"CalloutText": "Запись онлайн"}},
            ]
        },
    )
    state["callouts"] = ids(co)

    im = call(
        "images_add",
        "adimages",
        "add",
        {
            "AdImages": [
                {"ImageData": image(1080, 1080), "Name": "square.jpg", "Type": "REGULAR"},
                {"ImageData": image(1920, 1080), "Name": "wide.jpg", "Type": "WIDE"},
            ]
        },
    )
    state["images"] = ids(im, field="AdImageHash")

    ad = call(
        "ads_add",
        "ads",
        "add",
        {
            "Ads": [
                {
                    "AdGroupId": gid,
                    "ResponsiveAd": {
                        "Titles": [
                            "Маникюр с покрытием за 1500 ₽",
                            "Маникюр у метро Геологическая",
                            "Запись онлайн за минуту",
                        ],
                        "Texts": [
                            "Стерильные инструменты, 30 оттенков гель-лака. Запишитесь онлайн!",
                            "Опытные мастера, гарантия 7 дней на покрытие. Свободные окна сегодня.",
                        ],
                        "Href": "https://mlup.org/",
                        "SitelinkSetId": state["sitelinks"][0] if state["sitelinks"] else None,
                        "AdExtensionIds": state["callouts"],
                        "AdImageHashes": state["images"],
                    },
                }
            ]
        },
    )
    aid = ids(ad)

    call(
        "ads_get",
        "ads",
        "get",
        {"SelectionCriteria": {"Ids": aid}, "FieldNames": ["Id", "State", "Status", "StatusClarification", "Type"]},
    )
    call(
        "campaign_get",
        "campaigns",
        "get",
        {
            "SelectionCriteria": {"Ids": [cid]},
            "FieldNames": ["Id", "State", "Status", "NegativeKeywords", "ExcludedSites"],
            "UnifiedCampaignFieldNames": ["BiddingStrategy", "PriorityGoals", "Settings"],
        },
    )

    # what the hygiene loop and the placement logic will do after launch
    call(
        "campaign_update_channel_and_exclusions",
        "campaigns",
        "update",
        {
            "Campaigns": [
                {
                    "Id": cid,
                    "NegativeKeywords": {"Items": ["обучение", "курсы", "вакансии", "своими руками", "бесплатно"]},
                    "ExcludedSites": {"Items": ["example-game-app.com", "another-junk-site.ru"]},
                    "UnifiedCampaign": {"BiddingStrategy": {"Network": {"BiddingStrategyType": "NETWORK_DEFAULT"}}},
                }
            ]
        },
    )
    call("suspend_draft", "campaigns", "suspend", {"SelectionCriteria": {"Ids": [cid]}})
finally:
    if state["campaigns"]:
        call("cleanup_campaign", "campaigns", "delete", {"SelectionCriteria": {"Ids": state["campaigns"]}})
    if state["sitelinks"]:
        call("cleanup_sitelinks", "sitelinks", "delete", {"SelectionCriteria": {"Ids": state["sitelinks"]}})
    if state["callouts"]:
        call("cleanup_callouts", "adextensions", "delete", {"SelectionCriteria": {"Ids": state["callouts"]}})
    if state["images"]:
        call("cleanup_images", "adimages", "delete", {"SelectionCriteria": {"AdImageHashes": state["images"]}})
