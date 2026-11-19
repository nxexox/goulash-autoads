import pytest

from autotarget.integrations.direct import DirectClient, DirectError, Units
from tests.conftest import ok


def make(api, **kwargs):
    return DirectClient("token", base_url="https://direct.test/json", **kwargs, **api.kwargs)


def test_call_sends_method_and_parses_units(fake_api):
    api = fake_api(ok({"result": {"Campaigns": []}}, headers={"Units": "10/159990/160000", "RequestId": "r1"}))
    response = make(api, client_login="client").call("campaigns", "get", {"FieldNames": ["Id"]}, version="v501")
    request = api.requests[0]
    assert request.url.path == "/json/v501/campaigns"
    assert request.headers["Client-Login"] == "client"
    assert api.body() == {"method": "get", "params": {"FieldNames": ["Id"]}}
    assert response.result == {"Campaigns": []}
    assert response.units == Units(10, 159990, 160000) and response.request_id == "r1"


def test_api_error_is_typed_and_marks_retryable_codes(fake_api):
    api = fake_api(ok({"error": {"error_code": 506, "error_string": "Too many", "error_detail": "x"}}))
    with pytest.raises(DirectError) as err:
        make(api).call("campaigns", "get", {})
    assert err.value.code == 506 and err.value.retryable


def test_validation_error_is_not_retryable(fake_api):
    api = fake_api(ok({"error": {"error_code": 8000, "error_string": "Bad request", "error_detail": "x"}}))
    with pytest.raises(DirectError) as err:
        make(api).call("campaigns", "add", {})
    assert not err.value.retryable


def test_reads_retry_on_5xx_but_writes_do_not(fake_api):
    api = fake_api(ok(status=502), ok({"result": {}}))
    make(api).call("campaigns", "get", {})
    assert len(api.requests) == 2

    api = fake_api(ok({"result": {}}, status=502))
    make(api).call("campaigns", "add", {})  # the response body decides; the executor checks per-item results
    assert len(api.requests) == 1


def test_units_header_garbage_is_ignored():
    assert Units.parse("n/a") is None and Units.parse(None) is None
