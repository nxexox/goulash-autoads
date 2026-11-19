"""The only place that builds API clients from Django settings and stored tokens. Tests patch these functions."""

from django.conf import settings

from autotarget.integrations.direct import DirectClient, Live4Client
from autotarget.integrations.llm import LlmClient
from autotarget.integrations.metrika import MetrikaClient
from autotarget.integrations.site_crawler import SiteCrawler
from autotarget.integrations.wordstat import WordstatClient
from autotarget.integrations.yandex_oauth import YandexOAuthClient


def oauth_client() -> YandexOAuthClient:
    return YandexOAuthClient(settings.YANDEX_OAUTH_CLIENT_ID, settings.YANDEX_OAUTH_CLIENT_SECRET)


def metrika_client(access_token: str) -> MetrikaClient:
    return MetrikaClient(access_token, base_url=settings.METRIKA_API_URL)


def llm_client() -> LlmClient:
    return LlmClient(settings.AI_STUDIO_API_KEY, settings.AI_STUDIO_FOLDER_ID, base_url=settings.LLM_BASE_URL)


def site_crawler() -> SiteCrawler:
    return SiteCrawler()


def direct_client(access_token: str) -> DirectClient:
    return DirectClient(access_token, base_url=settings.DIRECT_API_URL)


def live4_client(access_token: str) -> Live4Client:
    return Live4Client(access_token, base_url=settings.DIRECT_LIVE4_URL)


def wordstat_client() -> WordstatClient:
    return WordstatClient(settings.AI_STUDIO_API_KEY, settings.AI_STUDIO_FOLDER_ID, base_url=settings.WORDSTAT_URL)
