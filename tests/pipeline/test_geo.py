import pytest

from autotarget.integrations.direct import DirectResponse
from autotarget.pipeline.geo import RUSSIA, Region, region_options

REGIONS = [
    {"GeoRegionId": 225, "GeoRegionName": "Россия", "GeoRegionType": "Country", "ParentId": 10001},
    {
        "GeoRegionId": 11162,
        "GeoRegionName": "Свердловская область",
        "GeoRegionType": "Federation subject",
        "ParentId": 52,
    },
    {
        "GeoRegionId": 121,
        "GeoRegionName": "Городской округ Екатеринбург",
        "GeoRegionType": "Federal subject district",
        "ParentId": 11162,
    },
    {"GeoRegionId": 54, "GeoRegionName": "Екатеринбург", "GeoRegionType": "City", "ParentId": 121},
]


class FakeDirect:
    calls = 0

    def call(self, service, method, params, version="v5"):
        FakeDirect.calls += 1
        return DirectResponse({"GeoRegions": REGIONS}, None, None)


@pytest.mark.django_db
def test_city_its_subject_and_russia():
    assert region_options("екатеринбург", FakeDirect()) == [
        Region(54, "Екатеринбург"),
        Region(11162, "Свердловская область"),
        Region(RUSSIA, "Вся Россия"),
    ]


@pytest.mark.django_db
def test_unknown_city_falls_back_to_russia_and_dictionary_is_cached():
    FakeDirect.calls = 0
    assert region_options("Неизвестноград", FakeDirect()) == [Region(RUSSIA, "Вся Россия")]
    region_options("Екатеринбург", FakeDirect())
    assert FakeDirect.calls == 1
