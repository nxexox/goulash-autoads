"""Blind grading tasks: ads of several runs, shuffled together, with ids that hide the run.

    python scripts/eval/ads_grade_tasks.py ads_base ads_v2 --out round1
Writes eval/data/ads_grading/<out>/task_<i>.json and the secret key (id → run, task) next to them.
"""

import argparse
import random

from common import DATA, RUNS, businesses, load, save

ap = argparse.ArgumentParser()
ap.add_argument("runs", nargs="+")
ap.add_argument("--out", required=True)
ap.add_argument("--chunks", type=int, default=2)
ap.add_argument("--tasks", default="ads_tasks.json")
args = ap.parse_args()

tasks = {t["task"]: t for t in load(DATA / args.tasks)}
profiles = {b["id"]: b["profile"] for b in businesses()}


def brief(p):
    texts = lambda k: [x["text"] for x in p.get(k) or [] if x and x.get("text")]  # noqa: E731
    return {
        "name": p.get("name"),
        "activity": (p.get("activity") or {}).get("text"),
        "services": [s["name"] + (f" ({s['price']})" if s.get("price") else "") for s in p.get("services", [])],
        "city": (p.get("city") or {}).get("text") or "не указан",
        "address": (p.get("address") or {}).get("text") or "не указан",
        "service_area": (p.get("service_area") or {}).get("text"),
        "advantages": texts("advantages"),
        "contacts": p.get("contacts") or {},
    }


items, key = [], {}
rng = random.Random(5 if args.out == "round1" else sum(map(ord, args.out)))  # stable ids per round
for run in args.runs:
    for ad in load(RUNS / run / "ads.json"):
        t = tasks[ad["task"]]
        aid = f"a{rng.randrange(10**6):06d}"
        key[aid] = {"run": run, "task": ad["task"]}
        items.append(
            {
                "id": aid,
                "business": t["business"],
                "service": t["service"]["name"],
                "main_queries": t["queries"][:5],
                "titles": ad["titles"],
                "texts": ad["texts"],
            }
        )
rng.shuffle(items)
out = DATA / "ads_grading" / args.out
by_biz = sorted({i["business"] for i in items})
for c in range(args.chunks):
    mine = [i for i in items if by_biz.index(i["business"]) % args.chunks == c]
    save(
        out / f"task_{c}.json",
        {"profiles": {b: brief(profiles[b]) for b in {i["business"] for i in mine}}, "ads": mine},
    )
save(out / "key.json", key)
print(len(items), "ads in", args.chunks, "chunks")
