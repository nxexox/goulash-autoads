"""Profile prompt experiment (variant B): profile_v1 vs profile_v2 on the same input, Qwen on all sites and Pro
with v2 on a subset. Paid. Input: the production crawler offline (snapshot_v2.json), no web search (the same for
both prompts, it does not change the difference), sources capped at 30k chars (-14% tokens, -1 p.p. facts).

    python scripts/eval/profile_prompts.py --dry          # one site, one call per arm: real tokens and cost
    python scripts/eval/profile_prompts.py                # everything not done yet (resumable)

Results: eval/runs/profiles/<id>/prompts/<model>__<prompt>.json
"""

import argparse
import time
from dataclasses import asdict

from common import DATA, RUNS, cost, load, patient, save

from autotarget import clients
from autotarget.integrations.llm import Usage
from autotarget.integrations.site_crawler import Page, SiteSnapshot
from autotarget.pipeline import research

QWEN, PRO = "qwen3.6-35b-a3b", "yandexgpt-5.1"
PRO_SITES = [
    "nebo",
    "pilkinail",
    "dvs-avto",
    "coffeecake",
    "zasorich",
    "inside-remont",
    "gazelkin",
    "js-service",
    "dulito",
    "welcomevet",
]  # noqa: E501 — local, b2c, long price lists, contradictions
ARMS = [(QWEN, "profile_v1", None), (QWEN, "profile_v2", None), (PRO, "profile_v2", PRO_SITES)]
SOURCE_CAP = 30_000

ap = argparse.ArgumentParser()
ap.add_argument("--dry", action="store_true")
ap.add_argument("--only", nargs="*")
ap.add_argument("--models", nargs="*", help="only these models, e.g. qwen3.6-35b-a3b")
args = ap.parse_args()

research.MAX_SOURCE_CHARS = SOURCE_CAP
llm = patient(clients.llm_client())
sites = [s["id"] for f in ("profile_sites.json", "profile_sites_holdout.json") for s in load(DATA / f)]
sites = [  # graded sites with the cached crawl (pedant was unavailable when the HTML was cached)
    s
    for s in sites
    if list((DATA / "profile_gold").glob(f"{s}_*.json")) and (RUNS / "profiles" / s / "snapshot_v2.json").exists()
]
total = 0.0

for model, prompt, subset in ARMS:
    for site in ["nebo"] if args.dry else sites:
        if (
            (subset and site not in subset)
            or (args.only and site not in args.only)
            or (args.models and model not in args.models)
        ):
            continue
        out = RUNS / "profiles" / site / "prompts" / f"{model}__{prompt}.json"
        if out.exists():
            continue
        raw = load(RUNS / "profiles" / site / "snapshot_v2.json")
        snapshot = SiteSnapshot(**{**raw, "pages": [Page(**p) for p in raw["pages"]]})
        found = research.Research(snapshot, "", Usage())
        research.PROFILE_PROMPT = prompt
        started = time.monotonic()
        try:
            result = research.build_profile(found, llm, model)
        except Exception as e:  # noqa: BLE001 — a failed call is a result too; nothing is saved, rerun retries it
            print(f"{site:14} {model:16} {prompt}: failed {e!r:.200}")
            continue
        price = cost(model, result.usage)
        total += price
        save(
            out,
            {
                "profile": research.profile_data(result, snapshot),
                "sources": research._sources_text(found),
                "usage": asdict(result.usage),
                "cost": price,
                "seconds": round(time.monotonic() - started, 1),
            },
        )
        print(
            f"{site:14} {model:16} {prompt}: in {result.usage.input_tokens:6} out {result.usage.output_tokens:5} "
            f"{price:5.2f} ₽"
        )
print(f"cost this run {total:.2f} ₽")
