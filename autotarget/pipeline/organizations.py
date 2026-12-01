"""The business's points in the Yandex directory (Yandex Business cards), found by the site URL through Direct.

Direct's Businesses.get searches the whole directory by URL, not only the account's own organisations
(scripts/probes/direct_business_lookup.py: 6 of 7 eval sites found). A card's address is entered by the owner and
checked by Yandex, so it beats the site text and the web search; the hours are not in the API.

Several cards for one site are normal: a chain (21 for pilkinail), branches, a duplicate, or another business that
put the same URL. Rules, all shown to the owner, who has the last word (checkboxes on the profile screen):
1. the same address twice is one point;
2. only the cities the start page names are checked (a chain's city section: pilkinail.ru/ekb), or, when it names
   none, the cities the site names; others (another business with the same URL) stay unchecked;
3. the main point is the checked one whose street is on the site, else the first checked one.
"""

import re
from urllib.parse import urlparse

from autotarget.core.http import ApiError
from autotarget.integrations.direct.client import DirectClient
from autotarget.integrations.vk import VK_HOSTS

SOURCE = "yandex-business"
FIELDS = ["Id", "Name", "Address", "Phone", "ProfileUrl", "IsPublished", "Rubric", "Urls", "HasOffice"]
REGION_PARTS = re.compile(r"федеральный округ|област|край|республик|муниципальн|городской округ|автономн|район$", re.I)


def _page_key(url: str) -> tuple[str, str, str]:
    parts = urlparse(url if "://" in url else f"https://{url}")
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/")
    if host in VK_HOSTS:
        return "vk.ru", path.lower(), ""  # tracking parameters do not identify a community
    return host, path, parts.query


def find(direct: DirectClient, site_url: str, *, ad_url: str = "") -> list[dict]:
    """On VK a domain identifies a platform. Require a link to this community or its advertised site."""
    host, _, _ = _page_key(site_url)
    community = host == "vk.ru"
    lookup = (ad_url or site_url) if community else host
    try:
        response = direct.call("businesses", "get", {"SelectionCriteria": {"Url": lookup}, "FieldNames": FIELDS})
    except ApiError:
        return []
    cards = response.result.get("Businesses") or []
    if community:
        pages = {_page_key(site_url)}
        if ad_url and _page_key(ad_url)[0] != "vk.ru":
            pages.add(_page_key(ad_url))
        return [
            card
            for card in cards
            if any(_page_key(link) in pages for link in (card.get("Urls") or {}).get("Items", []))
        ]
    return cards


def choose(cards: list[dict], start_text: str, site_text: str) -> list[dict]:
    """Points to show the owner: deduplicated, with the site's cities checked and one main point."""
    text = _norm(site_text)
    points, seen = [], set()
    for card in cards:
        if card.get("IsPublished") == "NO" or not card.get("Address"):
            continue
        city, address = _split(card["Address"])
        if (city, address) in seen:
            continue
        seen.add((city, address))
        points.append(
            {
                "id": card["Id"],
                "name": card.get("Name") or "",
                "city": city,
                "address": address,
                "phone": card.get("Phone") or "",
                "rubric": card.get("Rubric") or "",
                "url": card.get("ProfileUrl") or "",
                "checked": False,
                "main": False,
            }
        )
    if not points:
        return []
    named = _named_cities(points, _norm(start_text)) or _named_cities(points, text)
    for p in points:  # no city is named: nothing to tell the points apart, keep them all
        p["checked"] = not named or p["city"] in named
    checked = [p for p in points if p["checked"]]
    on_site = [p for p in checked if _street_on_site(p["address"], text)]
    (on_site or checked)[0]["main"] = True
    return sorted(points, key=lambda p: (not p["main"], not p["checked"]))


def main_point(points: list[dict]) -> dict | None:
    return next((p for p in points if p.get("main") and p.get("checked")), None) or next(
        (p for p in points if p.get("checked")), None
    )


def sources_block(points: list[dict]) -> str:
    """What the profile model reads about the cards (checked points only)."""
    lines = [
        f"- {p['name']}: {', '.join(x for x in (p['city'], p['address']) if x)}; {p['rubric']}"
        + (f"; {p['phone']}" if p["phone"] else "")
        for p in points
        if p["checked"]
    ]
    if not lines:
        return ""
    return f"### {SOURCE}\nКарточки организации в справочнике Яндекса (адрес проверен Яндексом)\n" + "\n".join(lines)


def _split(full: str) -> tuple[str, str]:
    """«…федеральный округ, Свердловская область, …, Екатеринбург, улица Кузнецова, 2Б» → city, street address."""
    parts = [p.strip() for p in full.split(",") if p.strip() and not REGION_PARTS.search(p.strip())]
    if not parts:
        return "", full
    street = next(
        (
            i
            for i, p in enumerate(parts)
            if re.search(
                r"улиц|проспект|переулок|шоссе|бульвар|набережн|"
                r"площадь|проезд|тупик|линия|аллея|\bул\.|\bпр\.",
                p,
                re.I,
            )
        ),
        None,
    )
    if street is None:  # «Москва» only: works on call-out, no street
        return parts[-1], ""
    city = parts[street - 1] if street else ""
    return city, ", ".join(parts[street:])


def _named_cities(points: list[dict], text: str) -> set[str]:
    return {p["city"] for p in points if p["city"] and _norm(p["city"]).split()[-1][:-1] in text}


def _street_on_site(address: str, text: str) -> bool:
    words = [w for w in re.findall(r"[а-яa-z]{4,}", _norm(address)) if not w.startswith(("улиц", "проспе", "корп"))]
    return any(w[:5] in text for w in words)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().replace("ё", "е"))
