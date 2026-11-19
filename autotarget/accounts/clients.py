"""The only place that builds API clients from Django settings and stored tokens. Tests patch these functions."""

from django.conf import settings

from autotarget.integrations.metrika import MetrikaClient
from autotarget.integrations.yandex_oauth import YandexOAuthClient


def oauth_client() -> YandexOAuthClient:
    return YandexOAuthClient(settings.YANDEX_OAUTH_CLIENT_ID, settings.YANDEX_OAUTH_CLIENT_SECRET)


def metrika_client(access_token: str) -> MetrikaClient:
    return MetrikaClient(access_token, base_url=settings.METRIKA_API_URL)
