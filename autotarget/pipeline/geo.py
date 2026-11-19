"""Where to show ads: the business city, its region, or all of Russia, by Direct's region dictionary."""

from dataclasses import asdict, dataclass
from datetime import timedelta

from autotarget.core.cache import cached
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


def as_dicts(regions: list[Region]) -> list[dict]:
    return [asdict(r) for r in regions]


def _load(direct: DirectClient) -> list[dict]:
    result = direct.call("dictionaries", "get", {"DictionaryNames": ["GeoRegions"]}).result
    keep = ("GeoRegionId", "GeoRegionName", "GeoRegionType", "ParentId")
    return [{k: r.get(k) for k in keep} for r in result.get("GeoRegions", [])]
