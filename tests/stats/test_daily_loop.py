import pytest

from autotarget import clients
from autotarget.campaigns.models import ChangeLog
from autotarget.integrations.llm import JsonResult, Usage
from autotarget.semantics.models import NegativeKeyword
from autotarget.stats import tasks
from tests.engine.test_executor import business, plan  # noqa: F401 — fixtures
from tests.fakes.direct import FakeDirect
from tests.stats.test_tasks import launched

pytestmark = pytest.mark.django_db


class FakeReports:
    def __init__(self, token, base_url=None):
        pass

    def fetch(self, definition):
        if definition["ReportType"] == "SEARCH_QUERY_PERFORMANCE_REPORT":
            return [
                {
                    "AdGroupId": GROUP[0],
                    "Query": "маникюр своими руками",
                    "Clicks": "4",
                    "Cost": "60",
                    "Conversions_11_AUTO": "0",
                },
                {
                    "AdGroupId": GROUP[0],
                    "Query": "маникюр рядом недорого",
                    "Clicks": "3",
                    "Cost": "45",
                    "Conversions_11_AUTO": "1",
                },
            ]
        return [{"Placement": "game.app", "Cost": "180", "Conversions_11_AUTO": "0"}]


GROUP = [0]


class FakeLlm:
    def complete_json(self, model, messages, schema, temperature=0.0):
        listing = messages[1]["content"].split("Запросы:\n")[1].splitlines()
        items = [{"n": i, "l": "i" if "руками" in line else "r", "s": 1} for i, line in enumerate(listing, 1)]
        return JsonResult(schema.model_validate({"items": items}), Usage())


def test_daily_loop_applies_negatives_keywords_and_site_exclusions(business, plan, monkeypatch):  # noqa: F811
    direct = FakeDirect()
    launched(business, plan, direct, monkeypatch)
    business.ad_settings = {
        **business.ad_settings,
        "goal": {"counter_id": 1, "goal_id": 11, "name": "Форма"},
        "placements": {"network": True},
    }
    business.save()
    GROUP[0] = str(business.platform_objects.get(kind="ad_group", local_key="group-1").platform_id)
    monkeypatch.setattr(tasks, "ReportsClient", FakeReports)
    monkeypatch.setattr(clients, "llm_client", lambda *_a, **_k: FakeLlm())
    from autotarget.businesses.models import Profile

    Profile.objects.create(business=business, version=1, data={"name": "НЕБО", "services": [{"name": "маникюр"}]})

    decisions = tasks.daily_loop(business)

    campaign = next(iter(direct.store["campaigns"].values()))
    assert "руками" in campaign["NegativeKeywords"]["Items"] and "плитки" in campaign["NegativeKeywords"]["Items"]
    assert campaign["ExcludedSites"]["Items"] == ["game.app"]
    assert decisions.keywords == {int(GROUP[0]): ["маникюр рядом недорого"]}
    assert any(k["Keyword"] == "маникюр рядом недорого" for k in direct.added("keywords"))
    assert NegativeKeyword.objects.filter(phrase="руками", source="loop").exists()
    codes = set(ChangeLog.objects.filter(actor="system").values_list("reason_code", flat=True))
    assert codes == {"loop_negatives_v2", "loop_sites_v2", "loop_keywords", "loop_review"}

    assert tasks.daily_loop(business).negatives == []  # the next day the same queries are not judged again
