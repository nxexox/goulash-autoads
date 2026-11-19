"""Direct API Live 4: only the budget forecast is used (Wordstat reports there are closed, error 509).

`forecast()` hides the create → poll → read → delete cycle; reports live 5 hours and at most 5 per user.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from autotarget.core.http import NO_RETRY, SAFE_RETRY, ApiError, HttpClient

DEFAULT_URL = "https://api.direct.yandex.ru/live/v4/json/"
MAX_PHRASES = 100


class Live4Error(ApiError):
    pass


@dataclass(frozen=True)
class PhraseForecast:
    phrase: str
    shows: int
    clicks: int
    premium_clicks: int
    cpc_min: Decimal
    cpc_premium_min: Decimal


@dataclass(frozen=True)
class Forecast:
    shows: int
    clicks: int
    premium_clicks: int
    budget_min: Decimal  # monthly budget at the lowest positions
    budget_max: Decimal
    budget_premium: Decimal
    phrases: list[PhraseForecast]


class Live4Client:
    def __init__(
        self,
        token: str,
        *,
        base_url: str = DEFAULT_URL,
        sleep: Callable[[float], None] = time.sleep,
        **http_kwargs,
    ):
        self._token = token
        self._sleep = sleep
        self._http = HttpClient("direct-live4", sleep=sleep, **http_kwargs)
        self._url = base_url

    def call(self, method: str, param=None, *, safe: bool = False):
        payload = {"method": method, "token": self._token, "locale": "ru"}
        if param is not None:
            payload["param"] = param
        body = self._http.json("POST", self._url, json=payload, retry=SAFE_RETRY if safe else NO_RETRY)
        if "error_code" in body:
            raise Live4Error(
                "direct-live4",
                f"{method}: {body.get('error_str')} {body.get('error_detail')}".strip(),
                code=body["error_code"],
                payload=body,
            )
        return body.get("data")

    def forecast(self, phrases: list[str], geo_ids: list[int], *, timeout: float = 120, poll: float = 5) -> Forecast:
        if not 0 < len(phrases) <= MAX_PHRASES:
            raise ValueError(f"forecast takes 1..{MAX_PHRASES} phrases, got {len(phrases)}")
        report_id = self.call("CreateNewForecast", {"Phrases": phrases, "GeoID": geo_ids, "Currency": "RUB"})
        try:
            self._wait_done(report_id, timeout, poll)
            return _parse_forecast(self.call("GetForecast", report_id, safe=True))
        finally:
            self.call("DeleteForecastReport", report_id)

    def _wait_done(self, report_id: int, timeout: float, poll: float) -> None:
        deadline = time.monotonic() + timeout
        while True:
            reports = self.call("GetForecastList", safe=True) or []
            status = next((r.get("StatusForecast") for r in reports if r.get("ForecastID") == report_id), None)
            if status == "Done":
                return
            if status == "Failed" or time.monotonic() > deadline:
                raise Live4Error("direct-live4", f"forecast {report_id}: status {status}", retryable=True)
            self._sleep(poll)


def _parse_forecast(data: dict) -> Forecast:
    common = data.get("Common", {})
    return Forecast(
        shows=int(common.get("Shows", 0)),
        clicks=int(common.get("Clicks", 0)),
        premium_clicks=int(common.get("PremiumClicks", 0)),
        budget_min=Decimal(str(common.get("Min", 0))),
        budget_max=Decimal(str(common.get("Max", 0))),
        budget_premium=Decimal(str(common.get("PremiumMin", 0))),
        phrases=[
            PhraseForecast(
                phrase=p["Phrase"],
                shows=int(p.get("Shows", 0)),
                clicks=int(p.get("Clicks", 0)),
                premium_clicks=int(p.get("PremiumClicks", 0)),
                cpc_min=Decimal(str(p.get("Min", 0))),
                cpc_premium_min=Decimal(str(p.get("PremiumMin", 0))),
            )
            for p in data.get("Phrases", [])
        ],
    )
