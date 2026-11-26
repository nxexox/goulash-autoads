"""Write ads for the evaluation tasks with a given variant and save them (plus cost) for blind grading.

Tasks: per business its first 2 services (48 ads); each task carries the top queries of that service from the
gold set, so variants that use queries can be compared fairly.

    python scripts/eval/run_ads.py --name ads_base
    python scripts/eval/run_ads.py --name ads_v2 --variant ads_v2
"""

import argparse
import importlib
from concurrent.futures import ThreadPoolExecutor

from common import DATA, RUNS, businesses, cost, load, patient, save

from autotarget import clients
from autotarget.pipeline import ads, semantics

parser = argparse.ArgumentParser()
parser.add_argument("--name", required=True)
parser.add_argument("--writer", default="yandexgpt-5.1")
parser.add_argument("--judge", default="aliceai-llm-flash")
parser.add_argument("--variant", default="")
parser.add_argument("--tasks", default="ads_tasks.json", help="task file in eval/data")
args = parser.parse_args()
llm = patient(clients.llm_client())
variant = importlib.import_module(f"variants.{args.variant}") if args.variant else None


def tasks() -> list[dict]:
    path = DATA / args.tasks
    found = load(path)
    if found:
        return found
    gold = load(DATA / "gold" / "gold.json")
    stem = semantics._stem  # noqa: SLF001
    out = []
    for b in businesses():
        good = sorted((g for g in gold if g["business"] == b["id"] and g["label"] == "y"), key=lambda g: -g["count"])
        for s in b["profile"]["services"][:2]:
            name = {stem(w) for w in semantics.words_of(s["name"]) if len(w) > 2}
            queries = [g["phrase"] for g in good if name & {stem(w) for w in semantics.words_of(g["phrase"])}][:10]
            out.append({"task": f"{b['id']}:{s['name']}", "business": b["id"], "service": s, "queries": queries})
    save(path, out)
    return out


profiles = {b["id"]: b["profile"] for b in businesses()}


def run(t: dict) -> dict:
    try:
        return _run(t)
    except Exception as exc:  # one broken task must not lose the whole paid run
        return {
            "task": t["task"],
            "titles": [],
            "texts": [],
            "score": 0,
            "rules_ok": False,
            "calls": 0,
            "cost": 0.0,
            "error": repr(exc)[:300],
        }


def _run(t: dict) -> dict:
    profile = profiles[t["business"]]
    if variant:
        r = variant.write(t, profile, llm, args.writer, args.judge)
    else:
        r = ads.write_ad(t["service"], profile, llm, args.writer, args.judge)
    usages = r.usage
    # writer and judge calls alternate in write_ad; price each by its model
    price = sum(cost(args.writer if i % 2 == 0 else args.judge, u) for i, u in enumerate(usages))
    price = getattr(r, "cost_rub", price)  # variants that price every call by its model
    return {
        "task": t["task"],
        "titles": r.titles,
        "texts": r.texts,
        "score": r.score,
        "rules_ok": r.rules_ok,
        "calls": len(usages),
        "cost": price,
    }


ts = tasks()
with ThreadPoolExecutor(2) as pool:
    results = list(pool.map(run, ts))
save(RUNS / args.name / "ads.json", results)
save(RUNS / args.name / "config.json", vars(args))
print(
    f"{args.name}: {len(results)} ads, {sum(r['cost'] for r in results) / len(results):.3f} ₽ per ad, "
    f"rules ok {sum(r['rules_ok'] for r in results)}/{len(results)}"
)
