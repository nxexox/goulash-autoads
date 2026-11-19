"""Business site crawler: robots.txt, sitemap, priority pages, readable text, contacts and photos. No JS rendering.

Contacts are taken from links (tel:, mailto:, messenger and booking URLs), not guessed by an LLM, so they are
facts with a source by construction.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import trafilatura

from autotarget.core.http import ApiError, HttpClient, RetryPolicy

USER_AGENT = "Mozilla/5.0 (compatible; AutoTargetBot/1.0; +https://autotarget.ru/bot)"
PAGE_RETRY = RetryPolicy(attempts=2, base_delay=1.0)
MAX_PAGE_BYTES = 3_000_000
SKIP_EXT = re.compile(r"\.(jpe?g|png|gif|webp|svg|pdf|docx?|xlsx?|zip|rar|mp4|mp3|css|js|ico|xml)$", re.I)
PRIORITY = re.compile(
    r"price|prais|cen[ay]|tsen|uslug|service|menu|katalog|catalog|contact|kontakt|about|o-nas|o-kompanii|"
    r"dostavk|delivery|raspisan|schedule|master|team|komand|otzyv|review|akci|promo",
    re.I,
)
MESSENGER = re.compile(r"(t\.me|telegram\.me|wa\.me|api\.whatsapp\.com|whatsapp\.com|vk\.com|vk\.ru|max\.ru)/", re.I)
BOOKING = re.compile(r"yclients\.com|dikidi\.|sonline\.|booking|zapis|record", re.I)
IMG_NOISE = re.compile(r"logo|icon|sprite|favicon|placeholder|pixel|counter|\.svg", re.I)


@dataclass(frozen=True)
class Page:
    url: str
    title: str
    text: str


@dataclass
class SiteSnapshot:
    url: str
    pages: list[Page] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    messengers: list[str] = field(default_factory=list)
    booking: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    blocked_by_robots: bool = False


class SiteCrawler:
    def __init__(self, *, max_pages: int = 30, **http_kwargs):
        self._max_pages = max_pages
        self._http = HttpClient("crawler", headers={"User-Agent": USER_AGENT}, **http_kwargs)

    def crawl(self, url: str) -> SiteSnapshot:
        start = _normalize(url)
        snapshot = SiteSnapshot(url=start)
        robots = self._robots(start)
        if not robots.can_fetch(USER_AGENT, start):
            snapshot.blocked_by_robots = True
            return snapshot

        home_html = self._get(start)
        if home_html is None:
            raise ApiError("crawler", f"site is unavailable: {start}", retryable=True)
        candidates = _links(start, home_html) | self._sitemap_urls(start, robots)
        queue = [start] + _rank(start, candidates - {start})[: self._max_pages - 1]

        htmls = {start: home_html}
        for page_url in queue[1:]:
            if robots.can_fetch(USER_AGENT, page_url) and (html := self._get(page_url)) is not None:
                htmls[page_url] = html
        for page_url, html in htmls.items():
            text = trafilatura.extract(html, include_tables=True, favor_recall=True) or ""
            if text.strip():
                snapshot.pages.append(Page(page_url, _title(html), text))
            _collect_contacts(snapshot, page_url, html)
        return snapshot

    def fetch_bytes(self, url: str) -> bytes | None:
        """Raw file (a photo); None when unavailable."""
        try:
            response = self._http.request("GET", url, retry=PAGE_RETRY, follow_redirects=True)
        except ApiError:
            return None
        return response.content if response.status_code == 200 else None

    def _get(self, url: str) -> str | None:
        try:
            response = self._http.request("GET", url, retry=PAGE_RETRY, follow_redirects=True)
        except ApiError:
            return None
        content_type = response.headers.get("content-type", "")
        if response.status_code != 200 or "html" not in content_type or len(response.content) > MAX_PAGE_BYTES:
            return None
        return response.text

    def _robots(self, start: str) -> RobotFileParser:
        parser = RobotFileParser()
        try:
            response = self._http.request("GET", urljoin(start, "/robots.txt"), retry=PAGE_RETRY)
            lines = response.text.splitlines() if response.status_code == 200 else []
        except ApiError:
            lines = []
        parser.parse(lines)  # no robots.txt means everything is allowed
        return parser

    def _sitemap_urls(self, start: str, robots: RobotFileParser) -> set[str]:
        sitemaps = robots.site_maps() or [urljoin(start, "/sitemap.xml")]
        urls: set[str] = set()
        for sitemap in sitemaps[:3]:
            xml = self._get_text(sitemap)
            locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml)
            if "<sitemapindex" in xml:  # an index of sitemaps: read a few children
                locs = [
                    loc
                    for child in locs[:3]
                    for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", self._get_text(child))
                ]
            urls.update(_normalize(loc) for loc in locs)
        return {u for u in urls if _same_site(start, u)}

    def _get_text(self, url: str) -> str:
        try:
            response = self._http.request("GET", url, retry=PAGE_RETRY, follow_redirects=True)
        except ApiError:
            return ""
        return response.text if response.status_code == 200 else ""


def _normalize(url: str) -> str:
    """One key per page: scheme added, fragment dropped, no trailing slash except the root."""
    url = url.strip()
    parts = urlparse(url if "://" in url else f"https://{url}")
    return parts._replace(path=parts.path.rstrip("/") or "/", fragment="").geturl()


def _same_site(start: str, url: str) -> bool:
    host = lambda u: urlparse(u).netloc.lower().removeprefix("www.")  # noqa: E731
    return host(url) == host(start)


def _links(base: str, html: str) -> set[str]:
    hrefs = {_normalize(urljoin(base, h)) for h in re.findall(r'href=["\']([^"\'#]+)', html)}
    return {h for h in hrefs if h.startswith("http") and _same_site(base, h) and not SKIP_EXT.search(h)}


def _rank(start: str, urls: set[str]) -> list[str]:
    """Pages about prices, services and contacts first; within a multi-city site, the start city section first."""
    prefix = urlparse(start).path.rstrip("/")

    def score(url: str) -> tuple:
        path = urlparse(url).path
        return (
            not (prefix and path.startswith(prefix)),
            not PRIORITY.search(path),
            path.count("/"),
            len(url),
        )

    return sorted((u for u in urls if not SKIP_EXT.search(u) and "?" not in u), key=score)


def _title(html: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    return re.sub(r"\s+", " ", match.group(1)).strip() if match else ""


def _collect_contacts(snapshot: SiteSnapshot, page_url: str, html: str) -> None:
    hrefs = re.findall(r'href=["\']([^"\']+)', html)
    for href in hrefs:
        if href.startswith("tel:"):
            _add(snapshot.phones, _phone(href[4:]))
        elif href.startswith("mailto:"):
            _add(snapshot.emails, href[7:].split("?")[0])
        elif MESSENGER.search(href):
            _add(snapshot.messengers, href)
        elif (
            BOOKING.search(href) and not SKIP_EXT.search(href) and not _same_site(snapshot.url, urljoin(page_url, href))
        ):
            _add(snapshot.booking, href)
    og = re.findall(r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)', html)
    srcs = re.findall(r'<img[^>]+(?:data-original|data-src|src)=["\']([^"\']+)', html)
    for src in og + srcs:
        absolute = urljoin(page_url, src)
        if absolute.startswith("http") and not IMG_NOISE.search(absolute) and len(snapshot.images) < 60:
            _add(snapshot.images, absolute)


def _phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits[0] in "78":
        return "+7" + digits[1:]
    return raw.strip()


def _add(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)
