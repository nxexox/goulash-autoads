"""Steps 1–2 of the pipeline: collect sources about the business, then build its profile with the LLM.

Functions take clients as arguments and return plain results, so they are tested without network or Django
views; persistence of the results is the caller's job (see businesses/tasks.py).
"""

from dataclasses import asdict, dataclass
from urllib.parse import urlparse

from autotarget import prompts
from autotarget.integrations.llm import LlmClient, Usage
from autotarget.integrations.site_crawler import SiteCrawler, SiteSnapshot

from .schemas import BusinessProfile

PROFILE_PROMPT = "profile_v1"
MAX_PAGE_CHARS = 3_500
MAX_SOURCE_CHARS = 40_000  # ~10k tokens, leaves room in a 32k context for the schema and the answer
WEB_SEARCH_SOURCE = "web-search"


@dataclass(frozen=True)
class Research:
    snapshot: SiteSnapshot
    search_text: str
    search_usage: Usage


@dataclass(frozen=True)
class ProfileResult:
    profile: BusinessProfile
    usage: Usage
    prompt: str


def collect(site_url: str, crawler: SiteCrawler, llm: LlmClient, search_model: str) -> Research:
    snapshot = crawler.crawl(site_url)
    title = snapshot.pages[0].title if snapshot.pages else ""
    domain = urlparse(snapshot.url).netloc.removeprefix("www.")
    search = llm.web_search(
        search_model,
        f"{title} {domain}: адрес, район, часы работы, рейтинг и отзывы на Яндекс Картах и 2ГИС, цены. "
        "Ответь фактами со ссылками на источники.",
    )
    return Research(snapshot, search.text, search.usage)


class NothingFound(Exception):
    """Neither the site nor the web gave anything to build a profile from."""


def build_profile(research: Research, llm: LlmClient, model: str) -> ProfileResult:
    if not research.snapshot.pages and not research.search_text.strip():
        raise NothingFound("Сайт не открылся, и в интернете о нём ничего не нашлось. Проверьте адрес сайта.")
    sources = _sources_text(research)
    messages = [
        {"role": "system", "content": prompts.load(PROFILE_PROMPT)},
        {"role": "user", "content": sources},
    ]
    result = llm.complete_json(model, messages, BusinessProfile)
    return ProfileResult(_drop_unknown_sources(result.data, research), result.usage, PROFILE_PROMPT)


def profile_data(result: ProfileResult, snapshot: SiteSnapshot) -> dict:
    """What we store: the LLM profile plus contacts and photos taken from the site directly (facts by design)."""
    return {
        **result.profile.model_dump(),
        "contacts": {
            "phones": snapshot.phones,
            "emails": snapshot.emails,
            "messengers": snapshot.messengers,
            "booking": snapshot.booking,
        },
        "photos": snapshot.images,
        "prompt": result.prompt,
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
    parts, used = [], 0
    for page in research.snapshot.pages:
        chunk = f"### {page.url}\n{page.title}\n{page.text[:MAX_PAGE_CHARS]}"
        if used + len(chunk) > MAX_SOURCE_CHARS:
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
    if research.search_text:
        parts.append(f"### {WEB_SEARCH_SOURCE}\nПоиск в интернете о бизнесе\n{research.search_text[:6_000]}")
    return "\n\n".join(parts)


def _drop_unknown_sources(profile: BusinessProfile, research: Research) -> BusinessProfile:
    """A source the model invented is worse than none: it would hide an assumption from the owner."""
    known = {page.url for page in research.snapshot.pages} | {WEB_SEARCH_SOURCE}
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
