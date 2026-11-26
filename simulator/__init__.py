"""Yandex Direct simulator: the same API as Direct over a tunable market model (docs/SIMULATOR.md)."""

from .account import MSK, Account
from .scenario import Intent, Scenario

__all__ = ["Account", "Intent", "MSK", "Scenario", "SimTransport"]


def __getattr__(name):
    if name == "SimTransport":
        from .server import SimTransport

        return SimTransport
    raise AttributeError(name)
