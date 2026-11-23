"""Labeling task files: 4 primary chunks (all queries) and 2 verification chunks (random 30% per business)."""

import random

from common import DATA, businesses, load, save


def brief(p: dict) -> dict:
    def texts(key):
        return [x["text"] for x in p.get(key) or [] if x and x.get("text")]

    return {
        "name": p.get("name"),
        "activity": (p.get("activity") or {}).get("text"),
        "services": [s["name"] + (f" ({s['price']})" if s.get("price") else "") for s in p.get("services", [])],
        "city": (p.get("city") or {}).get("text") or "не указан",
        "service_area": (p.get("service_area") or {}).get("text"),
        "not_offered": texts("not_offered"),
        "audience": texts("audience"),
    }


rows = load(DATA / "gold" / "queries.json")
profiles = {b["id"]: b for b in businesses()}
by_biz: dict[str, list] = {}
for r in rows:
    by_biz.setdefault(r["business"], []).append(r)


def task(ids: list[str], pick=lambda qs: qs):
    return [
        {
            "business": bid,
            "kind": profiles[bid]["kind"],
            "profile": brief(profiles[bid]["profile"]),
            "queries": [[q["qid"], q["phrase"]] for q in pick(by_biz[bid])],
        }
        for bid in ids
    ]


order = sorted(by_biz, key=lambda b: -len(by_biz[b]))
chunks = [[], [], [], []]
sizes = [0, 0, 0, 0]
for bid in order:  # balance chunks by size
    i = sizes.index(min(sizes))
    chunks[i].append(bid)
    sizes[i] += len(by_biz[bid])
for i, ids in enumerate(chunks):
    save(DATA / "gold" / "tasks" / f"primary_{i}.json", task(ids))
print("primary sizes", sizes)

rng = random.Random(11)
verify = sorted(by_biz)
half = [verify[::2], verify[1::2]]
for i, ids in enumerate(half):
    t = task(ids, lambda qs: rng.sample(qs, max(1, round(len(qs) * 0.3))))
    save(DATA / "gold" / "tasks" / f"verify_{i}.json", t)
    print("verify", i, sum(len(x["queries"]) for x in t))
