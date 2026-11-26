import pytest

from autotarget import clients
from autotarget.accounts.models import User
from autotarget.businesses import tasks
from autotarget.businesses.models import Business, Source, StepRun
from tests.pipeline.test_research import FakeCrawler, FakeLlm

pytestmark = pytest.mark.django_db


@pytest.fixture
def business():
    return Business.objects.create(user=User.objects.create(username="o"), site_url="https://nebo.salon/")


def test_research_builds_profile_and_moves_to_review(monkeypatch, business):
    monkeypatch.setattr(clients, "llm_client", lambda *_a, **_k: FakeLlm())
    monkeypatch.setattr(clients, "site_crawler", FakeCrawler)

    tasks.research_business(business_id=business.pk)

    business.refresh_from_db()
    assert business.stage == Business.Stage.PROFILE and business.name == "НЕБО"
    profile = business.profiles.get()
    assert profile.version == 1 and profile.data["contacts"]["phones"] == ["+73433430630"]
    assert Source.objects.filter(kind=Source.Kind.PAGE).count() == 2
    assert Source.objects.filter(kind=Source.Kind.SEARCH).exists()
    assert list(StepRun.objects.values_list("step", "status")) == [("collect", "done"), ("profile", "done")]


def test_failed_collection_is_visible_and_stage_unchanged(monkeypatch, business):
    class DownCrawler:
        def crawl(self, url):
            raise RuntimeError("site is unavailable")

    monkeypatch.setattr(clients, "llm_client", lambda *_a, **_k: FakeLlm())
    monkeypatch.setattr(clients, "site_crawler", DownCrawler)
    with pytest.raises(RuntimeError):
        tasks.research_business(business_id=business.pk)
    business.refresh_from_db()
    assert business.stage == Business.Stage.COLLECTING
    assert StepRun.objects.get().status == StepRun.Status.FAILED


def test_simple_mode_also_stops_for_the_profile_review(monkeypatch, business):
    from procrastinate.contrib.django.models import ProcrastinateJob

    monkeypatch.setattr(clients, "llm_client", lambda *_a, **_k: FakeLlm())
    monkeypatch.setattr(clients, "site_crawler", FakeCrawler)
    business.mode = Business.Mode.AUTO
    business.save()

    tasks.research_business(business_id=business.pk)

    business.refresh_from_db()
    assert business.stage == Business.Stage.PROFILE
    assert not ProcrastinateJob.objects.filter(task_name__endswith="semantics_business").exists()


def test_research_looks_up_the_directory_cards_with_the_owners_account(monkeypatch, business):
    from autotarget.accounts.models import AdAccount
    from autotarget.integrations.direct.client import DirectResponse
    from tests.pipeline.test_organizations import EKB, card

    class FakeDirect:
        def call(self, service, method, params):
            return DirectResponse({"Businesses": [card(7, EKB)]}, None, "id")

    AdAccount.objects.create(user=business.user, login="o", access_token="t")
    monkeypatch.setattr(clients, "llm_client", lambda *_a, **_k: FakeLlm())
    monkeypatch.setattr(clients, "site_crawler", FakeCrawler)
    monkeypatch.setattr(clients, "direct_client", lambda token: FakeDirect())

    tasks.research_business(business_id=business.pk)

    points = business.profiles.get().data["organizations"]
    assert [(p["id"], p["main"]) for p in points] == [(7, True)]
