"""How an ad's content moves its clicks and requests in the market. Multipliers are our assumptions, kept narrow
(about ±20%) until live per-ad CTR from Direct can calibrate them; the LLM judge's score is not used on purpose —
the simulator must not grade ads by the same judge that wrote them.

Search: extensions make the ad bigger (sitelinks, callouts), a number or a call to action draws the eye, the query's
words in the text help. Network: an image or not, and how well it fits the ad (CLIP, see vision.py). Requests: a link
to the service's own page converts better than the home page.
"""

import re
from urllib.parse import urlparse

from . import vision, words

CTR_RANGE = (0.8, 1.25)
DIGIT = re.compile(r"\d")
CTA = ("закаж", "запиш", "звон", "узна", "получ", "попроб", "подключ", "оформ", "куп", "начн", "созда")


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _bodies(account, group_id: int) -> list[dict]:
    return [a.served_version for a in account.serving_ads(group_id) if a.served_version]


def search_ctr(account, group_id: int) -> float:
    """The best serving ad's look on search: extensions, numbers, a call to action."""
    key = ("q-search", group_id)
    if key not in account.cache:
        best = 0.0
        for body in _bodies(account, group_id):
            m = 1.0
            links = (account.sitelinks.get(body.get("SitelinkSetId")) or {}).get("Sitelinks") or []
            m *= 1 + 0.03 * min(len(links), 4)  # four sitelinks: the ad takes twice the room
            m *= 1 + 0.015 * min(len(body.get("AdExtensionIds") or []), 4)
            text = " ".join([*(body.get("Titles") or []), *(body.get("Texts") or [])]).lower()
            m *= 1.04 if DIGIT.search(text) else 1.0
            m *= 1.03 if any(stem in text for stem in CTA) else 1.0
            best = max(best, m)
        account.cache[key] = _clamp(best or 1.0, *CTR_RANGE)
    return account.cache[key]


def text_match(account, group_id: int, query: str) -> float:
    """The query's words in an ad text, on top of the title match."""
    key = ("q-text", group_id, query)
    if key not in account.cache:
        q = words.lemmas(query)
        hit = q and any(
            len(q & words.lemmas(t)) >= max(1, len(q) - 1)
            for body in _bodies(account, group_id)
            for t in body.get("Texts") or []
        )
        account.cache[key] = 1.1 if hit else 1.0
    return account.cache[key]


def network_ctr(account, group_id: int) -> float:
    """Network: a text-only ad is small and pale; an image that fits the ad's words draws more clicks."""
    key = ("q-net", group_id)
    if key not in account.cache:
        best = 0.0
        for body in _bodies(account, group_id):
            hashes = body.get("AdImageHashes") or []
            if not hashes:
                best = max(best, 0.8)
                continue
            text = " ".join((body.get("Titles") or [])[:1] + (body.get("Texts") or [])[:1])
            fits = [vision.fit(account.images.get(h, {}).get("data"), text) for h in hashes]
            fits = [f for f in fits if f is not None]
            # multilingual CLIP: a photo of the thing ≈0.30–0.33, an abstract on-topic one ≈0.21–0.26 (amnezia.host),
            # an unrelated one ≈0.15–0.18; 0.25 is neutral
            best = max(best, _clamp(1 + (max(fits) - 0.25) * 3, 0.85, 1.2) if fits else 1.0)
        account.cache[key] = best or 1.0
    return account.cache[key]


def landing_cr(account, group_id: int) -> float:
    """A link to the service's page converts better than the home page, where the visitor has to look for it."""
    key = ("q-land", group_id)
    if key not in account.cache:
        deep = any(urlparse(b.get("Href", "")).path.strip("/") for b in _bodies(account, group_id))
        account.cache[key] = 1.1 if deep else 1.0
    return account.cache[key]
