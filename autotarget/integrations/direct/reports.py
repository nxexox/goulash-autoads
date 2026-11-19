"""Direct Reports API: offline mode with polling (online mode may hang over a minute), TSV parsed into dicts.

Money comes in rubles (returnMoneyInMicros=false). Goal columns look like `Conversions_<goal>_<model>`.
"""

import csv
import io
import time
import uuid
from collections.abc import Callable

from autotarget.core.http import SAFE_RETRY, ApiError, HttpClient

DEFAULT_URL = "https://api.direct.yandex.com/json/v5/reports"
QUEUED = frozenset({201, 202})


class ReportsError(ApiError):
    pass


class ReportsClient:
    def __init__(
        self,
        token: str,
        *,
        client_login: str | None = None,
        base_url: str = DEFAULT_URL,
        sleep: Callable[[float], None] = time.sleep,
        **http_kwargs,
    ):
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept-Language": "ru",
            "processingMode": "offline",
            "returnMoneyInMicros": "false",
            "skipReportHeader": "true",
            "skipReportSummary": "true",
        }
        if client_login:
            headers["Client-Login"] = client_login
        self._http = HttpClient("direct-reports", headers=headers, sleep=sleep, **http_kwargs)
        self._url = base_url
        self._sleep = sleep

    def fetch(self, definition: dict, *, timeout: float = 900) -> list[dict[str, str]]:
        """`definition` is a ReportDefinition without ReportName/Format; a unique name is added here."""
        body = {
            "params": {
                "SelectionCriteria": {},
                "ReportName": f"autotarget-{uuid.uuid4().hex[:12]}",
                "Format": "TSV",
                "IncludeVAT": "YES",
                **definition,
            }
        }
        deadline = time.monotonic() + timeout
        while True:
            response = self._http.request("POST", self._url, json=body, retry=SAFE_RETRY)
            if response.status_code == 200:
                return _parse_tsv(response.text)
            if response.status_code not in QUEUED:
                raise ReportsError(
                    "direct-reports",
                    f"HTTP {response.status_code}",
                    status=response.status_code,
                    payload=response.text[:1000],
                )
            if time.monotonic() > deadline:
                raise ReportsError("direct-reports", "report not ready in time", retryable=True)
            self._sleep(float(response.headers.get("retryIn", 10)))


def _parse_tsv(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text), delimiter="\t"))
