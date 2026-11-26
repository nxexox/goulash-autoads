"""Cache raw HTML of each eval site (home + up to N candidate links), so crawler variants are compared offline
on the same pages. Free (no LLM).

    python scripts/eval/html_cache.py --limit 80
Output: eval/runs/profiles/<id>/html/{index.json, <n>.html}
"""

import argparse
import hashlib

from common import DATA, RUNS, SITES_FILE, load, save

from autotarget import clients
from autotarget.integrations import site_crawler as sc

ap = argparse.ArgumentParser()
ap.add_argument("--limit", type=int, default=80)
args = ap.parse_args()
crawler = clients.site_crawler()

for site in load(DATA / SITES_FILE):
    folder = RUNS / "profiles" / site["id"] / "html"
    if (folder / "index.json").exists():
        continue
    start = sc._normalize(site["url"])
    robots = crawler._robots(start)
    home = crawler._get(start)
    if home is None:
        print(site["id"], "unavailable")
        continue
    candidates = (sc._links(start, home) | crawler._sitemap_urls(start, robots)) - {start}
    ranked = sc._rank(start, candidates)
    index = {"start": start, "candidates": sorted(candidates), "pages": {}}
    folder.mkdir(parents=True, exist_ok=True)
    for url in [start] + ranked[: args.limit]:
        html = home if url == start else (crawler._get(url) if robots.can_fetch(sc.USER_AGENT, url) else None)
        if html is None:
            continue
        name = hashlib.md5(url.encode()).hexdigest()[:12] + ".html"
        (folder / name).write_text(html)
        index["pages"][url] = name
    save(folder / "index.json", index)
    print(f"{site['id']:14} candidates {len(candidates):4} cached {len(index['pages'])}")
