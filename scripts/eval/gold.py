"""Final gold labels: primary annotator, overridden by adjudication where the two annotators disagreed."""

from common import DATA, load, save

primary = {}
for p in sorted((DATA / "gold" / "labels").glob("primary_*.json")):
    primary.update(load(p))
adjudicated = {}
for line in (DATA / "gold" / "adjudication.txt").read_text().splitlines():
    if line and not line.startswith("#"):
        b, phrase, label, category = line.split("|")
        adjudicated[(b, phrase)] = [label, category]
rows = []
for q in load(DATA / "gold" / "queries.json"):
    label, category = adjudicated.get((q["business"], q["phrase"]), primary[str(q["qid"])])
    rows.append({**q, "label": label, "category": category if label == "n" else ""})
save(DATA / "gold" / "gold.json", rows)
from collections import Counter  # noqa: E402

print(len(rows), Counter(r["label"] for r in rows), "adjudicated", len(adjudicated))
print(Counter(r["category"] for r in rows if r["label"] == "n").most_common())
