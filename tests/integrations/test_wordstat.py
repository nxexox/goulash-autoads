from autotarget.integrations.wordstat import PhraseCount, WordstatClient
from tests.conftest import ok


def test_top_requests_sends_folder_and_parses_counts(fake_api):
    api = fake_api(
        ok(
            {
                "totalCount": "45188",
                "results": [{"phrase": "маникюр", "count": "45188"}, {"phrase": "маникюр 2026", "count": "7050"}],
                "associations": [{"phrase": "педикюр", "count": "6122"}],
            }
        )
    )
    client = WordstatClient("key", "folder", base_url="https://wordstat.test/v2/wordstat", **api.kwargs)
    top = client.top_requests("маникюр", [54], limit=5000)
    assert api.requests[0].headers["Authorization"] == "Api-Key key"
    assert api.body() == {"phrase": "маникюр", "numPhrases": "2000", "regions": ["54"], "folderId": "folder"}
    assert top.total == 45188
    assert top.results[1] == PhraseCount("маникюр 2026", 7050)
    assert top.associations == [PhraseCount("педикюр", 6122)]
