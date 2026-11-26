"""The production crawler, offline on the cached HTML (html_cache.py): the same page choice and reading as
SiteCrawler.crawl, so crawler changes are compared on the same pages. Free (no LLM).
Writes eval/runs/profiles/<id>/snapshot_v2.json for crawler_eval.py --snapshot snapshot_v2.
"""

from dataclasses import asdict

from common import DATA, RUNS, SITES_FILE, load, save

from autotarget.integrations import site_crawler as sc

MAX_PAGES = 30  # as SiteCrawler

for site in load(DATA / SITES_FILE):
    folder = RUNS / "profiles" / site["id"]
    if not (folder / "html" / "index.json").exists():
        continue
    index = load(folder / "html" / "index.json")
    start, cached = index["start"], index["pages"]
    order = [start] + sc._rank(start, set(cached) - {start})[: MAX_PAGES - 1]
    snapshot = sc.SiteSnapshot(url=start)
    sc.read_pages(snapshot, {url: (folder / "html" / cached[url]).read_text() for url in order})
    save(folder / "snapshot_v2.json", asdict(snapshot))
    print(f"{site['id']:14} pages {len(snapshot.pages):2}  text {sum(len(p.text) for p in snapshot.pages):6}")
