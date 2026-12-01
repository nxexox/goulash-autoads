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


def group_rows(stats):
    """{group: (cost, conversions)} → report rows."""
    return [QueryRow(f"q{g}", g, 10, Decimal(cost), conv) for g, (cost, conv) in stats.items()]


def test_dear_service_is_suspended_when_the_budget_is_the_limit(monkeypatch):
    monkeypatch.setattr(loop, "GROUP_STOPLOSS", True)
    rows = group_rows({1: (6000, 12), 2: (5000, 10), 3: (6000, 1)})  # 500 ₽ against 6000 ₽ a request
    d = Decisions()
    loop.decide_groups(rows, {1, 2, 3}, budget_limited=True, decisions=d)
    assert d.paused_groups == [3] and d.paused_why[3]["cpa"] == 6000
    d = Decisions()
    loop.decide_groups(rows, {1, 2, 3}, budget_limited=False, decisions=d)  # demand is the limit: keep it
    assert d.paused_groups == []


def test_a_service_is_not_judged_by_too_little_money_or_left_alone(monkeypatch):
    monkeypatch.setattr(loop, "GROUP_STOPLOSS", True)
    d = Decisions()
    loop.decide_groups(group_rows({1: (6000, 12), 2: (5000, 10), 3: (900, 0)}), {1, 2, 3}, True, d)
    assert d.paused_groups == []  # 900 ₽ without a request is under 2 requests' worth: not enough to tell
    loop.decide_groups(group_rows({1: (6000, 12), 3: (6000, 1)}), {1, 3}, True, d)
    assert d.paused_groups == []  # never fewer than two services
    monkeypatch.setattr(loop, "GROUP_STOPLOSS", False)
    loop.decide_groups(group_rows({1: (6000, 12), 2: (5000, 10), 3: (6000, 1)}), {1, 2, 3}, True, d)
    assert d.paused_groups == []


def _site(name, cost, clicks=10, shows=100, conversions=0):
    return {"placement": name, "cost": Decimal(cost), "conversions": conversions, "clicks": clicks,
            "impressions": shows}  # fmt: skip


def test_apps_and_exchanges_look_untargeted():
    assert loop.looks_untargeted("com.vitastudio.mahjong") and loop.looks_untargeted("ai.socialapps.speakmaster")
    assert loop.looks_untargeted("dsp-opera-exchange.yandex.ru") and loop.looks_untargeted("dsp.yandex.ru")
    assert not loop.looks_untargeted("avito.ru") and not loop.looks_untargeted("Яндекс")


def test_breaker_trips_when_the_network_eats_the_day_on_junk():
    night = [_site("com.vitastudio.mahjong", 700, clicks=3, shows=900), _site("dsp.yandex.ru", 300, 2, 600),
             _site("avito.ru", 100, 1, 300)]  # fmt: skip
    why = loop.decide_network(night, Decimal(5000), has_goal=False)
    assert why == {"spent": "1100", "junk": "1000", "share": "91"}
    assert loop.decide_network(night, Decimal(10000), has_goal=False) is None  # too little of the day yet
    assert loop.decide_network(night, Decimal(5000), has_goal=True) is None  # a goal: only clicked-often counts
    night[2]["conversions"] = 1
    assert loop.decide_network(night, Decimal(5000), has_goal=False) is None  # a request: the network works


def test_typical_junk_does_not_lift_the_ctr_limit_above_the_cap():
    rows = [_site(f"com.game.app{i}", 10, clicks=7, shows=100) for i in range(9)] + [_site("news.ru", 10, 1, 100)]
    d = Decisions()
    loop.decide_sites(rows, set(), d, has_goal=False)
    assert len(d.sites) == 9  # 7% everywhere: still suspicious, the limit stops at MAX_SUSPICIOUS_CTR


def test_an_important_service_is_suspended_later(monkeypatch):
    monkeypatch.setattr(loop, "GROUP_STOPLOSS", True)
    monkeypatch.setattr(loop, "PRIORITY_CPA_RATIO", {"high": 50.0, "low": 1.5})
    rows = group_rows({1: (6000, 12), 2: (5000, 10), 3: (6000, 1)})
    d = Decisions()
    loop.decide_groups(rows, {1, 2, 3}, budget_limited=True, decisions=d, priorities={3: "high"})
    assert d.paused_groups == []


def test_no_new_phrases_for_a_minor_service():
    judged = [pair("маникюр недорого", "relevant", 5, group=9), pair("педикюр недорого", "relevant", 5, group=8)]
    d = Decisions()
    loop.decide_queries(judged, [], set(), d, no_new_phrases={8})
    assert 8 not in d.keywords and 9 in d.keywords
