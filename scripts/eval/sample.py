"""Gold-set sample: per business the 150 most frequent candidates + 50 random from the rest (count ≥ 10, ≤ 7 words —
rarer or longer phrases never reach the judge). Writes eval/data/gold/queries.json and labeling task files."""

import random

from common import DATA, businesses, load, save

from autotarget.pipeline import semantics

TOP, TAIL, SEED = 150, 50, 7
rng = random.Random(SEED)
rows = []
for b in businesses():
    data = load(DATA / "candidates" / "base" / f"{b['id']}.json")
    eligible = [
        c
        for c in data["candidates"]
        if c["count"] >= semantics.MIN_COUNT and len(semantics.words_of(c["phrase"])) <= semantics.MAX_WORDS
    ]
    eligible.sort(key=lambda c: -c["count"])
    top, rest = eligible[:TOP], eligible[TOP:]
    tail = rng.sample(rest, min(TAIL, len(rest)))
    for part, items in (("top", top), ("tail", tail)):
        for c in items:
            rows.append({"business": b["id"], "phrase": c["phrase"], "count": c["count"], "part": part})
    print(f"{b['id']:14} eligible={len(eligible):5} sampled={len(top) + len(tail)}")
for i, r in enumerate(rows):
    r["qid"] = i
save(DATA / "gold" / "queries.json", rows)
print("total", len(rows))
