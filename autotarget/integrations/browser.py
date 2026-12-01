"""A real browser look at the pages ads lead to: does the page open, does Metrika actually send a hit, can a visitor
on a phone see how to contact the business. Facts only; judging them is `pipeline.site_check`.

Chromium through Playwright: the system one in Docker (`BROWSER_EXECUTABLE`), Playwright's own in development.
Requests to private addresses are aborted, so an owner's «site» cannot reach our own services (SSRF).
"""

import ipaddress
import re
import socket
from dataclasses import dataclass, field
from functools import lru_cache
from urllib.parse import urlparse

MOBILE = {"width": 390, "height": 844}
DESKTOP = {"width": 1366, "height": 800}
MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"
)
OPEN_TIMEOUT_MS = 25_000
SETTLE_MS = 2_500  # Metrika sends its first hit a moment after load
METRIKA_HIT = re.compile(r"^https://mc\.yandex\.(?:ru|com|by|kz|uz|com\.tr)/(?:watch|webvisor|clmap)/(\d+)")
HTML_COUNTER = re.compile(r"""ym\(\s*(\d{5,})\s*,\s*['"]init['"]|mc\.yandex\.ru/watch/(\d{5,})""")
# the counter waits for «accept cookies»: a script of a non-JS type that a consent manager switches on later
CONSENT_GATED = re.compile(r"""<script[^>]*type=["']text/plain["'][^>]*>(?:(?!</script>)[\s\S]){0,4000}?\bym\(""", re.I)
BOT_WALL = re.compile(r"captcha|не робот|checking your browser|ddos-guard|access denied|доступ запрещ", re.I)

MESSENGERS = (
    'a[href*="wa.me"],a[href*="whatsapp"],a[href*="t.me/"],a[href*="telegram.me"],a[href*="viber:"],'
    'a[href*="vk.me/"],a[href*="max.ru/"]'
)
EXTRACT = r"""() => {
  const MESSENGERS = 'MESSENGERS_SELECTOR';
  const vh = innerHeight;
  const shown = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || s.visibility === 'hidden' || s.display === 'none') return false;
    return el.checkVisibility ? el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) : true;
  };
  const top = el => Math.round(el.getBoundingClientRect().top + scrollY);
  const items = sel => [...document.querySelectorAll(sel)].map(el => ({visible: shown(el), top: top(el)}));
  const forms = [...document.querySelectorAll('form')].filter(f =>
      f.querySelector('input[type=tel],input[type=email],input[type=text],input:not([type]),textarea'))
    .map(f => {
      const fields = [...f.querySelectorAll('input,textarea')]
        .filter(i => !['hidden', 'submit', 'button'].includes(i.type));
      return {visible: shown(f) && fields.some(shown), top: top(f)};
    });
  const text = (document.body && document.body.innerText) || '';
  return {
    phones: items('a[href^="tel:"]'),
    messengers: items(MESSENGERS),
    forms,
    plain_phones: (text.match(/(?:\+7|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}/g) || []).length,
    viewport_meta: !!document.querySelector('meta[name=viewport]'),
    overflow: document.documentElement.scrollWidth > innerWidth + 8,
    viewport_height: vh,
    text: text.slice(0, 1500),
    title: document.title || '',
    load_ms: Math.round((performance.getEntriesByType('navigation')[0] || {}).loadEventEnd || 0),
  };
}""".replace("MESSENGERS_SELECTOR", MESSENGERS)


@dataclass
class View:
    """What one viewport showed."""

    phones: list[dict] = field(default_factory=list)  # {visible, top}
    messengers: list[dict] = field(default_factory=list)
    forms: list[dict] = field(default_factory=list)
    plain_phones: int = 0  # phone numbers in the text, clickable or not
    viewport_meta: bool = True
    overflow: bool = False
    viewport_height: int = 0
    text: str = ""
    title: str = ""
    load_ms: int = 0


@dataclass
class PageProbe:
    url: str
    final_url: str = ""
    status: int | None = None
    error: str = ""  # did not open at all
    bot_wall: bool = False  # a captcha or anti-bot page: facts below are not the real page
    metrika_hits: list[int] = field(default_factory=list)  # counters that sent a hit
    html_counters: list[int] = field(default_factory=list)  # counters whose code is in the HTML
    consent_gated: bool = False  # Metrika starts only after the visitor accepts cookies
    mobile: View | None = None
    desktop: View | None = None
    screenshot: bytes = b""  # the first screen on a phone, JPEG

    @property
    def opened(self) -> bool:
        return not self.error and self.status is not None and self.status < 400 and not self.bot_wall


@lru_cache(maxsize=512)
def public_host(host: str) -> bool:
    """Every address the name resolves to is a public one."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)


def _allowed(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme in ("data", "blob", "about"):
        return True
    return parsed.scheme in ("http", "https") and bool(parsed.hostname) and public_host(parsed.hostname)


class Browser:
    """`with Browser() as b: b.probe(url)` — one Chromium for a batch of pages."""

    def __init__(self, executable: str = "", allow=_allowed):
        self.executable, self.allow = executable or None, allow

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            executable_path=self.executable, args=["--no-sandbox", "--disable-dev-shm-usage"]
        )
        return self

    def __exit__(self, *exc):
        self._browser.close()
        self._pw.stop()

    def probe(self, url: str) -> PageProbe:
        result = PageProbe(url=url)
        if not self.allow(url):
            result.error = "адрес недоступен из интернета"
            return result
        mobile = self._open(url, MOBILE, MOBILE_UA, result, shoot=True)
        if result.opened and mobile:
            self._open(url, DESKTOP, None, result, shoot=False)
        return result

    def _open(self, url: str, viewport: dict, user_agent: str | None, result: PageProbe, shoot: bool) -> View | None:
        from playwright.sync_api import Error as PlaywrightError

        context = self._browser.new_context(
            viewport=viewport, user_agent=user_agent, is_mobile=user_agent is not None, locale="ru-RU"
        )
        hits: set[int] = set()

        def route(r):
            if m := METRIKA_HIT.match(r.request.url):  # seen here too: an aborted request fires no event
                hits.add(int(m.group(1)))
            if self.allow(r.request.url):
                r.continue_()
            else:
                r.abort()

        context.route("**/*", route)
        page = context.new_page()
        page.on("request", lambda req: (m := METRIKA_HIT.match(req.url)) and hits.add(int(m.group(1))))
        try:
            response = page.goto(url, wait_until="load", timeout=OPEN_TIMEOUT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=8_000)
            except PlaywrightError:
                pass  # chats and analytics keep the network busy: the page is there anyway
            page.wait_for_timeout(SETTLE_MS)
            data = page.evaluate(EXTRACT)
            view = View(**data)
            if user_agent:  # the mobile pass decides what the page is
                result.status = response.status if response else None
                result.final_url = page.url
                html = page.content()
                result.html_counters = sorted({int(a or b) for a, b in HTML_COUNTER.findall(html)})
                result.consent_gated = bool(CONSENT_GATED.search(html))
                result.bot_wall = bool(BOT_WALL.search(view.title + " " + view.text[:400])) and len(view.text) < 600
                result.mobile = view
                if shoot:
                    result.screenshot = page.screenshot(type="jpeg", quality=60)
            else:
                result.desktop = view
            result.metrika_hits = sorted(set(result.metrika_hits) | hits)
            return view
        except PlaywrightError as exc:
            if user_agent:
                result.error = _short(str(exc))
            return None
        finally:
            context.close()


def _short(error: str) -> str:
    if "ERR_NAME_NOT_RESOLVED" in error:
        return "такого адреса нет (домен не найден)"
    if "Timeout" in error:
        return "страница не загрузилась за 25 секунд"
    if "ERR_CONNECTION" in error or "ERR_ADDRESS" in error:
        return "сайт не отвечает"
    if "ERR_CERT" in error or "SSL" in error:
        return "ошибка сертификата HTTPS"
    return error.splitlines()[0][:200]
