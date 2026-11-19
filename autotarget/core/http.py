"""Thin HTTP layer shared by every external API client: timeouts, retries with backoff, one error type.

Retries cover transport errors and 429/5xx only, and only when the caller passes a retry policy. Writes to ad
platforms never retry here: a lost response may hide an applied change, so the executor handles them
idempotently instead.
"""

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=5.0)


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0

    def delay(self, attempt: int, retry_after: float | None = None) -> float:
        if retry_after is not None:
            return min(retry_after, self.max_delay)
        backoff = min(self.base_delay * 2**attempt, self.max_delay)
        return backoff * (0.5 + random.random() / 2)  # jitter spreads simultaneous retries


NO_RETRY = RetryPolicy(attempts=1)
SAFE_RETRY = RetryPolicy()


class ApiError(Exception):
    """Any failure of an external API. `retryable` tells the task queue whether a later attempt makes sense."""

    def __init__(
        self,
        service: str,
        message: str,
        *,
        status: int | None = None,
        code: int | str | None = None,
        retryable: bool = False,
        payload: object = None,
    ):
        super().__init__(f"{service}: {message}")
        self.service = service
        self.message = message
        self.status = status
        self.code = code
        self.retryable = retryable
        self.payload = payload


class HttpClient:
    def __init__(
        self,
        service: str,
        base_url: str = "",
        *,
        headers: dict[str, str] | None = None,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.service = service
        self._http = httpx.Client(base_url=base_url, headers=headers or {}, timeout=timeout, transport=transport)
        self._sleep = sleep

    def request(self, method: str, url: str, *, retry: RetryPolicy = NO_RETRY, **kwargs) -> httpx.Response:
        for attempt in range(retry.attempts):
            is_last = attempt == retry.attempts - 1
            try:
                response = self._http.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                if is_last:
                    raise ApiError(self.service, f"transport error: {exc!r}", retryable=True) from exc
                self._wait(retry, attempt, None, repr(exc))
                continue
            if response.status_code in RETRY_STATUSES and not is_last:
                self._wait(retry, attempt, _retry_after(response), f"HTTP {response.status_code}")
                continue
            return response
        raise AssertionError("unreachable: the loop returns or raises on the last attempt")

    def json(self, method: str, url: str, *, retry: RetryPolicy = NO_RETRY, **kwargs) -> dict:
        """Request and decode a JSON body; HTTP errors become ApiError with the body attached."""
        response = self.request(method, url, retry=retry, **kwargs)
        try:
            body = response.json()
        except ValueError as exc:
            raise ApiError(
                self.service,
                f"non-JSON response, HTTP {response.status_code}",
                status=response.status_code,
                retryable=response.status_code in RETRY_STATUSES,
                payload=response.text[:500],
            ) from exc
        if response.is_error:
            raise ApiError(
                self.service,
                f"HTTP {response.status_code}",
                status=response.status_code,
                retryable=response.status_code in RETRY_STATUSES,
                payload=body,
            )
        return body

    def close(self) -> None:
        self._http.close()

    def _wait(self, retry: RetryPolicy, attempt: int, retry_after: float | None, reason: str) -> None:
        delay = retry.delay(attempt, retry_after)
        log.warning("%s: %s, retry %d/%d in %.1fs", self.service, reason, attempt + 1, retry.attempts - 1, delay)
        self._sleep(delay)


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After") or response.headers.get("retryIn")
    try:
        return float(value) if value else None
    except ValueError:
        return None
