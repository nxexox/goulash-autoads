from autotarget.integrations.llm import JsonResult, SearchResult, Usage
from autotarget.integrations.site_crawler import Page, SiteSnapshot
from autotarget.pipeline import research
from autotarget.pipeline.schemas import BusinessProfile

PROFILE = {
    "name": "НЕБО",
    "activity": {"text": "Маникюр и педикюр", "source": "https://nebo.salon/"},
    "services": [
        {"name": "Маникюр", "price": "от 900 ₽", "source": "https://nebo.salon/manikyur"},
        {"name": "Педикюр", "price": None, "source": "https://invented.example/"},
    ],
    "city": {"text": "Екатеринбург", "source": "web-search"},
    "address": None,
    "service_area": {"text": "В салоне", "source": None},
    "audience": [],
    "advantages": [],
    "not_offered": [{"text": "Выезд на дом", "source": None}],
    "suggested_goals": ["booking", "call"],
}


class FakeLlm:
    def __init__(self, *_args, **_kwargs):
        self.messages = None

    def web_search(self, model, query, **kwargs):
        return SearchResult("Екатеринбург, рейтинг 4.9 на Яндекс Картах", Usage(10, 20, 300))

    def complete_json(self, model, messages, schema):
        self.messages = messages
        return JsonResult(schema.model_validate(PROFILE), Usage(1000, 200))


class FakeCrawler:
    def crawl(self, url):
        return SiteSnapshot(
            url="https://nebo.salon/",
            pages=[Page("https://nebo.salon/", "НЕБО", "Маникюр"), Page("https://nebo.salon/manikyur", "", "От 900")],
            phones=["+73433430630"],
            booking=["https://yclients.com/x"],
            images=["https://nebo.salon/a.jpg"],
        )


def test_collect_and_build_profile():
    llm = FakeLlm()
    found = research.collect("nebo.salon", FakeCrawler(), llm, "flash")
    result = research.build_profile(found, llm, "pro")

    sources = llm.messages[1]["content"]
    assert "### https://nebo.salon/manikyur" in sources and "### web-search" in sources
    assert "телефон, онлайн-запись" in sources
    services = {s.name: s.source for s in result.profile.services}
    assert services == {"Маникюр": "https://nebo.salon/manikyur", "Педикюр": None}  # invented URL dropped
    assert result.profile.city.source == "web-search"


def test_profile_data_keeps_site_contacts_and_photos():
    found = research.Research(FakeCrawler().crawl(""), "", Usage())
    result = research.ProfileResult(BusinessProfile.model_validate(PROFILE), Usage(), "profile_v1")
    data = research.profile_data(result, found.snapshot)
    assert data["contacts"]["phones"] == ["+73433430630"] and data["photos"] == ["https://nebo.salon/a.jpg"]
    assert data["prompt"] == "profile_v1"


def test_sources_are_capped():
    pages = [Page(f"https://x.ru/{i}", "", "a" * 5000) for i in range(30)]
    text = research._sources_text(research.Research(SiteSnapshot(url="https://x.ru/", pages=pages), "", Usage()))
    assert len(text) < research.MAX_SOURCE_CHARS + 500


def sources(pages):
    return research._sources_text(research.Research(SiteSnapshot(url="https://x.ru/", pages=pages), "", Usage()))


def test_sections_come_first_with_a_larger_share():
    pages = [
        Page("https://x.ru/", "", "Главная"),
        Page("https://x.ru/services/big", "", "b" * 6000),  # a subpage of a section: the usual share
        Page("https://x.ru/blog-note", "", "n" * 100),
        Page("https://x.ru/ceny", "", "c" * 6000),  # a section: first after the home page, larger share
    ]
    text = sources(pages)
    assert text.index("https://x.ru/ceny") < text.index("https://x.ru/services/big") < text.index("blog-note")
    assert "c" * 6000 in text and "b" * 3600 not in text
    assert research._is_section("https://x.ru/contact/index.html") and not research._is_section("https://x.ru/")


def test_menus_repeated_across_pages_are_kept_once_but_prices_stay():
    menu = "Главная\nО нас\nКонтакты"
    pages = [Page(f"https://x.ru/{i}", "", f"{menu}\nУслуга {i}\nр.\nот 900") for i in range(5)]
    text = sources(pages)
    assert text.count("О нас") == 1 and text.count("Контакты") == 1
    assert text.count("от 900") == 5 and text.count("р.") == 5  # digits and short units next to their names


def test_usage_cost_sums_parts():
    cost = research.usage_cost(Usage(10, 1, 5), Usage(20, 2, 0))
    assert (cost["input_tokens"], cost["output_tokens"], cost["tool_tokens"]) == (30, 3, 5)


def test_nothing_to_build_a_profile_from_is_a_clear_error():
    import pytest

    empty = research.Research(SiteSnapshot(url="https://x.ru/", blocked_by_robots=True), "  ", Usage())
    with pytest.raises(research.NothingFound, match="Проверьте адрес"):
        research.build_profile(empty, FakeLlm(), "pro")


def test_the_directory_card_fills_an_address_the_model_left_empty():
    point = {
        "id": 1,
        "name": "Небо",
        "city": "Екатеринбург",
        "address": "улица Кузнецова, 2Б",
        "phone": "",
        "rubric": "Ногтевая студия",
        "url": "",
        "checked": True,
        "main": True,
    }
    found = research.Research(FakeCrawler().crawl(""), "", Usage(), [point])
    llm = FakeLlm()
    result = research.build_profile(found, llm, "qwen")
    assert "### yandex-business" in llm.messages[1]["content"]
    assert (result.profile.address.text, result.profile.address.source) == ("улица Кузнецова, 2Б", "yandex-business")


class GapLlm(FakeLlm):
    def __init__(self, items=None, fail=False):
        super().__init__()
        self.items, self.fail, self.calls = items or [], fail, 0

    def complete_json(self, model, messages, schema):
        self.calls += 1
        if schema is BusinessProfile:
            return super().complete_json(model, messages, schema)
        if self.fail:
            raise RuntimeError("boom")
        return JsonResult(schema.model_validate({"items": self.items}), Usage(500, 50))


def gap_profile(llm, gapfill=True):
    found = research.collect("nebo.salon", FakeCrawler(), llm, "flash")
    return research.build_profile(found, llm, "pro", gapfill)


def test_gapfill_adds_a_quoted_fact_with_its_page_as_source():
    llm = GapLlm([{"category": "hours", "text": "Работаем ежедневно 10–22", "quote": "МАНИКЮР"}])
    result = gap_profile(llm)
    added = [a for a in result.profile.advantages if a.text.startswith("Работаем")]
    assert [a.source for a in added] == ["https://nebo.salon/"]
    assert result.gap_added == 1 and result.usage.input_tokens == 1500 and result.usage.output_tokens == 250


def test_gapfill_quote_in_web_search_names_web_search_and_normalizes():
    llm = GapLlm([{"category": "proof", "text": "Рейтинг 4.9 на Картах", "quote": "рейтинг 4.9  на Яндекс картах"}])
    assert gap_profile(llm).profile.advantages[0].source == "web-search"


def test_gapfill_drops_an_invented_quote_and_duplicates():
    items = [
        {"category": "offer", "text": "Скидка 50%", "quote": "Скидка пятьдесят процентов всем"},
        {"category": "offer", "text": "Выезд на дом", "quote": "Маникюр"},
        {"category": "offer", "text": "выезд  на дом", "quote": "Маникюр"},  # duplicate of the one above
        {"category": "price", "text": "Маникюр", "quote": "Маникюр"},  # already a service
    ]
    result = gap_profile(GapLlm(items))
    assert [a.text for a in result.profile.advantages] == ["Выезд на дом"] and result.gap_added == 1


def test_gapfill_price_goes_to_services():
    result = gap_profile(GapLlm([{"category": "price", "text": "Гель-лак от 1 500 ₽", "quote": "От 900"}]))
    added = result.profile.services[-1]
    assert (added.name, added.price, added.source) == ("Гель-лак от 1 500 ₽", None, "https://nebo.salon/manikyur")


def test_gapfill_error_leaves_the_profile_as_is():
    result = gap_profile(GapLlm(fail=True))
    assert result.gap_added == 0 and result.profile.advantages == [] and result.usage == Usage(1000, 200)


def test_gapfill_off_makes_no_second_call():
    llm = GapLlm([{"category": "hours", "text": "x", "quote": "Маникюр"}])
    result = gap_profile(llm, gapfill=False)
    assert llm.calls == 1 and result.gap_added == 0


def test_price_left_in_the_service_name_moves_to_the_price_field():
    from autotarget.pipeline.research import split_price

    assert split_price({"name": "Вечерний макияж — 3 500 ₽ за 1 ч 15 мин", "price": None}) == {
        "name": "Вечерний макияж",
        "price": "3 500 ₽ за 1 ч 15 мин",
    }
    kept = {"name": "Маникюр (комбинированный, 4 руки)", "price": None}
    assert split_price(kept) == kept
    priced = {"name": "Педикюр — 2 000 ₽", "price": "от 1 800 ₽"}
    assert split_price(priced) == priced  # the field already has a price: nothing is moved


def test_a_schema_echo_instead_of_a_profile_is_asked_again_then_on_the_fallback_model():
    class Echo(FakeLlm):
        def __init__(self, bad):
            super().__init__()
            self.bad, self.models = bad, []

        def complete_json(self, model, messages, schema):
            self.models.append(model)
            if len(self.models) <= self.bad:
                return JsonResult(schema.model_validate({**PROFILE, "name": "business_profile", "services": []}),
                                  Usage(100, 10))  # fmt: skip
            return super().complete_json(model, messages, schema)

    found = research.Research(FakeCrawler().crawl(""), "", Usage(), [])
    llm = Echo(bad=1)
    assert research.build_profile(found, llm, "qwen", fallback="pro").profile.name == "НЕБО"
    assert llm.models == ["qwen", "qwen"]
    llm = Echo(bad=2)
    result = research.build_profile(found, llm, "qwen", fallback="pro")
    assert llm.models == ["qwen", "qwen", "pro"] and result.profile.services
    assert result.usage.input_tokens == 1200  # every try is counted
