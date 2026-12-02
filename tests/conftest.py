import json
from collections.abc import Callable

import httpx
import pytest


class FakeApi:
    """Scripted HTTP backend for client tests: replies in order, records requests, never sleeps for real."""

    def __init__(self, *replies: httpx.Response | Exception):
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    @property
    def kwargs(self) -> dict:
        """Pass to any client constructor: `Client(..., **api.kwargs)`."""
        return {"transport": httpx.MockTransport(self.handler), "sleep": self.sleeps.append}

    def body(self, index: int = -1) -> dict:
        return json.loads(self.requests[index].content)


@pytest.fixture
def fake_api() -> Callable[..., FakeApi]:
    return FakeApi


def ok(payload: dict | None = None, *, status: int = 200, headers: dict | None = None, text: str | None = None):
    if text is not None:
        return httpx.Response(status, text=text, headers=headers)
    return httpx.Response(status, json=payload or {}, headers=headers)


@pytest.fixture(autouse=True)
def simulations_inline(settings):
    """Side runs in other processes would not see the test's uncommitted data."""
    settings.SIM_PROCESSES = 0


@pytest.fixture(autouse=True)
def no_paid_pictures(settings):
    """Image generation is on by default in the service; tests that need it turn it on themselves."""
    settings.IMAGES_PER_GROUP = 0


@pytest.fixture(autouse=True)
def no_photo_downloads(settings, monkeypatch):
    """Backtests in tests never fetch real photos or score them with CLIP."""
    from simulator import vision

    settings.SIM_REAL_PHOTOS = False
    monkeypatch.setattr(vision, "ENABLED", False)
