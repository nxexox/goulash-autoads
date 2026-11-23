"""Metrics of query selection against the gold set.

A query is shown when the system labels it relevant AND none of its words is a negative word (Direct drops such
a phrase). Gold «m» (maybe) queries are left out of precision/recall: neither showing nor dropping them is wrong.

    python scripts/eval/evaluate.py base v2 [--vs base]   # metrics per run; McNemar + bootstrap against --vs
"""

import argparse
import random

from common import DATA, RUNS, load, save

from autotarget.pipeline import semantics

stem = semantics._stem  # noqa: SLF001 — same stemming Direct-like matching the pipeline uses


def blocked_by(phrase: str, negatives: set[str]) -> set[str]:
    return {w for w in semantics.words_of(phrase) if stem(w) in negatives}


SHOW = {"relevant"}


def per_query(run: dict, gold: list[dict]) -> list[dict]:
    rows = []
    for b, res in run.items():
        negs = {stem(w) for w in res["negatives"]}
        for g in (q for q in gold if q["business"] == b):
            d = res["decisions"].get(g["phrase"])
            relevant = bool(d and d["label"] in SHOW)
            block = blocked_by(g["phrase"], negs)
            rows.append(
                {
                    **g,
                    "relevant": relevant,
                    "blocked": bool(block),
                    "shown": relevant and not block,
                    "judged": d is not None,
                    "block_words": sorted(block),
                }
            )
    return rows


def metrics(rows: list[dict]) -> dict:
    yn = [r for r in rows if r["label"] in "yn"]
    tp = sum(r["shown"] and r["label"] == "y" for r in yn)
    fp = sum(r["shown"] and r["label"] == "n" for r in yn)
    fn = sum(not r["shown"] and r["label"] == "y" for r in yn)
    p = tp / (tp + fp) if tp + fp else 0
    rc = tp / (tp + fn) if tp + fn else 0
    vol = lambda xs: sum(r["count"] for r in xs)  # noqa: E731
    shown = [r for r in yn if r["shown"]]
    ys, ns = [r for r in yn if r["label"] == "y"], [r for r in yn if r["label"] == "n"]
    out = {
        "precision": p,
        "recall": rc,
        "f1": 2 * p * rc / (p + rc) if p + rc else 0,
        "waste_vol": vol(r for r in shown if r["label"] == "n") / vol(shown) if shown else 0,  # money on junk
        "lost_vol": vol(r for r in ys if not r["shown"]) / vol(ys) if ys else 0,  # demand we never show to
        "neg_collateral": sum(r["blocked"] for r in ys) / len(ys) if ys else 0,  # good queries killed by negatives
        "neg_coverage": vol(r for r in ns if r["blocked"]) / vol(ns) if ns else 0,  # junk demand cut by negatives
        "judge_recall": sum(r["relevant"] for r in ys) / len(ys) if ys else 0,  # before negatives
        "judge_precision": sum(r["relevant"] and r["label"] == "y" for r in yn)
        / max(1, sum(r["relevant"] for r in yn)),
        "n": len(yn),
    }
    jp, jr = out["judge_precision"], out["judge_recall"]
    out["judge_f1"] = 2 * jp * jr / (jp + jr) if jp + jr else 0
    return out


def bootstrap(rows_a, rows_b, key, n=1000, seed=1):
    """Cluster bootstrap over businesses: CI of metric(b) − metric(a)."""
    rng = random.Random(seed)
    biz = sorted({r["business"] for r in rows_a})
    ia = {b: [r for r in rows_a if r["business"] == b] for b in biz}
    ib = {b: [r for r in rows_b if r["business"] == b] for b in biz}
    diffs = []
    for _ in range(n):
        pick = [rng.choice(biz) for _ in biz]
        a = [r for b in pick for r in ia[b]]
        bb = [r for b in pick for r in ib[b]]
        diffs.append(metrics(bb)[key] - metrics(a)[key])
    diffs.sort()
    return diffs[int(0.025 * n)], diffs[int(0.975 * n)]


def mcnemar(rows_a, rows_b):
    """Exact two-sided McNemar on per-query correctness (gold y/n)."""
    from math import comb

    ok = lambda r: r["shown"] == (r["label"] == "y")  # noqa: E731
    pairs = [(ok(a), ok(b)) for a, b in zip(rows_a, rows_b, strict=True) if a["label"] in "yn"]
    b01 = sum(not a and b for a, b in pairs)
    b10 = sum(a and not b for a, b in pairs)
    n = b01 + b10
    p = min(1.0, 2 * sum(comb(n, k) for k in range(min(b01, b10) + 1)) / 2**n) if n else 1.0
    return b01, b10, p


def cost_of(run: dict) -> float:
    return sum(r["cost"] for r in run.values()) / len(run)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--vs", default="")
    ap.add_argument("--show-partial", action="store_true", help="J3: partial is shown too")
    args = ap.parse_args()
    if args.show_partial:
        SHOW.add("partial")
    gold = load(DATA / "gold" / "gold.json")
    keys = ["judge_precision", "judge_recall", "judge_f1", "precision", "recall", "f1", "waste_vol", "lost_vol"]
    print(f"{'run':16}" + "".join(f"{k:>15}" for k in keys) + f"{'₽/campaign':>12}")
    base_rows = per_query(load(RUNS / args.vs / "semantics.json"), gold) if args.vs else None
    for name in args.runs:
        run = load(RUNS / name / "semantics.json")
        rows = per_query(run, gold)
        m = metrics(rows)
        save(RUNS / name / "metrics.json", m)
        print(f"{name:16}" + "".join(f"{m[k]:15.3f}" for k in keys) + f"{cost_of(run):12.2f}")
        if base_rows and name != args.vs:
            b01, b10, p = mcnemar(base_rows, rows)
            lo, hi = bootstrap(base_rows, rows, "f1")
            print(
                f"{'':16}vs {args.vs}: fixed {b01}, broke {b10}, McNemar p={p:.4f}; ΔF1 95% CI [{lo:+.3f}, {hi:+.3f}]"
            )
