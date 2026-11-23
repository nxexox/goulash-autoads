"""Candidate queries per business, as the production pipeline sees them: seeds (given prompt) → Wordstat tails
in the business region → rule prefilter flags. Writes eval/data/candidates/<id>.json.

    python scripts/eval/collect.py [--seeds-prompt seeds_v1] [--tag base]
"""

import argparse

from common import DATA, businesses, cost, save

from autotarget import clients, prompts
from autotarget.pipeline import geo, semantics

parser = argparse.ArgumentParser()
parser.add_argument("--seeds-prompt", default="seeds_v1")
parser.add_argument("--model", default="aliceai-llm-flash")
parser.add_argument("--tag", default="base")
parser.add_argument("--only", default="")
args = parser.parse_args()

semantics.SEEDS_PROMPT = args.seeds_prompt
llm, wordstat = clients.llm_client(), clients.wordstat_client()
dictionary = geo.dictionary() or []


def region_of(profile: dict) -> list[int]:
    city = ((profile.get("city") or {}).get("text") or "").lower().replace("ё", "е")
    row = next(
        (
            r
            for r in dictionary
            if r["GeoRegionType"] == "City" and r["GeoRegionName"].lower().replace("ё", "е") == city
        ),
        None,
    )
    return [row["GeoRegionId"]] if row else [geo.RUSSIA]


total = 0.0
for b in businesses():
    if args.only and b["id"] not in args.only.split(","):
        continue
    profile = b["profile"]
    seeds, usage = semantics.generate_seeds(profile, llm, args.model)
    regions = region_of(profile)
    candidates = semantics.expand(seeds, regions, wordstat)
    kept, rejected = semantics.prefilter(candidates)
    rejected_reason = {j.phrase: j.reason for j in rejected}
    price = cost(args.model, usage)
    total += price
    save(
        DATA / "candidates" / args.tag / f"{b['id']}.json",
        {
            "id": b["id"],
            "regions": regions,
            "seeds": [{"phrase": p, "service": sv} for p, sv in seeds],
            "seed_cost": price,
            "candidates": [
                {"phrase": c.phrase, "count": c.count, "seed": c.seed, "prefilter": rejected_reason.get(c.phrase, "")}
                for c in candidates
            ],
        },
    )
    print(f"{b['id']:14} region={regions} seeds={len(seeds)} candidates={len(candidates)} kept={len(kept)}")
print(f"seeds cost {total:.2f} ₽; prompt {prompts.load(args.seeds_prompt)[:0]}")
