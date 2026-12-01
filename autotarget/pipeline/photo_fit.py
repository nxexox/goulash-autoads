"""Which photo goes with which ad: multilingual CLIP (simulator/vision.py) compares each photo with each service's
name and ad, locally — no API, nothing leaves the server. Runs in the worker (the ads step), never in a web request.

Site photos that fit a service are bound to it; a site photo that fits nothing is switched off (a logo, a team photo,
a stock picture of something else). Photos the owner set by hand, uploaded or drawn are never switched off — they
only get their scores, which order the photos within an ad. Without the model nothing changes.
"""

from collections.abc import Callable

from simulator import vision

from . import photos

# multilingual CLIP cosine: a photo of the thing ≈0.30–0.33, an on-topic abstract ≈0.21–0.26, unrelated ≈0.15–0.18
BIND = 0.25  # fits this service well enough to show with its ad
FAIR = 0.22  # … or is the service's best (within NEAR_BEST) and at least this; below, the service gets a drawn picture
NEAR_BEST = 0.02
OFF = 0.2  # fits no service at all: switched off


def group_text(name: str, titles: list[str], texts: list[str]) -> str:
    return ". ".join([name, *titles[:1], *texts[:1]])


def fit(library: list[dict], groups: dict[str, str], fetch: Callable[[str], bytes | None]) -> list[dict]:
    """`groups`: service name -> its text (group_text). Returns the library with `fit` {service: score} on each
    photo and, for site photos the owner has not touched, `groups` and `enabled` set by the scores."""
    if not groups or not vision.ENABLED:
        return library
    scores = []
    for p in library:
        data = photos.read(p["url"], fetch)
        row = {name: vision.fit(data, text) for name, text in groups.items()} if data else {}
        scores.append({k: round(v, 3) for k, v in row.items() if v is not None})
    if not any(scores):  # the model is not installed or no photo could be read
        return library
    best = {name: max((s.get(name, 0) for s in scores), default=0) for name in groups}
    out = []
    for p, s in zip(library, scores, strict=True):
        p = {**p, "fit": s} if s else dict(p)
        if s and p.get("source") == "site" and not p.get("owner"):
            by_fit = [n for n, v in s.items() if v >= BIND or (v >= FAIR and v >= best[n] - NEAR_BEST)]
            page_bound = [g for g in p.get("groups", []) if g not in groups or s.get(g, 0) >= OFF]
            p["groups"] = list(dict.fromkeys(page_bound + by_fit))
            p["enabled"] = bool(p["groups"]) or max(s.values()) >= OFF
            p["off_reason"] = "" if p["enabled"] else "не подходит ни к одной услуге"
        out.append(p)
    return out


def best_first(items: list[dict], name: str) -> list[dict]:
    """A service's photos, the best-fitting first (unscored ones keep their place after the scored)."""
    return sorted(items, key=lambda p: -(p.get("fit") or {}).get(name, -1))
