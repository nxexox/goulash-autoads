from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from autotarget.campaigns.tasks import _landing
from autotarget.integrations.site_crawler import SiteCrawler

FIXTURES = Path(__file__).parent / "fixtures" / "vk"


def reply(name):
    return httpx.Response(200, text=(FIXTURES / name).read_text())


@pytest.mark.parametrize("host", ["vk.ru", "vk.com", "m.vk.com"])
def test_vk_sources_and_landing(fake_api, host):
    api = fake_api(*map(reply, ["group.json", "wall.json", "market.json"]))
    url = f"https://{host}/club123"
    snap = SiteCrawler(vk_token="test", **api.kwargs).crawl(url)
    assert [r.url.path for r in api.requests] == ["/method/groups.getById", "/method/wall.get", "/method/market.get"]
    assert parse_qs(api.requests[0].content.decode())["group_id"] == ["123"]
    assert parse_qs(api.requests[1].content.decode())["owner_id"] == ["-123"]
    assert parse_qs(api.requests[1].content.decode())["count"] == ["20"]
    assert "Улица Мира, 1" in snap.pages[0].text and snap.phones == ["+7 000 000-00-00"]
    assert snap.pages[1].text == "Доставка по городу" and "900 ₽" in snap.pages[2].text
    assert snap.images == [f"https://images.example/{name}.jpg" for name in ["cover", "post", "item"]]
    assert list(snap.image_pages.values()) == [p.url for p in snap.pages]
    assert _landing({"source": snap.pages[2].url}, url, snap.ad_url) == "https://kovriki.example"


@pytest.mark.parametrize("token", ["", "expired"])
def test_html_with_or_without_api_error(fake_api, token):
    api = fake_api(
        *([httpx.Response(200, json={"error": {"error_code": 5}})] if token else []), reply("community.html")
    )
    url = "https://vk.ru/kovrikkomp"
    snap = SiteCrawler(vk_token=token, **api.kwargs).crawl(url)
    assert snap.pages[0].title == "Коврики"
    assert "Коврики на заказ" in snap.pages[0].text and "Доставка по городу" in snap.pages[0].text
    assert snap.images == ["https://images.example/cover.jpg"]
    assert _landing({"source": "https://vk.ru/wall-123_7"}, url, snap.ad_url) == url
    assert api.requests[-1].url == url and not api.requests[-1].content and not api.sleeps


def test_no_market(fake_api):
    api = fake_api(reply("group.json"), reply("wall.json"), httpx.Response(200, json={"response": {"items": []}}))
    assert len(SiteCrawler(vk_token="test", **api.kwargs).crawl("https://vk.ru/kovrikkomp").pages) == 2


def test_unavailable_without_retries(fake_api):
    api = fake_api(httpx.ConnectTimeout("timeout"), httpx.Response(503))
    with pytest.raises(ValueError, match="Попробуйте позже"):
        SiteCrawler(vk_token="test", **api.kwargs).crawl("https://vk.ru/kovrikkomp")
    assert len(api.requests) == 2 and not api.sleeps
