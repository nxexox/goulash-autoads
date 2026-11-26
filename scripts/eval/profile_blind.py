"""Blind packets for grading profiles: per site, the sources the model saw (identical for both arms), the gold
key facts (both graders, numbered) and the profiles under random labels X/Y. The label map is kept apart from the
graders in eval/runs/profile_blind/key.json. Free.

    python scripts/eval/profile_blind.py                                   # Qwen v1 vs v2
    python scripts/eval/profile_blind.py --name models --arms qwen3.6-35b-a3b__profile_v2 yandexgpt-5.1__profile_v2
"""

import argparse
import json
import random

from common import DATA, RUNS, load, save

ap = argparse.ArgumentParser()
ap.add_argument("--name", default="prompts")
ap.add_argument("--arms", nargs=2, default=["qwen3.6-35b-a3b__profile_v1", "qwen3.6-35b-a3b__profile_v2"])
args = ap.parse_args()
OUT = (
    RUNS / "profile_blind" / args.name if args.name != "prompts" else RUNS / "profile_blind"
)  # v1/v2 run is at the root
ARMS = args.arms
FIELDS = [
    "name",
    "activity",
    "services",
    "city",
    "address",
    "service_area",
    "audience",
    "advantages",
    "not_offered",
    "suggested_goals",
]
rng = random.Random(20261124)
key = {}
for f in ("profile_sites.json", "profile_sites_holdout.json"):
    for site in load(DATA / f):
        folder = RUNS / "profiles" / site["id"] / "prompts"
        if not all((folder / f"{a}.json").exists() for a in ARMS):
            continue
        runs = [load(folder / f"{a}.json") for a in ARMS]
        labels = ["X", "Y"]
        rng.shuffle(labels)
        key[site["id"]] = dict(zip(labels, ARMS, strict=True))
        gold = [x for g in sorted((DATA / "profile_gold").glob(f"{site['id']}_*.json")) for x in load(g)["facts"]]
        lines = [f"# Сайт {site['id']}", "", "## Эталонные ключевые факты", ""]
        lines += [f"{i}. [{x['cat']}] {x['quote']}" for i, x in enumerate(gold, 1)]
        for label in ("X", "Y"):
            profile = runs[labels.index(label)]["profile"]
            lines += [
                "",
                f"## Профиль {label}",
                "",
                "```json",
                json.dumps({k: profile.get(k) for k in FIELDS}, ensure_ascii=False, indent=1),
                "```",
            ]
        lines += ["", "## Источники (ровно то, что видела модель)", "", runs[0]["sources"]]
        (OUT / "packets").mkdir(parents=True, exist_ok=True)
        (OUT / "packets" / f"{site['id']}.md").write_text("\n".join(lines))
save(OUT / "key.json", key)
print(len(key), "packets")
