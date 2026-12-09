from decimal import Decimal
from fractions import Fraction

import pytest

from money import INTERVALS, from_cents_str, monthly_equivalent, round_cents, to_cents


def test_to_cents_basic_types():
    assert to_cents(12) == 1200
    assert to_cents("12.34") == 1234
    assert to_cents(Decimal("0.07")) == 7
    assert to_cents(12.34) == 1234


def test_to_cents_float_noise():
    assert to_cents(0.1 + 0.2) == 30
    assert to_cents(19.99) == 1999
    assert to_cents(1.1 * 3) == 330


@pytest.mark.parametrize("text,cents", [("2.675", 268), ("1.005", 101), ("2.674", 267), ("0.005", 1)])
def test_to_cents_half_up_strings(text, cents):
    assert to_cents(text) == cents


def test_to_cents_negative():
    assert to_cents(-12.5) == -1250
    assert to_cents("-0.005") == -1
    assert to_cents("-2.675") == -268


@pytest.mark.parametrize("bad", [True, False, float("nan"), float("inf"), "nan", "abc", "", None, [1]])
def test_to_cents_rejects(bad):
    with pytest.raises(ValueError):
        to_cents(bad)


def test_from_cents_str():
    assert from_cents_str(1234) == "12.34"
    assert from_cents_str(5) == "0.05"
    assert from_cents_str(0) == "0.00"
    assert from_cents_str(-5) == "-0.05"
    assert from_cents_str(-1250) == "-12.50"


def test_round_cents_half_up():
    assert round_cents(Fraction(1, 2)) == 1
    assert round_cents(Fraction(49, 100)) == 0
    assert round_cents(Fraction(5, 2)) == 3
    assert round_cents(Fraction(-1, 2)) == -1
    assert round_cents(Fraction(-49, 100)) == 0


def test_monthly_equivalent_standard_intervals():
    assert monthly_equivalent(1000, "monthly") == 1000
    assert monthly_equivalent(12000, "annual") == 1000
    assert monthly_equivalent(3000, "quarterly") == 1000
    assert monthly_equivalent(6000, "semiannual") == 1000
    assert monthly_equivalent(1200, "weekly") == Fraction(1200 * 52, 12)
    assert set(INTERVALS) == {"weekly", "monthly", "quarterly", "semiannual", "annual", "custom"}


def test_monthly_equivalent_custom():
    assert monthly_equivalent(900, "custom", 3, "month") == 300
    assert monthly_equivalent(1200, "custom", 2, "week") == Fraction(1200 * 52, 24)
    assert monthly_equivalent(1200, "custom", 1, "week") == monthly_equivalent(1200, "weekly")


@pytest.mark.parametrize("count,unit", [(None, "week"), (0, "month"), (-1, "week"), (2, "day"), (True, "week")])
def test_monthly_equivalent_custom_invalid(count, unit):
    with pytest.raises(ValueError):
        monthly_equivalent(100, "custom", count, unit)


def test_monthly_equivalent_unknown_interval():
    with pytest.raises(ValueError):
        monthly_equivalent(100, "daily")


def test_sum_then_round_once_differs_from_per_row():
    rows = [monthly_equivalent(100, "weekly") for _ in range(3)]  # 433.33.. each
    once = round_cents(sum(rows, Fraction(0)))
    per_row = sum(round_cents(r) for r in rows)
    assert once == 1300
    assert per_row == 1299
    assert once != per_row
