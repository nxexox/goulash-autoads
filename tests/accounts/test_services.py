from datetime import timedelta

import pytest
from django.utils import timezone

from autotarget.accounts import services
from autotarget.accounts.models import AdAccount, User
from autotarget.integrations.yandex_oauth import TokenSet, YandexUser

pytestmark = pytest.mark.django_db
OWNER = YandexUser("111", "salon-owner")


def tokens(access="a1", expires_in=timedelta(days=365)):
    return TokenSet(access, "r1", timezone.now() + expires_in, ["direct:api"])


def test_first_sign_in_creates_user_and_ad_account():
    user, account = services.sign_in(OWNER, tokens())
    assert user.yandex_id == "111" and user.username == "salon-owner"
    assert account.login == "salon-owner" and account.access_token == "a1"


def test_repeated_sign_in_updates_token_not_duplicates():
    services.sign_in(OWNER, tokens("a1"))
    user, account = services.sign_in(OWNER, tokens("a2"))
    assert User.objects.count() == 1 and AdAccount.objects.count() == 1
    assert AdAccount.objects.get().access_token == "a2"


def test_signed_in_user_connects_another_login_as_extra_account():
    user, _ = services.sign_in(OWNER, tokens())
    same_user, agency = services.sign_in(YandexUser("222", "agency-login"), tokens(), current_user=user)
    assert same_user == user and User.objects.count() == 1
    assert sorted(user.ad_accounts.values_list("login", flat=True)) == ["agency-login", "salon-owner"]


def test_renamed_login_keeps_the_same_user():
    services.sign_in(OWNER, tokens())
    user, _ = services.sign_in(YandexUser("111", "new-login"), tokens())
    assert User.objects.count() == 1 and user.username == "new-login"


class FakeOAuth:
    def __init__(self):
        self.refreshed = []

    def refresh(self, refresh_token):
        self.refreshed.append(refresh_token)
        return TokenSet("fresh", "", timezone.now() + timedelta(days=365), [])


def test_access_token_refreshes_only_near_expiry():
    _, account = services.sign_in(OWNER, tokens(expires_in=timedelta(days=30)))
    oauth = FakeOAuth()
    assert services.access_token(account, oauth) == "a1" and oauth.refreshed == []

    account.expires_at = timezone.now() + timedelta(hours=3)
    assert services.access_token(account, oauth) == "fresh" and oauth.refreshed == ["r1"]
    account.refresh_from_db()
    assert account.access_token == "fresh" and account.refresh_token == "r1"  # kept when Yandex sends none


def test_auth_errors_are_recognized():
    from autotarget.core.http import ApiError
    from autotarget.integrations.direct import DirectError

    assert services.is_auth_error(DirectError("direct", "token", code=53))
    assert services.is_auth_error(ApiError("metrika", "HTTP 403", status=403))
    assert services.is_auth_error(ApiError("yandex-oauth", "bad", code="invalid_grant"))
    assert not services.is_auth_error(DirectError("direct", "busy", code=506))
    assert not services.is_auth_error(ValueError("x"))


def test_failed_step_marks_account_and_new_sign_in_clears_it():
    from autotarget.businesses.models import Business
    from autotarget.integrations.direct import DirectError
    from autotarget.pipeline.runner import step

    user, account = services.sign_in(OWNER, tokens())
    business = Business.objects.create(user=user, ad_account=account, site_url="https://x.ru/")
    with pytest.raises(DirectError), step(business, "create", {}):
        raise DirectError("direct", "Неверный OAuth-токен", code=53)
    account.refresh_from_db()
    assert account.needs_reconnect

    services.sign_in(OWNER, tokens("new"))
    account.refresh_from_db()
    assert not account.needs_reconnect
