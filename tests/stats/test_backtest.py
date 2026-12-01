"""The backtest end to end on a small business: real executor, sync, guard and daily loop on the simulator."""

from decimal import Decimal

import pytest

from autotarget.accounts.models import AdAccount, User
from autotarget.businesses.models import Business, Profile
from autotarget.campaigns.models import AdDraft
from autotarget.semantics.models import Cluster, Query
from autotarget.stats import backtest

pytestmark = pytest.mark.django_db
SETTINGS = {
    "regions": [{"id": 213, "name": "Москва"}],
    "placements": {"network": True, "maps": False},
    "schedule": {"mode": "always", "from": 9, "to": 21},
    "goal": None,
    "budget": "3000",
    "start": "2026-11-20",
    "end": "2026-12-19",
    "sitelinks": [],
    "callouts": [],
    "photos": [],
}


@pytest.fixture
def business():
    user = User.objects.create(username="o")
    b = Business.objects.create(
        user=user,
        ad_account=AdAccount.objects.create(user=user, login="o", access_token="t"),
        site_url="https://donat.example/",
        name="Донаты",
        ad_settings=SETTINGS,
        stage=Business.Stage.LAUNCHED,
    )
    Profile.objects.create(business=b, version=1, data={"name": "Донаты", "services": [{"text": "Приём донатов"}]})
    c = Cluster.objects.create(business=b, name="донаты", is_selected=True, priority=1,
                               keywords=["донаты для стрима"], forecast={"clicks": 10, "budget": "200"})  # fmt: skip
    AdDraft.objects.create(cluster=c, titles=["Донаты для стрима"], texts=["Подключите приём донатов"])
    for phrase, freq, label in [
        ("донаты для стрима", 3000, "relevant"),
        ("донаты для стрима бесплатно", 400, "irrelevant"),
    ]:  # noqa: E501
        Query.objects.create(business=b, cluster=c, phrase=phrase, frequency=freq, source="wordstat", label=label)
    return b


def test_scenario_takes_the_business_demand(business):
    s = backtest.scenario_from_business(business, label_noise=0)
    assert {i.query: i.junk for i in s.intents} == {"донаты для стрима": False, "донаты для стрима бесплатно": True}
    assert s.intents[0].cpc == 6  # the forecast's 20 ₽ × FORECAST_TO_AUCTION: the entry; autotargeting pays more
    business.ad_settings = {
        **business.ad_settings,
        "auction": {"at": "2026-11-27", "prices": {"донаты для стрима": 31.5}},
    }
    business.save()
    live = backtest.scenario_from_business(business, label_noise=0)
    assert {i.query: i.cpc for i in live.intents}["донаты для стрима"] == 31.5  # the live auction wins


def test_run_rolls_back_and_scores(business, settings):
    settings.GUARD_FLOOR_RUB = 30
    s = backtest.scenario_from_business(business, label_noise=0)
    result = backtest.run(business.pk, s, backtest.Options(days=3, budget=Decimal(1000)))
    assert result.errors == []
    assert 0 < result.spent <= 1000 and result.reported <= result.spent
    assert "донаты для стрима" not in result.good_blocked
    business.refresh_from_db()
    assert business.stage == Business.Stage.LAUNCHED and not business.platform_objects.exists()  # nothing kept


def test_guard_stops_below_directs_limit(business, settings):
    settings.GUARD_FLOOR_RUB = 2
    s = backtest.scenario_from_business(business, label_noise=0)
    opts = backtest.Options(days=6, budget=Decimal(25), direct_budget=Decimal(300), guard_every=10, loop=False)
    result = backtest.run(business.pk, s, opts)
    assert result.stopped_at is not None and result.spent < 300


def test_simulate_from_the_cabinet_keeps_a_marked_copy(business, settings, client):
    from autotarget.businesses.models import Business
    from autotarget.stats import tasks
    from autotarget.stats.models import SimRun

    settings.GUARD_FLOOR_RUB = 30
    business.ad_settings = {**SETTINGS, "start": "2026-11-20", "end": "2026-11-24", "budget": "1000"}
    business.save()
    run = SimRun.objects.create(business=business, source=business)
    tasks.simulate_campaign(sim_run_id=run.pk)
    run.refresh_from_db()
    assert run.status == "done" and run.progress == 1.0 and run.business_id != business.pk
    assert run.result["range"]["spent"][0] > 0 and "without" in run.result
    copy = Business.objects.get(pk=run.business_id)
    assert copy.ad_settings["simulated"] and copy.name == business.name and copy.stats.exists()
    assert copy.changes.filter(reason_code="loop_review").exists()  # the optimiser explains every day
    business.refresh_from_db()
    assert not business.ad_settings.get("simulated") and not business.platform_objects.exists()
    client.force_login(business.user)
    assert "Симуляция" in client.get(f"/b/{copy.pk}/results/").content.decode()
    home = client.get("/").content.decode()
    assert "Симуляции" in home
