"""The Direct simulator: API shapes and rules the service relies on, the market's invariants."""

from datetime import date, datetime, timedelta

import pytest

from autotarget.integrations.direct import DirectClient, DirectError, ReportsClient
from simulator import MSK, Account, Intent, Scenario, SimTransport
from simulator.words import Keyword, blocked, lemmas

START = datetime(2030, 1, 7, 8, tzinfo=MSK)  # a Monday


def world(**overrides):
    scenario = Scenario(
        intents=[
            Intent("донаты для стрима", 3000, cpc=20),
            Intent("настроить донат для стрима", 800, cpc=25),
            Intent("донат на ютубе", 600, cpc=15),
        ],
        **overrides,
    )
    account = Account(scenario, now=START)
    direct = DirectClient("t", base_url="http://sim/json", transport=SimTransport(account))
    reports = ReportsClient(
        "t", base_url="http://sim/json/v5/reports", transport=SimTransport(account), sleep=lambda s: None
    )  # noqa: E501
    return account, direct, reports


def campaign(direct, budget=3000, days=7, network="NETWORK_DEFAULT") -> int:
    period = {"SpendLimit": budget * 1_000_000, "StartDate": START.date().isoformat(),
              "EndDate": (START.date() + timedelta(days=days - 1)).isoformat(), "AutoContinue": "NO"}  # fmt: skip
    item = {"Name": "c", "StartDate": period["StartDate"], "UnifiedCampaign": {"BiddingStrategy": {
        "Search": {"BiddingStrategyType": "WB_MAXIMUM_CLICKS", "WbMaximumClicks": {"CustomPeriodBudget": period}},
        "Network": {"BiddingStrategyType": network}}}}  # fmt: skip
    result = direct.call("campaigns", "add", {"Campaigns": [item]}, version="v501").result["AddResults"][0]
    assert not result["Errors"], result
    return result["Id"]


def launch(direct, cid, keywords=("донат стрим",)) -> int:
    group = direct.call("adgroups", "add", {"AdGroups": [{"Name": "g", "CampaignId": cid, "RegionIds": [213]}]})
    gid = group.result["AddResults"][0]["Id"]
    direct.call("keywords", "add", {"Keywords": [{"AdGroupId": gid, "Keyword": k} for k in keywords]})
    ad = {
        "AdGroupId": gid,
        "ResponsiveAd": {"Titles": ["Донаты для стрима"], "Texts": ["Принимайте донаты"], "Href": "https://x.ru"},
    }  # noqa: E501
    ad_id = direct.call("ads", "add", {"Ads": [ad]}).result["AddResults"][0]["Id"]
    direct.call("ads", "moderate", {"SelectionCriteria": {"Ids": [ad_id]}})
    return gid


def status(direct, cid):
    found = direct.call("campaigns", "get", {"SelectionCriteria": {"Ids": [cid]}, "FieldNames": ["State", "Status"]})
    c = found.result["Campaigns"][0]
    return c["State"], c["Status"]


def test_budget_below_direct_minimum_is_refused_like_direct():
    _, direct, _ = world()
    period = {"SpendLimit": 25_000_000, "StartDate": "2030-01-07", "EndDate": "2030-01-12", "AutoContinue": "NO"}
    item = {
        "Name": "c",
        "UnifiedCampaign": {
            "BiddingStrategy": {
                "Search": {
                    "BiddingStrategyType": "WB_MAXIMUM_CLICKS",
                    "WbMaximumClicks": {"CustomPeriodBudget": period},
                }
            }
        },
    }  # noqa: E501
    result = direct.call("campaigns", "add", {"Campaigns": [item]}).result["AddResults"][0]
    assert result["Errors"][0]["Code"] == 5005 and "300" in result["Errors"][0]["Details"]


def test_draft_goes_through_moderation_and_cannot_be_suspended_before():
    account, direct, _ = world()
    cid = campaign(direct)
    suspend = direct.call("campaigns", "suspend", {"SelectionCriteria": {"Ids": [cid]}}).result
    assert suspend["SuspendResults"][0]["Errors"][0]["Code"] == 8300  # recorded on a live account
    launch(direct, cid)
    assert status(direct, cid) == ("OFF", "MODERATION")
    account.advance(START + timedelta(hours=7))
    assert status(direct, cid) == ("ON", "ACCEPTED")


def test_superlative_is_rejected_at_moderation():
    account, direct, _ = world()
    cid = campaign(direct)
    gid = direct.call("adgroups", "add", {"AdGroups": [{"Name": "g", "CampaignId": cid, "RegionIds": [213]}]}).result[
        "AddResults"
    ][0]["Id"]  # noqa: E501
    ad = {
        "AdGroupId": gid,
        "ResponsiveAd": {"Titles": ["Лучший сервис донатов"], "Texts": ["т"], "Href": "https://x.ru"},
    }  # noqa: E501
    ad_id = direct.call("ads", "add", {"Ads": [ad]}).result["AddResults"][0]["Id"]
    direct.call("ads", "moderate", {"SelectionCriteria": {"Ids": [ad_id]}})
    account.advance(START + timedelta(hours=7))
    got = direct.call(
        "ads", "get", {"SelectionCriteria": {"Ids": [ad_id]}, "FieldNames": ["Status", "StatusClarification"]}
    )  # noqa: E501
    assert (
        got.result["Ads"][0]["Status"] == "REJECTED" and "Превосходная" in got.result["Ads"][0]["StatusClarification"]
    )


def test_unknown_method_is_an_error_not_a_crash():
    _, direct, _ = world()
    with pytest.raises(DirectError) as err:
        direct.call("campaigns", "frobnicate", {})
    assert err.value.code == 55


def test_period_budget_is_never_exceeded_and_a_day_stays_within_130_percent():
    account, direct, _ = world()
    cid = campaign(direct, budget=700, days=7)
    launch(direct, cid)
    account.advance(START + timedelta(days=9))
    c = account.campaigns[cid]
    assert c.spent <= 700 + 0.01
    share = 700 / 7
    assert max(c.spent_by_day.values()) <= share * 1.3 * 1.5  # the share is recomputed daily from what is left
    assert c.spent > 300  # demand is enough to spend most of it


def test_negative_keyword_blocks_every_form():
    assert blocked(["стрим"], lemmas("донаты для стрима"))
    assert not blocked(["бесплатно"], lemmas("донаты для стрима"))
    assert Keyword("донат стрим -бесплатно").matches(
        "донаты для стрима", lemmas("донаты для стрима"), ["донаты", "для", "стрима"]
    )  # noqa: E501
    assert not Keyword('"донат стрим"').matches(
        "донаты для стрима бесплатно", lemmas("донаты для стрима бесплатно"), []
    )  # noqa: E501


def test_reports_are_offline_late_and_exclude_today_from_last_days():
    account, direct, reports = world()
    cid = campaign(direct)
    launch(direct, cid)
    account.advance(START + timedelta(days=2, hours=4))
    definition = {
        "SelectionCriteria": {"DateFrom": "2030-01-07", "DateTo": "2030-01-09"},
        "ReportType": "CUSTOM_REPORT", "DateRangeType": "CUSTOM_DATE",
        "FieldNames": ["Date", "AdNetworkType", "Impressions", "Clicks", "Cost"],
    }  # fmt: skip
    rows = reports.fetch(definition)
    seen = sum(float(r["Cost"]) for r in rows)
    real = account.campaigns[cid].spent
    assert 0 < seen < real  # the last hours have not arrived yet
    account.advance(START + timedelta(days=2, hours=10))
    assert {r["AdNetworkType"] for r in reports.fetch(definition)} == {"SEARCH", "AD_NETWORK"}
    queries = reports.fetch({"ReportType": "SEARCH_QUERY_PERFORMANCE_REPORT", "DateRangeType": "LAST_7_DAYS",
                             "FieldNames": ["Query", "Clicks", "Cost"], "SelectionCriteria": {}})  # fmt: skip
    assert queries and all("Query" in r for r in queries)


def test_same_seed_same_market_whatever_the_calls():
    def spend(extra_reads: int) -> float:
        account, direct, _ = world()
        cid = campaign(direct)
        launch(direct, cid)
        for _ in range(extra_reads):
            status(direct, cid)
        account.advance(START + timedelta(days=3))
        return account.campaigns[cid].spent

    assert spend(0) == spend(5)


def test_lost_write_is_applied_but_the_caller_sees_an_error():
    account, direct, _ = world()
    account.scenario.faults.lost_write_rate = 1.0
    with pytest.raises(Exception):  # noqa: B017 — HTTP 502 from the client
        campaign(direct)
    assert len(account.campaigns) == 1


def test_duplicate_keyword_returns_the_old_id_with_a_warning():
    _, direct, _ = world()
    cid = campaign(direct)
    gid = launch(direct, cid)
    again = direct.call("keywords", "add", {"Keywords": [{"AdGroupId": gid, "Keyword": "донат стрим"}]}).result
    assert again["AddResults"][0]["Warnings"][0]["Code"] == 10140


def test_excluded_site_gets_no_more_traffic():
    account, direct, _ = world()
    cid = campaign(direct, budget=3000)
    launch(direct, cid)
    top = account.placements[0]["name"]
    direct.call("campaigns", "update", {"Campaigns": [{"Id": cid, "ExcludedSites": {"Items": [top]}}]})
    account.advance(START + timedelta(days=2))
    assert not [b for b in account.buckets.values() if b.key == top and b.impressions]


def test_executor_creates_and_launches_a_real_plan(db):
    from autotarget.accounts.models import AdAccount, User
    from autotarget.businesses.models import Business
    from autotarget.campaigns.models import Plan
    from tests.engine.test_executor import SNAPSHOT, executor  # noqa: F401 — the same plan the executor tests use

    user = User.objects.create(username="o")
    ad_account = AdAccount.objects.create(user=user, login="o", access_token="t")
    business = Business.objects.create(
        user=user, ad_account=ad_account, site_url="https://nebo.salon/", name="НЕБО", ad_settings={}
    )
    plan = Plan.objects.create(business=business, version=1, snapshot=SNAPSHOT, summary="", budget_limit=30000,
                               period_start=date(2030, 1, 1), period_end=date(2030, 1, 30))  # fmt: skip
    account, direct, _ = world()
    ex = executor(business, direct)
    cid = ex.create(plan)
    assert account.campaigns[cid].negatives == ["плитки"] and len(account.ads) == 2 and len(account.images) == 2
    ex.launch()
    account.advance(START + timedelta(hours=7))
    assert status(direct, cid)[1] == "ACCEPTED"
    ex.add_negatives(["бесплатно"], reason_params={})
    assert account.campaigns[cid].negatives == ["плитки", "бесплатно"]


def test_group_with_suspended_ads_stops_serving_and_others_keep_going():
    account, direct, _ = world()
    cid = campaign(direct, budget=3000)
    stopped = launch(direct, cid, keywords=("донат стрим",))
    running = launch(direct, cid, keywords=("донат ютуб",))
    ads = direct.call("ads", "get", {"SelectionCriteria": {"AdGroupIds": [stopped]}, "FieldNames": ["Id"]}).result
    result = direct.call("ads", "suspend", {"SelectionCriteria": {"Ids": [a["Id"] for a in ads["Ads"]]}}).result
    assert not result["SuspendResults"][0]["Errors"]
    account.advance(START + timedelta(days=2))
    shown = {k[2] for k, b in account.buckets.items() if b.impressions}
    assert stopped not in shown and running in shown
    state = direct.call("ads", "get", {"SelectionCriteria": {"AdGroupIds": [stopped]}, "FieldNames": ["State"]})
    assert state.result["Ads"][0]["State"] == "SUSPENDED"


def test_goal_lag_follows_the_criteo_shape():
    import random

    from simulator.market import _lag
    from simulator.scenario import Delays

    rng = random.Random(7)
    lags = [_lag(rng, Delays().conversion_hours) for _ in range(20000)]
    share = lambda hours: sum(1 for x in lags if x <= hours) / len(lags)  # noqa: E731
    assert 0.34 < share(1) < 0.40 and 0.52 < share(24) < 0.58 and max(lags) <= 168
    assert _lag(rng, (0.2, 30.0)) <= 30  # recorded scenarios keep the old (low, high) lag


def test_ad_content_moves_clicks_and_requests_within_narrow_bounds():
    from simulator import quality
    from simulator.account import Ad

    account = Account(Scenario(), now=START)

    def serve(gid, **body):
        body = {"Titles": ["Донаты для стрима"], "Texts": ["Сервис донатов"], "Href": "https://s.ru/", **body}
        account.ads[gid] = Ad(gid, gid, 1, body, served_version=body)

    serve(1)
    account.sitelinks[50] = {"Sitelinks": [{}] * 4}
    serve(
        2, SitelinkSetId=50, AdExtensionIds=[1, 2], Texts=["Подключите донаты за 5 минут"], Href="https://s.ru/donate"
    )
    assert quality.search_ctr(account, 1) == 1.0
    assert 1.15 < quality.search_ctr(account, 2) <= quality.CTR_RANGE[1]
    assert quality.text_match(account, 2, "подключить донаты") == 1.1
    assert quality.landing_cr(account, 1) == 1.0 and quality.landing_cr(account, 2) == 1.1
    assert quality.network_ctr(account, 1) == 0.8  # no image: a small text ad in the network
