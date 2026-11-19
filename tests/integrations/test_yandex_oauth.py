from urllib.parse import parse_qs, urlparse

import pytest

from autotarget.integrations.yandex_oauth import OAuthError, YandexOAuthClient, YandexUser
from tests.conftest import ok


def make(api):
    return YandexOAuthClient("cid", "secret", **api.kwargs)


def test_authorize_url_carries_state_and_force_confirm(fake_api):
    url = make(fake_api()).authorize_url("http://localhost:8000/auth/yandex/callback/", "st", force_confirm=True)
    query = parse_qs(urlparse(url).query)
    assert query["client_id"] == ["cid"] and query["state"] == ["st"] and query["force_confirm"] == ["yes"]
    assert query["redirect_uri"] == ["http://localhost:8000/auth/yandex/callback/"]


def test_exchange_code_returns_tokens_with_expiry(fake_api):
    api = fake_api(ok({"access_token": "a", "refresh_token": "r", "expires_in": 31536000, "scope": "direct:api"}))
    tokens = make(api).exchange_code("code")
    form = parse_qs(api.requests[0].content.decode())
    assert form["grant_type"] == ["authorization_code"] and form["code"] == ["code"]
    assert tokens.access_token == "a" and tokens.refresh_token == "r" and tokens.expires_at is not None
    assert tokens.scopes == ["direct:api"]


def test_bad_code_raises_without_retry(fake_api):
    api = fake_api(ok({"error": "invalid_grant", "error_description": "Code has expired"}, status=400))
    with pytest.raises(OAuthError) as err:
        make(api).exchange_code("old")
    assert err.value.code == "invalid_grant" and len(api.requests) == 1


def test_user_info(fake_api):
    api = fake_api(ok({"id": "1130000012345678", "login": "salon-owner", "client_id": "cid"}))
    assert make(api).user_info("a") == YandexUser("1130000012345678", "salon-owner")
    assert api.requests[0].headers["Authorization"] == "OAuth a"
