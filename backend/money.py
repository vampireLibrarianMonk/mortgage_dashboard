"""Integer-cent money helpers.

Amounts in the subscription store and API are integer cents. Conversion from
floats happens at the boundary only, through ``Decimal(str(x))`` so a value that
was already rounded to 2 dp (as the old app stores) converts exactly.
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction

INTERVALS = ("weekly", "monthly", "quarterly", "semiannual", "annual", "custom")
CUSTOM_UNITS = ("week", "month")

_CENT = Decimal("0.01")


def to_cents(value) -> int:
    """Convert int/str/Decimal/float dollars to integer cents (half up)."""
    if isinstance(value, bool):
        raise ValueError("bool is not a money amount")
    if isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, float):
        dec = Decimal(str(value))
    elif isinstance(value, Decimal):
        dec = value
    elif isinstance(value, str):
        try:
            dec = Decimal(value.strip())
        except InvalidOperation as exc:
            raise ValueError(f"invalid money amount: {value!r}") from exc
    else:
        raise ValueError(f"unsupported money type: {type(value).__name__}")
    if not dec.is_finite():
        raise ValueError("money amount must be finite")
    return int(dec.quantize(_CENT, rounding=ROUND_HALF_UP) * 100)


def from_cents_str(cents: int) -> str:
    """Format integer cents as a dollars string such as "12.34" or "-0.05"."""
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(int(cents)), 100)
    return f"{sign}{whole}.{frac:02d}"


def monthly_equivalent(price_cents: int, interval: str, custom_count: int | None = None,
                       custom_unit: str | None = None) -> Fraction:
    """Exact monthly cost of a price billed on ``interval``, as a Fraction of cents."""
    price = Fraction(price_cents)
    if interval == "weekly":
        return price * Fraction(52, 12)
    if interval == "monthly":
        return price
    if interval == "quarterly":
        return price / 3
    if interval == "semiannual":
        return price / 6
    if interval == "annual":
        return price / 12
    if interval == "custom":
        if not isinstance(custom_count, int) or isinstance(custom_count, bool) or custom_count < 1:
            raise ValueError("custom interval needs custom_count >= 1")
        if custom_unit == "week":
            return price * Fraction(52, 12 * custom_count)
        if custom_unit == "month":
            return price / custom_count
        raise ValueError("custom_unit must be 'week' or 'month'")
    raise ValueError(f"unknown interval: {interval!r}")


def round_cents(value: Fraction) -> int:
    """Round a Fraction of cents to an integer, half up (away from zero on ties)."""
    frac = Fraction(value)
    sign = -1 if frac < 0 else 1
    frac = abs(frac)
    return sign * int((frac + Fraction(1, 2)) // 1)
