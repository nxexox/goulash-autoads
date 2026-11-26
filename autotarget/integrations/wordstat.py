"""Wordstat via Yandex AI Studio Search API. One topRequests call returns up to 2000 tails of a phrase for the last
30 days plus up to 20 similar queries. Quota: 100 requests/hour per cloud, so callers cache results.
"""

from dataclasses import dataclass

from autotarget.core.http import SAFE_RETRY, HttpClient

DEFAULT_URL = "https://searchapi.api.cloud.yandex.net/v2/wordstat"
MAX_PHRASES = 2000


@dataclass(frozen=True)
class PhraseCount:
    phrase: str
    count: int


@dataclass(frozen=True)
class TopRequests:
    phrase: str
    total: int
    results: list[PhraseCount]
    associations: list[PhraseCount]


class WordstatClient:
    def __init__(self, api_key: str, folder_id: str, *, base_url: str = DEFAULT_URL, meter=None, **http_kwargs):
        self._folder_id = folder_id
        self._meter = meter  # meter(kind, model, usage, units), see integrations.llm
        self._http = HttpClient("wordstat", base_url, headers={"Authorization": f"Api-Key {api_key}"}, **http_kwargs)

    def top_requests(self, phrase: str, regions: list[int], *, limit: int = MAX_PHRASES) -> TopRequests:
        body = self._http.json(
            "POST",
            "/topRequests",
            json={
                "phrase": phrase,
                "numPhrases": str(min(limit, MAX_PHRASES)),
                "regions": [str(r) for r in regions],
                "folderId": self._folder_id,
            },
            retry=SAFE_RETRY,
        )
        if self._meter:
            from autotarget.integrations.llm import Usage

            self._meter("wordstat", "wordstat", Usage(), 1)
        return TopRequests(
            phrase=phrase,
            total=int(body.get("totalCount", 0)),
            results=_counts(body.get("results", [])),
            associations=_counts(body.get("associations", [])),
        )


def _counts(items: list[dict]) -> list[PhraseCount]:
    return [PhraseCount(phrase=i["phrase"], count=int(i.get("count", 0))) for i in items]
