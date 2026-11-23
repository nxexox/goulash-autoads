"""Inter-annotator agreement: primary labels vs independent verification labels (Cohen's kappa, per business)."""

import json
from collections import Counter

from common import DATA, load

primary, verify = {}, {}
for p in (DATA / "gold" / "labels").glob("primary_*.json"):
    primary.update(load(p))
for p in (DATA / "gold" / "labels").glob("verify_*.json"):
    verify.update(load(p))
queries = {str(q["qid"]): q for q in load(DATA / "gold" / "queries.json")}


def kappa(pairs):
    n = len(pairs)
    po = sum(a == b for a, b in pairs) / n
    ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / n / n
    return (po - pe) / (1 - pe) if pe < 1 else 1.0, po


both = [q for q in verify if q in primary]
three = [(primary[q][0], verify[q][0]) for q in both]
binary = [(primary[q][0] == "y", verify[q][0] == "y") for q in both]
strict = [(a, b) for a, b in three if "m" not in (a, b)]  # y vs n where neither said «maybe»
print(f"overlap {len(both)} of {len(verify)} verify, {len(primary)} primary of {len(queries)}")
for name, pairs in (("3-class", three), ("show=y", binary), ("y vs n (no m)", strict)):
    k, po = kappa(pairs)
    print(f"{name:14} agreement {po:.3f} kappa {k:.3f} n={len(pairs)}")
print("confusion primary→verify", Counter(three).most_common())
by_biz = {}
for q in both:
    by_biz.setdefault(queries[q]["business"], []).append((primary[q][0], verify[q][0]))
for b, pairs in sorted(by_biz.items()):
    k, po = kappa(pairs) if len(pairs) > 5 else (float("nan"), 0)
    print(f"  {b:14} n={len(pairs):3} agree={po:.2f} kappa={k:.2f}")
dis = [
    (queries[q]["business"], queries[q]["phrase"], primary[q], verify[q]) for q in both if primary[q][0] != verify[q][0]
]
json.dump(dis, open(DATA / "gold" / "disagreements.json", "w"), ensure_ascii=False, indent=0)
print("disagreements", len(dis))
