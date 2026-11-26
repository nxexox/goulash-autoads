"""v9 step 1 («5 из 50»): from a pool of whole-ad variants per task keep the one that passes the code rules and the
fact checker, preferring more distinct lines. Paid (the checker, Qwen). Writes eval/runs/<out>/ads.json for blind
grading with ads_grade_tasks.py.

    python scripts/eval/select_pool.py --pool ads_v5q_pool_ --tasks ads_tasks_dev_v4fail.json --out ads_v9_dev
"""

import argparse
from concurrent.futures import ThreadPoolExecutor

from common import DATA, RUNS, businesses, cost, load, patient, save
from fact_checker_eval_prompt import PROMPT, PROMPT_LANG
from pydantic import BaseModel
from variants import ads_v4, ads_v8

from autotarget import clients

ap = argparse.ArgumentParser()
ap.add_argument("--pool", required=True)
ap.add_argument("--tasks", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--model", default="qwen3.6-35b-a3b")
ap.add_argument("--lt", action="store_true", help="LanguageTool first (free), then the checker until a clean variant")
ap.add_argument("--lang", action="store_true", help="the checker also marks language errors (same call)")
ap.add_argument("--missing", default="", help="write task ids with no language-clean variant to this tasks file")
args = ap.parse_args()
llm = patient(clients.llm_client())
profiles = {b["id"]: b["profile"] for b in businesses()}
tasks = {t["task"]: t for t in load(DATA / args.tasks)}
pool = {}
for path in sorted(p for prefix in args.pool.split(",") for p in RUNS.glob(f"{prefix}*/ads.json")):
    for ad in load(path):
        pool.setdefault(ad["task"], []).append(ad)


def facts_of(t):
    profile = profiles[t["business"]]
    contacts = profile.get("contacts") or {}
    ways = [
        n
        for n, k in (("онлайн-запись", "booking"), ("телефон", "phones"), ("мессенджеры", "messengers"))
        if contacts.get(k)
    ]
    every = [a["text"] for a in profile.get("advantages") or [] if a.get("text")]
    return (
        [f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}"]
        + ads_v4.facts(t, profile)
        + [f"Другое преимущество бизнеса (только для услуг, к которым относится): {a}" for a in every]
        + ([f"Способы связи: {', '.join(ways)}"] if ways else [])
    )


LT_URL = "http://localhost:8010/v2/check"
LT_SKIP = {"TYPOGRAPHY", "PUNCTUATION", "CASING"}  # quotes, dashes, capitals: ads have their own conventions


def lt_errors(lines: list[str]) -> int:
    import httpx

    n = 0
    for line in lines:
        try:
            matches = httpx.post(LT_URL, data={"language": "ru-RU", "text": line}, timeout=20).json()["matches"]
        except Exception:  # noqa: BLE001 — no LanguageTool: no language signal, the rest still works
            return 0
        n += sum(m["rule"]["category"]["id"] not in LT_SKIP for m in matches)
    return n


class LangIssue(BaseModel):
    line: str
    problem: str


class VerdictLang(ads_v8._Verdict):
    lang: list[LangIssue]


def score_lt(task_id):
    """Rules and language first (free), the fact checker only until one variant comes out clean."""
    t, spent, best = tasks[task_id], 0.0, None
    ranked = sorted(
        (a for a in pool.get(task_id, []) if a["titles"] and a["texts"]),
        key=lambda a: (not a["rules_ok"], lt_errors(a["titles"] + a["texts"]), -(len(a["titles"]) + len(a["texts"]))),
    )
    for ad in ranked:
        lines = ad["titles"] + ad["texts"]
        user = (
            "Факты:\n"
            + "\n".join(f"- {f}" for f in facts_of(t))
            + "\n\nОбъявление:\n"
            + "\n".join(f"- {x}" for x in lines)
        )
        try:
            r = llm.complete_json(
                args.model,
                [
                    {"role": "system", "content": PROMPT_LANG if args.lang else PROMPT},
                    {"role": "user", "content": user},
                ],
                VerdictLang if args.lang else ads_v8._Verdict,
            )
        except Exception:  # noqa: BLE001
            continue
        spent += cost(args.model, r.usage)
        bad = {c.line.strip() for c in r.data.claims if not c.ok}
        if args.lang:
            bad |= {i.line.strip() for i in r.data.lang}
        titles, texts = [x for x in ad["titles"] if x not in bad], [x for x in ad["texts"] if x not in bad]
        if titles and texts and (best is None or len(bad) < len(best[1]["flagged"])):
            best = (0, {**ad, "titles": titles, "texts": texts, "flagged": sorted(bad)})
        if not bad:
            break
    ad = best[1] if best else {**(ranked or pool[task_id])[0]}
    ad["cost"] = sum(a["cost"] for a in pool.get(task_id, [])) + spent
    return ad, spent


def score(task_id):
    t, spent, best = tasks[task_id], 0.0, None
    for ad in pool.get(task_id, []):
        lines = ad["titles"] + ad["texts"]
        if not ad["titles"] or not ad["texts"]:
            continue
        user = (
            "Факты:\n"
            + "\n".join(f"- {f}" for f in facts_of(t))
            + "\n\nОбъявление:\n"
            + "\n".join(f"- {x}" for x in lines)
        )
        try:
            r = llm.complete_json(
                args.model,
                [
                    {"role": "system", "content": PROMPT_LANG if args.lang else PROMPT},
                    {"role": "user", "content": user},
                ],
                VerdictLang if args.lang else ads_v8._Verdict,
            )
        except Exception:  # noqa: BLE001 — an unchecked variant just loses to checked ones
            continue
        spent += cost(args.model, r.usage)
        bad = {c.line.strip() for c in r.data.claims if not c.ok}
        titles = [x for x in ad["titles"] if x not in bad]
        texts = [x for x in ad["texts"] if x not in bad]
        if not titles or not texts:
            continue
        key = (ad["rules_ok"], not bad, min(len(titles), 5) + min(len(texts), 3))
        if best is None or key > best[0]:
            best = (key, {**ad, "titles": titles, "texts": texts, "flagged": sorted(bad)})
    ad = best[1] if best else {**pool[task_id][0]}
    ad["cost"] = sum(a["cost"] for a in pool.get(task_id, [])) + spent
    return ad, spent


with ThreadPoolExecutor(4) as ex:
    results = list(ex.map(score_lt if args.lt else score, tasks))
save(RUNS / args.out / "ads.json", [a for a, _ in results])
if args.missing:  # tasks where no variant came out clean: candidates for a Pro pool
    dirty = {a["task"] for a, _ in results if a.get("flagged")}
    save(DATA / args.missing, [t for t in load(DATA / args.tasks) if t["task"] in dirty])
    print(f"{len(dirty)} tasks without a clean variant → {args.missing}")
print(
    f"{args.out}: {len(results)} ads, checker {sum(s for _, s in results):.2f} ₽, "
    f"clean {sum(not a.get('flagged') for a, _ in results)}/{len(results)}"
)
