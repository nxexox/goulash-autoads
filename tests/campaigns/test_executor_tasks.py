import pytest

from autotarget import clients
from autotarget.businesses.models import Business, StepRun
from autotarget.campaigns import tasks
from autotarget.campaigns.models import Plan, PlatformObject
from tests.engine.test_executor import business, plan  # noqa: F401 — fixtures
from tests.fakes.direct import FakeDirect

pytestmark = pytest.mark.django_db


@pytest.fixture
def direct(monkeypatch):
    fake = FakeDirect()
    monkeypatch.setattr(clients, "direct_client", lambda token: fake)
    return fake


def test_create_task_moves_to_created_and_syncs_status(business, plan, direct):  # noqa: F811
    business.stage = Business.Stage.CREATING
    business.save()
    tasks.create_campaign(business_id=business.pk, plan_id=plan.pk)
    business.refresh_from_db()
    assert business.stage == Business.Stage.CREATED
    assert PlatformObject.objects.get(kind="campaign").last_state["Status"] == "DRAFT"
    assert PlatformObject.objects.get(kind="ad", local_key="group-1:ad").last_state["Status"] == "DRAFT"


def test_launch_then_failed_pause_is_recorded(business, plan, direct):  # noqa: F811
    business.stage = Business.Stage.CREATING
    business.save()
    tasks.create_campaign(business_id=business.pk, plan_id=plan.pk)
    tasks.campaign_action(business_id=business.pk, action="launch", params={})
    business.refresh_from_db()
    assert business.stage == Business.Stage.LAUNCHED
    assert PlatformObject.objects.get(kind="ad", local_key="group-1:ad").last_state["Status"] == "MODERATION"

    with pytest.raises(Exception, match="Неверный статус"):  # still a draft campaign in the fake
        tasks.campaign_action(business_id=business.pk, action="pause", params={})
    assert StepRun.objects.filter(step="pause", status="failed").exists()


def test_budget_action_updates_settings(business, plan, direct):  # noqa: F811
    business.stage = Business.Stage.CREATING
    business.save()
    tasks.create_campaign(business_id=business.pk, plan_id=plan.pk)
    tasks.campaign_action(business_id=business.pk, action="budget", params={"budget": "20000", "end": "2030-01-20"})
    business.refresh_from_db()
    assert business.ad_settings["budget"] == "20000" and business.ad_settings["end"] == "2030-01-20"
    assert Plan.objects.get().status == Plan.Status.CREATED
