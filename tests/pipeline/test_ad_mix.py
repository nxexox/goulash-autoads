from autotarget.integrations.llm import JsonResult, LlmError, Usage
from autotarget.pipeline import ad_mix, ads
from autotarget.pipeline.ad_mix import AdModels, Flat6, _Verdict

SERVICE = {"name": "маникюр", "price": "от 900 ₽"}
PROFILE = {
    "name": "НЕБО",
    "activity": {"text": "Маникюр и педикюр"},
    "city": {"text": "Екатеринбург"},
    "advantages": [{"text": "Стерилизация инструментов"}],
    "contacts": {"booking": ["https://yclients.com/x"], "messengers": [], "phones": []},
}
MODELS = AdModels("pro", "qwen", "check")


def flat(titles, texts):
    data = {f"title{i}": t for i, t in enumerate(titles, 1)} | {f"text{i}": t for i, t in enumerate(texts, 1)}
    return Flat6.model_validate(data)


GOOD = flat(
    [
        "Маникюр от 900 ₽",
        "Маникюр рядом с метро",
        "Стерильный маникюр",
        "Маникюр в салоне",
        "Запись на маникюр",
        "Салон маникюра",
    ],
    ["Запишитесь онлайн за минуту", "Приходите на маникюр", "Оставьте заявку на сайте"],
)
BAD_RULES = flat(["Лучший маникюр"] * 6, ["Приходите"] * 3)  # superlatives, one-word texts


class Llm:
    """The writer returns scripted ads; the checker marks scripted lines; the repair maps old → new lines."""

    def __init__(self, writers: dict[str, list], marked=(), lang=(), fixes: dict[str, str] | None = None):
        self.writers, self.marked, self.lang, self.fixes = writers, list(marked), list(lang), fixes or {}
        self.calls: list[str] = []

    def complete_json(self, model, messages, schema, temperature=0.0, **kw):
        self.calls.append(f"{model}:{schema.__name__}")
        if schema is Flat6:
            queue = self.writers[model]
            item = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(item, Exception):
                raise item
            return JsonResult(item, Usage(10, 5))
        text = messages[-1]["content"]
        if schema is ad_mix._Fixes:
            lines = [{"old": old, "new": new} for old, new in self.fixes.items() if old in text]
            return JsonResult(ad_mix._Fixes.model_validate({"lines": lines}), Usage(30, 10))
        assert schema is _Verdict
        listed = text.split("Объявление:")[-1]
        claims = [
            {"line": line, "claim": "x", "fact": "", "ok": False, "problem": "выдумка"}
            for line in self.marked
            if line in listed
        ]
        lang = [{"line": line, "problem": "падеж"} for line in self.lang if line in listed]
        return JsonResult(_Verdict.model_validate({"claims": claims, "ok": not claims, "lang": lang}), Usage(20, 5))


def test_clean_ad_is_checked_once_and_every_call_is_counted():
    llm = Llm({"pro": [GOOD]})
    result = ad_mix.write_ad(SERVICE, PROFILE, llm, MODELS, ["маникюр цена"])
    assert result.rules_ok and result.score == 5 and "Маникюр от 900 ₽" in result.titles
    assert len(result.titles) == 5 and len(result.texts) == 3
    assert llm.calls == ["pro:Flat6", "check:_Verdict"]  # one ad, one check, nothing to repair
    assert len(result.usage) == 2


def test_marked_line_is_rewritten_by_the_writer_and_checked_again():
    llm = Llm({"pro": [GOOD]}, marked=["Стерильный маникюр"], fixes={"Стерильный маникюр": "Маникюр со стерилизацией"})
    result = ad_mix.write_ad(SERVICE, PROFILE, llm, MODELS, [])
    assert "Стерильный маникюр" not in result.titles and "Маникюр со стерилизацией" in result.titles
    assert llm.calls == ["pro:Flat6", "check:_Verdict", "pro:_Fixes", "check:_Verdict"]
    assert result.score == 4 and any("переписана" in i for i in result.issues)


def test_rewritten_line_still_marked_is_dropped():
    llm = Llm(
        {"pro": [GOOD]},
        marked=["Стерильный маникюр", "Маникюр без боли"],
        fixes={"Стерильный маникюр": "Маникюр без боли"},
    )
    result = ad_mix.write_ad(SERVICE, PROFILE, llm, MODELS, [])
    assert "Стерильный маникюр" not in result.titles and "Маникюр без боли" not in result.titles


def test_language_notes_are_repaired_like_fact_notes():
    llm = Llm({"pro": [GOOD]}, lang=["Салон маникюра"])
    result = ad_mix.write_ad(SERVICE, PROFILE, llm, MODELS, [])
    assert "Салон маникюра" not in result.titles


def test_template_titles_go_to_repair_without_a_checker():
    same = flat(
        [
            "Маникюр в салоне. Запись онлайн",
            "Маникюр в салоне: цена от 900 ₽",
            "Маникюр в салоне — рядом с метро",
            "Стерильный маникюр",
            "Запись на маникюр",
            "Салон маникюра",
        ],
        ["Запишитесь онлайн за минуту", "Приходите на маникюр", "Оставьте заявку на сайте"],
    )
    assert list(ad_mix.template_titles(same.to_copy().titles)) == ["Маникюр в салоне — рядом с метро"]
    llm = Llm({"pro": [same]}, fixes={"Маникюр в салоне — рядом с метро": "Ногти в порядке рядом с метро"})
    result = ad_mix.write_ad(SERVICE, PROFILE, llm, AdModels("pro"), [])
    assert "Маникюр в салоне — рядом с метро" not in result.titles
    assert "Ногти в порядке рядом с метро" in result.titles


def test_queries_count_as_names_of_the_service_for_the_checker():
    facts = ad_mix.checked_facts(SERVICE, PROFILE, ["наращивание ногтей"])
    assert any("наращивание ногтей" in f for f in facts)


def test_fallback_writer_when_the_writer_gives_nothing():
    junk = flat(["Заголовки:"] * 6, ["Тексты:"] * 3)
    llm = Llm({"pro": [junk], "qwen": [GOOD]})
    result = ad_mix.write_ad(SERVICE, PROFILE, llm, MODELS, [])
    assert "Маникюр от 900 ₽" in result.titles and any(c.startswith("qwen:") for c in llm.calls)


def test_never_empty_and_survives_answers_off_the_schema():
    junk = flat(["Заголовки:"] * 6, ["Тексты:"] * 3)
    err = LlmError("llm", "off schema", retryable=True)
    result = ad_mix.write_ad(SERVICE, PROFILE, Llm({"pro": [err], "qwen": [junk]}), MODELS, [])
    assert result.titles[0] == "Маникюр от 900 ₽" and result.texts and result.score == 0


def test_rule_failure_gets_one_rewrite_with_reasons():
    llm = Llm({"qwen": [BAD_RULES, GOOD]})
    ad, usages = ad_mix.write_variant(SERVICE, PROFILE, [], llm, "qwen")
    assert ad.rules_ok and len(usages) == 2


def test_rules_numbers_filler_and_repeats():
    copy = ads.AdCopy(
        titles=["Запись и записи на сайте", "Маникюр за 500 ₽", "Комфортный маникюр здесь", "Маникюр в Екатеринбурге"],
        texts=["Запишитесь онлайн сегодня"],
    )
    titles, texts, problems = ad_mix.check(copy, SERVICE, PROFILE)
    assert titles == ["Маникюр в Екатеринбурге"] and texts == ["Запишитесь онлайн сегодня"]
    reasons = " ".join(problems)
    for expected in ["цены нет", "вода", "повторяется"]:
        assert expected in reasons


def test_city_case_is_fixed_by_code():
    assert ad_mix.fix_city_case("Маникюр в Казань", "Казань") == "Маникюр в Казани"
    assert ad_mix.fix_city_case("Ремонт в Санкт-Петербург", "Санкт-Петербург").startswith("Ремонт в Санкт-Петербурге")
    assert ad_mix.fix_city_case("Маникюр рядом", "") == "Маникюр рядом"
