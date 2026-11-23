from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from django.urls import reverse
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from autotarget import clients
from autotarget.accounts.models import AdAccount, User
from autotarget.integrations.yandex_oauth import TokenSet, YandexOAuthClient, YandexUser

pytestmark = pytest.mark.django_db


class FakeOAuth(YandexOAuthClient):
    def __init__(self):
        super().__init__("cid", "secret")

    def exchange_code(self, code):
        assert code == "good-code"
        return TokenSet("token", "refresh", timezone.now() + timedelta(days=365), ["direct:api"])

    def user_info(self, access_token):
        return YandexUser("111", "salon-owner")


@pytest.fixture(autouse=True)
def fake_oauth(monkeypatch):
    monkeypatch.setattr(clients, "oauth_client", FakeOAuth)


def start(client, query=""):
    response = client.get(reverse("yandex_start") + query)
    return parse_qs(urlparse(response.url).query)


def test_start_redirects_to_yandex_with_state(client):
    query = start(client)
    assert query["state"][0] == client.session["yandex_oauth_state"]
    assert query["redirect_uri"][0].endswith("/auth/yandex/callback/")


def test_callback_signs_in_saves_account_and_queues_metrika_sync(client):
    state = start(client, "?next=/new/")["state"][0]
    response = client.get(reverse("yandex_callback"), {"code": "good-code", "state": state})
    assert response.url == "/new/"
    assert client.session["_auth_user_id"] == str(User.objects.get(yandex_id="111").pk)
    assert AdAccount.objects.get().login == "salon-owner"
    assert ProcrastinateJob.objects.filter(task_name__endswith="sync_metrika").exists()


def test_wrong_state_is_rejected(client):
    start(client)
    response = client.get(reverse("yandex_callback"), {"code": "good-code", "state": "forged"})
    assert response.url == reverse("login") and not AdAccount.objects.exists()


def test_denied_consent_returns_to_login(client):
    state = start(client)["state"][0]
    response = client.get(reverse("yandex_callback"), {"error": "access_denied", "state": state})
    assert response.url == reverse("login") and not User.objects.exists()


def test_external_next_is_ignored(client):
    state = start(client, "?next=https://evil.example/")["state"][0]
    response = client.get(reverse("yandex_callback"), {"code": "good-code", "state": state})
    assert response.url == reverse("business_list")


def test_connect_asks_yandex_to_choose_account(client):
    client.force_login(User.objects.create(username="owner"))
    assert start(client, "?connect=1")["force_confirm"] == ["yes"]


def test_logout_requires_post(client):
    client.force_login(User.objects.create(username="owner"))
    assert client.get(reverse("logout")).status_code == 405
    assert client.post(reverse("logout")).url == reverse("login")


def test_reconnect_banner_on_every_screen(client):
    user = User.objects.create(username="owner")
    AdAccount.objects.create(user=user, login="salon-owner", access_token="t", needs_reconnect=True)
    client.force_login(user)
    page = client.get(reverse("business_list")).content.decode()
    assert "Доступ к кабинету Директа <strong>salon-owner</strong> пропал" in page and "connect=1" in page


def test_account_switcher_filters_campaigns_and_preselects_new(client):
    from autotarget.businesses.models import Business

    user = User.objects.create(username="owner")
    first = AdAccount.objects.create(user=user, login="first", access_token="t")
    second = AdAccount.objects.create(user=user, login="second", access_token="t")
    strangers = AdAccount.objects.create(user=User.objects.create(username="x"), login="x", access_token="t")
    Business.objects.create(user=user, site_url="https://a.ru/", name="Альфа", ad_account=first)
    Business.objects.create(user=user, site_url="https://b.ru/", name="Бета", ad_account=second)
    client.force_login(user)

    client.get(reverse("select_account", args=[second.pk]))
    page = client.get(reverse("business_list")).content.decode()
    assert "Бета" in page and "Альфа" not in page
    assert f'value="{second.pk}" selected' in client.get(reverse("business_new")).content.decode()

    client.get(reverse("select_account", args=[strangers.pk]))  # not yours: ignored
    assert "Альфа" not in client.get(reverse("business_list")).content.decode()
    client.get(reverse("select_account", args=[0]))
    page = client.get(reverse("business_list")).content.decode()
    assert "Альфа" in page and "Бета" in page


def test_profile_lists_what_we_keep(client):
    user = User.objects.create(username="owner", yandex_id="111")
    AdAccount.objects.create(user=user, login="salon-owner", access_token="t", needs_reconnect=True)
    client.force_login(user)
    page = client.get(reverse("profile")).content.decode()
    assert "111" in page and "salon-owner" in page and "нет доступа" in page and "Что мы храним" in page
