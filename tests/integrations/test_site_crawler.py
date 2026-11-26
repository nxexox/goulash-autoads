import httpx

from autotarget.integrations.site_crawler import (
    SiteCrawler,
    SiteSnapshot,
    _normalize,
    _rank,
    home_text,
    is_junk,
    read_pages,
)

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


def test_home_page_keeps_the_footer_address_and_hours():
    body = "<article><h1>Салон</h1><p>" + "Маникюр и педикюр в центре города, опытные мастера. " * 8 + "</p></article>"
    footer = (
        "<footer><div>Наш адрес</div><div>ул. Малышева, 51</div>"
        "<div>Ежедневно 09:00–21:00</div><a>Вакансии</a></footer>"
    )
    text = home_text(f"<html><body><nav>Меню</nav>{body}{footer}</body></html>")
    assert "Маникюр и педикюр" in text
    assert "ул. Малышева, 51" in text and "Ежедневно 09:00–21:00" in text
    assert "Меню" not in text  # an uninformative header line is not kept


def test_junk_pages_are_not_crawled_but_promotions_are():
    assert is_junk("https://x.ru/politika-konfidencialnosti") and is_junk("https://x.ru/blog/kak-vybrat")
    assert not is_junk("https://x.ru/blog") and not is_junk("https://x.ru/zhurnal/akcii-noyabrya")
    assert _rank("https://x.ru/", {"https://x.ru/vakansii", "https://x.ru/ceny"}) == ["https://x.ru/ceny"]


def test_the_same_page_under_two_urls_is_kept_once():
    snapshot = SiteSnapshot(url="https://x.ru/")
    contact = PAGE.format(t="Контакты", body="Адрес и часы работы салона на карте. " * 5)
    read_pages(
        snapshot, {"https://x.ru/": HOME, "https://x.ru/contact": contact, "https://x.ru/contact/index.html": contact}
    )
    assert [p.url for p in snapshot.pages] == ["https://x.ru/", "https://x.ru/contact"]


def test_booking_deep_links_collapse_to_one_company_page():
    from autotarget.integrations.site_crawler import compact_links

    links = [f"https://n1.yclients.com/company/135272/personal/select-services?o=s{i}" for i in range(57)]
    links += ["https://dikidi.net/123?p=1", "https://dikidi.net/123?p=2", "https://a.b/zapis#x", "https://c.d/booking"]
    assert compact_links(links) == [
        "https://n1.yclients.com/company/135272",
        "https://dikidi.net/123",
        "https://a.b/zapis",
    ]
