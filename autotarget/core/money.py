"""Money at the Direct boundary: the service keeps rubles as Decimal, Direct wants integer micros (× 1 000 000)."""

from decimal import ROUND_DOWN, Decimal

MICROS = 1_000_000


def to_micros(rubles: Decimal | int) -> int:
    # rounding down keeps a budget limit from creeping above what the owner set
    return int((Decimal(rubles) * MICROS).to_integral_value(rounding=ROUND_DOWN))


def from_micros(micros: int) -> Decimal:
    return Decimal(micros) / MICROS
