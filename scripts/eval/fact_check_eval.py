"""How well the code fact check catches what the blind graders marked wrong. Free.

For each graded profile (both blind runs), every item the check removes is matched to the grader's verdict on it:
precision — removed items the grader called unsupported/wrong; recall — grader errors the check removed.

    python scripts/eval/fact_check_eval.py
"""

from collections import Counter, defaultdict

from common import RUNS, load

from autotarget.pipeline import fact_check
from autotarget.pipeline.schemas import BusinessProfile

FIELDS = {"address": "address", "city": "city", "price": "services", "advantage": "advantages", "guess": "not_offered"}
BAD = ("unsupported", "wrong")


def items(profile: dict) -> list[tuple[str, str]]:
    out = []
    if profile.get("address"):
        out.append(("address", profile["address"]["text"]))
    if profile.get("city"):
        out.append(("city", profile["city"]["text"]))
    return out


def verdict(grade: dict, kind: str, text: str) -> str:
    key = fact_check.norm(text)[:25]
    for c in grade["claims"]:
        if c["field"] == FIELDS[kind] and key and key in fact_check.norm(c["text"]):
            return c["v"]
    return "?"


table = defaultdict(Counter)  # kind -> (removed?, verdict) counts
examples = []
for root in (RUNS / "profile_blind", RUNS / "profile_blind" / "models"):
    for site, labels in load(root / "key.json").items():
        grade = load(root / "grades" / f"{site}.json")
        for label, arm in labels.items():
            run = load(RUNS / "profiles" / site / "prompts" / f"{arm}.json")
            fields = {k: run["profile"][k] for k in BusinessProfile.model_fields}
            original = BusinessProfile.model_validate(fields)
            checked, _ = fact_check.check(original, run["sources"])
            after = set(items(checked.model_dump()))
            for kind, text in items(original.model_dump()):
                removed = (kind, text) not in after
                if kind == "city":
                    removed = checked.city is not None and checked.city.source is None and original.city.source
                v = verdict(grade[label], kind, text)
                table[kind][(bool(removed), v in BAD)] += 1
                if removed or v in BAD:
                    examples.append((kind, bool(removed), v, site, text[:70]))

print(f"{'kind':10}{'removed':>8}{'of them bad':>12}{'precision':>10}{'bad total':>10}{'caught':>8}{'recall':>8}")
for kind, c in table.items():
    removed = c[(True, True)] + c[(True, False)]
    bad = c[(True, True)] + c[(False, True)]
    print(
        f"{kind:10}{removed:8}{c[(True, True)]:12}{c[(True, True)] / removed if removed else 0:10.2f}"
        f"{bad:10}{c[(True, True)]:8}{c[(True, True)] / bad if bad else 0:8.2f}"
    )
print("\nremoved but graded fine (false alarms) and missed errors:")
for kind, removed, v, site, text in sorted(examples):
    if removed != (v in BAD):
        print(f"  {kind:10} {'REMOVED' if removed else 'missed':8} {v:11} {site:13} {text}")
