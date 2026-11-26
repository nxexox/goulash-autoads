"""Step 7, the «v12» ad writer (docs/EVAL.md §5.3): one ad from YandexGPT Pro, checked, the marked lines rewritten.

1. Pro writes the ad (prompt `ads_v5`: the group's queries, a list of facts, the buyer named); code checks it
   (lengths, numbers only from the facts, filler, a repeated word, near-duplicate titles), the city case is fixed by
   pymorphy3, one rewrite when a rule fails.
2. Code marks titles built on one template (three and more starting with the same two words); Qwen marks lines with
   invented or distorted facts and language errors (the group's queries count as names of the service).
3. Pro rewrites only the marked lines with the reasons; a new line passes the code rules and one more check, a line
   still marked is dropped. Measured on the held-out set: as good as «v9 mix» (5 Qwen variants) at half the price.

An LLM only writes and checks; the rules and what stays in the ad are code.
"""

import re
from dataclasses import dataclass
from functools import cache

from pydantic import BaseModel

from autotarget import prompts
from autotarget.integrations.llm import LlmClient, LlmError, Usage
from autotarget.pipeline import ads, semantics

CHECK_PROMPT = "ad_check_v1"
REPAIR_PROMPT = "ad_repair_v1"
ATTEMPTS = 2  # the first try and one rewrite when a rule fails
TEMPLATE_HEAD = 2  # titles sharing their first two words count as one template
NUMBER = re.compile(r"\d[\d\s.,]*\d|\d")
# words that say nothing: the prompt asks to avoid them, the code rejects the line that still has one
FILLER = re.compile(
    r"\b(комфортн\w*|удобн\w*|качественн\w*|профессиональн\w*|с использованием|осуществля\w*|предоставля\w*)\b", re.I
)
STOP = {"для", "при", "без", "под", "над", "ваш", "вам", "вас", "наш", "нас", "это", "или", "все", "как"}


@dataclass(frozen=True)
class AdModels:
    writer: str  # writes the ad and rewrites the marked lines
    fallback: str = ""  # writes the ad when the writer gave nothing usable; empty — a template then
    checker: str = ""  # marks invented facts and language; empty — only the code rules

    @classmethod
    def from_settings(cls) -> "AdModels":
        from django.conf import settings

        return cls(settings.LLM_MODEL_ADS, settings.LLM_MODEL_ADS_FALLBACK, settings.LLM_MODEL_AD_CHECK)


class Flat6(BaseModel):
    """Separate string fields: with two lists the model often dumps everything into one or leaves it empty."""

    title1: str
    title2: str
    title3: str
    title4: str
    title5: str
    title6: str
    text1: str
    text2: str
    text3: str

    def to_copy(self) -> ads.AdCopy:
        d = self.model_dump()
        return ads.AdCopy(titles=[d[f"title{i}"] for i in range(1, 7)], texts=[d[f"text{i}"] for i in range(1, 4)])


class _Claim(BaseModel):
    line: str
    claim: str
    fact: str
    ok: bool
    problem: str


class _LangIssue(BaseModel):
    line: str
    problem: str


class _Verdict(BaseModel):
    claims: list[_Claim]
    ok: bool
    lang: list[_LangIssue]


# ---- what the writer and the checker are told


def mode(profile: dict) -> str:
    """How the business meets clients: it sets the call to action."""
    area = ((profile.get("service_area") or {}).get("text") or "").lower()
    if "онлайн" in area and not profile.get("address"):
        return "онлайн-сервис"
    if "доставка по россии" in area or "по всей россии" in area:
        return "B2B или интернет-магазин с доставкой по России"
    if "доставка" in area:
        return "магазин с доставкой"
    if any(w in area for w in ("выезд", "на дом", "по городу")) and not profile.get("address"):
        return "мастер выезжает к клиенту"
    return "клиент приходит сам"


def facts(service: dict, profile: dict) -> list[str]:
    # the service has no own facts in the profile: every advantage belongs to the business as a whole
    out = [
        f"Услуга: {service['name']}" + (f", цена {service['price']}" if service.get("price") else " (цена не указана)")
    ]
    for key, label in (("city", "Город"), ("address", "Адрес"), ("service_area", "Как работает")):
        text = (profile.get(key) or {}).get("text")
        if text:
            out.append(f"{label}: {text}")
    return out + [f"О бизнесе в целом: {a['text']}" for a in profile.get("advantages") or [] if a.get("text")]


def task_text(service: dict, profile: dict, queries: list[str]) -> str:
    audience = "; ".join(a["text"] for a in profile.get("audience") or [] if a.get("text")) or "не указаны"
    listing = ", ".join(queries[:5]) or service["name"]
    fact_lines = "\n".join(f"- {f}" for f in facts(service, profile))
    return (
        f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}\n"
        f"Клиенты: {audience}\nКак работает с клиентом: {mode(profile)}\n\nФакты:\n{fact_lines}\n\n"
        f"Главные запросы группы: {listing}"
    )


def checker_facts(service: dict, profile: dict) -> list[str]:
    contacts = profile.get("contacts") or {}
    ways = [
        name
        for name, key in (("онлайн-запись", "booking"), ("телефон", "phones"), ("мессенджеры", "messengers"))
        if contacts.get(key)
    ]
    every = [a["text"] for a in profile.get("advantages") or [] if a.get("text")]
    return (
        [f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}"]
        + facts(service, profile)
        + [f"Другое преимущество бизнеса (только для услуг, к которым относится): {a}" for a in every]
        + ([f"Способы связи: {', '.join(ways)}"] if ways else [])
    )


# ---- code rules


@cache
def _morph():
    import pymorphy3

    return pymorphy3.MorphAnalyzer()


def fix_city_case(line: str, city: str) -> str:
    """«в Казань» → «в Казани»: the preposition wants the locative; the model often leaves the nominative."""
    if not city:
        return line
    loct = _morph().parse(city)[0].inflect({"loct"})
    if not loct or loct.word == city.lower():
        return line
    form = "-".join(  # keep each part's capital: «Санкт-Петербурге», «Ростове-на-Дону»
        part[:1].upper() + part[1:] if orig[:1].isupper() else part
        for part, orig in zip(loct.word.split("-"), city.split("-"), strict=False)
    )
    return re.sub(rf"\b([вВ]о?) {re.escape(city)}\b", rf"\1 {form}", line)


def _numbers(text: str) -> set[str]:
    return {re.sub(r"\D", "", n) for n in NUMBER.findall(text)}


def _stems(line: str) -> list[str]:
    return [semantics._stem(w) for w in semantics.words_of(line) if len(w) > 2 and w not in STOP]  # noqa: SLF001


def check(copy: ads.AdCopy, service: dict, profile: dict) -> tuple[list[str], list[str], list[str]]:
    """Base rules (ads.check), then numbers from the facts only, no «!» in titles, near-duplicate titles dropped
    (6 asked, 5 kept), a repeated word or filler rejects the line. Returns kept titles, texts and the problems."""
    titles, texts, problems = ads.check(copy, service, profile)
    allowed = _numbers(" ".join(facts(service, profile)))
    city = ((profile.get("city") or {}).get("text") or "").strip()
    kept = {"title": [], "text": []}
    for kind, lines in (("title", titles), ("text", texts)):
        for line in lines:
            reason = ""
            if _numbers(line) - allowed:
                reason = "число, которого нет в фактах"
            elif city and re.search(rf"\b[вВ] {re.escape(city)}\b", line) and not city.endswith(("е", "и")):
                reason = f"город не в том падеже: «в {city}»"
            elif kind == "title" and "!" in line:
                reason = "«!» в заголовке"
            if reason:
                problems.append(f"«{line}»: {reason}")
            else:
                kept[kind].append(line)
    if sum(line.count("!") for line in kept["text"]) > 1:
        problems.append("больше одного «!» на объявление")

    unique, seen = [], []
    for title in kept["title"]:
        stems = set(_stems(title))
        if any(len(stems & s) >= 0.8 * min(len(stems), len(s)) for s in seen if s):
            continue  # a near-duplicate: dropped silently, the 6th title covers it
        seen.append(stems)
        unique.append(title)
    bad: set[str] = set()
    for line in unique[:5] + kept["text"]:
        stems = _stems(line)
        if len(stems) != len(set(stems)):
            problems.append(f"«{line}»: одно слово повторяется в строке")
            bad.add(line)
        elif FILLER.search(line):
            problems.append(f"«{line}»: вода — «{FILLER.search(line).group(0)}»")
            bad.add(line)
    return [t for t in unique[:5] if t not in bad], [t for t in kept["text"] if t not in bad], problems


# ---- writing variants


def _effort(model: str) -> dict:
    # Qwen thinks before answering unless told otherwise: 10–100× the tokens for the same ad
    return {"reasoning_effort": "none"} if model.startswith(("qwen", "deepseek")) else {}


def write_variant(
    service: dict, profile: dict, queries: list[str], llm: LlmClient, model: str
) -> tuple[ads.AdResult, list[Usage]]:
    city = ((profile.get("city") or {}).get("text") or "").strip()
    messages = [
        {"role": "system", "content": prompts.load(ads.ADS_PROMPT)},
        {"role": "user", "content": task_text(service, profile, queries)},
    ]
    usages, best = [], ads.AdResult([], [], 0)
    for _ in range(ATTEMPTS):
        try:
            flat = llm.complete_json(model, messages, Flat6, temperature=0.5, **_effort(model))
        except LlmError:  # an answer off the schema now and then: one bad attempt must not fail the whole step
            continue
        usages.append(flat.usage)
        copy = flat.data.to_copy()
        copy.titles = [fix_city_case(t, city) for t in copy.titles]
        copy.texts = [fix_city_case(t, city) for t in copy.texts]
        titles, texts, problems = check(copy, service, profile)
        candidate = ads.AdResult(titles, texts, 0 if problems else 5, problems, rules_ok=not problems)
        if not best.titles or ads._rank(candidate) > ads._rank(best):  # noqa: SLF001
            best = candidate
        if not problems:
            break
        messages = messages + [
            {"role": "assistant", "content": flat.data.model_dump_json()},
            {"role": "user", "content": "Исправь объявление. Замечания:\n- " + "\n- ".join(problems)},
        ]
    return best, usages


# ---- checking and repairing (v12)


def template_titles(titles: list[str]) -> dict[str, str]:
    """Titles that start the same way as two earlier ones («Удаление зуба. X», «Удаление зуба: Y», …): the owner
    reads such an ad as a template. The third and later of a group are sent back to the writer."""
    groups: dict[tuple[str, ...], list[str]] = {}
    for title in titles:
        words = [w for w in re.findall(r"[а-яёa-z0-9]+", title.lower()) if len(w) > 2 and w not in STOP]
        head = tuple(semantics._stem(w) for w in words[:TEMPLATE_HEAD])  # noqa: SLF001 — in reading order
        if len(head) == TEMPLATE_HEAD:
            groups.setdefault(head, []).append(title)
    return {
        t: f"однотипный заголовок: ещё {len(group) - 1} начинаются так же — скажи иначе, другим построением фразы"
        for group in groups.values()
        for t in group[2:]
    }


def checked_facts(service: dict, profile: dict, queries: list[str]) -> list[str]:
    # the group's queries are how people name the service: «коррекция бровей» for «оформление бровей» is no lie
    named = f"Так эту услугу ищут (эти слова можно использовать как её название): {', '.join(queries[:5])}"
    return checker_facts(service, profile) + ([named] if queries else [])


def marks(
    lines: list[str], facts_list: list[str], llm: LlmClient, model: str
) -> tuple[dict[str, list[str]] | None, list[Usage]]:
    """Line → what the checking model found wrong (facts and language); None — the check failed."""
    user = (
        "Факты:\n" + "\n".join(f"- {f}" for f in facts_list) + "\n\nОбъявление:\n" + "\n".join(f"- {x}" for x in lines)
    )
    try:
        verdict = llm.complete_json(
            model,
            [{"role": "system", "content": prompts.load(CHECK_PROMPT)}, {"role": "user", "content": user}],
            _Verdict,
            **_effort(model),
        )
    except LlmError:
        return None, []
    found: dict[str, list[str]] = {}
    for claim in verdict.data.claims:
        if not claim.ok and claim.line.strip() in lines:
            found.setdefault(claim.line.strip(), []).append(claim.problem or "этого нет в фактах")
    for issue in verdict.data.lang:
        if issue.line.strip() in lines:
            found.setdefault(issue.line.strip(), []).append("язык: " + issue.problem)
    return found, [verdict.usage]


class _Fix(BaseModel):
    old: str
    new: str


class _Fixes(BaseModel):
    lines: list[_Fix]


def repair(
    ad: ads.AdResult,
    found: dict[str, str],
    service: dict,
    profile: dict,
    queries: list[str],
    llm: LlmClient,
    model: str,
) -> tuple[dict[str, str], list[Usage]]:
    """The writer rewrites only the marked lines; new lines that break a code rule are not taken."""
    user = (
        task_text(service, profile, queries)
        + "\n\nОбъявление:\n"
        + "\n".join(f"- {x}" for x in ad.titles + ad.texts)
        + "\n\nПомеченные строки:\n"
        + "\n".join(f"- «{line}»: {why}" for line, why in found.items())
    )
    try:
        answer = llm.complete_json(
            model,
            [{"role": "system", "content": prompts.load(REPAIR_PROMPT)}, {"role": "user", "content": user}],
            _Fixes,
            **_effort(model),
        )
    except LlmError:
        return {}, []
    city = ((profile.get("city") or {}).get("text") or "").strip()
    proposed = {f.old.strip(): fix_city_case(" ".join(f.new.split()), city) for f in answer.data.lines}
    taken: dict[str, str] = {}
    for line in found:
        new = proposed.get(line, "")
        if not new or new in ad.titles + ad.texts or new in taken.values():
            continue
        kind_titles = [new] if line in ad.titles else []
        titles, texts, _ = check(ads.AdCopy(titles=kind_titles, texts=[] if kind_titles else [new]), service, profile)
        if titles or texts:
            taken[line] = new
    return taken, [answer.usage]


def write_ad(
    service: dict, profile: dict, llm: LlmClient, models: AdModels, queries: list[str] | None = None
) -> ads.AdResult:
    """One ad for a group; never empty (a template when nothing came out).

    The writer (YandexGPT Pro) writes the ad with the code rules; same-start titles and the lines the checking
    model marks (facts and language) go back to the writer once, with the reasons; a new line is checked again,
    a line still marked is dropped."""
    queries = queries or []
    ad, usages = write_variant(service, profile, queries, llm, models.writer)
    if not (ad.titles and ad.texts) and models.fallback:
        ad, more = write_variant(service, profile, queries, llm, models.fallback)
        usages += more
    if not ad.titles or not ad.texts:  # never leave a group without an ad
        result = ads.AdResult(*ads.fallback(service, profile), 0)
        result.usage = usages
        return result

    found: dict[str, str] = dict(template_titles(ad.titles))
    facts_list = checked_facts(service, profile, queries)
    checked = False
    if models.checker:
        marked, used = marks(ad.titles + ad.texts, facts_list, llm, models.checker)
        usages += used
        checked = marked is not None
        for line, why in (marked or {}).items():
            found[line] = "; ".join([found[line], *why] if line in found else why)

    replaced: dict[str, str] = {}
    if found:
        replaced, used = repair(ad, found, service, profile, queries, llm, models.writer)
        usages += used
        if replaced and models.checker:
            again, used = marks(list(replaced.values()), facts_list, llm, models.checker)
            usages += used
            replaced = {old: new for old, new in replaced.items() if again is not None and new not in again}

    titles = [replaced.get(t, t) for t in ad.titles if t in replaced or t not in found]
    texts = [replaced.get(t, t) for t in ad.texts if t in replaced or t not in found]
    if not titles or not texts:  # everything was marked: an imperfect line beats a template
        titles, texts = titles or ad.titles[:2], texts or ad.texts[:1]
    notes = [
        f"проверка: «{line}» — {why}" + (" (переписана)" if line in replaced else " (убрана)")
        for line, why in found.items()
    ]
    score = 5 if checked and not found else 4 if checked or not models.checker else 3
    result = ads.AdResult(titles, texts, score, ad.issues + notes, rules_ok=ad.rules_ok)
    result.usage = usages
    return result
