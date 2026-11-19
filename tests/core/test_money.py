from decimal import Decimal

from autotarget.core.money import from_micros, to_micros


def test_round_trip():
    assert to_micros(Decimal("3000")) == 3_000_000_000
    assert from_micros(3_000_000_000) == Decimal("3000")


def test_rounds_down_so_a_limit_never_grows():
    assert to_micros(Decimal("0.0000019")) == 1
