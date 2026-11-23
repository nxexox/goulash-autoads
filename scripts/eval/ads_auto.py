"""Automatic ad metrics (no grader): rules pass, main query in a title, CTA, wrong-channel CTA, cost.

python scripts/eval/ads_auto.py ads_base ads_v2_nojudge_pro ...
"""

import re
import sys

from common import DATA, RUNS, businesses, load
from variants.ads_v2 import CTA, kind

from autotarget.pipeline import ads, semantics

stem = semantics._stem  # noqa: SLF001
tasks = {t["task"]: t for t in load(DATA / "ads_tasks.json")}
profiles = {b["id"]: b["profile"] for b in businesses()}
SALON_CTA = re.compile(r"\b(напишите в мессендж|запишитесь|приходите)", re.I)


def content(text):
    return {stem(w) for w in semantics.words_of(text) if len(w) > 2}


print(f"{'run':24}{'rules ok':>9}{'query↑title':>12}{'cta':>6}{'odd cta':>9}{'titles':>8}{'₽/ad':>7}")
for name in sys.argv[1:]:
    rows = load(RUNS / name / "ads.json")
    n = len(rows)
    q_hit = cta = odd = rules = titles = 0
    for r in rows:
        t = tasks[r["task"]]
        p = profiles[t["business"]]
        main = content(t["queries"][0]) if t["queries"] else content(t["service"]["name"])
        q_hit += any(main <= content(x) for x in r["titles"])
        cta += any(CTA.search(x) for x in r["texts"])
        odd += kind(p) == "онлайн-сервис" and any(SALON_CTA.search(x) for x in r["texts"])
        copy = ads.AdCopy(titles=r["titles"], texts=r["texts"])
        rules += not ads.check(copy, t["service"], p)[2] or r.get("rules_ok", False)
        titles += len(r["titles"])
    cost = sum(r["cost"] for r in rows) / n
    print(f"{name:24}{rules / n:9.2f}{q_hit / n:12.2f}{cta / n:6.2f}{odd:9d}{titles / n:8.1f}{cost:7.2f}")
