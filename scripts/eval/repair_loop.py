# ruff: noqa: E501 — an experiment script: long prompt strings read better unbroken
"""v10: check → fix by the checker's notes, with the whole business profile as context; at most 2 rounds.
Starts from the best of the first N pool variants (rules, LanguageTool), so no new writing is paid for unless a fix
is needed. Paid (Qwen checker + fixer). Writes eval/runs/<out>/ads.json for blind grading.

    python scripts/eval/repair_loop.py --pool ads_v5q_pool_ --tasks ads_tasks_dev_v4fail.json --out ads_v10_dev
"""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor

from common import DATA, RUNS, businesses, cost, load, patient, save
from fact_checker_eval_prompt import PROMPT_LANG
from pydantic import BaseModel
from select_pool_lib import facts_of, lt_errors
from variants import ads_v4, ads_v5, ads_v8

from autotarget import clients, prompts

ap = argparse.ArgumentParser()
ap.add_argument("--pool", required=True)
ap.add_argument("--tasks", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--model", default="qwen3.6-35b-a3b")
ap.add_argument("--start", type=int, default=3, help="pool variants to start from")
ap.add_argument("--rounds", type=int, default=2)
args = ap.parse_args()
llm = patient(clients.llm_client())
profiles = {b["id"]: b["profile"] for b in businesses()}
tasks = load(DATA / args.tasks)
pools = sorted(RUNS.glob(f"{args.pool}*/ads.json"))[: args.start]
pool = {}
for path in pools:
    for ad in load(path):
        pool.setdefault(ad["task"], []).append(ad)


class LangIssue(BaseModel):
    line: str
    problem: str


class Verdict(ads_v8._Verdict):
    lang: list[LangIssue]


def profile_context(profile: dict) -> str:
    texts = lambda k: "; ".join(x["text"] for x in profile.get(k) or [] if x and x.get("text"))  # noqa: E731
    fact = lambda k: (profile.get(k) or {}).get("text", "")  # noqa: E731
    services = "; ".join(
        f"{s['name']}" + (f" ({s['price']})" if s.get("price") else "") for s in profile.get("services", [])
    )
    return (
        f"Профиль бизнеса (весь, для понимания; новые факты в объявление брать нельзя, только из раздела «Факты»):\n"
        f"- Чем занимается: {fact('activity')}\n- Услуги: {services}\n- Город: {fact('city')}; адрес: {fact('address')}; "
        f"как обслуживает: {fact('service_area')}\n- Клиенты: {texts('audience')}\n- Преимущества: {texts('advantages')}\n"
        f"- Чего не делает: {texts('not_offered')}"
    )


def check(t, ad, spent):
    lines = ad["titles"] + ad["texts"]
    user = (
        "Факты:\n"
        + "\n".join(f"- {f}" for f in facts_of(t, profiles))
        + "\n\nОбъявление:\n"
        + "\n".join(f"- {x}" for x in lines)
    )
    r = llm.complete_json(
        args.model, [{"role": "system", "content": PROMPT_LANG}, {"role": "user", "content": user}], Verdict
    )
    spent.append(cost(args.model, r.usage))
    return [f"«{c.line}»: {c.problem or 'нет такого факта'}" for c in r.data.claims if not c.ok] + [
        f"«{i.line}»: {i.problem}" for i in r.data.lang
    ]


def fix(t, ad, notes, spent):
    profile = profiles[t["business"]]
    messages = [
        {"role": "system", "content": prompts.load("ads_v5")},
        {"role": "user", "content": ads_v4.task_text(t, profile) + "\n\n" + profile_context(profile)},
        {
            "role": "assistant",
            "content": json.dumps(
                {
                    **{f"title{i + 1}": x for i, x in enumerate((ad["titles"] + [""] * 6)[:6])},
                    **{f"text{i + 1}": x for i, x in enumerate((ad["texts"] + [""] * 3)[:3])},
                },
                ensure_ascii=False,
            ),
        },
        {
            "role": "user",
            "content": "Исправь объявление по замечаниям. Правь только отмеченные строки, остальное оставь. Замечания:\n- "
            + "\n- ".join(notes),
        },
    ]
    r = llm.complete_json(args.model, messages, ads_v5.Flat6, temperature=0.3)
    spent.append(cost(args.model, r.usage))
    copy = r.data.to_copy()
    city = ((profile.get("city") or {}).get("text") or "").strip()
    copy.titles = [ads_v4.fix_city_case(x, city) for x in copy.titles]
    copy.texts = [ads_v4.fix_city_case(x, city) for x in copy.texts]
    titles, texts, problems = ads_v5.check(copy, t["service"], profile, {**t, "_facts": ads_v4.facts(t, profile)})
    return {**ad, "titles": titles, "texts": texts, "rules_ok": not problems}, problems


def run(t):
    spent = []
    ranked = sorted(
        (a for a in pool.get(t["task"], []) if a["titles"] and a["texts"]),
        key=lambda a: (not a["rules_ok"], lt_errors(a["titles"] + a["texts"]), -(len(a["titles"]) + len(a["texts"]))),
    )
    if not ranked:
        return {**pool[t["task"]][0], "cost": 0.0}, 0.0
    ad, notes = ranked[0], []
    for _ in range(args.rounds):
        notes = check(t, ad, spent)
        if not notes:
            break
        fixed, problems = fix(t, ad, notes, spent)
        if fixed["titles"] and fixed["texts"]:
            ad = fixed
        notes = notes + problems
    else:
        notes = check(t, ad, spent)
    out = {**ad, "flagged": notes, "cost": sum(spent) + sum(a["cost"] for a in pool.get(t["task"], [])[: args.start])}
    return out, sum(spent)


with ThreadPoolExecutor(4) as ex:
    results = list(ex.map(run, tasks))
save(RUNS / args.out / "ads.json", [a for a, _ in results])
print(
    f"{args.out}: {len(results)} ads, loop {sum(s for _, s in results):.2f} ₽, clean {sum(not a['flagged'] for a, _ in results)}/{len(results)}"
)
