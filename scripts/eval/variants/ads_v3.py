"""Round 2 (B1–B4): natural query phrasing, an explicit list of facts, CTA by how the business serves clients;
deterministic checks for numbers absent from the facts, an undeclined city and «!»; Flash judge kept."""

import re

from autotarget import prompts
from autotarget.pipeline import ads
from variants import ads_v2

PROMPT = "ads_v3"
NUMBER = re.compile(r"\d[\d\s.,]*\d|\d")


def mode(profile: dict) -> str:
    area = ((profile.get("service_area") or {}).get("text") or "").lower()
    kind = ads_v2.kind(profile)
    if kind != "местные услуги":
        return kind
    if any(w in area for w in ("выезд", "на дом", "по городу")) and not profile.get("address"):
        return "мастер выезжает к клиенту"
    return "клиент приходит сам"


def facts(task: dict, profile: dict) -> list[str]:
    s = task["service"]
    out = [f"Услуга: {s['name']}" + (f", цена {s['price']}" if s.get("price") else " (цена не указана)")]
    for key, label in (("city", "Город"), ("address", "Адрес"), ("service_area", "Как работает")):
        text = (profile.get(key) or {}).get("text")
        if text:
            out.append(f"{label}: {text}")
    out += [f"Преимущество: {a['text']}" for a in profile.get("advantages") or [] if a.get("text")]
    return out


def task_text(task: dict, profile: dict) -> str:
    queries = ", ".join(task["queries"][:5]) or task["service"]["name"]
    fact_lines = "\n".join(f"- {f}" for f in facts(task, profile))
    return (
        f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}\n"
        f"Как работает с клиентом: {mode(profile)}\n\nФакты:\n{fact_lines}\n\n"
        f"Главные запросы группы: {queries}"
    )


def _numbers(text: str) -> set[str]:
    return {re.sub(r"\D", "", n) for n in NUMBER.findall(text)}


def check(copy, service, profile, task):
    titles, texts, problems = ads_v2.check(copy, service, profile)
    allowed = _numbers(" ".join(facts(task, profile)))
    city = ((profile.get("city") or {}).get("text") or "").strip()
    kept_titles, kept_texts = [], []
    for kind, lines, kept in (("title", titles, kept_titles), ("text", texts, kept_texts)):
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
                kept.append(line)
    if sum(line.count("!") for line in kept_texts) > 1:
        problems.append("больше одного «!» на объявление")
    return kept_titles, kept_texts, problems


def write(task, profile, llm, writer, judge, *, rewrites: int = 2):
    service = task["service"]
    brief = task_text(task, profile)
    messages = [{"role": "system", "content": prompts.load(PROMPT)}, {"role": "user", "content": brief}]
    usages, best = [], None
    for _ in range(rewrites + 1):
        try:
            copy = llm.complete_json(writer, messages, ads.AdCopy, temperature=0.5)
        except ads.LlmError:
            continue
        usages.append(copy.usage)
        titles, texts, problems = check(copy.data, service, profile, task)
        score, issues = 0, []
        if titles and texts:
            try:
                verdict = llm.complete_json(
                    judge,
                    [
                        {"role": "system", "content": prompts.load("ad_judge_v2")},
                        {
                            "role": "user",
                            "content": f"{brief}\n\nЗаголовки:\n"
                            + "\n".join(titles)
                            + "\n\nТексты:\n"
                            + "\n".join(texts),
                        },
                    ],
                    ads.AdScore,
                )
                usages.append(verdict.usage)
                score, issues = verdict.data.score, verdict.data.issues
            except ads.LlmError:
                usages.append(ads.Usage(0, 0))
                score = ads.MIN_SCORE if not problems else 0
        cand = ads.AdResult(titles, texts, score, problems + issues)
        cand.rules_ok = not problems
        if best is None or ads._rank(cand) > ads._rank(best):  # noqa: SLF001
            best = cand
        if not problems and score >= ads.MIN_SCORE:
            break
        messages = messages + [
            {"role": "assistant", "content": copy.data.model_dump_json()},
            {"role": "user", "content": "Исправь объявление. Замечания:\n- " + "\n- ".join(problems + issues)},
        ]
    if best is None:
        best = ads.AdResult([], [], 0)
    if not best.titles or not best.texts:
        best.titles, best.texts = ads.fallback(service, profile)
    best.usage = usages
    return best
