"""Where to show ads: the business city, its region, or all of Russia, by Direct's region dictionary."""

from dataclasses import asdict, dataclass
from datetime import timedelta

from autotarget.core.cache import cached, peek
from autotarget.integrations.direct import DirectClient

RUSSIA = 225
DICTIONARY_TTL = timedelta(days=30)


@dataclass(frozen=True)
class Region:
    id: int
    name: str


def region_options(city: str, direct: DirectClient) -> list[Region]:
    """[city, its federal subject, Russia]; only Russia when the city is unknown to Direct."""
    regions = cached("direct-georegions", "ru", DICTIONARY_TTL, lambda: _load(direct))
    by_id = {r["GeoRegionId"]: r for r in regions}
    name = city.strip().lower().replace("ё", "е")
    city_row = next(
        (r for r in regions if r["GeoRegionType"] == "City" and r["GeoRegionName"].lower().replace("ё", "е") == name),
        None,
    )
    options = []
    if city_row:
        options.append(Region(city_row["GeoRegionId"], city_row["GeoRegionName"]))
        parent = by_id.get(city_row.get("ParentId"))
        while parent and parent["GeoRegionType"] not in ("Federation subject", "Country"):
            parent = by_id.get(parent.get("ParentId"))
        if parent and parent["GeoRegionType"] == "Federation subject":
            options.append(Region(parent["GeoRegionId"], parent["GeoRegionName"]))
    options.append(Region(RUSSIA, "Вся Россия"))
    return options


SEARCHABLE = ("City", "Federation subject", "Federal district", "Country")


def dictionary() -> list[dict] | None:
    """Direct's region dictionary if it was loaded recently (the semantics step loads it); no API call."""
    return peek("direct-georegions", "ru")


def search(query: str, regions: list[dict], limit: int = 12) -> list[Region]:
    """Russian cities and regions whose name starts with (then contains) the query; the region is in the label."""
    by_id = {r["GeoRegionId"]: r for r in regions}
    q = query.strip().lower().replace("ё", "е")
    if len(q) < 2:
        return []

    def in_russia(r):
        seen = 0
        while r and seen < 10:
            if r["GeoRegionId"] == RUSSIA:
                return True
            r, seen = by_id.get(r.get("ParentId")), seen + 1
        return False

    def subject(r):
        parent = by_id.get(r.get("ParentId"))
        while parent and parent["GeoRegionType"] not in ("Federation subject", "Country"):
            parent = by_id.get(parent.get("ParentId"))
        return parent["GeoRegionName"] if parent and parent["GeoRegionType"] == "Federation subject" else ""

    found = []
    for r in regions:
        name = r["GeoRegionName"].lower().replace("ё", "е")
        if r["GeoRegionType"] in SEARCHABLE and q in name and in_russia(r):
            found.append((not name.startswith(q), r["GeoRegionType"] != "City", len(name), r))
    found.sort(key=lambda t: t[:3])
    result = []
    for *_, r in found[:limit]:
        where = subject(r) if r["GeoRegionType"] == "City" else ""
        result.append(Region(r["GeoRegionId"], r["GeoRegionName"] + (f", {where}" if where else "")))
    return result


def find(region_id: int, regions: list[dict]) -> Region | None:
    row = next((r for r in regions if r["GeoRegionId"] == region_id), None)
    return Region(row["GeoRegionId"], row["GeoRegionName"]) if row else None


def as_dicts(regions: list[Region]) -> list[dict]:
    return [asdict(r) for r in regions]


def _load(direct: DirectClient) -> list[dict]:
    result = direct.call("dictionaries", "get", {"DictionaryNames": ["GeoRegions"]}).result
    keep = ("GeoRegionId", "GeoRegionName", "GeoRegionType", "ParentId")
    return [{k: r.get(k) for k in keep} for r in result.get("GeoRegions", [])]
