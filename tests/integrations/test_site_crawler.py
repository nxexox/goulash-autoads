import httpx

from autotarget.integrations.site_crawler import SiteCrawler, _normalize, _rank

HOME = """<html><head><title>Салон НЕБО</title><meta property="og:image" content="/img/hall.jpg"></head><body>
<a href="/manikyur">Маникюр</a> <a href="/ceny/">Цены</a> <a href="/blog/post-1">Блог</a> <a href="/logo.png">x</a>
<a href="tel:+7 (343) 343-06-30">Позвонить</a> <a href="https://t.me/nebo_salon">Telegram</a>
<a href="https://n1139481.yclients.com/company/1">Записаться</a> <a href="mailto:hi@nebo.salon">Почта</a>
<img src="/img/work-1.jpg"><img src="/static/icon-phone.svg">
<p>Салон маникюра и педикюра в Екатеринбурге. Работаем каждый день с 9 до 21. Маникюр с покрытием от 1500 рублей.</p>
</body></html>"""
PAGE = "<html><head><title>{t}</title></head><body><article><h1>{t}</h1><p>{t}: {body}</p></article></body></html>"


def site(routes: dict[str, httpx.Response]):
    def handler(request: httpx.Request) -> httpx.Response:
        return routes.get(request.url.path, httpx.Response(404))

    return {"transport": httpx.MockTransport(handler), "sleep": lambda s: None}


def html(text: str) -> httpx.Response:
    return httpx.Response(200, text=text, headers={"content-type": "text/html; charset=utf-8"})


def page(title: str) -> httpx.Response:
    return html(PAGE.format(t=title, body="Подробное описание услуги с ценами и условиями записи. " * 5))


def test_crawl_collects_pages_and_contacts():
    snapshot = SiteCrawler(
        **site(
            {
                "/robots.txt": httpx.Response(200, text="User-agent: *\nDisallow: /blog/\n"),
                "/": html(HOME),
                "/manikyur": page("Маникюр"),
                "/ceny": page("Цены"),
                "/blog/post-1": page("Блог"),
            }
        )
    ).crawl("nebo.salon")

    urls = [p.url for p in snapshot.pages]
    assert urls[0] == "https://nebo.salon/"
    assert set(urls[1:]) == {"https://nebo.salon/manikyur", "https://nebo.salon/ceny"}  # /blog is disallowed
    assert snapshot.phones == ["+73433430630"]
    assert snapshot.messengers == ["https://t.me/nebo_salon"]
    assert snapshot.booking == ["https://n1139481.yclients.com/company/1"]
    assert snapshot.emails == ["hi@nebo.salon"]
    assert "https://nebo.salon/img/hall.jpg" in snapshot.images
    assert not any("icon" in i for i in snapshot.images)


def test_robots_disallow_all_stops_crawling():
    snapshot = SiteCrawler(**site({"/robots.txt": httpx.Response(200, text="User-agent: *\nDisallow: /\n")})).crawl(
        "https://closed.example/"
    )
    assert snapshot.blocked_by_robots and snapshot.pages == []


def test_city_section_and_price_pages_rank_first():
    ranked = _rank(
        "https://pilkinail.ru/ekb",
        {
            "https://pilkinail.ru/spb/ceny",
            "https://pilkinail.ru/ekb/o-nas",
            "https://pilkinail.ru/ekb/zhurnal/x",
            "https://pilkinail.ru/ekb/ceny/manikyur",
        },
    )
    assert ranked[:2] == ["https://pilkinail.ru/ekb/o-nas", "https://pilkinail.ru/ekb/ceny/manikyur"]
    assert ranked[-1] == "https://pilkinail.ru/spb/ceny"


def test_normalize():
    assert _normalize("nebo.salon") == "https://nebo.salon/"
    assert _normalize("https://x.ru/a/#top") == "https://x.ru/a"
