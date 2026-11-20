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
    def __init__(self):
        self.messages = None

    def web_search(self, model, query, **kwargs):
        return SearchResult("Рейтинг 4.9 на Яндекс Картах", Usage(10, 20, 300))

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


def test_usage_cost_sums_parts():
    cost = research.usage_cost(Usage(10, 1, 5), Usage(20, 2, 0))
    assert (cost["input_tokens"], cost["output_tokens"], cost["tool_tokens"]) == (30, 3, 5)


def test_nothing_to_build_a_profile_from_is_a_clear_error():
    import pytest

    empty = research.Research(SiteSnapshot(url="https://x.ru/", blocked_by_robots=True), "  ", Usage())
    with pytest.raises(research.NothingFound, match="Проверьте адрес"):
        research.build_profile(empty, FakeLlm(), "pro")
