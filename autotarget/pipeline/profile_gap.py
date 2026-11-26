"""Profile, second pass «what is missing» (docs/EVAL.md §6.2): a call lists facts an ad needs that the profile lost,
each with a verbatim quote; the code keeps a fact only if its quote is in the sources. Never fails the profile."""

import json
import logging
import re

from pydantic import BaseModel

from autotarget import prompts
from autotarget.integrations.llm import LlmClient, Usage

from .schemas import BusinessProfile

PROMPT = "profile_gap_v1"
MIN_QUOTE = 5
SHOWN = ("name", "activity", "services", "city", "address", "service_area", "advantages")
HEADING = re.compile(r"^### (https?://\S+|web-search)\s*$", re.M)  # pages and the web search; not «На сайте найдены…»
log = logging.getLogger(__name__)


class Item(BaseModel):
    category: str
    text: str
    quote: str


class Items(BaseModel):
    items: list[Item]


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s.lower().replace("ё", "е"))


def fill(profile: BusinessProfile, sources: str, llm: LlmClient, model: str) -> tuple[BusinessProfile, Usage, int]:
    """The profile with the facts the second pass found, the usage of the call, and how many facts were added."""
    shown = {k: v for k, v in profile.model_dump().items() if k in SHOWN}
    user = f"Профиль:\n{json.dumps(shown, ensure_ascii=False)}\n\nТексты сайта:\n{sources}"
    try:
        result = llm.complete_json(
            model, [{"role": "system", "content": prompts.load(PROMPT)}, {"role": "user", "content": user}], Items
        )
    except Exception:  # the pass is a bonus: the profile stays as it is
        log.warning("profile gap pass failed", exc_info=True)
        return profile, Usage(), 0
    blocks = _blocks(sources)
    data = profile.model_dump()
    known = {norm(f["text"]) for f in data["advantages"]} | {norm(s["name"]) for s in data["services"]}
    added = 0
    for item in result.data.items:
        quote, key = norm(item.quote), norm(item.text)
        if len(item.quote.strip()) < MIN_QUOTE or not key or key in known:
            continue
        source = next((url for url, text in blocks if quote in norm(text)), None)
        if source is None:
            continue
        known.add(key)
        added += 1
        if item.category == "price":
            data["services"].append({"name": item.text, "price": None, "source": source})
        else:
            data["advantages"].append({"text": item.text, "source": source})
    return BusinessProfile.model_validate(data), result.usage, added


def _blocks(sources: str) -> list[tuple[str, str]]:
    """(source, text) per `### <URL>` block; pages first, so a quote found on a page names the page."""
    marks = list(HEADING.finditer(sources))
    return [
        (m.group(1), sources[m.end() : marks[i + 1].start() if i + 1 < len(marks) else len(sources)])
        for i, m in enumerate(marks)
    ]
