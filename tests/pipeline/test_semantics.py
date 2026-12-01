from decimal import Decimal

import pytest

from autotarget.integrations.direct import DirectResponse, Forecast
from autotarget.integrations.llm import JsonResult, Usage
from autotarget.integrations.wordstat import PhraseCount, TopRequests
from autotarget.pipeline import semantics as sm
from autotarget.pipeline.semantics import Candidate, GroupForecast, Judged

PROFILE = {
    "name": "НЕБО",
    "activity": {"text": "Маникюр и педикюр"},
    "city": {"text": "Екатеринбург"},
    "services": [{"name": "Маникюр"}, {"name": "Педикюр"}],
    "not_offered": [{"text": "Обучение"}],
}


class FakeLlm:
    def __init__(self, data):
        self.data, self.calls = data, 0

    def complete_json(self, model, messages, schema):
        self.calls += 1
        data = self.data(messages) if callable(self.data) else self.data
        return JsonResult(schema.model_validate(data), Usage(100, 50))


def test_seeds_are_normalized_deduplicated_and_tied_to_services():
    llm = FakeLlm(
        {
            "seeds": [
                {"phrase": "Маникюр", "service": 1},
                {"phrase": "маникюр", "service": 1},
                {"phrase": "педикюр!", "service": 2},
                {"phrase": "стрижка", "service": 9},
            ]
        }
    )
    seeds, _ = sm.generate_seeds(PROFILE, llm, "flash")
    assert seeds == [("маникюр", "Маникюр"), ("педикюр", "Педикюр")]


class FakeWordstat:
    def __init__(self, *_args, **_kwargs):
        self.calls = []

    def top_requests(self, phrase, regions):
        self.calls.append(phrase)
        return TopRequests(
            phrase,
            100,
            [PhraseCount(f"{phrase} цена", 50), PhraseCount("маникюр цена", 40)],
            [PhraseCount(f"{phrase} рядом", 30), PhraseCount("понятно", 900)],
        )


@pytest.mark.django_db
def test_expand_merges_tails_drops_offtopic_associations_and_caches():
    wordstat = FakeWordstat()
    seeds = [("маникюр", "Маникюр"), ("педикюр", "Педикюр")]
    found = sm.expand(seeds, [54], wordstat)
    assert [c.phrase for c in found] == ["маникюр цена", "педикюр цена", "маникюр рядом", "педикюр рядом"]
    assert found[0].seed == "маникюр"  # first seed wins
    sm.expand(seeds, [54], wordstat)
    assert wordstat.calls == ["маникюр", "педикюр"]  # second run served from cache


def test_prefilter_rejects_rare_long_and_informational():
    kept, rejected = sm.prefilter(
        [
            Candidate("маникюр цена", 500, "маникюр"),
            Candidate("маникюр фото идеи", 900, "маникюр"),
            Candidate("маникюр редкий", 3, "маникюр"),
            Candidate("один два три четыре пять шесть семь восемь", 50, "маникюр"),
        ]
    )
    assert [c.phrase for c in kept] == ["маникюр цена"]
    assert {j.reason for j in rejected} == {"ищут информацию, а не услугу", "редкий запрос", "слишком длинный"}


def test_judge_maps_numbers_to_services_and_treats_missing_answers_as_irrelevant():
    llm = FakeLlm({"items": [{"n": 1, "l": "r", "s": 1}, {"n": 2, "l": "r", "s": 0}, {"n": 3, "l": "p", "s": 2}]})
    candidates = [Candidate(p, 10, "x") for p in ["маникюр цена", "маникюр загадка", "педикюр отзывы", "лишний"]]
    judged, _ = sm.judge(candidates, PROFILE, llm, "flash")
    assert [(j.label, j.service) for j in judged] == [
        ("relevant", "Маникюр"),
        ("irrelevant", None),
        ("partial", "Педикюр"),
        ("irrelevant", None),
    ]


def test_judge_isolates_a_phrase_the_model_refuses_to_judge():
    from autotarget.integrations.llm import LlmError

    def answer(messages):
        listing = messages[1]["content"].split("Запросы:\n")[1].splitlines()
        if any("запретное" in line for line in listing):
            raise LlmError("llm", "answer does not match Verdicts", retryable=True)
        return {"items": [{"n": i, "l": "r", "s": 1} for i in range(1, len(listing) + 1)]}

    candidates = [Candidate(f"маникюр {i}", 10, "x") for i in range(7)] + [Candidate("маникюр запретное", 10, "x")]
    judged, _ = sm.judge(candidates, PROFILE, FakeLlm(answer), "flash")
    by_phrase = {j.phrase: j for j in judged}
    assert by_phrase["маникюр запретное"].label == "irrelevant"
    assert by_phrase["маникюр запретное"].reason == "модель отказалась оценивать"
    assert all(by_phrase[f"маникюр {i}"].label == "relevant" for i in range(7))


def test_judge_sends_batches():
    llm = FakeLlm(lambda messages: {"items": []})
    sm.judge([Candidate(f"маникюр {i}", 10, "x") for i in range(250)], PROFILE, llm, "flash")
    assert llm.calls == 3


def test_negative_words_skip_any_form_of_a_kept_word():
    judged = [
        Judged("укладка волос", 500, "relevant", "Укладки"),
        Judged("какой маникюр выбрать", 100, "relevant", "Маникюр"),
        Judged("сделать укладку плитки", 300, "irrelevant", None),
        Judged("укладка плитки цена", 100, "irrelevant", None),
        Judged("какую пудру выбрать", 200, "irrelevant", None),
        Judged("маникюр фото", 50, "irrelevant", None),
        Judged("педикюр фото", 50, "irrelevant", None),
    ]
    negatives = sm.negative_words(judged)
    assert "плитки" in negatives and "фото" in negatives
    assert "укладку" not in negatives  # would also block «укладка»
    assert "какую" not in negatives  # Direct treats «какую» as a form of «какой»


def test_groups_drop_phrases_containing_negative_words():
    judged = [
        Judged("маникюр цена", 300, "relevant", "Маникюр"),
        Judged("маникюр на хэллоуин", 80, "relevant", "Маникюр"),
        Judged("педикюр", 100, "partial", "Педикюр"),
    ]
    assert {s: [j.phrase for j in items] for s, items in sm.groups(judged, ["хэллоуинский"]).items()} == {
        "Маникюр": ["маникюр цена"]
    }


class FakeLive4:
    def forecast(self, phrases, regions):
        return Forecast(1000, 40, 0, Decimal("4000"), Decimal("5000"), Decimal("9000"), [])


def test_forecast_groups():
    result = sm.forecast_groups({"Маникюр": [Judged("маникюр цена", 300, "relevant", "Маникюр")]}, [54], FakeLive4())
    assert result == [GroupForecast("Маникюр", 1, 1000, 40, Decimal("4000"), Decimal("5000"))]


def forecasts():
    return [
        GroupForecast("Маникюр", 100, 9000, 200, Decimal("20000"), Decimal("25000")),  # 0.010 clicks per ruble
        GroupForecast("Педикюр", 20, 2000, 40, Decimal("5000"), Decimal("6000")),  # 0.008
        GroupForecast("Брови", 10, 800, 12, Decimal("3000"), Decimal("3500")),  # 0.004
        GroupForecast("Мужской маникюр", 1, 50, 2, Decimal("100"), Decimal("120")),  # cheap but too small
    ]


def test_select_takes_cheapest_clicks_first_within_budget():
    selection = sm.select(forecasts(), Decimal("20500"), 30)  # 500 left: less than a third of any other group
    assert selection.selected == ["Маникюр"]
    assert selection.reserve == {
        "Педикюр": "не хватает бюджета",
        "Брови": "не хватает бюджета",
        "Мужской маникюр": "мало запросов",
    }
    assert selection.recommended == Decimal("28000")


def test_select_funds_a_group_that_gets_at_least_a_third_of_its_demand():
    assert sm.select(forecasts(), Decimal("22000") + Decimal("1700"), 30).selected == ["Маникюр", "Педикюр"]


def test_select_respects_exclusions_and_period():
    selection = sm.select(forecasts(), Decimal("100000"), 15, excluded={"Маникюр"})
    assert selection.selected == ["Педикюр", "Брови"]
    assert selection.reserve["Маникюр"] == "выключено вами"
    assert selection.recommended == Decimal("4000")  # (5000 + 3000) for half a month


def test_round_budget():
    assert sm.round_budget(Decimal("27150")) == Decimal("28000")
    assert sm.round_budget(Decimal("111449")) == Decimal("115000")


class DedupDirect:
    def call(self, service, method, params, version="v5"):
        assert (service, method) == ("keywordsresearch", "deduplicate")
        return DirectResponse(
            {
                "Add": [
                    {"Keyword": "маникюр -покрытием"},
                    {"Keyword": "маникюр с покрытием"},
                    {"Keyword": "педикюр цена"},
                ]
            },
            None,
            None,
        )


def test_final_keywords_map_dedup_result_back_to_groups():
    final = sm.final_keywords(
        {"Маникюр": ["маникюр", "маникюр с покрытием", "маникюр"], "Педикюр": ["педикюр цена"]}, DedupDirect()
    )
    assert final == {"Маникюр": ["маникюр -покрытием", "маникюр с покрытием"], "Педикюр": ["педикюр цена"]}


def test_broader_drops_words_from_the_end_down_to_two():
    assert sm.broader("прием донатов на стрим telegram") == [
        "прием донатов на стрим telegram",
        "прием донатов на стрим",
        "прием донатов на",
        "прием донатов",
    ]
    assert sm.broader("маникюр") == ["маникюр"]


class NicheWordstat:
    def top_requests(self, phrase, regions):
        hits = [PhraseCount("донаты на стрим", 7000)] if phrase == "донаты на стрим" else []
        return TopRequests(phrase, len(hits), hits, [])


@pytest.mark.django_db
def test_expand_shortens_a_seed_nobody_searches():
    found = sm.expand([("донаты на стрим через telegram", "Донаты")], [225], NicheWordstat())
    assert [(c.phrase, c.seed) for c in found] == [("донаты на стрим", "донаты на стрим")]


def test_negative_words_generalize_one_off_commercial_and_own_words_never_block():
    profile = {"services": [{"name": "Ремонт квартир под ключ"}], "activity": {"text": "ремонт"}}
    judged = [
        Judged("ремонт квартир", 900, "relevant", "Ремонт квартир под ключ"),
        Judged("стоимость ремонта гаража", 300, "irrelevant", None),
        Judged("ремонт гаража своими руками", 200, "irrelevant", None),
        Judged("ремонт квартиры своими руками", 200, "irrelevant", None),
        Judged("ремонт кухни под ключ видео", 50, "irrelevant", None),
    ]
    negatives = sm.negative_words(judged, profile)
    assert "своими" in negatives and "гаража" in negatives  # two rejected phrases each
    assert not {"стоимость", "под", "ключ", "видео", "кухни"} & set(negatives)  # commercial, own, one-off
    assert "видео" in sm.negative_words(judged, profile, min_phrases=1)  # the daily loop: paid junk is enough


def test_judge_keeps_the_reason_class_and_negative_words_explain_themselves():
    llm = FakeLlm(
        {
            "items": [
                {"n": 1, "l": "r", "s": 1, "c": ""},
                {"n": 2, "l": "i", "s": 0, "c": "adult"},
                {"n": 3, "l": "i", "s": 0, "c": "нечто"},
            ]
        }
    )
    candidates = [Candidate(p, 10, "x") for p in ["маникюр цена", "маникюр секс", "маникюр загадка"]]
    judged, _ = sm.judge(candidates, PROFILE, llm, "flash")
    assert [j.category for j in judged] == ["", "adult", "other"]  # unknown code → «other»
    details = sm.explain_negatives(["секс"], judged + [Judged("секс видео", 500, "irrelevant", None, "", "adult")])
    assert details["секс"] == ("adult", ["секс видео", "маникюр секс"])
    assert "c" in sm.Verdict.model_json_schema()["required"]  # AI Studio rejects optional fields


def test_a_small_budget_still_takes_the_best_group_and_splits_the_budget():
    selection = sm.select(forecasts(), Decimal("1500"), 30)
    assert selection.selected == ["Маникюр"] and selection.allocation == {"Маникюр": Decimal("1500")}
    assert 0 < selection.clicks["Маникюр"] < 1500
    big = sm.select(forecasts(), Decimal("100000"), 30)
    assert sum(big.allocation.values()) <= Decimal("100000") and set(big.allocation) == set(big.selected)


def test_negative_words_protect_kept_words_by_lemma_too():
    """Found by the simulator: the crude stem gave «стр» for «стрим» and «стри» for «стрима», so the daily loop
    made «стрим» a negative word and Direct cut every «донаты для стрима»."""
    judged = [
        Judged("донаты для стрима", 1, "relevant", "kept"),
        Judged("стрим игра", 5, "irrelevant", None),
        Judged("стрим фото", 5, "irrelevant", None),
    ]
    negatives = sm.negative_words(judged, min_count=1, min_phrases=1)
    assert "стрим" not in negatives and "игра" in negatives


def test_select_takes_groups_the_owner_added_first_whatever_their_demand():
    selection = sm.select(forecasts(), Decimal("20500"), 30, included={"Брови", "Мужской маникюр"})
    assert set(selection.selected[:2]) == {"Брови", "Мужской маникюр"}
    assert "Мужской маникюр" not in selection.reserve


def test_important_services_get_the_money_first():
    groups = [
        GroupForecast("Маникюр", 100, 9000, 200, Decimal("20000"), Decimal("25000")),
        GroupForecast("Брови", 10, 800, 12, Decimal("3000"), Decimal("3500")),
    ]
    chosen = sm.select(groups, Decimal("3000"), 30, priorities={"Брови": "high"})
    assert chosen.selected[0] == "Брови" and chosen.allocation["Брови"] == 3000


def test_adding_a_service_does_not_drop_the_best_one():
    groups = [
        GroupForecast("Билеты", 1673, 2219419, 590, Decimal("164318"), Decimal("170395")),
        GroupForecast("Публикация", 19, 28712, 8, Decimal("1883"), Decimal("1949")),
    ]
    chosen = sm.select(groups, Decimal("10000"), 7, included={"Публикация"})
    assert set(chosen.selected) == {"Билеты", "Публикация"} and sum(chosen.allocation.values()) <= 10000
