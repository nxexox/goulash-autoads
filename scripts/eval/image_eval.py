"""Pictures, measured: scene descriptions by prompt v1 (the 25.11 probe) and v2 (the service) for every eval business,
then (with --draw) one square picture per version. Blind grading files go to eval/data/image_grading/<out>/.

    python scripts/eval/image_eval.py --out round1            # scenes only, ~1 ₽
    python scripts/eval/image_eval.py --out round1 --draw     # + 2 pictures a business, 2.23 ₽ each
"""

import argparse
import json
import random
from concurrent.futures import ThreadPoolExecutor

from common import DATA, RUNS, businesses, cost, load, patient, save

from autotarget import clients
from autotarget.pipeline import images

ap = argparse.ArgumentParser()
ap.add_argument("--out", required=True)
ap.add_argument("--draw", action="store_true")
ap.add_argument("--limit", type=int, default=12)
ap.add_argument("--versions", default="", help="v1=image_scene_v1,v3=image_scene_v3")
args = ap.parse_args()

MODEL, ART = "qwen3.6-35b-a3b", "aliceai-image-art-3.0"
VERSIONS = dict(v.split("=") for v in (args.versions or "v1=image_scene_v1,v2=image_scene_v2").split(","))
OUT = DATA / "image_grading" / args.out
PICS = RUNS / "images" / args.out
spent = [0.0]


class Priced:
    def __init__(self, llm):
        self.llm = llm

    def complete_json(self, model, *a, **kw):
        r = self.llm.complete_json(model, *a, **kw)
        spent[0] += cost(model, r.usage)
        return r

    def generate_image(self, *a, **kw):
        spent[0] += 2.23
        return self.llm.generate_image(*a, **kw)


llm = Priced(patient(clients.llm_client()))
chosen = [b for b in businesses() if b["profile"].get("services")][: args.limit]


def one(b):
    service = b["profile"]["services"][0]["name"]
    row = {"business": b["id"], "service": service}
    for version, prompt in VERSIONS.items():
        row[version] = images.scenes(service, b["profile"], llm, MODEL, prompt)
    return row


saved = load(OUT / "scenes.json")
if saved is None:
    with ThreadPoolExecutor(4) as ex:
        saved = list(ex.map(one, chosen))
    save(OUT / "scenes.json", saved)

rng = random.Random(7)
tasks, key = [], {}
for row in saved:
    b = next(x for x in chosen if x["id"] == row["business"])
    p = b["profile"]
    brief = {
        "name": p.get("name"),
        "activity": (p.get("activity") or {}).get("text"),
        "service": row["service"],
        "facts": [a["text"] for a in p.get("advantages") or [] if a.get("text")],
    }
    versions = list(VERSIONS)
    rng.shuffle(versions)
    for v in versions:
        item_id = f"s{rng.randrange(10**6):06d}"
        key[item_id] = {"business": row["business"], "version": v}
        item = {"id": item_id, "business": brief, "scene": (row[v] or [""])[0]}
        if args.draw and item["scene"]:
            PICS.mkdir(parents=True, exist_ok=True)
            path = PICS / f"{item_id}.jpg"
            if not path.exists():
                try:
                    path.write_bytes(llm.generate_image(ART, item["scene"], "1024x1024"))
                except Exception as exc:  # noqa: BLE001 — one refused picture must not lose the paid run
                    item["error"] = repr(exc)[:200]
            item["image"] = str(path)
        tasks.append(item)
save(OUT / "task.json", {"items": tasks})
save(OUT / "key.json", key)
print(f"{len(saved)} businesses, {len(tasks)} items; spent {spent[0]:.2f} ₽")
print(json.dumps(saved[:2], ensure_ascii=False, indent=1)[:1500])
