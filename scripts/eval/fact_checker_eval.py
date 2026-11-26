"""Can an LLM checker catch distorted facts in ads? Paid (cheap models). Over the blind-graded held-out ads of
round 4 (current generator and v5): the checker quotes, for every promise in the ad, the fact it comes from and
says whether the fact's conditions and scope survived; compared with the graders' «true» = 0.

    python scripts/eval/fact_checker_eval.py --model aliceai-llm-flash --dry
"""

import argparse
import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from common import DATA, RUNS, businesses, cost, load, patient, save
from fact_checker_eval_prompt import PROMPT
from pydantic import BaseModel
from variants import ads_v4

from autotarget import clients


class Claim(BaseModel):
    line: str
    claim: str
    fact: str
    ok: bool
    problem: str


class Verdict(BaseModel):
    claims: list[Claim]
    ok: bool


ap = argparse.ArgumentParser()
ap.add_argument("--model", required=True)
ap.add_argument("--dry", action="store_true")
args = ap.parse_args()
llm = patient(clients.llm_client())
profiles = {b["id"]: b["profile"] for b in businesses()}
tasks = {t["task"]: t for t in load(DATA / "ads_tasks_heldout.json")}
folder = DATA / "ads_grading" / "round4_heldout"
key = load(folder / "key.json")
truth = defaultdict(list)
for path in folder.glob("grades_*.json"):
    for aid, g in load(path).items():
        truth[aid].append(g["true"])
ads = {run: {a["task"]: a for a in load(RUNS / run / "ads.json")} for run in ("ads_base_ho", "ads_v5_ho")}
items = [(aid, k["run"], k["task"]) for aid, k in key.items()][: 3 if args.dry else None]


def check(item):
    aid, run, task = item
    t, ad = tasks[task], ads[run][task]
    profile = profiles[t["business"]]
    contacts = profile.get("contacts") or {}
    ways = [
        n
        for n, k in (("онлайн-запись", "booking"), ("телефон", "phones"), ("мессенджеры", "messengers"))
        if contacts.get(k)
    ]
    own, _ = ads_v4.scoped_advantages(t["business"], t["service"]["name"], profile)
    every = [a["text"] for a in profile.get("advantages") or [] if a.get("text")]
    facts = (
        [f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}"]
        + ads_v4.facts(t, profile)
        + [f"Другое преимущество бизнеса (только для услуг, к которым относится): {a}" for a in every if a not in own]
        + ([f"Способы связи: {', '.join(ways)}"] if ways else [])
    )
    user = (
        "Факты:\n"
        + "\n".join(f"- {f}" for f in facts)
        + "\n\nОбъявление:\n"
        + "\n".join(f"- {line}" for line in ad["titles"] + ad["texts"])
    )
    r = llm.complete_json(
        args.model, [{"role": "system", "content": PROMPT}, {"role": "user", "content": user}], Verdict
    )
    flagged = not r.data.ok or any(not c.ok for c in r.data.claims)
    return aid, run, flagged, [c.model_dump() for c in r.data.claims if not c.ok], cost(args.model, r.usage)


with ThreadPoolExecutor(6) as pool:
    results = list(pool.map(check, items))
spent = sum(r[4] for r in results)
stats = defaultdict(lambda: [0, 0, 0, 0])  # run -> tp, fp, fn, tn
for aid, run, flagged, _, _ in results:
    wrong = any(v == 0 for v in truth[aid])
    stats[run][0 if flagged and wrong else 1 if flagged else 2 if wrong else 3] += 1
for run, (tp, fp, fn, tn) in stats.items():
    print(f"{run:12} caught {tp}/{tp + fn} distorted ads, false alarms {fp}/{fp + tn}")
print(f"{args.model}: {len(results)} ads, {spent:.2f} ₽")
save(
    RUNS / f"fact_checker_{args.model}.json",
    [{"id": a, "run": r, "flagged": f, "problems": p} for a, r, f, p, _ in results],
)
if args.dry:
    print(json.dumps(results[:2], ensure_ascii=False)[:1500])
