"""Yandex Metrika Management API: counters and goals of the connected account (same OAuth token as Direct)."""

from dataclasses import dataclass

from autotarget.core.http import NO_RETRY, SAFE_RETRY, HttpClient

DEFAULT_URL = "https://api-metrika.yandex.net/management/v1"


@dataclass(frozen=True)
class Counter:
    id: int
    name: str
    site: str
    code_status: str = ""  # CS_OK — Metrika sees the code on the site


@dataclass(frozen=True)
class Goal:
    id: int
    name: str
    type: str
    is_auto: bool


class MetrikaClient:
    def __init__(self, token: str, *, base_url: str = DEFAULT_URL, **http_kwargs):
        self._http = HttpClient("metrika", base_url, headers={"Authorization": f"OAuth {token}"}, **http_kwargs)

    def counters(self) -> list[Counter]:
        body = self._http.json("GET", "/counters", params={"per_page": 1000}, retry=SAFE_RETRY)
        return [_counter(c) for c in body.get("counters", [])]

    def create_counter(self, name: str, site: str) -> tuple[Counter, str]:
        """New counter for the site; returns it with the HTML code the owner puts on every page."""
        body = self._http.json(
            "POST", "/counters", json={"counter": {"name": name, "site2": {"site": site}}}, retry=NO_RETRY
        )
        return _counter(body["counter"]), body["counter"].get("code", "")

    def counter_code(self, counter_id: int) -> str:
        body = self._http.json("GET", f"/counter/{counter_id}", retry=SAFE_RETRY)
        return body["counter"].get("code", "")

    def goals(self, counter_id: int) -> list[Goal]:
        body = self._http.json("GET", f"/counter/{counter_id}/goals", retry=SAFE_RETRY)
        return [_goal(g) for g in body.get("goals", [])]

    def create_goal(self, counter_id: int, name: str, goal_type: str, conditions: list[dict]) -> Goal:
        body = self._http.json(
            "POST",
            f"/counter/{counter_id}/goals",
            json={"goal": {"name": name, "type": goal_type, "conditions": conditions}},
            retry=NO_RETRY,
        )
        return _goal(body["goal"])


def _counter(c: dict) -> Counter:
    return Counter(
        id=c["id"],
        name=c.get("name") or "",
        site=(c.get("site2") or {}).get("site", ""),
        code_status=c.get("code_status", ""),
    )


def _goal(g: dict) -> Goal:
    return Goal(id=g["id"], name=g.get("name", ""), type=g.get("type", ""), is_auto=g.get("goal_source") == "auto")
