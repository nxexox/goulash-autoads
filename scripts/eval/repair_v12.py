# ruff: noqa: E501 — an experiment script
"""v12: the v5 ad from YandexGPT Pro (one call) → Qwen checks facts and language → only if something is marked, Pro
rewrites just the marked lines (with the checker's reasons) → code rules and one more check of the new lines; a line
still marked is dropped. Reuses a saved v5 run, so it pays only for the check and the repair.

    python scripts/eval/repair_v12.py --src ads_v5_h15 --tasks ads_tasks_heldout15.json --out ads_v12_h15
"""

import argparse
from concurrent.futures import ThreadPoolExecutor

from common import DATA, RUNS, businesses, cost, load, patient, save
from pydantic import BaseModel
from variants import ads_v11

from autotarget import clients, prompts
from autotarget.integrations.llm import LlmError
from autotarget.pipeline import ad_mix

ap = argparse.ArgumentParser()
ap.add_argument("--src", required=True)
ap.add_argument("--tasks", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--writer", default="yandexgpt-5.1")
ap.add_argument("--checker", default="qwen3.6-35b-a3b")
ap.add_argument("--cap", type=float, default=12.0, help="stop when the spend reaches this many ₽")
args = ap.parse_args()

REPAIR = """Ты редактор поисковых объявлений Яндекса. Проверяющий пометил строки объявления как ошибочные. Перепиши
ТОЛЬКО эти строки так, чтобы ошибки не было, а смысл строки (её роль в объявлении) остался. Правила те же, что при
написании: только факты из списка, точная передача условий; общий факт бизнеса — только если он правда относится к
этой услуге; естественный русский язык, без канцелярита и обрывков; заголовок до 56 символов, текст до 81, в
заголовке нет «!»; без улицы и дома. Не повторяй другие строки объявления — новая строка должна говорить о другом.
Если исправить нельзя без выдумки — напиши строку о другом факте из списка.

## Ответ
JSON: {"lines": [{"old": "строка как была", "new": "новая строка"}, …]} — по одной на каждую помеченную строку."""


class Fix(BaseModel):
    old: str
    new: str


class Fixes(BaseModel):
    lines: list[Fix]


llm = patient(clients.llm_client())
tasks = {t["task"]: t for t in load(DATA / args.tasks)}
profiles = {b["id"]: b["profile"] for b in businesses()}
spent = [0.0]


def check(lines, facts):
    user = "Факты:\n" + "\n".join(f"- {f}" for f in facts) + "\n\nОбъявление:\n" + "\n".join(f"- {x}" for x in lines)
    r = llm.complete_json(
        args.checker,
        [{"role": "system", "content": prompts.load(ad_mix.CHECK_PROMPT)}, {"role": "user", "content": user}],
        ad_mix._Verdict,  # noqa: SLF001
    )
    spent[0] += cost(args.checker, r.usage)
    why: dict[str, list[str]] = {}
    for c in r.data.claims:
        if not c.ok and c.line.strip() in lines:
            why.setdefault(c.line.strip(), []).append(c.problem or "нет в фактах")
    for i in r.data.lang:
        if i.line.strip() in lines:
            why.setdefault(i.line.strip(), []).append("язык: " + i.problem)
    return why, cost(args.checker, r.usage)


def one(ad: dict) -> dict:
    t = tasks[ad["task"]]
    service, profile, queries = t["service"], profiles[t["business"]], t.get("queries") or []
    facts = ad_mix.checker_facts(service, profile) + (
        [f"Так эту услугу ищут (эти слова можно использовать как её название): {', '.join(queries[:5])}"]
        if queries
        else []
    )
    titles, texts = list(ad["titles"]), list(ad["texts"])
    price = ad.get("cost", 0.0)
    if spent[0] >= args.cap:
        return {**ad, "note": "cap"}
    try:
        why, c = check(titles + texts, facts)
    except LlmError:
        return {**ad, "cost": price}
    price += c
    if not why:
        return {**ad, "cost": price, "marked": 0}
    user = (
        ad_mix.task_text(service, profile, queries)
        + "\n\nОбъявление:\n"
        + "\n".join(f"- {x}" for x in titles + texts)
        + "\n\nПомеченные строки:\n"
        + "\n".join(f"- «{line}»: {'; '.join(p)}" for line, p in why.items())
    )
    try:
        r = llm.complete_json(
            args.writer, [{"role": "system", "content": REPAIR}, {"role": "user", "content": user}], Fixes
        )
        fixes = {f.old.strip(): " ".join(f.new.split()) for f in r.data.lines}
        price += cost(args.writer, r.usage)
        spent[0] += cost(args.writer, r.usage)
    except LlmError:
        fixes = {}
    city = ((profile.get("city") or {}).get("text") or "").strip()
    allowed = ad_mix._numbers(" ".join(ad_mix.facts(service, profile)))  # noqa: SLF001
    new = {}
    for line in why:
        cand = ad_mix.fix_city_case(fixes.get(line, ""), city)
        kind = "title" if line in titles else "text"
        if cand and cand not in titles + texts and not ads_v11.line_problem(cand, kind, allowed):
            new[line] = cand
    if new:
        try:
            why2, c = check(list(new.values()), facts)
            price += c
        except LlmError:
            why2 = {v: ["не проверено"] for v in new.values()}
        new = {k: v for k, v in new.items() if v not in why2}
    titles = [new.get(x, x) for x in titles if x in new or x not in why]
    texts = [new.get(x, x) for x in texts if x in new or x not in why]
    if not titles or not texts:  # keep something rather than leave the group without an ad
        titles, texts = titles or ad["titles"][:2], texts or ad["texts"][:1]
    return {**ad, "titles": titles, "texts": texts, "cost": price, "marked": len(why), "fixed": len(new)}


src = load(RUNS / args.src / "ads.json")
with ThreadPoolExecutor(3) as ex:
    out = list(ex.map(one, src))
save(RUNS / args.out / "ads.json", out)
print(
    f"{args.out}: {len(out)} ads, marked lines {sum(a.get('marked', 0) for a in out)}, fixed {sum(a.get('fixed', 0) for a in out)}, "
    f"ads touched {sum(bool(a.get('marked')) for a in out)}; spent now {spent[0]:.2f} ₽, per ad total {sum(a['cost'] for a in out) / len(out):.2f} ₽"
)
