from decimal import Decimal

import pytest

from autotarget import clients
from autotarget.accounts.models import AdAccount, User
from autotarget.businesses.models import Business, Profile
from autotarget.integrations.direct import DirectResponse, Forecast
from autotarget.integrations.llm import JsonResult, Usage
from autotarget.integrations.wordstat import PhraseCount, TopRequests
from autotarget.semantics import tasks
from autotarget.semantics.models import NegativeKeyword
from tests.pipeline.test_geo import REGIONS

pytestmark = pytest.mark.django_db
PROFILE = {
    "name": "НЕБО",
    "activity": {"text": "Маникюр"},
    "city": {"text": "Екатеринбург"},
    "services": [{"name": "Маникюр"}],
    "not_offered": [],
    "photos": [],
    "address": None,
    "suggested_goals": ["call"],
}


class FakeLlm:
    def complete_json(self, model, messages, schema):
        if schema.__name__ == "Seeds":
            return JsonResult(schema.model_validate({"seeds": [{"phrase": "маникюр", "service": 1}]}), Usage())
        listing = messages[1]["content"].split("Запросы:\n")[1].splitlines()
        items = [{"n": i, "l": "i" if "плитк" in line else "r", "s": 1} for i, line in enumerate(listing, 1)]
        return JsonResult(schema.model_validate({"items": items}), Usage())


class FakeWordstat:
    def top_requests(self, phrase, regions):
        return TopRequests(
            phrase,
            900,
            [PhraseCount("маникюр цена", 400), PhraseCount("укладка плитки", 300), PhraseCount("плитки купить", 200)],
            [],
        )


class FakeDirect:
    def call(self, *args, **kwargs):
        return DirectResponse({"GeoRegions": REGIONS}, None, None)


class FakeLive4:
    def forecast(self, phrases, regions):
        return Forecast(900, 60, 0, Decimal("6000"), Decimal("7000"), Decimal("9000"), [])


def test_semantics_saves_groups_negatives_defaults_and_moves_to_parameters(monkeypatch):
    for name, fake in [
        ("llm_client", lambda *_a, **_k: FakeLlm()),
        ("wordstat_client", lambda *_a, **_k: FakeWordstat()),
        ("direct_client", lambda token: FakeDirect()),
        ("live4_client", lambda token: FakeLive4()),
    ]:
        monkeypatch.setattr(clients, name, fake)
    user = User.objects.create(username="o")
    account = AdAccount.objects.create(user=user, login="o", access_token="t", metrika=[])
    business = Business.objects.create(
        user=user, site_url="https://nebo.salon/", stage=Business.Stage.SEMANTICS, mode=Business.Mode.EXPERT
    )
    Profile.objects.create(business=business, version=1, data=PROFILE)

    tasks.semantics_business(business_id=business.pk)

    business.refresh_from_db()
    assert business.stage == Business.Stage.PARAMETERS and business.ad_account == account
    cluster = business.clusters.get()
    assert cluster.name == "Маникюр" and cluster.forecast["clicks"] == 60
    assert list(cluster.queries.values_list("phrase", flat=True)) == ["маникюр цена"]
    assert "плитки" in business.negative_keywords.values_list("phrase", flat=True)
    assert business.ad_settings["regions"] == [{"id": 54, "name": "Екатеринбург"}]
    assert business.ad_settings["budget"] == "6000"


def test_other_places_drop_queries_about_other_cities_and_recompute_the_forecast(monkeypatch):
    test_semantics_saves_groups_negatives_defaults_and_moves_to_parameters(monkeypatch)
    business = Business.objects.get()
    cluster = business.clusters.get()
    business.queries.create(
        phrase="маникюр москва", frequency=300, source="wordstat", label="relevant", cluster=cluster
    )

    class GeoLlm:
        def complete_json(self, model, messages, schema):
            assert "город: Казань" in messages[1]["content"]  # judged for the new place
            listing = messages[1]["content"].split("Запросы:\n")[1].splitlines()
            items = [
                {"n": i, "l": "i", "s": 0, "c": "geo"} if "москва" in line else {"n": i, "l": "r", "s": 1}
                for i, line in enumerate(listing, 1)
            ]
            return JsonResult(schema.model_validate({"items": items}), Usage())

    class SmallLive4:
        def forecast(self, phrases, regions):
            assert regions == [43] and phrases == ["маникюр цена"]
            return Forecast(90, 6, 0, Decimal("600"), Decimal("700"), Decimal("900"), [])

    monkeypatch.setattr(clients, "llm_client", lambda *_a, **_k: GeoLlm())
    monkeypatch.setattr(clients, "live4_client", lambda token: SmallLive4())
    business.ad_settings = {**business.ad_settings, "regions": [{"id": 43, "name": "Казань"}]}
    business.stale = "recheck"
    business.save()

    tasks.recheck_region(business_id=business.pk)

    business.refresh_from_db()
    cluster.refresh_from_db()
    assert business.stale == "region" and cluster.forecast["clicks"] == 6
    assert list(cluster.queries.values_list("phrase", flat=True)) == ["маникюр цена"]
    assert business.negative_keywords.filter(phrase="москва", category="geo").exists() is False  # a city stays usable
    assert business.ad_settings["searched_in"] == {"key": "54", "names": "Екатеринбург"}


def test_rerun_keeps_owner_negative_words(monkeypatch):
    test_semantics_saves_groups_negatives_defaults_and_moves_to_parameters(monkeypatch)
    business = Business.objects.get()
    NegativeKeyword.objects.create(business=business, phrase="бесплатно", source=NegativeKeyword.Source.USER)
    tasks.semantics_business(business_id=business.pk)
    assert business.negative_keywords.filter(phrase="бесплатно").exists()


def test_quick_mode_takes_owner_budget_and_result_and_goes_on_to_ads(monkeypatch):
    from procrastinate.contrib.django.models import ProcrastinateJob

    for name, fake in [
        ("llm_client", lambda *_a, **_k: FakeLlm()),
        ("wordstat_client", lambda *_a, **_k: FakeWordstat()),
        ("direct_client", lambda token: FakeDirect()),
        ("live4_client", lambda token: FakeLive4()),
    ]:
        monkeypatch.setattr(clients, name, fake)
    user = User.objects.create(username="o")
    metrika = [{"id": 1, "site": "nebo.salon", "goals": [{"id": 7, "type": "phone", "name": "Звонок"}]}]
    AdAccount.objects.create(user=user, login="o", access_token="t", metrika=metrika)
    business = Business.objects.create(
        user=user,
        site_url="https://nebo.salon/",
        stage=Business.Stage.SEMANTICS,
        mode=Business.Mode.AUTO,
        brief={"city": "", "budget": "1500", "result": "visit"},
    )
    Profile.objects.create(business=business, version=1, data=PROFILE)

    tasks.semantics_business(business_id=business.pk)

    business.refresh_from_db()
    assert business.stage == Business.Stage.ADS
    assert business.ad_settings["budget"] == "1500" and business.ad_settings["goal"] is None  # visits: no goal
    assert business.clusters.get().is_selected  # even a small budget keeps the best group
    assert ProcrastinateJob.objects.filter(task_name__endswith="ads_business").exists()


def test_a_small_quick_budget_runs_for_fewer_days():
    from autotarget.accounts.models import User
    from autotarget.semantics.tasks import quick_settings

    business = Business.objects.create(
        user=User.objects.create(username="s"),
        site_url="https://x.ru/",
        brief={"budget": "400", "result": "visit"},
        ad_settings={
            "budget": "30000",
            "start": "2026-12-01",
            "end": "2026-12-30",
            "placements": {"network": False, "maps": False},
            "schedule": {"mode": "always"},
        },
    )
    settings = quick_settings(business, {}, [])
    assert settings["budget"] == "400" and settings["end"] == "2026-12-08"  # 8 days × 50 ₽


def test_search_log_says_per_service_what_was_searched_and_where_queries_went():
    from autotarget.pipeline.semantics import Candidate, Judged
    from autotarget.semantics.tasks import search_log

    seeds = [("билеты на концерт", "Билеты"), ("организовать концерт", "Организация")]
    candidates = [Candidate("билеты на концерт москва", 900, "билеты на концерт"),
                  Candidate("организовать концерт билеты", 50, "организовать концерт"),
                  Candidate("организовать концерт бесплатно", 30, "организовать концерт")]  # fmt: skip
    judged = [Judged("билеты на концерт москва", 900, "relevant", "Билеты"),
              Judged("организовать концерт билеты", 50, "relevant", "Билеты"),
              Judged("организовать концерт бесплатно", 30, "irrelevant", None)]  # fmt: skip
    log = search_log(seeds, candidates, judged)
    org = log["Организация"]
    assert (org["kept"], org["other"], org["rejected"]) == (0, 1, 1)
    assert org["seeds"][0] == {"phrase": "организовать концерт", "found": 2,
                               "top": ["организовать концерт билеты", "организовать концерт бесплатно"]}  # fmt: skip
    assert log["Билеты"]["kept"] == 1


def test_a_site_check_that_ran_on_the_profile_does_not_stop_the_defaults(monkeypatch):
    """The check runs as the profile is confirmed and writes its result first (stand, 02.12.2026: KeyError)."""
    for name, fake in [
        ("llm_client", lambda *_a, **_k: FakeLlm()),
        ("wordstat_client", lambda *_a, **_k: FakeWordstat()),
        ("direct_client", lambda token: FakeDirect()),
        ("live4_client", lambda token: FakeLive4()),
    ]:
        monkeypatch.setattr(clients, name, fake)
    user = User.objects.create(username="o")
    AdAccount.objects.create(user=user, login="o", access_token="t", metrika=[])
    check = {"tracking_broken": True, "problems": 1}
    business = Business.objects.create(
        user=user, site_url="https://nebo.salon/", stage=Business.Stage.SEMANTICS, mode=Business.Mode.EXPERT,
        ad_settings={"site_check": check},
    )  # fmt: skip
    Profile.objects.create(business=business, version=1, data=PROFILE)

    tasks.semantics_business(business_id=business.pk)

    business.refresh_from_db()
    assert business.stage == Business.Stage.PARAMETERS
    assert business.ad_settings["placements"] and business.ad_settings["site_check"] == check
