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
