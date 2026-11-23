"""Share of «normal» ads (no hard defect by both graders' average) and what blocks the rest, per run.

A defect counts when the two graders' mean for the criterion is < 1 (at least one grader saw it).
    python scripts/eval/ads_defects.py round1 round2
"""

import sys
from collections import Counter, defaultdict

from common import DATA, load

HARD = ["lang", "match", "true", "cta", "safe"]
SOFT = ["fact", "distinct"]
for rnd in sys.argv[1:]:
    folder = DATA / "ads_grading" / rnd
    key = load(folder / "key.json")
    grades = defaultdict(dict)
    for path in sorted(folder.glob("grades_*.json")):
        for aid, g in load(path).items():
            grades[aid][path.stem.split("_")[-1]] = g
    by_run = defaultdict(list)
    for aid, gs in grades.items():
        by_run[key[aid]["run"]].append((aid, gs))
    print(f"== {rnd}")
    for run, items in sorted(by_run.items()):
        defects = Counter()
        normal = strict_normal = 0
        for _, gs in items:
            bad = [c for c in HARD if any(g[c] == 0 for g in gs.values())]
            defects.update(bad)
            normal += not bad
            strict_normal += not bad and not [c for c in SOFT if any(g[c] == 0 for g in gs.values())]
        n = len(items)
        print(
            f"{run:22} normal {normal / n:.2f} (+fact,distinct {strict_normal / n:.2f})  defects: "
            + ", ".join(f"{c} {v / n:.0%}" for c, v in defects.most_common())
        )
