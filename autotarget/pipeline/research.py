"""Steps 1–2 of the pipeline: collect sources about the business, then build its profile with the LLM.

Functions take clients as arguments and return plain results, so they are tested without network or Django
views; persistence of the results is the caller's job (see businesses/tasks.py).
"""

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from urllib.parse import urlparse

from autotarget import prompts
from autotarget.integrations.direct.client import DirectClient
from autotarget.integrations.llm import JsonResult, LlmClient, Usage
from autotarget.integrations.site_crawler import Page, SiteCrawler, SiteSnapshot, compact_links

from . import fact_check, organizations, profile_gap
from .schemas import BusinessProfile

PROFILE_PROMPT = "profile_v1"
MAX_PAGE_CHARS = 3_500
MAX_KEY_PAGE_CHARS = 7_000  # the home page and section pages (prices, services, contacts, about)
MAX_SOURCE_CHARS = 40_000  # ~10k tokens, leaves room in a 32k context for the schema and the answer
WEB_SEARCH_SOURCE = "web-search"
SECTION = re.compile(  # the last path segment names a key section: /ceny, /services, /contacts (not /services/x)
    r"price|prais|cen[ay]|tsen|uslug|service|menu|contact|kontakt|about|o-nas|o-kompanii|dostavk|delivery", re.I
)
BOILERPLATE_SHARE = 0.4  # a line on 40%+ of pages is a menu or a footer


@dataclass(frozen=True)
class Research:
    snapshot: SiteSnapshot
    search_text: str
    search_usage: Usage
    organizations: list[dict] = field(default_factory=list)  # points in the Yandex directory (organizations.py)


@dataclass(frozen=True)
class ProfileResult:
    profile: BusinessProfile
    usage: Usage
    prompt: str
    checks: list[str] = field(default_factory=list)  # what the code fact check removed or marked
    gap_added: int = 0  # facts added by the second pass (debug only)


def collect(
    site_url: str, crawler: SiteCrawler, llm: LlmClient, search_model: str, direct: DirectClient | None = None
) -> Research:
    snapshot = crawler.crawl(site_url)
    points = []
    if direct is not None:  # the advertiser's Direct account: its cards in the Yandex directory by the site URL
        start = f"{snapshot.pages[0].title} {snapshot.pages[0].text}" if snapshot.pages else ""
        site_text = " ".join(f"{p.title} {p.text}" for p in snapshot.pages)
        points = organizations.choose(
            organizations.find(direct, snapshot.url, ad_url=snapshot.ad_url), start, site_text
        )
    title = snapshot.pages[0].title if snapshot.pages else ""
    domain = urlparse(snapshot.url).netloc.removeprefix("www.")
    search = llm.web_search(
        search_model,
        f"{title} {domain}: адрес, район, часы работы, рейтинг и отзывы на Яндекс Картах и 2ГИС, цены. "
        "Ответь фактами со ссылками на источники.",
    )
    return Research(snapshot, search.text, search.usage, points)


class NothingFound(Exception):
    """Neither the site nor the web gave anything to build a profile from."""


def broken_profile(profile: BusinessProfile) -> bool:
    """The model echoed the schema («business_profile») or found no services: not a profile of the business.
    Seen on potalonu.com (01.12.2026): a site whose pages are mostly a cookie banner."""
    name = (profile.name or "").strip()
    return not profile.services or not name or bool(re.fullmatch(r"[a-z_]+", name))


def build_profile(
    research: Research, llm: LlmClient, model: str, gapfill: bool = False, fallback: str = ""
) -> ProfileResult:
    """`fallback` — a second model when the first twice returns no profile of the business (`broken_profile`)."""
    if not research.snapshot.pages and not research.search_text.strip():
        raise NothingFound("Сайт не открылся, и в интернете о нём ничего не нашлось. Проверьте адрес сайта.")
    sources = _sources_text(research)
    messages = [
        {"role": "system", "content": prompts.load(PROFILE_PROMPT)},
        {"role": "user", "content": sources},
    ]
    result = llm.complete_json(model, messages, BusinessProfile)
    usage = result.usage
    for again in (model, fallback):
        if not again or not broken_profile(result.data):
            break
        retry = llm.complete_json(again, messages, BusinessProfile)
        usage = Usage(
            usage.input_tokens + retry.usage.input_tokens,
            usage.output_tokens + retry.usage.output_tokens,
            usage.tool_tokens + retry.usage.tool_tokens,
        )
        result = JsonResult(retry.data, usage)
    profile, checks = fact_check.check(_drop_unknown_sources(result.data, research), sources)
    added = 0
    if gapfill:
        profile, gap_usage, added = profile_gap.fill(profile, sources, llm, model)
        usage = Usage(
            usage.input_tokens + gap_usage.input_tokens,
            usage.output_tokens + gap_usage.output_tokens,
            usage.tool_tokens + gap_usage.tool_tokens,
        )
    profile = _fill_from_card(profile, organizations.main_point(research.organizations))
    return ProfileResult(profile, usage, PROFILE_PROMPT, checks, added)


# «Вечерний макияж — 3 500 ₽ за 1 ч 15 мин»: the model left the price in the name; the price field is what ads use
PRICE_IN_NAME = re.compile(
    r"^(?P<name>.{3,}?)\s*[—–:-]\s*(?P<price>(?:от\s*|до\s*)?\d[\d\s]*(?:[.,]\d+)?\s?(?:₽|руб).*)$", re.I
)


def split_price(service: dict) -> dict:
    """Moves a price written into the service name to its own field (only when the field is empty)."""
    if not isinstance(service, dict) or service.get("price"):
        return service
    found = PRICE_IN_NAME.match((service.get("name") or "").strip())
    if not found:
        return service
    return {**service, "name": found["name"].strip(" .,"), "price": found["price"].strip(" .")}


def profile_data(result: ProfileResult, snapshot: SiteSnapshot, points: list[dict] | None = None) -> dict:
    """What we store: the LLM profile plus contacts and photos taken from the site directly (facts by design)."""
    data = result.profile.model_dump()
    return {
        **data,
        "services": [split_price(x) for x in data.get("services") or []],
        "contacts": {
            "phones": snapshot.phones,
            "emails": snapshot.emails,
            "messengers": snapshot.messengers,
            "booking": compact_links(snapshot.booking),
        },
        **({"ad_url": snapshot.ad_url} if snapshot.ad_url else {}),
        "photos": snapshot.images,
        "photo_pages": snapshot.image_pages,  # photo → its page: a service page's photo goes with that service
        "prompt": result.prompt,
        "checks": result.checks,
        "gap_added": result.gap_added,  # facts of the second pass «what is missing», for debugging
        "organizations": points or [],  # the owner checks which points to advertise on the profile screen
        "site_read": bool(snapshot.pages),  # False: robots.txt closed the site or it showed no text
        "blocked_by_robots": snapshot.blocked_by_robots,
    }


def usage_cost(*usages: Usage) -> dict:
    return {
        "input_tokens": sum(u.input_tokens for u in usages),
        "output_tokens": sum(u.output_tokens for u in usages),
        "tool_tokens": sum(u.tool_tokens for u in usages),
        "parts": [asdict(u) for u in usages],
    }


def _sources_text(research: Research) -> str:
    """What the profile model reads: the home page and key sections first with a larger share, menus and
    footers repeated across pages kept once; then the contacts found and the web search."""
    pages = _page_order(research.snapshot.pages)
    repeated, seen = _boilerplate(research.snapshot.pages), set()
    parts, used = [], 0
    for i, page in enumerate(pages):
        lines = []
        for line in page.text.splitlines():
            s = line.strip()
            # a repeated line with digits stays: it is a price or an address next to its name
            if not s or (s in repeated and s in seen and len(s) > 3 and not re.search(r"\d", s)):
                continue
            seen.add(s)
            lines.append(line)
        cap = MAX_KEY_PAGE_CHARS if i == 0 or _is_section(page.url) else MAX_PAGE_CHARS
        chunk = f"### {page.url}\n{page.title}\n{'\n'.join(lines)[:cap]}"
        if used + len(chunk) > MAX_SOURCE_CHARS:
            chunk = chunk[: MAX_SOURCE_CHARS - used]
            if len(chunk) < 500:
                break
        parts.append(chunk)
        used += len(chunk)
    contacts = research.snapshot
    found = [
        name
        for name, present in [
            ("телефон", contacts.phones),
            ("онлайн-запись", contacts.booking),
            ("мессенджеры", contacts.messengers),
            ("e-mail", contacts.emails),
        ]
        if present
    ]
    parts.append(f"### На сайте найдены способы связи\n{', '.join(found) or 'не найдены'}")
    if cards := organizations.sources_block(research.organizations):
        parts.append(cards)
    if research.search_text:
        parts.append(f"### {WEB_SEARCH_SOURCE}\nПоиск в интернете о бизнесе\n{research.search_text[:6_000]}")
    return "\n\n".join(parts)


def _page_order(pages: list[Page]) -> list[Page]:
    home, rest = pages[:1], pages[1:]
    return home + sorted(rest, key=lambda p: not _is_section(p.url))  # stable: crawler order inside each group


def _is_section(url: str) -> bool:
    segments = [s for s in urlparse(url).path.split("/") if s and not s.startswith("index.")]
    return bool(segments) and bool(SECTION.search(segments[-1]))


def _boilerplate(pages: list[Page]) -> set[str]:
    counts = Counter(line.strip() for p in pages for line in set(p.text.splitlines()) if line.strip())
    floor = max(3, BOILERPLATE_SHARE * len(pages))  # a dish on 3 cards is content, not a menu
    return {line for line, n in counts.items() if n >= floor}


def _fill_from_card(profile: BusinessProfile, point: dict | None) -> BusinessProfile:
    """An address or a city the model left empty comes from the main directory card (checked by Yandex)."""
    if point is None:
        return profile
    data = profile.model_dump()
    if not (data.get("address") or {}).get("text") and point["address"]:
        data["address"] = {"text": point["address"], "source": organizations.SOURCE}
    if not (data.get("city") or {}).get("text") and point["city"]:
        data["city"] = {"text": point["city"], "source": organizations.SOURCE}
    return BusinessProfile.model_validate(data)


def _drop_unknown_sources(profile: BusinessProfile, research: Research) -> BusinessProfile:
    """A source the model invented is worse than none: it would hide an assumption from the owner."""
    known = {page.url for page in research.snapshot.pages} | {WEB_SEARCH_SOURCE, organizations.SOURCE}
    data = profile.model_dump()

    def clean(node):
        if isinstance(node, dict):
            if "source" in node and node["source"] not in known:
                node["source"] = None
            for value in node.values():
                clean(value)
        elif isinstance(node, list):
            for item in node:
                clean(item)

    clean(data)
    return BusinessProfile.model_validate(data)
