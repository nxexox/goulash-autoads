from decimal import Decimal

from autotarget.engine import loop
from autotarget.engine.loop import Decisions, QueryRow
from autotarget.pipeline.semantics import Judged


def pair(query, label, clicks=1, cost="10", group=5):
    return QueryRow(query, group, clicks, Decimal(cost), 0), Judged(query, clicks, label, "Маникюр")


def test_junk_queries_become_negatives_protected_against_kept_forms():
    judged = [
        pair("маникюр своими руками дома", "irrelevant", cost="40"),
        pair("укладку волос сделать дома видео", "irrelevant", cost="25"),
        pair("маникюр рядом с метро", "relevant", clicks=3),
    ]
    decisions = Decisions()
    loop.decide_queries(judged, kept_phrases=["укладка волос"], existing_negatives={"видео"}, decisions=decisions)
    assert "руками" in decisions.negatives and "дома" in decisions.negatives
    assert "укладку" not in decisions.negatives  # a form of a kept phrase
    assert "видео" not in decisions.negatives  # already a negative
    assert decisions.negatives_cost == Decimal("65")
    assert decisions.keywords == {5: ["маникюр рядом с метро"]}


def test_new_keywords_per_group_are_capped():
    judged = [pair(f"маникюр вариант {i}", "relevant", clicks=i + 1) for i in range(15)]
    decisions = Decisions()
    loop.decide_queries(judged, [], set(), decisions)
    assert len(decisions.keywords[5]) == loop.MAX_NEW_KEYWORDS_PER_GROUP
    assert decisions.keywords[5][0] == "маникюр вариант 14"  # most clicks first


def test_judge_only_fresh_queries():
    class Llm:
        calls = 0

        def complete_json(self, model, messages, schema, temperature=0.0):
            from autotarget.integrations.llm import JsonResult, Usage

            Llm.calls += 1
            return JsonResult(schema.model_validate({"items": [{"n": 1, "l": "i", "s": 0}]}), Usage())

    rows = [QueryRow("Маникюр  цена", 5, 2, Decimal(5), 0), QueryRow("игра маникюр", 5, 1, Decimal(3), 0)]
    judged = loop.judge_queries(rows, {"маникюр цена"}, {"services": [{"name": "Маникюр"}]}, Llm(), "flash")
    assert [j.phrase for _, j in judged] == ["игра маникюр"] and Llm.calls == 1
    assert loop.judge_queries(rows[:1], {"маникюр цена"}, {}, Llm(), "flash") == []


def test_sites_without_requests_above_threshold_are_excluded():
    rows = [
        {"placement": "game.app", "cost": Decimal(150), "conversions": 0},
        {"placement": "news.ru", "cost": Decimal(300), "conversions": 2},
        {"placement": "cheap.ru", "cost": Decimal(20), "conversions": 0},
        {"placement": "old.ru", "cost": Decimal(500), "conversions": 0},
    ]
    decisions = Decisions()
    loop.decide_sites(rows, {"old.ru"}, decisions)
    assert decisions.sites == ["game.app"] and decisions.sites_cost == Decimal(150)
