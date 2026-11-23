"""Held-out quality of negative words: a word that appears in a known good query can never become negative, so
in-sample collateral is ~0 by construction. Here, per business, gold queries are split into 5 folds; negatives are
rebuilt from the run's decisions WITHOUT the fold, then scored on the fold — how often a new good query is killed.

    python scripts/eval/negatives_cv.py base [--negatives module.function]
"""

import argparse
import importlib
import random
from collections import Counter

from common import DATA, RUNS, load

from autotarget.pipeline import semantics

ap = argparse.ArgumentParser()
ap.add_argument("runs", nargs="+")
ap.add_argument("--negatives", default="", help="variants.<module>.<function>(judged, profile) -> list[str]")
args = ap.parse_args()
gold = load(DATA / "gold" / "gold.json")
profiles = {b["id"]: b["profile"] for b in load(DATA / "businesses.json")}
stem = semantics._stem  # noqa: SLF001
build = semantics.negative_words
if args.negatives:
    mod, fn = args.negatives.rsplit(".", 1)
    func = getattr(importlib.import_module(mod), fn)
    build = None


def cv(run: dict, seed: int = 3):
    rng = random.Random(seed)
    good_hit = good_n = junk_vol_hit = junk_vol = 0
    killers = Counter()
    for b, res in run.items():
        qs = [g for g in gold if g["business"] == b]
        rng.shuffle(qs)
        for k in range(5):
            fold = qs[k::5]
            held = {g["phrase"] for g in fold}
            judged = [
                semantics.Judged(p, 0, d["label"], d["service"], d["reason"])
                for p, d in res["decisions"].items()
                if p not in held
            ]
            counts = {c["phrase"]: c["count"] for c in load(DATA / "candidates" / "base" / f"{b}.json")["candidates"]}
            judged = [
                semantics.Judged(j.phrase, counts.get(j.phrase, 10), j.label, j.service, j.reason) for j in judged
            ]
            negs = build(judged) if build else func(judged, profiles[b])
            stems = {stem(w) for w in negs}
            for g in fold:
                hit = [w for w in semantics.words_of(g["phrase"]) if stem(w) in stems]
                if g["label"] == "y":
                    good_n += 1
                    if hit:
                        good_hit += 1
                        killers.update(hit)
                elif g["label"] == "n":
                    junk_vol += g["count"]
                    junk_vol_hit += g["count"] if hit else 0
    return good_hit / good_n, junk_vol_hit / junk_vol, killers


for name in args.runs:
    collateral, coverage, killers = cv(load(RUNS / name / "semantics.json"))
    print(f"{name}: held-out collateral {collateral:.3f} (good queries killed), coverage {coverage:.3f} of junk volume")
    print("   top killer words:", ", ".join(f"{w}:{n}" for w, n in killers.most_common(30)))
