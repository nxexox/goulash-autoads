"""Pipeline step 1 feasibility: robots + sitemap, main text, phones, messengers, prices and photos from a real site.

Usage: python -m scripts.probes.crawl [url]
"""

import re
import sys
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura

from ._common import dump, show

START = sys.argv[1] if len(sys.argv) > 1 else "https://pilkinail.ru/ekb"
UA = {"User-Agent": "Mozilla/5.0 (compatible; AutoTargetBot/0.1)"}
http = httpx.Client(timeout=30, follow_redirects=True, headers=UA)

root = f"{urlparse(START).scheme}://{urlparse(START).netloc}"
robots = http.get(f"{root}/robots.txt")
sitemaps = re.findall(r"(?im)^sitemap:\s*(\S+)", robots.text) or [f"{root}/sitemap.xml"]
urls: list[str] = []
for sm in sitemaps[:3]:
    try:
        urls += re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", http.get(sm).text)
    except httpx.HTTPError:
        pass

page = http.get(START)
html = page.text
text = trafilatura.extract(html, include_links=False, include_tables=True) or ""
links = {urljoin(START, h) for h in re.findall(r'href="([^"#]+)"', html)}
images = [urljoin(START, s) for s in re.findall(r'<img[^>]+src="([^"]+)"', html)]
og_image = re.findall(r'property="og:image"\s+content="([^"]+)"', html)

result = {
    "status": page.status_code,
    "final_url": str(page.url),
    "robots_has_disallow_all": bool(re.search(r"(?im)^disallow:\s*/\s*$", robots.text)),
    "sitemaps": sitemaps,
    "sitemap_urls": len(urls),
    "sitemap_sample": urls[:10],
    "html_kb": len(html) // 1024,
    "text_chars": len(text),
    "text_head": text[:800],
    "phones": sorted(set(re.findall(r"\+?[78][\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}", html)))[:5],
    "messengers": sorted({u for u in links if re.search(r"t\.me|wa\.me|whatsapp|vk\.com|max\.ru", u)})[:10],
    "booking": sorted({u for u in links if re.search(r"yclients|dikidi|n\d+\.yclients|booking", u)})[:5],
    "prices_found": re.findall(r"\d[\d\s]{1,6}\s?(?:₽|руб)", text)[:10],
    "images_total": len(images),
    "og_image": og_image,
    "js_heavy_guess": len(text) < 500,
}
dump("crawl", result)
show(f"crawl {START}", result, 4000)
