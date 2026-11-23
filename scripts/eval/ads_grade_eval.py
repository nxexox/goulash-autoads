"""Unblind ad grades: per run mean overall, share launch-ready (overall ≥ 4), criteria; grader agreement;
paired sign test of each run against the base on the same tasks.

    python scripts/eval/ads_grade_eval.py round1 --base ads_base
"""

import argparse
from collections import defaultdict
from math import comb

from common import DATA, load

ap = argparse.ArgumentParser()
ap.add_argument("round")
ap.add_argument("--base", default="ads_base")
args = ap.parse_args()
folder = DATA / "ads_grading" / args.round
key = load(folder / "key.json")
grades = defaultdict(dict)  # ad id -> grader -> grade
for path in sorted(folder.glob("grades_*.json")):
    grader = path.stem.split("_")[-1]
    for aid, g in load(path).items():
        grades[aid][grader] = g
CRIT = ["lang", "match", "fact", "cta", "true", "safe", "distinct"]

pairs = [(g["A"]["overall"], g["B"]["overall"]) for g in grades.values() if "A" in g and "B" in g]
exact = sum(a == b for a, b in pairs) / len(pairs)
near = sum(abs(a - b) <= 1 for a, b in pairs) / len(pairs)
ready = sum((a >= 4) == (b >= 4) for a, b in pairs) / len(pairs)
print(
    f"graders: {len(pairs)} ads double-graded; overall exact {exact:.2f}, within ±1 {near:.2f}, "
    f"launch-ready agreement {ready:.2f}"
)


def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else 0.0


by_run = defaultdict(dict)  # run -> task -> averaged grade
for aid, gs in grades.items():
    k = key[aid]
    avg = {c: mean(g[c] for g in gs.values()) for c in CRIT + ["overall"]}
    by_run[k["run"]][k["task"]] = avg
print(f"\n{'run':24}{'overall':>8}{'ready≥4':>8}" + "".join(f"{c:>9}" for c in CRIT))
for run, tasks in sorted(by_run.items()):
    rows = list(tasks.values())
    print(
        f"{run:24}{mean(r['overall'] for r in rows):8.2f}{mean(r['overall'] >= 4 for r in rows):8.2f}"
        + "".join(f"{mean(r[c] for r in rows):9.2f}" for c in CRIT)
    )

base = by_run.get(args.base, {})
for run, tasks in sorted(by_run.items()):
    if run == args.base:
        continue
    common_tasks = [t for t in tasks if t in base]
    wins = sum(tasks[t]["overall"] > base[t]["overall"] for t in common_tasks)
    losses = sum(tasks[t]["overall"] < base[t]["overall"] for t in common_tasks)
    n = wins + losses
    p = min(1.0, 2 * sum(comb(n, k) for k in range(min(wins, losses) + 1)) / 2**n) if n else 1.0
    print(f"{run} vs {args.base}: better {wins}, worse {losses}, ties {len(common_tasks) - n}, sign test p={p:.4f}")
