"""Read a VK community into the same sources as an ordinary business site."""

import re
from urllib.parse import urljoin, urlsplit

import httpx
import lxml.html

from autotarget.core.http import ApiError, HttpClient

from .site_crawler import MAX_PAGE_BYTES, Page, SiteSnapshot

VK_HOSTS = {"vk.ru", "vk.com", "m.vk.com"}
FIELDS = "description,status,site,addresses,contacts,links,cover,city"
UNAVAILABLE = "Не удалось прочитать страницу ВКонтакте. Попробуйте позже."


def _web_url(value: str) -> str:
    parts = urlsplit(value)
    return value if parts.scheme in {"http", "https"} and parts.hostname and not parts.username else ""


def _photo(snapshot, url, page):
    if _web_url(url) and url not in snapshot.image_pages and len(snapshot.images) < 60:
        snapshot.images.append(url)
        snapshot.image_pages[url] = page


def _largest(images):
    best = max(images, key=lambda image: image.get("width", 0), default={})
    return best.get("url", "")


def _group(snapshot, group):
    site = group.get("site") or ""
    if site and "://" not in site and re.fullmatch(r"[\w.-]+\.[\w-]+(?:/\S*)?", site):
        site = "https://" + site
    snapshot.ad_url = _web_url(site) or snapshot.url
    lines = [group["name"], group.get("description"), group.get("status"), group.get("city", {}).get("title"), site]
    address = group.get("addresses", {}).get("main_address") or {}
    lines.extend([address.get("title"), address.get("address")])
    for contact in group.get("contacts", []):
        for field, values in (("phone", snapshot.phones), ("email", snapshot.emails)):
            if value := contact.get(field):
                values.append(value)
                lines.append(value)
        lines.append(contact.get("desc"))
    for link in group.get("links", []):
        lines.extend([link.get("name"), link.get("url")])
    snapshot.pages.append(Page(snapshot.url, group["name"], "\n".join(filter(None, lines))))
    _photo(snapshot, _largest(group.get("cover", {}).get("images", [])), snapshot.url)


def _posts(snapshot, owner, items):
    for post in items:
        url = urljoin(snapshot.url, f"/wall{owner}_{post['id']}")
        if text := post.get("text"):
            snapshot.pages.append(Page(url, "Запись сообщества", text))
        for obj in post.get("attachments", []):
            if obj.get("type") == "photo":
                _photo(snapshot, _largest(obj["photo"].get("sizes", [])), url)


def _products(snapshot, owner, items):
    for item in items:
        url = urljoin(snapshot.url, f"/market{owner}?w=product{owner}_{item['id']}")
        lines = [item["title"], item.get("description"), item.get("price", {}).get("text")]
        snapshot.pages.append(Page(url, item["title"], "\n".join(filter(None, lines))))
        for photo in item.get("photos", []):
            _photo(snapshot, _largest(photo.get("sizes", [])), url)
        _photo(snapshot, item.get("thumb_photo", ""), url)


def _html(http, snapshot):
    response = http.request("GET", snapshot.url, follow_redirects=True)
    if response.status_code != 200 or len(response.content) > MAX_PAGE_BYTES:
        raise ValueError(UNAVAILABLE)
    doc = lxml.html.fromstring(response.text)
    meta = {el.get("property"): el.get("content", "").strip() for el in doc.xpath("//meta[@property]")}
    title = meta.get("og:title", "")
    lines = [title, meta.get("og:description")]
    for el in doc.xpath(
        '//*[contains(concat(" ", normalize-space(@class), " "), " wall_post_text ") or '
        'contains(concat(" ", normalize-space(@class), " "), " pi_text ")]'
    ):
        lines.append(" ".join(el.itertext()).strip())
    text = "\n".join(filter(None, lines))
    if not text or (title.casefold() in {"вконтакте", "vk", "вход | вконтакте"} and not any(lines[2:])):
        raise ValueError(UNAVAILABLE)
    if not snapshot.pages or text != snapshot.pages[0].text:
        snapshot.pages.append(Page(snapshot.url, title, text))
    if image := meta.get("og:image"):
        _photo(snapshot, urljoin(snapshot.url, image), snapshot.url)
    site = doc.xpath(
        '//*[contains(@class, "group_info") or @itemtype="https://schema.org/Organization"]'
        '//*[@itemprop="url" and @href]/@href'
    )
    if snapshot.ad_url == snapshot.url and site and _web_url(site[0]) and urlsplit(site[0]).hostname not in VK_HOSTS:
        snapshot.ad_url = site[0]


def crawl_community(http: HttpClient, url: str, token: str) -> SiteSnapshot:
    parts = urlsplit(url)
    slug = parts.path.strip("/")
    if not re.fullmatch(r"[\w.-]+", slug):
        raise ValueError("Укажите ссылку на главную страницу сообщества ВКонтакте.")
    url = f"https://{parts.hostname}/{slug}"
    snapshot = SiteSnapshot(url=url, ad_url=url)

    def call(method, **params):
        body = http.json(
            "POST", f"https://api.vk.com/method/{method}", data={**params, "v": "5.199", "access_token": token}
        )
        return body["response"]

    failures = (ApiError, ValueError, KeyError, TypeError, IndexError, AttributeError)
    if token:
        try:
            group_id = re.sub(r"^(?:club|public|event)(?=\d+$)", "", slug)
            group = call("groups.getById", group_id=group_id, fields=FIELDS)["groups"][0]
            _group(snapshot, group)
            owner = -int(group["id"])
            partial = False
            for method, reader, params in (("wall.get", _posts, {}), ("market.get", _products, {"extended": 1})):
                try:
                    reader(snapshot, owner, call(method, owner_id=owner, count=20, **params)["items"])
                except failures:
                    partial = True
            if not partial:
                return snapshot
        except failures:
            pass
    try:
        _html(http, snapshot)
    except (*failures, lxml.etree.ParserError, httpx.TooManyRedirects):
        if not snapshot.pages:
            raise ValueError(UNAVAILABLE) from None
    return snapshot


def community_status(http: HttpClient, url: str, token: str) -> dict | None:
    """Is the community open to a visitor from an ad, and how can one reach it — through the API, not a browser:
    VK shows a robot a login wall. None — could not tell (no token, a personal page, the API failed)."""
    slug = urlsplit(url).path.strip("/")
    if not token or not re.fullmatch(r"[\w.-]+", slug):
        return None
    try:
        body = http.json(
            "POST",
            "https://api.vk.com/method/groups.getById",
            data={
                "group_id": re.sub(r"^(?:club|public|event)(?=\d+$)", "", slug),
                "fields": "contacts,links,site,addresses,can_message",
                "v": "5.199",
                "access_token": token,
            },
        )
        group = body["response"]["groups"][0]
    except (ApiError, KeyError, IndexError, TypeError, ValueError):
        return None
    return {
        "name": group.get("name", ""),
        "closed": int(group.get("is_closed") or 0),  # 0 open, 1 closed, 2 private
        "deactivated": group.get("deactivated", ""),  # «banned» / «deleted»
        "contacts": bool(
            group.get("contacts") or group.get("site") or (group.get("addresses") or {}).get("is_enabled")
        ),
        "can_message": group.get("can_message"),  # 1/0; absent for some tokens
    }
