"""Yandex OAuth (authorization code) and Yandex ID user info.

One app grants Direct + Metrika access; login.yandex.ru/info returns the user's id and login even without
login:* scopes, so the same consent signs the user in. Code exchange and refresh never retry: a code is
single-use, and a lost refresh response must not be replayed blindly.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from autotarget.core.http import NO_RETRY, SAFE_RETRY, ApiError, HttpClient

AUTHORIZE_URL = "https://oauth.yandex.ru/authorize"
TOKEN_URL = "https://oauth.yandex.ru/token"
INFO_URL = "https://login.yandex.ru/info"


class OAuthError(ApiError):
    pass


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    refresh_token: str
    expires_at: datetime | None
    scopes: list[str]


@dataclass(frozen=True)
class YandexUser:
    id: str
    login: str


class YandexOAuthClient:
    def __init__(self, client_id: str, client_secret: str, **http_kwargs):
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = HttpClient("yandex-oauth", **http_kwargs)

    def authorize_url(self, redirect_uri: str, state: str, *, force_confirm: bool = False) -> str:
        params = {"response_type": "code", "client_id": self._client_id, "redirect_uri": redirect_uri, "state": state}
        if force_confirm:  # lets the user pick another Yandex login, e.g. to connect a second ad account
            params["force_confirm"] = "yes"
        return f"{AUTHORIZE_URL}?{urlencode(params)}"

    def exchange_code(self, code: str) -> TokenSet:
        return self._token({"grant_type": "authorization_code", "code": code})

    def refresh(self, refresh_token: str) -> TokenSet:
        return self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def user_info(self, access_token: str) -> YandexUser:
        body = self._http.json(
            "GET",
            INFO_URL,
            params={"format": "json"},
            headers={"Authorization": f"OAuth {access_token}"},
            retry=SAFE_RETRY,
        )
        return YandexUser(id=str(body["id"]), login=body["login"])

    def _token(self, form: dict) -> TokenSet:
        response = self._http.request(
            "POST",
            TOKEN_URL,
            data={**form, "client_id": self._client_id, "client_secret": self._client_secret},
            retry=NO_RETRY,
        )
        try:
            body = response.json()
        except ValueError as exc:
            raise OAuthError(
                "yandex-oauth",
                f"non-JSON response, HTTP {response.status_code}",
                status=response.status_code,
                retryable=response.status_code >= 500,
            ) from exc
        if response.is_error or "access_token" not in body:
            raise OAuthError(
                "yandex-oauth",
                f"{body.get('error')}: {body.get('error_description')}",
                status=response.status_code,
                code=body.get("error"),
                payload=body,
            )
        expires_in = body.get("expires_in")
        return TokenSet(
            access_token=body["access_token"],
            refresh_token=body.get("refresh_token", ""),
            expires_at=datetime.now(UTC) + timedelta(seconds=int(expires_in)) if expires_in else None,
            scopes=(body.get("scope") or "").split(),
        )
