import pytest

from autotarget import clients
from autotarget.campaigns.models import ChangeLog
from autotarget.integrations.llm import JsonResult, Usage
from autotarget.semantics.models import NegativeKeyword
from autotarget.stats import tasks
from tests.engine.test_executor import business, plan  # noqa: F401 — fixtures
from tests.fakes.direct import FakeDirect
from tests.stats.test_tasks import launched

pytestmark = pytest.mark.django_db


class FakeReports:
    def __init__(self, token, base_url=None):
        pass

    def fetch(self, definition):
        if definition["ReportType"] == "SEARCH_QUERY_PERFORMANCE_REPORT":
            return [
                {
                    "AdGroupId": GROUP[0],
                    "Query": "маникюр своими руками",
                    "Clicks": "4",
                    "Cost": "60",
                    "Conversions_11_AUTO": "0",
                },
                {
                    "AdGroupId": GROUP[0],
                    "Query": "маникюр рядом недорого",
                    "Clicks": "3",
                    "Cost": "45",
                    "Conversions_11_AUTO": "1",
                },
            ]
        return [{"Placement": "game.app", "Cost": "180", "Conversions_11_AUTO": "0"}]


GROUP = [0]


class FakeLlm:
    def complete_json(self, model, messages, schema, temperature=0.0):
        listing = messages[1]["content"].split("Запросы:\n")[1].splitlines()
        items = [{"n": i, "l": "i" if "руками" in line else "r", "s": 1} for i, line in enumerate(listing, 1)]
        return JsonResult(schema.model_validate({"items": items}), Usage())


def test_daily_loop_applies_negatives_keywords_and_site_exclusions(business, plan, monkeypatch):  # noqa: F811
    direct = FakeDirect()
    launched(business, plan, direct, monkeypatch)
    business.ad_settings = {
        **business.ad_settings,
        "goal": {"counter_id": 1, "goal_id": 11, "name": "Форма"},
        "placements": {"network": True},
    }
    business.save()
    GROUP[0] = str(business.platform_objects.get(kind="ad_group", local_key="group-1").platform_id)
    monkeypatch.setattr(tasks, "ReportsClient", FakeReports)
    monkeypatch.setattr(clients, "llm_client", lambda *_a, **_k: FakeLlm())
    from autotarget.businesses.models import Profile

    Profile.objects.create(business=business, version=1, data={"name": "НЕБО", "services": [{"name": "маникюр"}]})

    decisions = tasks.daily_loop(business)

    campaign = next(iter(direct.store["campaigns"].values()))
    assert "руками" in campaign["NegativeKeywords"]["Items"] and "плитки" in campaign["NegativeKeywords"]["Items"]
    assert campaign["ExcludedSites"]["Items"] == ["game.app"]
    assert decisions.keywords == {int(GROUP[0]): ["маникюр рядом недорого"]}
    assert any(k["Keyword"] == "маникюр рядом недорого" for k in direct.added("keywords"))
    assert NegativeKeyword.objects.filter(phrase="руками", source="loop").exists()
    codes = set(ChangeLog.objects.filter(actor="system").values_list("reason_code", flat=True))
    assert codes == {"loop_negatives_v2", "loop_sites_v2", "loop_keywords", "loop_review"}

    assert tasks.daily_loop(business).negatives == []  # the next day the same queries are not judged again


class NightReports(FakeReports):
    def fetch(self, definition):
        if definition["ReportType"] == "SEARCH_QUERY_PERFORMANCE_REPORT":
            return []
        today = definition["SelectionCriteria"]["DateTo"]
        return [{"Date": today, "Placement": "com.vitastudio.mahjong", "Cost": "900", "Clicks": "3",
                 "Impressions": "900"}]  # fmt: skip


def test_the_breaker_turns_the_network_off_and_brings_it_back_the_next_day(business, plan, monkeypatch):  # noqa: F811
    from datetime import timedelta

    from django.utils import timezone

    direct = FakeDirect()
    launched(business, plan, direct, monkeypatch)
    today = timezone.localdate()
    business.ad_settings = {**business.ad_settings, "goal": None, "placements": {"network": True},
                            "budget": "6000", "start": today.isoformat(),
                            "end": (today + timedelta(days=1)).isoformat()}  # fmt: skip
    business.save()
    monkeypatch.setattr(tasks, "ReportsClient", NightReports)
    monkeypatch.setattr(clients, "llm_client", lambda *_a, **_k: FakeLlm())
    from autotarget.businesses.models import Profile

    Profile.objects.create(business=business, version=1, data={"name": "НЕБО", "services": [{"name": "маникюр"}]})

    assert tasks.daily_loop(business, hourly=True).network == "off"
    campaign = next(iter(direct.store["campaigns"].values()))
    assert campaign["UnifiedCampaign"]["BiddingStrategy"]["Network"]["BiddingStrategyType"] == "SERVING_OFF"
    business.refresh_from_db()
    pause = business.ad_settings["network_pause"]
    assert pause == {"until": (today + timedelta(days=1)).isoformat(), "trips": 1}
    assert not business.ad_settings["placements"]["network"]
    assert not ChangeLog.objects.filter(reason_code="loop_review").exists()  # the review line is the day's

    assert tasks.daily_loop(business, hourly=True).network == ""  # the same day: stays off
    business.ad_settings = {**business.ad_settings, "network_pause": {**pause, "until": today.isoformat()}}
    business.save()
    decisions = tasks.daily_loop(business, hourly=True)  # the next day: back on, and today's junk is still junk…
    assert decisions.network == "on"
    business.refresh_from_db()
    assert business.ad_settings["placements"]["network"]
    assert business.ad_settings["network_pause"]["until"] is None  # …but not tripped again within the same run
    assert ChangeLog.objects.filter(reason_code="loop_network_on").exists()


def test_hourly_and_daily_reach_real_campaigns_and_skip_simulated(business, monkeypatch):  # noqa: F811
    """`exclude(ad_settings__simulated=True)` dropped campaigns without the key — every real one (27.11.2026)."""
    from autotarget.businesses.models import Business
    from autotarget.campaigns import tasks as campaign_tasks

    business.stage = Business.Stage.LAUNCHED
    business.ad_settings = {k: v for k, v in business.ad_settings.items() if k != "simulated"}
    business.save()
    copy = Business.objects.create(user=business.user, name="копия", stage=Business.Stage.LAUNCHED,
                                   ad_settings={"simulated": True})  # fmt: skip
    seen = {"guard": [], "loop": [], "status": []}
    monkeypatch.setattr(tasks, "sync_and_guard", lambda b: seen["guard"].append(b.pk))
    monkeypatch.setattr(tasks, "daily_loop", lambda b, hourly=False: seen["loop"].append(b.pk))
    monkeypatch.setattr(tasks.accounts, "refresh_balance", lambda a: None)
    monkeypatch.setattr(campaign_tasks, "sync_status", lambda b: seen["status"].append(b.pk))
    from procrastinate.contrib.django.models import ProcrastinateJob

    tasks.hourly(0)
    tasks.daily_loop_all(0)
    campaign_tasks.sync_all_statuses(0)
    queued = ProcrastinateJob.objects.order_by("id")
    assert [(j.task_name.rsplit(".", 1)[-1], j.lock) for j in queued] == [  # a job per campaign, under its lock
        ("guard_one", f"campaign-{business.pk}"),
        ("daily_one", f"campaign-{business.pk}"),
    ]
    tasks.guard_one(business.pk)
    tasks.daily_one(business.pk)
    assert seen == {"guard": [business.pk], "loop": [business.pk, business.pk], "status": [business.pk]}
    assert copy.pk not in seen["guard"]


def test_stopped_campaign_gets_statistics_but_no_optimiser(business, monkeypatch):  # noqa: F811
    """Ended, archived or paused in Direct: the hour still syncs statistics, but nothing is changed there."""
    from autotarget.businesses.models import Business
    from autotarget.campaigns.models import PlatformObject

    business.stage = Business.Stage.LAUNCHED
    business.save()
    campaign = PlatformObject.objects.create(
        business=business, kind="campaign", local_key="campaign", platform_id="1", last_state={"State": "ENDED"}
    )
    seen = {"guard": 0, "loop": 0}
    monkeypatch.setattr(tasks, "sync_and_guard", lambda b: seen.__setitem__("guard", seen["guard"] + 1))
    monkeypatch.setattr(tasks, "daily_loop", lambda b, hourly=False: seen.__setitem__("loop", seen["loop"] + 1))
    tasks.guard_one(business.pk)
    tasks.daily_one(business.pk)
    assert seen == {"guard": 1, "loop": 0}

    campaign.last_state = {"State": "ON"}
    campaign.save()
    tasks.guard_one(business.pk)
    tasks.daily_one(business.pk)
    assert seen == {"guard": 2, "loop": 2}


def test_ended_campaign_is_synced_for_a_week_after_the_end_then_left_alone(business, monkeypatch):  # noqa: F811
    from datetime import date, timedelta

    from procrastinate.contrib.django.models import ProcrastinateJob

    from autotarget.businesses.models import Business
    from autotarget.campaigns.models import PlatformObject

    monkeypatch.setattr(tasks.accounts, "refresh_balance", lambda a: None)
    business.stage = Business.Stage.LAUNCHED
    business.ad_settings = {**business.ad_settings, "end": (date.today() - timedelta(days=3)).isoformat()}
    business.save()
    PlatformObject.objects.create(
        business=business, kind="campaign", local_key="campaign", platform_id="1", last_state={"State": "ENDED"}
    )
    tasks.hourly(0)
    assert ProcrastinateJob.objects.filter(task_name__endswith="guard_one").count() == 1  # late conversions still come

    ProcrastinateJob.objects.all().delete()
    business.ad_settings = {**business.ad_settings, "end": (date.today() - timedelta(days=8)).isoformat()}
    business.save()
    tasks.hourly(0)
    assert not ProcrastinateJob.objects.filter(task_name__endswith="guard_one").exists()


@pytest.mark.django_db
def test_site_is_rechecked_weekly_and_when_clicks_bring_no_requests(business):  # noqa: F811
    launched = business
    from datetime import timedelta

    from django.utils import timezone

    from autotarget.stats.models import StatsDaily
    from autotarget.stats.tasks import site_signals

    assert site_signals(launched) == "weekly"  # never checked
    old = (timezone.now() - timedelta(days=4)).isoformat()
    launched.ad_settings = {**launched.ad_settings, "goal": {"counter_id": 1, "goal_id": 7, "name": "Звонок"},
                            "site_check": {"at": old, "tracking_broken": False}}  # fmt: skip
    for d in (1, 2, 3):
        StatsDaily.objects.create(business=launched, date=timezone.localdate() - timedelta(days=d), campaign_id=1,
                                  clicks=15, cost=300, conversions={})  # fmt: skip
    assert site_signals(launched) == "quiet"
    assert launched.changes.filter(reason_code="site_quiet").exists()
    launched.ad_settings["site_check"]["at"] = timezone.now().isoformat()
    assert site_signals(launched) == ""  # just checked
