"""Unblind the profile grades and compare the two arms per site. Free.

    python scripts/eval/profile_blind_report.py                 # Qwen v1 vs v2
    python scripts/eval/profile_blind_report.py --name models   # Qwen v2 vs Pro v2

Coverage: gold key facts in the profile (yes 1, partial 0.5, na excluded). Errors: claims unsupported or wrong
against the sources the model saw; vague: true but generic advantages.
"""

import argparse
import random
from collections import Counter
from math import comb

from common import RUNS, load

ap = argparse.ArgumentParser()
ap.add_argument("--name", default="prompts")
args = ap.parse_args()
root = RUNS / "profile_blind" if args.name == "prompts" else RUNS / "profile_blind" / args.name
key = load(root / "key.json")
arms = sorted({a for m in key.values() for a in m.values()})
per = {}  # site -> arm -> stats
notes = []
prefer = Counter()
for site, labels in key.items():
    grade = load(root / "grades" / f"{site}.json")
    if not grade:
        continue
    per[site] = {}
    for label, arm in labels.items():
        g = grade[label]
        cov = [{"yes": 1, "partial": 0.5, "no": 0}[c["v"]] for c in g["coverage"] if c["v"] != "na"]
        claims = Counter(c["v"] for c in g["claims"] if c["field"] != "not_offered")  # facts
        claims.update(f"no_{c['v']}" for c in g["claims"] if c["field"] == "not_offered")  # guesses by design
        per[site][arm] = {"cov": sum(cov), "n": len(cov), "claims": claims}
        notes += [
            (arm, site, c["v"], c["field"], c["text"], c.get("note", ""))
            for c in g["claims"]
            if c["v"] in ("unsupported", "wrong") and (c["field"] != "not_offered" or c["v"] == "wrong")
        ]
    prefer[labels.get(grade["prefer"], "tie")] += 1


def stats(arm, sites):
    cov = sum(per[s][arm]["cov"] for s in sites) / sum(per[s][arm]["n"] for s in sites)
    c = sum((per[s][arm]["claims"] for s in sites), Counter())
    total = sum(c.values())
    return cov, c, total


sites = sorted(per)
print(f"{len(sites)} sites; preferred: {dict(prefer)}")
for arm in arms:
    cov, c, total = stats(arm, sites)
    facts = sum(v for k, v in c.items() if not k.startswith("no_"))
    guesses = total - facts
    err = c["unsupported"] + c["wrong"]
    print(
        f"{arm:30} coverage {cov:.3f}  facts {facts:4} ({facts / len(sites):.1f}/profile)  errors {err:3} "
        f"({err / facts:.1%}: unsupported {c['unsupported']}, wrong {c['wrong']})  vague {c['vague']}  "
        f"| not_offered {guesses}, contradicts the site {c['no_wrong']}"
    )
a, b = arms
diffs = [per[s][b]["cov"] / per[s][b]["n"] - per[s][a]["cov"] / per[s][a]["n"] for s in sites]
better, worse = sum(d > 0 for d in diffs), sum(d < 0 for d in diffs)
m = better + worse
sign_p = min(1, 2 * sum(comb(m, i) for i in range(min(better, worse) + 1)) / 2**m) if m else 1
print(f"coverage {b} - {a}: sites better {better} worse {worse}, sign p={sign_p:.3f}")
rng = random.Random(1)
boot = []
for _ in range(10000):
    pick = rng.choices(sites, k=len(sites))
    boot.append(
        sum(per[s][b]["cov"] for s in pick) / sum(per[s][b]["n"] for s in pick)
        - sum(per[s][a]["cov"] for s in pick) / sum(per[s][a]["n"] for s in pick)
    )
boot.sort()
print(f"bootstrap coverage diff {sum(boot) / len(boot):+.3f} CI [{boot[250]:+.3f}; {boot[9750]:+.3f}]")
print("\nby site (coverage, errors):")
for s in sites:
    row = "  ".join(
        f"{per[s][x]['cov'] / per[s][x]['n']:.2f}/{per[s][x]['claims']['unsupported'] + per[s][x]['claims']['wrong']}"
        for x in arms
    )
    print(f"  {s:14} {row}")
print("\nerrors:")
for n in sorted(notes):
    print(f"  {n[0][:24]:24} {n[1]:13} {n[2]:11} {n[3]:12} {n[4][:60]} — {n[5][:90]}")
