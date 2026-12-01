import pytest

from autotarget import clients
from autotarget.accounts import tasks
from autotarget.accounts.models import AdAccount, User
from autotarget.integrations.metrika import Counter, Goal

pytestmark = pytest.mark.django_db


class FakeMetrika:
    def counters(self):
        return [Counter(1, "Салон", "salon.ru")]

    def goals(self, counter_id):
        return [Goal(7, "Отправка формы", "form", is_auto=True)]


def test_sync_metrika_stores_counters_with_goals(monkeypatch):
    monkeypatch.setattr(clients, "metrika_client", lambda token: FakeMetrika())
    user = User.objects.create(username="owner")
    account = AdAccount.objects.create(user=user, login="owner", access_token="t")

    assert tasks.sync_metrika(ad_account_id=account.pk) == 1
    account.refresh_from_db()
    assert account.metrika == [
        {
            "id": 1,
            "name": "Салон",
            "site": "salon.ru",
            "goals": [{"id": 7, "name": "Отправка формы", "type": "form", "is_auto": True}],
            "code_status": "",
        }
    ]
    assert account.metrika_synced_at is not None


def test_setup_tracking_creates_goals_and_picks_one(monkeypatch):
    from autotarget.businesses.models import Business, Profile
    from tests.pipeline.test_tracking import CONTACTS
    from tests.pipeline.test_tracking import FakeMetrika as TrackingMetrika

    fake = TrackingMetrika()
    fake.counters = lambda: [Counter(500, "НЕБО", "nebo.salon")] if fake.created else []
    real_goals = fake.goals
    fake.goals = lambda counter_id: [Goal(g.id, g.name, g.type, False) for g in real_goals(counter_id)]
    monkeypatch.setattr(clients, "metrika_client", lambda token: fake)
    user = User.objects.create(username="o")
    account = AdAccount.objects.create(user=user, login="o", access_token="t")
    business = Business.objects.create(
        user=user, ad_account=account, site_url="https://nebo.salon/", name="НЕБО", ad_settings={"goal": None}
    )
    Profile.objects.create(business=business, version=1, data={"contacts": CONTACTS, "suggested_goals": ["messenger"]})

    tasks.setup_tracking(business_id=business.pk)

    business.refresh_from_db()
    assert business.ad_settings["tracking"]["counter_id"] == 500
    assert business.ad_settings["goal"]["name"] == "Переход в мессенджер"


def test_refresh_goals_brings_a_goal_made_later(monkeypatch, client):
    from django.urls import reverse

    from autotarget.businesses.models import Business

    monkeypatch.setattr(clients, "metrika_client", lambda token: FakeMetrika())
    user = User.objects.create(username="owner")
    account = AdAccount.objects.create(user=user, login="owner", access_token="t", metrika=[])
    business = Business.objects.create(user=user, name="Салон", ad_account=account)
    client.force_login(user)
    response = client.post(reverse("refresh_goals", args=[business.pk]), HTTP_HX_REQUEST="true")
    assert response.status_code == 204 and response["HX-Refresh"] == "true"
    account.refresh_from_db()
    assert account.metrika[0]["goals"][0]["id"] == 7
    other = User.objects.create(username="other")
    client.force_login(other)
    assert client.post(reverse("refresh_goals", args=[business.pk])).status_code == 204  # not theirs: nothing done
