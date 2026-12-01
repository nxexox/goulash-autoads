from autotarget.integrations.llm import JsonResult, Usage
from autotarget.pipeline import ads
from autotarget.pipeline.ads import AdCopy

SERVICE = {"name": "маникюр", "price": "от 900 ₽"}
PROFILE = {
    "name": "НЕБО",
    "activity": {"text": "Маникюр и педикюр"},
    "city": {"text": "Екатеринбург"},
    "advantages": [{"text": "Стерилизация инструментов"}],
    "contacts": {"booking": ["https://yclients.com/x"], "messengers": ["https://t.me/nebo"], "phones": []},
}
GOOD = {
    "titles": ["Маникюр от 900 ₽", "Маникюр в Екатеринбурге"],
    "texts": ["Стерильные инструменты. Запишитесь онлайн"],
}


def test_clean_removes_markdown_labels_and_invisible_characters():
    assert ads.clean("Заголовок 1: маникюр от 900 ₽") == "Маникюр от 900 ₽"
    assert ads.clean("**Педикюр**  в салоне") == "Педикюр в салоне"
    assert ads.clean(". скидка 15%") == "Скидка 15%"
    assert ads.clean("Онлайн‑запись") == "Онлайн-запись"


def test_check_drops_lines_that_break_rules_and_explains_why():
    copy = AdCopy(
        titles=[
            "Маникюр от 900 ₽",
            "Лучший маникюр в городе",
            "Маникюр от 500 ₽",
            "Заголовки:",
            "Маникюр " + "о" * 60,
            "МАНИКЮР со скидкой",
        ],
        texts=["Звоните +7 343 343-06-30", "Стерильные инструменты. Запишитесь онлайн"],
    )
    titles, texts, problems = ads.check(copy, SERVICE, PROFILE)
    assert titles == ["Маникюр от 900 ₽"]
    assert texts == ["Стерильные инструменты. Запишитесь онлайн"]
    reasons = " ".join(problems)
    for expected in ["превосходная", "цены нет", "подпись", "длиннее 56", "заглавными", "телефон"]:
        assert expected in reasons


def test_missing_call_to_action_is_a_problem():
    _, _, problems = ads.check(
        AdCopy(titles=["Маникюр от 900 ₽"], texts=["Стерильные инструменты и уют"]), SERVICE, PROFILE
    )
    assert "призыва" in problems[-1]


def test_owner_may_use_any_price():
    assert ads.owner_violation("Маникюр от 700 ₽", ads.TITLE_MAX) == ""
    assert ads.owner_violation("Самый быстрый маникюр", ads.TITLE_MAX)


class ExtrasLlm:
    def complete_json(self, model, messages, schema, temperature=0.0):
        return JsonResult(
            schema.model_validate(
                {
                    "sitelinks": [
                        {"title": "Цены!", "description": "Маникюр от 900 ₽", "url": "https://nebo.salon/ceny"},
                        {"title": "Выдумка", "description": "x", "url": "https://nebo.salon/invented"},
                    ],
                    "callouts": [
                        "комфортная атмосфера",
                        "Онлайн‑запись",
                        "Самые низкие цены",
                        "Очень длинное уточнение тут",
                    ],
                }
            ),
            Usage(),
        )


def test_extras_keep_real_pages_and_short_true_callouts():
    extras, _ = ads.write_extras(PROFILE, [("https://nebo.salon/ceny", "Цены")], ExtrasLlm(), "flash")
    assert [(s.title, s.url) for s in extras.sitelinks] == [("Цены", "https://nebo.salon/ceny")]
    assert extras.callouts == ["Комфортная атмосфера", "Онлайн-запись", "Пишите в Telegram"]


def test_online_service_calls_to_action_count_and_fallback_avoids_wrong_case():
    copy = AdCopy(titles=["Донаты на стрим в Telegram"], texts=["Приём донатов в Telegram. Попробуйте бесплатно"])
    _, _, problems = ads.check(copy, {"name": "донаты"}, {})
    assert "ни в одном тексте нет призыва к действию" not in problems
    titles, texts = ads.fallback({"name": "маникюр"}, {"name": "НЕБО", "city": {"text": "Казань"}})
    assert "в Казань" not in " ".join(titles + texts)
    assert ads.clean("Маникюр | от 900 ₽") == "Маникюр от 900 ₽"


def test_rewriting_extras_asks_for_other_variants_than_the_current():
    class Seen(ExtrasLlm):
        def complete_json(self, model, messages, schema, temperature=0.0):
            self.prompt = getattr(self, "prompt", None) or messages[-1]["content"]  # the first request
            return super().complete_json(model, messages, schema, temperature)

    llm = Seen()
    before = ads.Extras(sitelinks=[ads.Sitelink(title="Цены", description="", url="https://nebo.salon/ceny")],
                        callouts=["Онлайн-запись"])  # fmt: skip
    ads.write_extras(PROFILE, [("https://nebo.salon/ceny", "Цены")], llm, "flash", before=before)
    assert "предложи ДРУГИЕ" in llm.prompt and "уточнение: Онлайн-запись" in llm.prompt
