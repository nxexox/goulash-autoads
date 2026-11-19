import httpx
import pytest

from autotarget.core.http import NO_RETRY, SAFE_RETRY, ApiError, HttpClient, RetryPolicy
from tests.conftest import ok


def make(api):
    return HttpClient("test", "https://api.example", **api.kwargs)


def test_safe_request_retries_5xx_then_succeeds(fake_api):
    api = fake_api(ok(status=503), ok({"x": 1}))
    assert make(api).json("GET", "/a", retry=SAFE_RETRY) == {"x": 1}
    assert len(api.requests) == 2 and len(api.sleeps) == 1


def test_write_is_not_retried(fake_api):
    api = fake_api(ok(status=503))
    with pytest.raises(ApiError) as err:
        make(api).json("POST", "/a", retry=NO_RETRY)
    assert len(api.requests) == 1
    assert err.value.status == 503 and err.value.retryable


def test_transport_error_after_last_attempt_is_retryable_api_error(fake_api):
    api = fake_api(*[httpx.ConnectError("down")] * 3)
    with pytest.raises(ApiError) as err:
        make(api).request("GET", "/a", retry=SAFE_RETRY)
    assert err.value.retryable and len(api.requests) == 3


def test_retry_after_header_sets_delay(fake_api):
    api = fake_api(ok(status=429, headers={"Retry-After": "7"}), ok({}))
    make(api).json("GET", "/a", retry=SAFE_RETRY)
    assert api.sleeps == [7.0]


def test_client_error_is_not_retried_and_keeps_body(fake_api):
    api = fake_api(ok({"message": "bad"}, status=400))
    with pytest.raises(ApiError) as err:
        make(api).json("GET", "/a", retry=SAFE_RETRY)
    assert err.value.payload == {"message": "bad"} and not err.value.retryable


def test_backoff_is_capped():
    assert RetryPolicy(base_delay=10, max_delay=15).delay(5) <= 15
