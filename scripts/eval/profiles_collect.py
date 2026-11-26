"""Profile check, step 1: collect profiles of real sites with the production code (crawler → web search →
profile_v1), keeping every source the model saw, so graders can verify each fact against the input.

    python scripts/eval/profiles_collect.py --crawl-only     # free: which sites can be read at all
    python scripts/eval/profiles_collect.py                  # paid: web search (Flash) + profile (Pro)
    python scripts/eval/profiles_collect.py --model qwen3.6-35b-a3b --only nebo   # same sources, other model

Results: eval/runs/profiles/<id>/{snapshot,search,profile_<model>}.json (resumable, nothing is redone).
"""

import argparse
from dataclasses import asdict
from urllib.parse import urlparse

from common import DATA, RUNS, SITES_FILE, cost, load, patient, save

from autotarget import clients
from autotarget.integrations.llm import SearchResult, Usage
from autotarget.integrations.site_crawler import Page, SiteSnapshot
from autotarget.pipeline import research

ap = argparse.ArgumentParser()
ap.add_argument("--crawl-only", action="store_true")
ap.add_argument("--model", default="yandexgpt-5.1")
ap.add_argument("--search-model", default="aliceai-llm-flash")
ap.add_argument("--only", nargs="*")
args = ap.parse_args()

SITES = load(DATA / SITES_FILE)
OUT = RUNS / "profiles"
crawler = clients.site_crawler()
llm = None if args.crawl_only else patient(clients.llm_client())
total = 0.0

for site in SITES:
    if args.only and site["id"] not in args.only:
        continue
    folder = OUT / site["id"]
    snap_path = folder / "snapshot.json"
    if snap_path.exists():
        raw = load(snap_path)
        snapshot = SiteSnapshot(**{**raw, "pages": [Page(**p) for p in raw["pages"]]})
    else:
        try:
            snapshot = crawler.crawl(site["url"])
        except Exception as e:  # a dead site is a result too
            print(f"{site['id']:14} crawl failed: {e}")
            continue
        save(snap_path, asdict(snapshot))
    chars = sum(len(p.text) for p in snapshot.pages)
    print(
        f"{site['id']:14} pages {len(snapshot.pages):2}  text {chars:6}  robots {snapshot.blocked_by_robots!s:5}  "
        f"phones {len(snapshot.phones)} booking {len(snapshot.booking)}"
    )
    if args.crawl_only:
        continue

    search_path = folder / "search.json"
    if search_path.exists():
        s = load(search_path)
        search = SearchResult(s["text"], Usage(**s["usage"]))
    else:
        title = snapshot.pages[0].title if snapshot.pages else ""
        domain = urlparse(snapshot.url).netloc.removeprefix("www.")
        search = llm.web_search(
            args.search_model,
            f"{title} {domain}: адрес, район, часы работы, рейтинг и отзывы на Яндекс Картах и 2ГИС, цены. "
            "Ответь фактами со ссылками на источники.",
        )  # the query of research.collect, kept in sync by hand
        save(search_path, {"text": search.text, "usage": asdict(search.usage)})
        total += cost(args.search_model, search.usage)

    prof_path = folder / f"profile_{args.model}.json"
    if prof_path.exists():
        continue
    found = research.Research(snapshot, search.text, search.usage)
    try:
        result = research.build_profile(found, llm, args.model)
    except Exception as e:
        print(f"{site['id']:14} profile failed: {e}")
        continue
    total += cost(args.model, result.usage)
    save(
        prof_path,
        {
            "profile": research.profile_data(result, snapshot),
            "sources": research._sources_text(found),  # exactly what the model saw
            "usage": asdict(result.usage),
        },
    )
print(f"cost this run {total:.2f} ₽")
