from datetime import date

import pytest

from autotarget.accounts.models import AdAccount, User
from autotarget.businesses.models import Business
from autotarget.campaigns.models import ChangeLog, Operation, Plan, PlatformObject
from autotarget.core.http import ApiError
from autotarget.engine.executor import Executor, ExecutorError
from tests.fakes.direct import FakeDirect
from tests.pipeline.test_photos import jpeg

pytestmark = pytest.mark.django_db

SNAPSHOT = {
    "campaign": {
        "name": "x",
        "start": "2030-01-01",
        "end": "2030-01-30",
        "budget": "30000",
        "regions": [54],
        "placements": {"search": True, "network": True, "maps": True},
        "schedule": {"mode": "always", "from": 9, "to": 21},
        "negative_keywords": ["плитки"],
        "strategy": "WB_MAXIMUM_CONVERSION_RATE",
        "goal": {"counter_id": 1, "goal_id": 11, "name": "Форма"},
        "counter_ids": [1],
    },
    "groups": [
        {
            "key": "group-1",
            "name": "маникюр",
            "keywords": ["маникюр цена", "маникюр рядом"],
            "autotargeting": {"exact": True, "narrow": True},
            "landing_url": "https://nebo.salon/manikyur",
            "titles": ["Маникюр от 900 ₽"],
            "texts": ["Запишитесь онлайн"],
        },
        {
            "key": "group-2",
            "name": "педикюр",
            "keywords": ["педикюр"],
            "autotargeting": {"exact": True},
            "landing_url": "https://nebo.salon/",
            "titles": ["Педикюр от 1 900 ₽"],
            "texts": ["Запишитесь онлайн"],
        },
    ],
    "sitelinks": [{"title": "Цены", "description": "", "url": "https://nebo.salon/ceny"}],
    "callouts": ["Онлайн-запись", "Пишите в Telegram"],
    "photos": [{"url": "https://nebo.salon/a.jpg", "width": 1600, "height": 1200}],
}


@pytest.fixture
def business():
    user = User.objects.create(username="o")
    account = AdAccount.objects.create(user=user, login="o", access_token="t")
    return Business.objects.create(
        user=user,
        ad_account=account,
        site_url="https://nebo.salon/",
        name="НЕБО",
        ad_settings={"budget": "30000", "start": "2030-01-01", "end": "2030-01-30"},
    )


@pytest.fixture
def plan(business):
    return Plan.objects.create(
        business=business,
        version=1,
        snapshot=SNAPSHOT,
        summary="",
        budget_limit=30000,
        period_start=date(2030, 1, 1),
        period_end=date(2030, 1, 30),
    )


def executor(business, direct):
    return Executor(business, direct, lambda url: jpeg(1600, 1200))


def test_create_builds_everything_as_drafts(business, plan):
    direct = FakeDirect()
    campaign_id = executor(business, direct).create(plan)

    campaign = direct.store["campaigns"][campaign_id]
    assert campaign["Name"] == f"НЕБО · EasyTarget #{business.pk}.1"
    strategy = campaign["UnifiedCampaign"]["BiddingStrategy"]
    assert strategy["Search"]["WbMaximumConversionRate"]["GoalId"] == 11
    assert strategy["Search"]["WbMaximumConversionRate"]["CustomPeriodBudget"]["SpendLimit"] == 30_000_000_000
    assert strategy["Network"]["BiddingStrategyType"] == "NETWORK_DEFAULT"
    assert len(direct.added("adgroups")) == 2
    assert len(direct.added("keywords")) == 5  # 3 phrases + autotargeting in each of 2 groups
    ads = direct.added("ads")
    assert len(ads) == 2 and all(a["Status"] == "DRAFT" for a in ads)
    assert ads[0]["ResponsiveAd"]["SitelinkSetId"] and len(ads[0]["ResponsiveAd"]["AdExtensionIds"]) == 2
    assert len(ads[0]["ResponsiveAd"]["AdImageHashes"]) == 2  # 4:3 photo → square + wide
    plan.refresh_from_db()
    assert plan.status == Plan.Status.CREATED
    assert ChangeLog.objects.get().reason_code == "owner_created"


def test_create_again_changes_nothing(business, plan):
    direct = FakeDirect()
    executor(business, direct).create(plan)
    writes = [c for c in direct.calls if c[1] == "add"]
    executor(business, direct).create(plan)
    assert [c for c in direct.calls if c[1] == "add"] == writes


@pytest.mark.parametrize("lost", [("campaigns", "add"), ("adgroups", "add"), ("keywords", "add"), ("ads", "add")])
def test_lost_response_does_not_duplicate_on_retry(business, plan, lost):
    direct = FakeDirect(lose_response_on=lost)
    with pytest.raises(ApiError):
        executor(business, direct).create(plan)
    assert Operation.objects.filter(status=Operation.Status.PENDING).count() == 1

    executor(business, direct).create(plan)
    assert len(direct.added("campaigns")) == 1
    assert len(direct.added("adgroups")) == 2
    assert len(direct.added("ads")) == 2
    assert len(direct.added("keywords")) == 5


def test_rejected_phrase_is_skipped_but_empty_group_fails(business, plan):
    direct = FakeDirect(reject_keywords={"маникюр рядом"})
    executor(business, direct).create(plan)
    state = PlatformObject.objects.get(kind="keyword", local_key="group-1:keywords").last_state
    assert state["added"] == 2 and state["rejected"][0]["keyword"] == "маникюр рядом"

    other = Business.objects.create(user=business.user, ad_account=business.ad_account, site_url="https://x.ru/")
    plan2 = Plan.objects.create(
        business=other,
        version=1,
        snapshot=SNAPSHOT,
        summary="",
        budget_limit=1,
        period_start=date(2030, 1, 1),
        period_end=date(2030, 1, 30),
    )
    everything = {"маникюр цена", "маникюр рядом", "---autotargeting"}
    with pytest.raises(ExecutorError, match="не принял ни одной"):
        executor(other, FakeDirect(reject_keywords=everything)).create(plan2)


def test_launch_pause_resume_and_budget(business, plan):
    direct = FakeDirect()
    ex = executor(business, direct)
    campaign_id = ex.create(plan)

    with pytest.raises(ExecutorError, match="Неверный статус"):  # a draft cannot be paused
        ex.pause()
    ex.launch()
    assert {a["Status"] for a in direct.added("ads")} == {"MODERATION"}

    direct.store["campaigns"][campaign_id]["Status"] = "ACCEPTED"
    ex.pause()
    assert direct.store["campaigns"][campaign_id]["State"] == "SUSPENDED"
    ex.resume()
    assert direct.store["campaigns"][campaign_id]["State"] == "ON"

    ex.set_budget("20000", "2030-01-01", "2030-01-20", before="30000")
    search = direct.store["campaigns"][campaign_id]["UnifiedCampaign"]["BiddingStrategy"]["Search"]
    assert search["WbMaximumConversionRate"]["CustomPeriodBudget"]["SpendLimit"] == 20_000_000_000
    assert search["WbMaximumConversionRate"]["GoalId"] == 11  # the strategy keeps its goal
    assert list(ChangeLog.objects.order_by("created_at").values_list("reason_code", flat=True)) == [
        "owner_created",
        "owner_launched",
        "owner_paused",
        "owner_resumed",
        "owner_budget",
    ]


SETTINGS = {
    "regions": [{"id": 54, "name": "Екатеринбург"}],
    "placements": {"network": True, "maps": True},
    "schedule": {"mode": "always", "from": 9, "to": 21},
    "goal": {"counter_id": 1, "goal_id": 11, "name": "Форма"},
}


def test_update_settings_applies_only_what_changed(business, plan):
    direct = FakeDirect()
    ex = executor(business, direct)
    campaign_id = ex.create(plan)
    new = {
        "regions": [{"id": 225, "name": "Вся Россия"}],
        "placements": {"network": False, "maps": True},
        "schedule": {"mode": "hours", "from": 10, "to": 20},
        "goal": None,
    }
    changed = ex.update_settings(SETTINGS, new, ["плитки", "бесплатно"])

    assert {g["RegionIds"][0] for g in direct.added("adgroups")} == {225}
    campaign = direct.store["campaigns"][campaign_id]
    assert campaign["TimeTargeting"]["Schedule"]["Items"][0].startswith("1,0,0,0,0,0,0,0,0,0,0,100")
    assert campaign["NegativeKeywords"]["Items"] == ["плитки", "бесплатно"]
    strategy = campaign["UnifiedCampaign"]["BiddingStrategy"]
    assert strategy["Search"]["BiddingStrategyType"] == "WB_MAXIMUM_CLICKS"  # no goal → clicks
    assert strategy["Search"]["WbMaximumClicks"]["CustomPeriodBudget"]["SpendLimit"] == 30_000_000_000  # kept
    assert strategy["Network"]["BiddingStrategyType"] == "SERVING_OFF"
    assert changed[0] == "регион: Вся Россия" and "цель: переходы на сайт" in changed
    assert ChangeLog.objects.filter(reason_code="owner_settings").exists()

    calls = len(direct.calls)
    assert ex.update_settings(new, new, ["плитки", "бесплатно"]) == []  # nothing changed — only a read
    assert [c[1] for c in direct.calls[calls:]] == ["get"]


def test_update_ads_resends_edited_ads_to_moderation_when_launched(business, plan):
    direct = FakeDirect()
    ex = executor(business, direct)
    ex.create(plan)
    ad_id = int(business.platform_objects.get(kind="ad", local_key="group-1:ad").platform_id)
    business.stage = Business.Stage.LAUNCHED
    ex.update_ads({ad_id: {"titles": ["Маникюр от 1000 ₽"], "texts": ["Запишитесь сегодня"]}})
    ad = direct.store["ads"][ad_id]
    assert ad["ResponsiveAd"]["Titles"] == ["Маникюр от 1000 ₽"] and ad["Status"] == "MODERATION"


def test_advertiser_data_round_trip(business, plan):
    direct = FakeDirect()
    ex = executor(business, direct)
    ex.set_advertiser("INDIVIDUAL", "500100732259", "ИП Иванов")
    client = ex.advertiser()
    assert client["TinInfo"] == {"TinType": "INDIVIDUAL", "Tin": "500100732259"}
    assert ChangeLog.objects.get().reason_code == "owner_advertiser"


def test_long_operation_keys_fit_and_stay_stable(business, plan):
    executor = Executor(business, FakeDirect())
    url = "image:https://sun9-1.userapi.com/" + "x" * 300 + ".jpg:square"
    key = executor._op_key(plan, url)
    assert len(key) <= 128 and key == executor._op_key(plan, url) and key != executor._op_key(plan, url + "2")
    assert executor._op_key(plan, "campaign") == f"{business.pk}:{plan.version}:campaign"  # short keys as before


def test_the_strategy_follows_metrika_on_the_ad_pages(business, plan):
    direct = FakeDirect()
    campaign_id = executor(business, direct).create(plan)
    goal = {"counter_id": 1, "goal_id": 11, "name": "Форма"}
    business.ad_settings = {**business.ad_settings, "goal": goal, "placements": SNAPSHOT["campaign"]["placements"],
                            "site_check": {"tracking_broken": True}}  # fmt: skip
    search = lambda: direct.store["campaigns"][campaign_id]["UnifiedCampaign"]["BiddingStrategy"]["Search"]  # noqa: E731
    assert executor(business, direct).follow_tracking()
    assert "WbMaximumConversionRate" not in search() and business.ad_settings["strategy_clicks"]
    assert not executor(business, direct).follow_tracking()  # already on clicks: nothing to write
    executor(business, direct).set_network(False, reason_code="loop_network_off", reason_params={})
    assert "WbMaximumConversionRate" not in search()  # other changes keep clicks while Metrika is silent

    business.ad_settings["site_check"] = {"tracking_broken": False}
    assert executor(business, direct).follow_tracking()
    assert search()["WbMaximumConversionRate"]["GoalId"] == 11
    assert [c.reason_code for c in business.changes.filter(action="strategy")] == ["site_requests", "site_clicks"]
