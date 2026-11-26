"""Profile sources v2: what the profile model reads, built smarter than research._sources_text.

- junk pages (policies, FAQ, blog, vacancies, cart…) are dropped;
- boilerplate (a line on 40%+ of pages: menus, footers) is kept once, on its first page;
- the home page first, then prices / services / contacts / about; key pages get a larger share of the budget;
- the same 40k cap as production, so cost does not grow.
"""

import re
from collections import Counter

from autotarget.integrations.site_crawler import SiteSnapshot
from autotarget.pipeline import research

JUNK = re.compile(  # never useful for a profile
    r"polit|privacy|konfid|soglas|agree|oferta|cookie|personal|terms|vakans|rabota|career|/job|thanks|spasibo|"
    r"login|cart|korzin|search|/tag",
    re.I,
)
ARTICLE = re.compile(r"/(faq|vopros\w*|blog|zhurnal|stat[iy]\w*|articles?|news|novost\w*)/[^/]+", re.I)  # one article
PROMO = re.compile(r"akci|promo|skidk|sale", re.I)


def is_junk(url: str) -> bool:
    return not PROMO.search(url) and bool(JUNK.search(url) or ARTICLE.search(url))


KEY = re.compile(
    r"price|prais|cen[ay]|tsen|uslug|service|menu|contact|kontakt|about|o-nas|o-kompanii|dostavk|delivery", re.I
)
KEY_CAP, OTHER_CAP = 7_000, 3_500


def _boilerplate(pages) -> set[str]:
    counts = Counter(line.strip() for p in pages for line in set(p.text.splitlines()) if line.strip())
    floor = max(3, 0.4 * len(pages))  # menus and footers are on most pages; a dish on 3 cards is content
    return {line for line, n in counts.items() if n >= floor}


def page_order(snapshot: SiteSnapshot):
    pages = [p for i, p in enumerate(snapshot.pages) if i == 0 or not is_junk(p.url)]
    home, rest = pages[:1], pages[1:]
    rest.sort(key=lambda p: not KEY.search(p.url))  # stable: crawler order inside each group
    return home + rest


def sources_text(snapshot: SiteSnapshot, search_text: str) -> str:
    pages = page_order(snapshot)
    repeated, seen = _boilerplate(snapshot.pages), set()
    parts, used = [], 0
    for i, page in enumerate(pages):
        lines = []
        for line in page.text.splitlines():
            s = line.strip()
            if not s or (s in repeated and s in seen and len(s) > 3 and not re.search(r"\d", s)):
                continue
            seen.add(s)
            lines.append(line)
        cap = KEY_CAP if i == 0 or KEY.search(page.url) else OTHER_CAP
        chunk = f"### {page.url}\n{page.title}\n{'\n'.join(lines)[:cap]}"
        if used + len(chunk) > research.MAX_SOURCE_CHARS:
            chunk = chunk[: research.MAX_SOURCE_CHARS - used]
            if len(chunk) < 500:
                break
        parts.append(chunk)
        used += len(chunk)
    found = [
        name
        for name, present in [
            ("телефон", snapshot.phones),
            ("онлайн-запись", snapshot.booking),
            ("мессенджеры", snapshot.messengers),
            ("e-mail", snapshot.emails),
        ]
        if present
    ]
    parts.append(f"### На сайте найдены способы связи\n{', '.join(found) or 'не найдены'}")
    if search_text:
        parts.append(f"### {research.WEB_SEARCH_SOURCE}\nПоиск в интернете о бизнесе\n{search_text[:6_000]}")
    return "\n\n".join(parts)
