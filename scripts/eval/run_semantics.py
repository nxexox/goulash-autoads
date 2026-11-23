"""Run a query-selection variant over the candidates and save its decisions:
prefilter → judge → negative words, as the production pipeline does.

    python scripts/eval/run_semantics.py --name base                       # production as is
    python scripts/eval/run_semantics.py --name v2 --judge judge_v2 --model yandexgpt-5.1

`--universe full` judges every kept candidate (up to 800, like production) — negatives then come from the
full run and are scored on the gold set; `gold` judges only gold queries (cheaper, for judge comparisons).
"""

import argparse
import importlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from common import DATA, FAILURES, RUNS, businesses, cost, load, patient, save

from autotarget import clients
from autotarget.pipeline import semantics

parser = argparse.ArgumentParser()
parser.add_argument("--name", required=True)
parser.add_argument("--judge", default="", help="prompt file in autotarget/prompts; default — the service's")
parser.add_argument("--model", default="aliceai-llm-flash")
parser.add_argument("--universe", choices=["gold", "full"], default="full")
parser.add_argument("--variant", default="", help="module in scripts/eval/variants overriding pipeline functions")
parser.add_argument("--only", default="")
args = parser.parse_args()

semantics.JUDGE_PROMPT = args.judge or semantics.JUDGE_PROMPT
variant = importlib.import_module(f"variants.{args.variant}") if args.variant else None
llm = patient(clients.llm_client())
semantics.JUDGE_PARALLEL = 2
gold = load(DATA / "gold" / "queries.json")
gold_by_biz: dict[str, set] = {}
for q in gold:
    gold_by_biz.setdefault(q["business"], set()).add(q["phrase"])


def run(b: dict) -> dict:
    data = load(DATA / "candidates" / "base" / f"{b['id']}.json")
    candidates = [semantics.Candidate(c["phrase"], c["count"], c["seed"]) for c in data["candidates"]]
    if args.universe == "gold":
        candidates = [c for c in candidates if c.phrase in gold_by_biz.get(b["id"], set())]
    started = time.monotonic()
    if variant and hasattr(variant, "select"):  # a variant may replace the whole step
        out = variant.select(candidates, b["profile"], llm, args.model)
        judged, negatives, usd = out["judged"], out["negatives"], out["cost"]
    else:
        kept, rejected = semantics.prefilter(candidates)
        judged_kept, usage = semantics.judge(kept, b["profile"], llm, args.model) if kept else ([], None)
        judged = judged_kept + rejected
        negatives = semantics.negative_words(judged, b["profile"])
        usd = cost(args.model, usage) if usage else 0.0
    return {
        "id": b["id"],
        "decisions": {
            j.phrase: {"label": j.label, "service": j.service, "reason": j.reason, "category": j.category}
            for j in judged
        },
        "negatives": negatives,
        "cost": usd,
        "seconds": round(time.monotonic() - started, 1),
    }


out = RUNS / args.name
done = load(out / "semantics.json", {})  # resumable: finished businesses are kept
targets = [
    b for b in businesses() if (not args.only or b["id"] in args.only.split(",")) and (args.only or b["id"] not in done)
]
lock = threading.Lock()


def run_and_save(b):
    r = run(b)
    with lock:
        done[r["id"]] = r
        save(out / "semantics.json", done)
    return r


with ThreadPoolExecutor(2) as pool:
    results = list(pool.map(run_and_save, targets)) or list(done.values())
save(out / "config.json", {**vars(args), "schema_failures": FAILURES})
print(
    f"{args.name}: {len(results)} businesses, cost {sum(r['cost'] for r in results):.2f} ₽, "
    f"max {max(r['seconds'] for r in results)} s"
)
