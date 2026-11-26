"""Round 3: facts scoped to the service (eval/data/fact_scopes.json), the buyer named, Pro writer, no LLM judge
(it did not catch defects), the city case fixed by code (pymorphy3) instead of rejecting the line, one rewrite
only when a rule fails."""

import re

import pymorphy3
from common import DATA, load

from autotarget import prompts
from autotarget.integrations.llm import JsonResult
from autotarget.pipeline import ads
from variants import ads_v3

PROMPT = "ads_v4"


class Flat(ads.BaseModel):
    """Pro fills separate string fields reliably; with two lists it often dumps everything into one or leaves it
    empty (dev set: 12 of 21 ads fell to the template)."""

    title1: str
    title2: str
    title3: str
    title4: str
    title5: str
    text1: str
    text2: str
    text3: str

    def to_copy(self) -> ads.AdCopy:
        d = self.model_dump()
        return ads.AdCopy(titles=[d[f"title{i}"] for i in range(1, 6)], texts=[d[f"text{i}"] for i in range(1, 4)])


SCOPES = load(DATA / "fact_scopes.json")
morph = pymorphy3.MorphAnalyzer()


def scoped_advantages(business: str, service: str, profile: dict) -> tuple[list[str], list[str]]:
    """(facts of this service, facts of the business as a whole)."""
    scope = SCOPES.get(business, {})
    own, general = [], []
    for a in profile.get("advantages") or []:
        text = a.get("text")
        rule = scope.get(text, "all")
        if rule == "none" or not text:
            continue
        (general if rule == "all" else own if service in rule else []).append(text)
    return own, general


def facts(task: dict, profile: dict) -> list[str]:
    s = task["service"]
    own, general = scoped_advantages(task["business"], s["name"], profile)
    out = [f"Услуга: {s['name']}" + (f", цена {s['price']}" if s.get("price") else " (цена не указана)")]
    for key, label in (("city", "Город"), ("address", "Адрес"), ("service_area", "Как работает")):
        text = (profile.get(key) or {}).get("text")
        if text:
            out.append(f"{label}: {text}")
    out += [f"Об этой услуге: {t}" for t in own] + [f"О бизнесе в целом: {t}" for t in general]
    return out


def task_text(task: dict, profile: dict) -> str:
    audience = "; ".join(a["text"] for a in profile.get("audience") or [] if a.get("text")) or "не указаны"
    queries = ", ".join(task["queries"][:5]) or task["service"]["name"]
    fact_lines = "\n".join(f"- {f}" for f in facts(task, profile))
    return (
        f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}\n"
        f"Клиенты: {audience}\nКак работает с клиентом: {ads_v3.mode(profile)}\n\nФакты:\n{fact_lines}\n\n"
        f"Главные запросы группы: {queries}"
    )


def fix_city_case(line: str, city: str) -> str:
    """«в Казань» → «в Казани»: the preposition wants the locative; the model often leaves the nominative."""
    if not city:
        return line
    parsed = morph.parse(city)[0]
    loct = parsed.inflect({"loct"})
    if not loct or loct.word == city.lower():
        return line
    form = "-".join(  # keep each part's capital: «Санкт-Петербурге», «Ростове-на-Дону»
        part[:1].upper() + part[1:] if orig[:1].isupper() else part
        for part, orig in zip(loct.word.split("-"), city.split("-"), strict=False)
    )
    return re.sub(rf"\b([вВ]о?) {re.escape(city)}\b", rf"\1 {form}", line)


def write(task: dict, profile: dict, llm, writer: str, judge: str):
    service = task["service"]
    brief = task_text(task, profile)
    city = ((profile.get("city") or {}).get("text") or "").strip()
    messages = [{"role": "system", "content": prompts.load(PROMPT)}, {"role": "user", "content": brief}]
    usages, best = [], None
    fact_task = {**task, "_facts": facts(task, profile)}
    for _ in range(2):  # the first try and one rewrite when a rule fails
        try:
            flat = llm.complete_json(writer, messages, Flat, temperature=0.5)
        except ads.LlmError:
            continue
        copy = JsonResult(flat.data.to_copy(), flat.usage)
        usages += [copy.usage, ads.Usage(0, 0)]  # writer/judge alternation for pricing; no judge here
        copy.data.titles = [fix_city_case(t, city) for t in copy.data.titles]
        copy.data.texts = [fix_city_case(t, city) for t in copy.data.texts]
        titles, texts, problems = check(copy.data, service, profile, fact_task)
        cand = ads.AdResult(titles, texts, 5 if not problems else 0, problems)
        cand.rules_ok = not problems
        if best is None or ads._rank(cand) > ads._rank(best):  # noqa: SLF001
            best = cand
        if not problems:
            break
        messages = messages + [
            {"role": "assistant", "content": copy.data.model_dump_json()},
            {"role": "user", "content": "Исправь объявление. Замечания:\n- " + "\n- ".join(problems)},
        ]
    if best is None:
        best = ads.AdResult([], [], 0)
    if not best.titles or not best.texts:
        best.titles, best.texts = ads.fallback(service, profile)
    best.usage = usages
    return best


def check(copy, service, profile, task):
    """v3 rules, but numbers are checked against this service's scoped facts."""
    original = ads_v3.facts
    ads_v3.facts = lambda t, p: task["_facts"]
    try:
        return ads_v3.check(copy, service, profile, task)
    finally:
        ads_v3.facts = original
