"""Where a run goes wrong: junk shown (by gold category), good queries lost (by cause), harmful negative words.

python scripts/eval/errors.py base [--examples 15]
"""

import argparse
from collections import Counter

from common import DATA, RUNS, load
from evaluate import per_query

ap = argparse.ArgumentParser()
ap.add_argument("run")
ap.add_argument("--examples", type=int, default=12)
args = ap.parse_args()
run = load(RUNS / args.run / "semantics.json")
rows = per_query(run, load(DATA / "gold" / "gold.json"))

fp = [r for r in rows if r["shown"] and r["label"] == "n"]
print(f"junk shown: {len(fp)}, by category:", Counter(r["category"] for r in fp).most_common())
for r in sorted(fp, key=lambda r: -r["count"])[: args.examples]:
    print(f"   FP {r['business']:12} {r['count']:6} {r['phrase']}  [{r['category']}]")


def cause(r):
    d = run[r["business"]]["decisions"].get(r["phrase"])
    if d is None:
        return "not judged"
    if d["reason"]:
        return "prefilter: " + d["reason"]
    if d["label"] != "relevant":
        return f"judge: {d['label']}"
    return "negative word"


fn = [r for r in rows if not r["shown"] and r["label"] == "y"]
print(f"\ngood lost: {len(fn)}, by cause:", Counter(cause(r) for r in fn).most_common())
for r in sorted(fn, key=lambda r: -r["count"])[: args.examples]:
    print(f"   FN {r['business']:12} {r['count']:6} {r['phrase']}  [{cause(r)}] {r['block_words'] or ''}")

harm = Counter()
for r in rows:
    if r["label"] == "y":
        for w in r["block_words"]:
            harm[(r["business"], w)] += 1
print(f"\nharmful negative words (block ≥1 good query): {len(harm)}")
print("  ", ", ".join(f"{w}({b[:6]}:{n})" for (b, w), n in harm.most_common(40)))
negs = sum(len(r["negatives"]) for r in run.values())
print(f"negative words total: {negs}, harmful share: {len(harm) / max(1, negs):.1%}")
