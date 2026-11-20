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
