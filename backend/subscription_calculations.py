"""Pure lifecycle evaluation and money summaries for subscriptions.

Subscriptions and payments are the dicts held in the store (ISO date strings,
integer cents). Nothing here mutates a record: a date passing never changes
stored status (SUB-04). Unknown is never treated as inactive or as zero.
"""
import calendar
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from fractions import Fraction

from money import monthly_equivalent, round_cents

_MAX_ROLL = 5000


@dataclass
class Evaluation:
    current_access: str
    future_commitment: str
    display: str
    needs_review_reasons: list[str] = field(default_factory=list)
    potential_first_charge: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def _d(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def evaluate(sub: dict, as_of: date) -> Evaluation:
    """Current access, future commitment, display label and review reasons as of a date."""
    status = sub.get("status", "unknown")
    auto_renew = sub.get("auto_renew", "unknown")
    expires = _d(sub.get("access_expires_on"))
    trial_ends = _d(sub.get("trial_ends_on"))
    renewal = _d(sub.get("next_renewal_date"))
    reasons: list[str] = []
    first_charge = False

    commitment_from_renew = {"on": "yes", "off": "no"}.get(auto_renew, "unknown")

    if status == "active":
        access, commitment, display = "yes", commitment_from_renew, "Active"
        if renewal is not None and renewal < as_of:
            reasons.append("renewal_date_passed")
    elif status == "trial":
        access, commitment, display = "yes", commitment_from_renew, "Trial"
        first_charge = auto_renew != "off"
        if trial_ends is not None and trial_ends < as_of:
            access = "unknown"
            reasons.append("trial_ended")
    elif status == "paused":
        access = "unknown"
        commitment = "no" if auto_renew == "off" else "unknown"
        display = "Paused"
    elif status == "cancelled":
        commitment = "no"
        if expires is None:
            access, display = "unknown", "Cancelled"
            reasons.append("cancelled_no_expiry")
        elif as_of <= expires:
            access, display = "yes", "Ending soon"
        else:
            access, display = "no", "Cancelled"
    elif status == "expired":
        access, commitment, display = "no", "no", "Expired"
    else:
        access, commitment, display = "unknown", "unknown", "Unknown"
        reasons.append("status_unknown")
    return Evaluation(access, commitment, display, reasons, first_charge)


def _add_months(anchor: date, months: int) -> date:
    total = anchor.year * 12 + (anchor.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def add_interval(anchor: date, interval: str, n_periods: int, custom_count: int | None = None,
                 custom_unit: str | None = None) -> date:
    """Anchor plus n billing periods. Months clamp to month end but keep the anchor day,
    so Jan 31 monthly is Feb 28/29 then Mar 31, and Feb 29 annual is Feb 28 in common years."""
    if interval == "weekly":
        return anchor + timedelta(days=7 * n_periods)
    if interval == "monthly":
        return _add_months(anchor, n_periods)
    if interval == "quarterly":
        return _add_months(anchor, 3 * n_periods)
    if interval == "semiannual":
        return _add_months(anchor, 6 * n_periods)
    if interval == "annual":
        return _add_months(anchor, 12 * n_periods)
    if interval == "custom":
        if not custom_count or custom_count < 1:
            raise ValueError("custom interval needs custom_count >= 1")
        if custom_unit == "week":
            return anchor + timedelta(days=7 * custom_count * n_periods)
        if custom_unit == "month":
            return _add_months(anchor, custom_count * n_periods)
        raise ValueError("custom_unit must be 'week' or 'month'")
    raise ValueError(f"unknown interval: {interval!r}")


def _renews(sub: dict) -> bool:
    return sub.get("status") in ("active", "trial") and sub.get("auto_renew") == "on"


def estimate_next_renewal(sub: dict, as_of: date) -> tuple[date, str] | None:
    """(date, confidence) of the next charge on or after as_of, or None when unknown or not renewing."""
    if not _renews(sub):
        return None
    anchor = _d(sub.get("next_renewal_date"))
    if anchor is None and sub.get("status") == "trial":
        anchor = _d(sub.get("trial_ends_on"))
    if anchor is None:
        return None
    if anchor >= as_of:
        return anchor, sub.get("next_renewal_confidence") or "estimated"
    if sub.get("status") == "trial":
        return None
    for n in range(1, _MAX_ROLL):
        nxt = add_interval(anchor, sub["interval"], n, sub.get("custom_count"), sub.get("custom_unit"))
        if nxt >= as_of:
            return nxt, "estimated"
    return None


def monthly_fraction(sub: dict) -> Fraction | None:
    if sub.get("price_cents") is None:
        return None
    return monthly_equivalent(sub["price_cents"], sub["interval"], sub.get("custom_count"),
                              sub.get("custom_unit"))


def net_actual_cents(payments: list[dict]) -> int:
    """Payments minus refunds, voided rows excluded."""
    total = 0
    for p in payments:
        if p.get("voided"):
            continue
        total += p["amount_cents"] if p["kind"] == "payment" else -p["amount_cents"]
    return total


def renewals(subs: list[dict], as_of: date, days: int) -> list[dict]:
    """Expected charges within [as_of, as_of + days], soonest first."""
    end = as_of + timedelta(days=days)
    out = []
    for sub in subs:
        if sub.get("archived"):
            continue
        est = estimate_next_renewal(sub, as_of)
        if est is None or est[0] > end:
            continue
        out.append({
            "subscription_id": sub["id"], "service_name": sub["service_name"], "date": est[0].isoformat(),
            "confidence": est[1], "price_cents": sub.get("price_cents"), "currency": sub["currency"],
        })
    out.sort(key=lambda r: (r["date"], r["service_name"]))
    return out


def summarize(subs: list[dict], payments: list[dict], as_of: date) -> dict[str, dict]:
    """Per-currency totals. Currencies are never added together."""
    buckets: dict[str, dict] = {}

    def bucket(currency: str) -> dict:
        return buckets.setdefault(currency, {
            "current_access_count": 0, "unknown_access_count": 0, "needs_review_count": 0,
            "monthly_run_rate_cents": 0, "annualized_cents": 0, "actual_ytd_cents": 0,
            "renewals_next_30": 0, "renewals_next_30_cents": 0,
            "incomplete": {"unknown_price": 0, "unknown_auto_renew": 0},
            "_run": Fraction(0),
        })

    live = [s for s in subs if not s.get("archived")]
    for sub in live:
        b = bucket(sub["currency"])
        ev = evaluate(sub, as_of)
        if ev.current_access == "yes":
            b["current_access_count"] += 1
        elif ev.current_access == "unknown":
            b["unknown_access_count"] += 1
        if ev.needs_review_reasons:
            b["needs_review_count"] += 1
        if sub["status"] in ("active", "trial") and sub.get("price_cents") is None:
            b["incomplete"]["unknown_price"] += 1
        if sub["status"] == "active" and sub.get("auto_renew") == "unknown":
            b["incomplete"]["unknown_auto_renew"] += 1
        if sub["status"] == "active" and sub.get("auto_renew") == "on" and sub.get("price_cents") is not None:
            b["_run"] += monthly_fraction(sub)
    for r in renewals(live, as_of, 30):
        b = bucket(r["currency"])
        b["renewals_next_30"] += 1
        b["renewals_next_30_cents"] += r["price_cents"] or 0
    year_start = date(as_of.year, 1, 1)
    by_currency: dict[str, list[dict]] = {}
    for p in payments:
        if year_start <= _d(p["date"]) <= as_of:
            by_currency.setdefault(p["currency"], []).append(p)
    for currency, rows in by_currency.items():
        bucket(currency)["actual_ytd_cents"] = net_actual_cents(rows)
    for b in buckets.values():
        run = b.pop("_run")
        b["monthly_run_rate_cents"] = round_cents(run)
        b["annualized_cents"] = round_cents(run * 12)
    return buckets
