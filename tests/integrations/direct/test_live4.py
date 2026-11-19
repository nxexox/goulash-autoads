from decimal import Decimal

import pytest

from autotarget.integrations.direct import Live4Client, Live4Error
from tests.conftest import ok

FORECAST = {
    "Common": {
        "Shows": 51553,
        "Clicks": 90,
        "PremiumClicks": 1790,
        "Min": 9673.87,
        "Max": 10249.3,
        "PremiumMin": 138275.59,
    },
    "Phrases": [
        {"Phrase": "маникюр", "Shows": 45188, "Clicks": 71, "PremiumClicks": 1394, "Min": 104.21, "PremiumMin": 74.52}
    ],
}


def make(api):
    return Live4Client("token", base_url="https://live4.test/", **api.kwargs)


def test_forecast_polls_reads_and_deletes_the_report(fake_api):
    api = fake_api(
        ok({"data": 42}),
        ok({"data": [{"ForecastID": 42, "StatusForecast": "Pending"}]}),
        ok({"data": [{"ForecastID": 42, "StatusForecast": "Done"}]}),
        ok({"data": FORECAST}),
        ok({"data": 1}),
    )
    forecast = make(api).forecast(["маникюр"], [54])
    assert [api.body(i)["method"] for i in range(5)] == [
        "CreateNewForecast",
        "GetForecastList",
        "GetForecastList",
        "GetForecast",
        "DeleteForecastReport",
    ]
    assert api.body(0)["param"] == {"Phrases": ["маникюр"], "GeoID": [54], "Currency": "RUB"}
    assert forecast.budget_min == Decimal("9673.87") and forecast.clicks == 90
    assert forecast.phrases[0].cpc_min == Decimal("104.21")


def test_report_is_deleted_even_when_reading_fails(fake_api):
    api = fake_api(
        ok({"data": 42}),
        ok({"data": [{"ForecastID": 42, "StatusForecast": "Failed"}]}),
        ok({"data": 1}),
    )
    with pytest.raises(Live4Error):
        make(api).forecast(["маникюр"], [54])
    assert api.body()["method"] == "DeleteForecastReport"


def test_error_code_raises(fake_api):
    api = fake_api(ok({"error_code": 509, "error_str": "Метод недоступен"}))
    with pytest.raises(Live4Error) as err:
        make(api).call("CreateNewWordstatReport", {})
    assert err.value.code == 509


def test_phrase_limit_is_checked_before_calling(fake_api):
    with pytest.raises(ValueError):
        make(fake_api()).forecast(["x"] * 101, [54])
