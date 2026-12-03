"""
Money conventions for administration figures.

* Every amount is IRR (rials), computed with Decimal and serialised as a string. Nothing is converted to Toman and
  nothing is a float. The display currency of an order is presentation only and is never summed.
* A figure that cannot be computed from recorded data is `None` with a status, never 0.
"""

from decimal import ROUND_HALF_UP, Decimal

CURRENCY = "IRR"
ZERO = Decimal(0)
HUNDRED = Decimal(100)

# Metric statuses
ESTIMATED = "estimated"  # computed from quote-time cost snapshots, not from actual costs
PROVISIONAL = "provisional"  # computed, but part of the inputs is itself an estimate or incomplete
CONFIRMED = "confirmed"  # derived from recorded payments / refunds (cash facts)
UNAVAILABLE = "unavailable"  # the data needed does not exist


def dec(value) -> Decimal:
    return ZERO if value is None else Decimal(value)


def whole(value) -> Decimal:
    """Round once, at the end of a calculation, to whole IRR (half up)."""
    return Decimal(value).quantize(Decimal(1), rounding=ROUND_HALF_UP)


def text(value) -> str | None:
    return None if value is None else format(Decimal(value), "f")


def percent(numerator, denominator) -> str | None:
    if not denominator:
        return None
    return format(
        (Decimal(numerator) / Decimal(denominator) * HUNDRED).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"
    )


def metric(amount, status: str, note: str = "", **extra) -> dict:
    return {"amount_irr": text(amount), "status": status, "note": note, **extra}
