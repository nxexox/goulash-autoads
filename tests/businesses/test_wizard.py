import pytest

from autotarget.accounts.models import User
from autotarget.businesses import wizard
from autotarget.businesses.models import Business, Profile
from autotarget.campaigns.models import PlatformObject
from autotarget.stats.models import StatsDaily

pytestmark = pytest.mark.django_db


@pytest.fixture
def business():
    return Business.objects.create(user=User.objects.create(username="o"), site_url="https://x.ru/")


def test_steps_link_back_only_to_reached_steps(business):
    business.stage = Business.Stage.PARAMETERS
    business.ad_settings = {"region_options": [{"id": 54}]}
    business.save()
    Profile.objects.create(business=business, version=1, data={})
    steps = wizard.steps(business, current=2)
    assert steps[0].url and steps[0].url.endswith("/profile/")
    assert steps[1].url is None  # current step
    assert steps[2].url is None and steps[3].url is None  # not reached yet


def test_after_creation_steps_lead_to_campaign_and_results(business):
    business.stage = Business.Stage.LAUNCHED
    business.save()
    steps = wizard.steps(business, current=4)
    assert steps[0].url is None and steps[2].url.endswith("/campaign/") and steps[3].url.endswith("/results/")


def test_card_for_a_launched_business_shows_status_and_spend(business):
    business.stage = Business.Stage.LAUNCHED
    business.ad_settings = {"start": "2030-01-01", "end": "2030-01-30", "budget": "3000"}
    business.save()
    PlatformObject.objects.create(
        business=business,
        kind="campaign",
        local_key="campaign",
        platform_id="1",
        last_state={"State": "SUSPENDED", "Status": "ACCEPTED"},
    )
    StatsDaily.objects.create(business=business, date="2030-01-05", campaign_id=1, cost=120)
    card = wizard.card(business)
    assert card.status == "на паузе" and card.spent == 120 and card.action == "Результаты"


def test_card_before_launch_points_to_the_next_screen(business):
    business.stage = Business.Stage.PROFILE
    business.save()
    assert wizard.card(business).action == "Проверить описание"


def _launched(business, state, **settings):
    business.stage = Business.Stage.LAUNCHED
    business.ad_settings = {"start": "2030-01-01", "end": "2030-01-30", "budget": "3000", **settings}
    business.save()
    PlatformObject.objects.create(
        business=business, kind="campaign", local_key="campaign", platform_id="1", last_state=state
    )


def test_guard_pause_is_a_decision_with_money_and_requests(business):
    from autotarget.campaigns.models import ChangeLog

    _launched(business, {"State": "SUSPENDED", "Status": "ACCEPTED"})
    ChangeLog.objects.create(business=business, action="pause", reason_code="budget_guard", actor="system")
    StatsDaily.objects.create(business=business, date="2030-01-05", campaign_id=1, cost=2900, conversions={"7": 2})
    card = wizard.card(business)
    assert card.tone == "warn" and card.todo.level == "warn" and card.todo.action == "Изменить бюджет"
    assert card.spent_share == 96 and card.requests == 2 and card.cost_per_request == 1450


def test_no_impressions_a_day_after_launch_is_flagged(business):
    from datetime import timedelta

    from django.utils import timezone

    from autotarget.campaigns.models import ChangeLog

    _launched(business, {"State": "ON", "Status": "ACCEPTED"}, end="2099-01-01")
    launch = ChangeLog.objects.create(business=business, action="launch", reason_code="owner_launched", actor="user")
    assert wizard.card(business).tone == "ok"  # just launched: give Yandex time
    ChangeLog.objects.filter(pk=launch.pk).update(created_at=timezone.now() - timedelta(hours=30))
    card = wizard.card(business)
    assert card.status == "нет показов" and card.todo.level == "bad"


def test_overview_puts_the_most_urgent_first_and_groups_tabs(business):
    owner = business.user
    draft = Business.objects.create(user=owner, site_url="https://a.ru/", stage=Business.Stage.PROFILE)
    created = Business.objects.create(user=owner, site_url="https://b.ru/", stage=Business.Stage.CREATED)
    _launched(business, {"State": "ON", "Status": "REJECTED"}, end="2099-01-01")
    view = wizard.overview(Business.objects.filter(user=owner))
    assert [t.level for t in view.todos] == ["bad", "warn", "ok"]
    groups = {c.business.pk: c.group for c in view.cards}
    assert groups == {business.pk: "running", draft.pk: "drafts", created.pk: "drafts"}
    assert wizard.card(draft).note == "осталось 3 шага — около 5 минут"
