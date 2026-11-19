"""Yandex Direct API v5 / v501 JSON client: one `call` per service method, units accounting, typed errors.

Only reads retry. Per-item errors of add/update/delete come back inside the result and are the caller's job.
"""

from dataclasses import dataclass

from autotarget.core.http import NO_RETRY, SAFE_RETRY, ApiError, HttpClient

DEFAULT_URL = "https://api.direct.yandex.com/json"
READ_METHODS = frozenset({"get", "hasSearchVolume", "deduplicate"})
# 52 auth server busy, 506 concurrent requests limit, 1000-1002 service temporarily unavailable
RETRYABLE_CODES = frozenset({52, 506, 1000, 1001, 1002})


class DirectError(ApiError):
    pass


@dataclass(frozen=True)
class Units:
    spent: int
    rest: int
    limit: int

    @classmethod
    def parse(cls, header: str | None) -> "Units | None":
        try:
            spent, rest, limit = (int(x) for x in (header or "").split("/"))
        except ValueError:
            return None
        return cls(spent, rest, limit)


@dataclass(frozen=True)
class DirectResponse:
    result: dict
    units: Units | None
    request_id: str | None


class DirectClient:
    def __init__(self, token: str, *, client_login: str | None = None, base_url: str = DEFAULT_URL, **http_kwargs):
        headers = {"Authorization": f"Bearer {token}", "Accept-Language": "ru"}
        if client_login:
            headers["Client-Login"] = client_login
        self._http = HttpClient("direct", base_url, headers=headers, **http_kwargs)

    def call(self, service: str, method: str, params: dict, *, version: str = "v5") -> DirectResponse:
        response = self._http.request(
            "POST",
            f"/{version}/{service}",
            json={"method": method, "params": params},
            retry=SAFE_RETRY if method in READ_METHODS else NO_RETRY,
        )
        body = response.json()
        if "error" in body:
            error = body["error"]
            code = int(error.get("error_code", 0))
            raise DirectError(
                "direct",
                f"{service}.{method}: {error.get('error_string')} — {error.get('error_detail')}",
                status=response.status_code,
                code=code,
                retryable=code in RETRYABLE_CODES,
                payload=error,
            )
        return DirectResponse(
            result=body.get("result", {}),
            units=Units.parse(response.headers.get("Units")),
            request_id=response.headers.get("RequestId"),
        )
