"""Dump every page the crawler read (untruncated) to eval/runs/profiles/<id>/pages_full.txt for the graders.

EVAL_SITES=profile_sites_holdout.json python scripts/eval/pages_full.py
"""

from common import DATA, RUNS, SITES_FILE, load

for site in load(DATA / SITES_FILE):
    folder = RUNS / "profiles" / site["id"]
    if not (folder / "snapshot.json").exists():
        continue
    s = load(folder / "snapshot.json")
    out = [
        f"САЙТ: {s['url']}",
        f"Телефоны со ссылок: {s['phones']}",
        f"Мессенджеры: {s['messengers']}",
        f"Запись: {s['booking']}",
        "",
    ]
    for p in s["pages"]:
        out += [f"===== {p['url']}", p["title"], p["text"], ""]
    (folder / "pages_full.txt").write_text("\n".join(out))
    print(f"{site['id']:14} pages {len(s['pages'])}")
