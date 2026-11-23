"""A1–A3: the writer sees the group's main queries and the business type; titles are built around the query;
every text has a fact and a call to action that fits the business. Same rules and rewrite loop as production.

Module flags (set by thin wrappers below): JUDGE — LLM judge + rewrites on/off."""

import re

from autotarget import prompts
from autotarget.pipeline import ads

PROMPT = "ads_v2"
CTA = re.compile(
    r"\b(запиш|записать|позвон|напиш|приход|приезж|закаж|заказ|узна|оставь|оставьте|звони|бронир|вызов|подключ|"
    r"попроб|зарегистр|начн|начните|оформ|выбер|получ|запрос|рассчит|присоедин|приглаш)\w*",
    re.I,
)


def kind(profile: dict) -> str:
    area = ((profile.get("service_area") or {}).get("text") or "").lower()
    if "онлайн" in area and not profile.get("address"):
        return "онлайн-сервис"
    if "доставка по россии" in area or "по всей россии" in area:
        return "B2B или интернет-магазин с доставкой по России"
    if "доставка" in area:
        return "магазин с доставкой"
    return "местные услуги"


def task_text(task: dict, profile: dict) -> str:
    s = task["service"]
    queries = ", ".join(task["queries"][:5]) or s["name"]
    price = f"цена: {s['price']}" if s.get("price") else "цена не указана"
    return (
        f"{ads.business_brief(profile)}\nТип бизнеса: {kind(profile)}\n\n"
        f"Услуга: {s['name']}, {price}\nГлавные запросы группы: {queries}"
    )


def check(copy, service, profile):
    titles, texts, problems = ads.check(copy, service, profile)
    problems = [p for p in problems if p != "ни в одном тексте нет призыва к действию"]
    if texts and not any(CTA.search(t) for t in texts):
        problems.append("ни в одном тексте нет призыва к действию")
    return titles, texts, problems


def write(task: dict, profile: dict, llm, writer: str, judge: str, *, use_judge: bool = True, rewrites: int = 2):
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
        titles, texts, problems = check(copy.data, service, profile)
        score, issues = 0, []
        if titles and texts and use_judge:
            verdict = llm.complete_json(
                judge,
                [
                    {"role": "system", "content": prompts.load(ads.JUDGE_PROMPT)},
                    {
                        "role": "user",
                        "content": f"{brief}\n\nЗаголовки:\n" + "\n".join(titles) + "\n\nТексты:\n" + "\n".join(texts),
                    },
                ],
                ads.AdScore,
            )
            usages.append(verdict.usage)
            score, issues = verdict.data.score, verdict.data.issues
        elif titles and texts:
            usages.append(ads.Usage(0, 0))  # keeps writer/judge alternation for pricing
            score = 5 if not problems else 0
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
