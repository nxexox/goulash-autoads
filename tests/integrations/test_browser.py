"""The browser probe on local pages: a real Chromium, no internet (Metrika's hit is aborted but still seen)."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("playwright")
from autotarget.integrations.browser import Browser  # noqa: E402

VIEWPORT = '<meta name="viewport" content="width=device-width">'
PAGES = {
    "/ok": f"""<html><head>{VIEWPORT}<title>Салон</title></head><body>
        <a href="tel:+79990000000">Позвонить</a>
        <form style="display:none"><input type="tel"></form>
        <script>window.ym = function () {{}}; ym(12345678, "init"); new Image().src = "https://mc.yandex.ru/watch/12345678?x=1";</script></body></html>""",
    "/below": f"""<html><head>{VIEWPORT}</head><body><div style="height:3000px">Маникюр</div>
        <a href="https://wa.me/79990000000">WhatsApp</a> +7 999 000-00-00</body></html>""",
    "/consent": """<html><body><script type="text/plain" data-consent="analytics">
        for (var j = 0; j < 1; j++) {}; ym(12345678, "init", {});</script></body></html>""",
    "/wide": '<html><body><div style="width:2000px">Широкая страница</div></body></html>',
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/redir":
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{self.server.server_port}/ok")
            self.end_headers()
            return
        body = PAGES.get(self.path)
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((body or "нет такой страницы").encode())

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    local = lambda url: url.startswith(("http://127.0.0.1", "http://localhost", "data:", "about:"))  # noqa: E731
    try:
        with Browser(allow=local) as b:
            yield b
    except Exception as exc:  # no Chromium on this machine
        pytest.skip(f"no browser: {exc}")


def test_metrika_hit_contacts_and_hidden_form(site, browser):
    p = browser.probe(f"{site}/ok")
    assert p.opened and p.status == 200
    assert p.metrika_hits == [12345678] and p.html_counters == [12345678]
    assert p.mobile.phones[0]["visible"] and p.mobile.phones[0]["top"] < p.mobile.viewport_height
    assert p.mobile.forms == [{"visible": False, "top": 0}] or not p.mobile.forms[0]["visible"]
    assert p.screenshot[:2] == b"\xff\xd8"  # a JPEG of the first screen


def test_contacts_below_the_fold_and_a_plain_number(site, browser):
    p = browser.probe(f"{site}/below")
    assert p.mobile.messengers[0]["top"] > p.mobile.viewport_height
    assert p.mobile.plain_phones == 1 and not p.mobile.phones and not p.metrika_hits


def test_metrika_waiting_for_cookie_consent(site, browser):
    p = browser.probe(f"{site}/consent")
    assert p.consent_gated and p.html_counters == [12345678] and not p.metrika_hits


def test_not_found_redirect_and_no_mobile_layout(site, browser):
    assert browser.probe(f"{site}/nope").status == 404
    assert "localhost" in browser.probe(f"{site}/redir").final_url
    wide = browser.probe(f"{site}/wide")
    assert not wide.mobile.viewport_meta


def test_private_addresses_are_never_opened():
    b = Browser()  # the default guard answers before a browser is needed
    assert b.probe("http://127.0.0.1:1/").error == "адрес недоступен из интернета"
    assert b.probe("http://10.0.0.1/").error and b.probe("file:///etc/passwd").error
