import pytest

from autotarget.integrations.direct import ReportsClient, ReportsError
from tests.conftest import ok

TSV = "CampaignId\tCost\tConversions_313866938_AUTO\n716480025\t152.4\t2\n"


def make(api):
    return ReportsClient("token", base_url="https://reports.test/", **api.kwargs)


def test_waits_for_offline_report_and_parses_tsv(fake_api):
    api = fake_api(ok(status=201, headers={"retryIn": "3"}), ok(status=202, headers={"retryIn": "5"}), ok(text=TSV))
    rows = make(api).fetch(
        {"ReportType": "CAMPAIGN_PERFORMANCE_REPORT", "DateRangeType": "TODAY", "FieldNames": ["CampaignId", "Cost"]}
    )
    assert rows == [{"CampaignId": "716480025", "Cost": "152.4", "Conversions_313866938_AUTO": "2"}]
    assert api.sleeps == [3.0, 5.0]
    params = api.body(0)["params"]
    assert params["SelectionCriteria"] == {} and params["ReportName"].startswith("autotarget-")
    assert api.requests[0].headers["processingMode"] == "offline"


def test_bad_request_raises_with_body(fake_api):
    api = fake_api(ok(text='{"error": "x"}', status=400))
    with pytest.raises(ReportsError) as err:
        make(api).fetch({"ReportType": "CUSTOM_REPORT"})
    assert err.value.status == 400
