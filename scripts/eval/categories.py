"""Accuracy of the judge's reason class on gold «n» queries the judge also rejected.

python scripts/eval/categories.py j3_flash
"""

import sys
from collections import Counter

from common import DATA, RUNS, load

GOLD_TO_CODE = {"other_meaning": "meaning", "not_offered": "absent"}
gold = load(DATA / "gold" / "gold.json")
for name in sys.argv[1:]:
    run = load(RUNS / name / "semantics.json")
    pairs = []
    for g in gold:
        d = run.get(g["business"], {}).get("decisions", {}).get(g["phrase"])
        if g["label"] == "n" and d and d["label"] == "irrelevant" and not d.get("reason"):
            pairs.append((GOLD_TO_CODE.get(g["category"], g["category"]), d.get("category") or "other", g["count"]))
    acc = sum(a == b for a, b, _ in pairs) / len(pairs)
    vol = sum(c for a, b, c in pairs if a == b) / sum(c for *_, c in pairs)
    print(f"{name}: {len(pairs)} rejected junk queries; class accuracy {acc:.2f} (by volume {vol:.2f})")
    per = Counter(a for a, _, _ in pairs)
    hit = Counter(a for a, b, _ in pairs if a == b)
    print("  recall by gold class:", ", ".join(f"{k} {hit[k] / v:.2f} (n={v})" for k, v in per.most_common()))
    print("  most common confusions:", Counter((a, b) for a, b, _ in pairs if a != b).most_common(8))
