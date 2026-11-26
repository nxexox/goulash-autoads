"""Profile check: how much of what a profile needs reaches the model. No LLM, free.

Against the gold key facts (eval/data/profile_gold/<site>_<grader>.json, quotes from the site):
- crawled — the quote is somewhere in the pages the crawler read (untruncated);
- in prompt — the quote is in the text the profile model gets (pages cut and capped as in production);
- junk — share of the prompt taken by pages a profile does not need (policies, FAQ, blog, vacancies…).

    python scripts/eval/crawler_eval.py                       # production crawl and source builder
    python scripts/eval/crawler_eval.py --snapshot snapshot_v2 --builder v2
"""

import argparse
import re
from collections import defaultdict

from common import DATA, RUNS, SITES_FILE, load

from autotarget.integrations.site_crawler import Page, SiteSnapshot
from autotarget.pipeline import research

ap = argparse.ArgumentParser()
ap.add_argument("--snapshot", default="snapshot")
ap.add_argument("--builder", default="prod")
ap.add_argument("--show-missed", action="store_true")
args = ap.parse_args()

JUNK = re.compile(
    r"polit|privacy|konfid|soglas|agree|oferta|offer|cookie|personal|terms|faq|vopros|blog|zhurnal|stat[ia]|"
    r"article|news|novost|vakans|rabota|career|job|thanks|spasibo|login|cart|korzin|search|tag",
    re.I,
)


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s.lower().replace("ё", "е").replace(" ", " "))


def build(snapshot: SiteSnapshot) -> str:
    if args.builder == "prod":
        return research._sources_text(research.Research(snapshot, "", None))
    from variants import sources_v2

    return sources_v2.sources_text(snapshot, "")


rows = []  # (site, grader, cat, crawled, in_prompt)
junk = {}
for site in load(DATA / SITES_FILE):
    path = RUNS / "profiles" / site["id"] / f"{args.snapshot}.json"
    if not path.exists() or not list((DATA / "profile_gold").glob(f"{site['id']}_*.json")):
        continue
    raw = load(path)
    snapshot = SiteSnapshot(**{**raw, "pages": [Page(**p) for p in raw["pages"]]})
    crawled = norm(" ".join(p.title + " " + p.text for p in snapshot.pages))
    prompt = build(snapshot)
    chunks = re.split(r"\n\n(?=### )", prompt)
    junk_chars = sum(len(c) for c in chunks if c.startswith("### http") and JUNK.search(c.split("\n", 1)[0]))
    junk[site["id"]] = (junk_chars / max(len(prompt), 1), len(prompt))
    prompt_n = norm(prompt)
    for gpath in sorted((DATA / "profile_gold").glob(f"{site['id']}_*.json")):
        grader = gpath.stem.rsplit("_", 1)[-1]
        for f in load(gpath)["facts"]:
            q = norm(f["quote"])
            rows.append((site["id"], grader, f["cat"], q in crawled, q in prompt_n, f["quote"]))


def share(xs):
    xs = list(xs)
    return f"{sum(xs) / len(xs):.2f}" if xs else "  - "


print(
    f"snapshot={args.snapshot} builder={args.builder}; {len(rows)} gold facts, graders {sorted({r[1] for r in rows})}"
)
print(f"\n{'site':14}{'facts':>6}{'crawled':>9}{'prompt':>8}{'junk':>7}{'chars':>8}")
by_site = defaultdict(list)
for r in rows:
    by_site[r[0]].append(r)
for site, rs in by_site.items():
    j, n = junk[site]
    print(f"{site:14}{len(rs):6}{share(r[3] for r in rs):>9}{share(r[4] for r in rs):>8}{j:7.2f}{n:8}")
mean_junk = sum(j for j, _ in junk.values()) / max(len(junk), 1)
mean_chars = sum(n for _, n in junk.values()) // max(len(junk), 1)
all_crawled, all_prompt = share(r[3] for r in rows), share(r[4] for r in rows)
print(f"{'ALL':14}{len(rows):6}{all_crawled:>9}{all_prompt:>8}{mean_junk:7.2f}{mean_chars:8}")
print(f"\n{'category':12}{'facts':>6}{'crawled':>9}{'prompt':>8}")
by_cat = defaultdict(list)
for r in rows:
    by_cat[r[2]].append(r)
for cat, rs in sorted(by_cat.items()):
    print(f"{cat:12}{len(rs):6}{share(r[3] for r in rs):>9}{share(r[4] for r in rs):>8}")
by_grader = defaultdict(list)
for r in rows:
    by_grader[r[1]].append(r)
print("\nby grader: " + ", ".join(f"{g}: prompt {share(r[4] for r in rs)} of {len(rs)}" for g, rs in by_grader.items()))
if args.show_missed:
    for r in rows:
        if not r[4]:
            print(f"  missed {r[0]:13} {r[2]:9} {'crawled' if r[3] else 'NOT CRAWLED':12} {r[5][:90]}")
