"""Subscription business logic. Every mutation runs inside one store.update call.

This module only reads the transaction store (to link payments); it never writes it.
Logging carries ids only, never names or amounts.
"""
import logging
import uuid
from datetime import date, datetime, timezone

import subscription_calculations as calc
import subscription_store as sstore
import txn_store as ts
from money import round_cents, to_cents
from subscription_models import (
    LifecycleEvent,
    LifecycleIn,
    Payment,
    PaymentIn,
    SubscriptionIn,
    SubscriptionPatch,
)

log = logging.getLogger("subscriptions")

IN_FIELDS = tuple(SubscriptionIn.model_fields)
SORTS = ("service_name", "status", "price", "next_renewal")
SPLIT_MESSAGE = "Split transactions cannot be linked in V1"

_TRANSITIONS = {
    "cancel": {"active", "trial", "paused", "unknown"},
    "pause": {"active", "trial"},
    "resume": {"paused"},
    "mark_expired": {"active", "trial", "paused", "cancelled", "unknown"},
    "reactivate": {"cancelled", "expired", "paused"},
    "start_trial": {"unknown", "cancelled", "expired"},
    "verify": {"active", "trial", "paused", "cancelled", "expired", "unknown"},
}
_STATE_FIELDS = ("status", "auto_renew", "cancellation_requested_on", "access_expires_on", "trial_ends_on",
                 "last_verified")


class ServiceError(Exception):
    """Base class; routes map subclasses to HTTP statuses."""


class NotFoundError(ServiceError):
    pass


class VersionConflict(ServiceError):
    pass


class InvalidTransition(ServiceError):
    pass


class UnprocessableError(ServiceError):
    pass


class DuplicateLinkError(ServiceError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_id() -> str:
    return uuid.uuid4().hex


def _find_sub(data: dict, sub_id: str) -> dict:
    for sub in data["subscriptions"]:
        if sub["id"] == sub_id:
            return sub
    raise NotFoundError("Subscription not found")


def _add_event(data: dict, sub_id: str, type_: str, effective: date | None = None, old: dict | None = None,
               new: dict | None = None, note: str | None = None) -> None:
    event = LifecycleEvent(id=_new_id(), subscription_id=sub_id, type=type_, effective_date=effective,
                           at=_now(), old=old, new=new, note=note)
    data["events"].append(event.model_dump(mode="json"))


def _check_version(sub: dict, expected: int | None) -> None:
    if expected is not None and sub["version"] != expected:
        raise VersionConflict("Subscription was changed elsewhere; reload and retry")


def _touch(sub: dict) -> None:
    sub["version"] += 1
    sub["updated_at"] = _now()


# -- presentation ----------------------------------------------------------------
def _present(data: dict, sub: dict, as_of: date) -> dict:
    payments = [p for p in data["payments"] if p["subscription_id"] == sub["id"]]
    monthly = calc.monthly_fraction(sub)
    nxt = calc.estimate_next_renewal(sub, as_of)
    live = [p for p in payments if not p["voided"] and p["kind"] == "payment"]
    return {
        **sub,
        "evaluation": calc.evaluate(sub, as_of).as_dict(),
        "monthly_equivalent_cents": None if monthly is None else round_cents(monthly),
        "net_actual_cents": calc.net_actual_cents(payments),
        "last_payment_date": max((p["date"] for p in live), default=None),
        "next_renewal": None if nxt is None else {"date": nxt[0].isoformat(), "confidence": nxt[1]},
    }


# -- subscriptions ---------------------------------------------------------------
def create(body: SubscriptionIn) -> dict:
    holder: dict = {}

    def fn(data: dict) -> None:
        now = _now()
        sub = {**body.model_dump(mode="json"), "id": _new_id(), "version": 1, "archived": False,
               "last_verified": None, "created_at": now, "updated_at": now}
        data["subscriptions"].append(sub)
        _add_event(data, sub["id"], "created", date.today())
        holder["sub"] = sub

    data = sstore.update(fn)
    log.info("subscription created id=%s", holder["sub"]["id"])
    return _present(data, holder["sub"], date.today())


def get(sub_id: str, as_of: date | None = None) -> dict:
    data, _ = sstore.load()
    return _present(data, _find_sub(data, sub_id), as_of or date.today())


def list_subscriptions(q: str | None = None, status: str | None = None, category: str | None = None,
                       archived: str = "false", sort: str = "service_name",
                       as_of: date | None = None) -> list[dict]:
    if archived not in ("false", "true", "all"):
        raise UnprocessableError("archived must be false, true or all")
    if sort not in SORTS:
        raise UnprocessableError(f"sort must be one of {', '.join(SORTS)}")
    as_of = as_of or date.today()
    data, _ = sstore.load()
    rows = [_present(data, s, as_of) for s in data["subscriptions"]]
    if archived != "all":
        rows = [r for r in rows if r["archived"] == (archived == "true")]
    if q:
        needle = q.strip().lower()
        rows = [r for r in rows if needle in " ".join(
            str(r.get(k) or "") for k in ("service_name", "provider", "plan", "category", "subscriber")
        ).lower()]
    if status:
        if status == "needs_review":
            rows = [r for r in rows if r["evaluation"]["needs_review_reasons"]]
        elif status == "ending_soon":
            rows = [r for r in rows if r["evaluation"]["display"] == "Ending soon"]
        else:
            rows = [r for r in rows if r["status"] == status]
    if category:
        rows = [r for r in rows if (r.get("category") or "").lower() == category.strip().lower()]
    if sort == "service_name":
        rows.sort(key=lambda r: r["service_name"].lower())
    elif sort == "status":
        rows.sort(key=lambda r: (r["status"], r["service_name"].lower()))
    elif sort == "price":
        rows.sort(key=lambda r: (r["monthly_equivalent_cents"] is None, r["monthly_equivalent_cents"] or 0,
                                 r["service_name"].lower()))
    else:
        rows.sort(key=lambda r: (r["next_renewal"] is None, (r["next_renewal"] or {}).get("date", ""),
                                 r["service_name"].lower()))
    return rows


def patch(sub_id: str, body: SubscriptionPatch, as_of: date | None = None) -> dict:
    changes = body.model_dump(mode="json", exclude_unset=True, exclude={"expected_version"})
    holder: dict = {}

    def fn(data: dict) -> None:
        sub = _find_sub(data, sub_id)
        _check_version(sub, body.expected_version)
        merged = {k: sub[k] for k in IN_FIELDS}
        merged.update(changes)
        try:
            valid = SubscriptionIn.model_validate(merged).model_dump(mode="json")
        except ValueError as exc:
            raise UnprocessableError(str(exc)) from exc
        price_keys = ("price_cents", "currency", "interval", "custom_count", "custom_unit")
        old_price = {k: sub[k] for k in price_keys}
        new_price = {k: valid[k] for k in price_keys}
        old_plan, new_plan = sub.get("plan"), valid.get("plan")
        sub.update(valid)
        _touch(sub)
        if old_price != new_price:
            _add_event(data, sub_id, "price_change", date.today(), old_price, new_price)
        if old_plan != new_plan:
            _add_event(data, sub_id, "plan_change", date.today(), {"plan": old_plan}, {"plan": new_plan})
        holder["sub"] = sub

    data = sstore.update(fn)
    log.info("subscription updated id=%s", sub_id)
    return _present(data, holder["sub"], as_of or date.today())


def lifecycle(sub_id: str, body: LifecycleIn, as_of: date | None = None) -> dict:
    today = as_of or date.today()
    effective = body.effective_date or today
    holder: dict = {}

    def fn(data: dict) -> None:
        sub = _find_sub(data, sub_id)
        _check_version(sub, body.expected_version)
        action = body.action
        if sub["status"] not in _TRANSITIONS[action]:
            raise InvalidTransition(f"Cannot {action.replace('_', ' ')} a subscription that is {sub['status']}")
        before = {k: sub[k] for k in _STATE_FIELDS}
        if action == "cancel":
            sub.update(status="cancelled", cancellation_requested_on=effective.isoformat(), auto_renew="off")
            if body.access_expires_on:
                sub["access_expires_on"] = body.access_expires_on.isoformat()
        elif action == "pause":
            sub["status"] = "paused"
        elif action == "resume":
            sub["status"] = "active"
        elif action == "mark_expired":
            sub.update(status="expired", auto_renew="off")
            if not sub.get("access_expires_on"):
                sub["access_expires_on"] = (body.access_expires_on or effective).isoformat()
        elif action == "reactivate":
            renew = body.auto_renew.value if body.auto_renew else (
                sub["auto_renew"] if sub["auto_renew"] != "off" else "unknown")
            sub.update(status="active", auto_renew=renew, cancellation_requested_on=None, access_expires_on=None)
        elif action == "start_trial":
            sub.update(status="trial", cancellation_requested_on=None, access_expires_on=None,
                       trial_ends_on=body.trial_ends_on.isoformat() if body.trial_ends_on else None)
            if body.auto_renew:
                sub["auto_renew"] = body.auto_renew.value
        else:  # verify
            sub["last_verified"] = effective.isoformat()
        _touch(sub)
        after = {k: sub[k] for k in _STATE_FIELDS}
        changed = [k for k in _STATE_FIELDS if before[k] != after[k]]
        _add_event(data, sub_id, action, effective, {k: before[k] for k in changed},
                   {k: after[k] for k in changed}, body.note)
        holder["sub"] = sub

    data = sstore.update(fn)
    log.info("subscription lifecycle id=%s action=%s", sub_id, body.action)
    return _present(data, holder["sub"], today)


def _set_archived(sub_id: str, archived: bool, as_of: date | None) -> dict:
    holder: dict = {}

    def fn(data: dict) -> None:
        sub = _find_sub(data, sub_id)
        if sub["archived"] == archived:
            raise InvalidTransition("Subscription is already archived" if archived
                                    else "Subscription is not archived")
        sub["archived"] = archived
        _touch(sub)
        _add_event(data, sub_id, "archive" if archived else "restore", date.today())
        holder["sub"] = sub

    data = sstore.update(fn)
    return _present(data, holder["sub"], as_of or date.today())


def archive(sub_id: str, as_of: date | None = None) -> dict:
    return _set_archived(sub_id, True, as_of)


def restore(sub_id: str, as_of: date | None = None) -> dict:
    return _set_archived(sub_id, False, as_of)


def history(sub_id: str) -> list[dict]:
    data, _ = sstore.load()
    _find_sub(data, sub_id)
    return [e for e in data["events"] if e["subscription_id"] == sub_id]


# -- payments --------------------------------------------------------------------
def list_payments(sub_id: str) -> list[dict]:
    data, _ = sstore.load()
    _find_sub(data, sub_id)
    rows = [p for p in data["payments"] if p["subscription_id"] == sub_id]
    return sorted(rows, key=lambda p: (p["date"], p["created_at"]), reverse=True)


def _build_payment(data: dict, sub: dict, *, kind: str, amount_cents: int, currency: str | None, when: date,
                   refund_of: str | None, idempotency_key: str | None, transaction_id: str | None = None,
                   note: str | None = None) -> tuple[dict, bool]:
    """Validate and append a payment row. Returns (row, duplicate)."""
    sub_id = sub["id"]
    if idempotency_key:
        for p in data["payments"]:
            if p["subscription_id"] == sub_id and p.get("idempotency_key") == idempotency_key:
                return p, True
    currency = currency or sub["currency"]
    if currency != sub["currency"]:
        raise UnprocessableError("Payment currency must match the subscription currency")
    if kind == "refund":
        original = next((p for p in data["payments"] if p["id"] == refund_of and p["subscription_id"] == sub_id
                         and p["kind"] == "payment" and not p["voided"]), None)
        if original is None:
            raise UnprocessableError("A refund must reference an existing, non-voided payment (refund_of)")
        refunded = sum(p["amount_cents"] for p in data["payments"]
                       if p["kind"] == "refund" and p["refund_of"] == refund_of and not p["voided"])
        if refunded + amount_cents > original["amount_cents"]:
            raise UnprocessableError("Refunds cannot exceed the original payment")
    elif refund_of:
        raise UnprocessableError("refund_of is only valid for refunds")
    row = Payment(
        id=_new_id(), subscription_id=sub_id, kind=kind, amount_cents=amount_cents, currency=currency,
        date=when, refund_of=refund_of, transaction_id=transaction_id, idempotency_key=idempotency_key,
        source="transaction" if transaction_id else "manual", verified=bool(transaction_id), note=note,
        created_at=_now(),
    ).model_dump(mode="json")
    data["payments"].append(row)
    return row, False


def add_payment(sub_id: str, body: PaymentIn) -> tuple[dict, bool]:
    holder: dict = {}

    def fn(data: dict) -> None:
        sub = _find_sub(data, sub_id)
        holder["row"], holder["dup"] = _build_payment(
            data, sub, kind=body.kind, amount_cents=body.amount_cents, currency=body.currency, when=body.date,
            refund_of=body.refund_of, idempotency_key=body.idempotency_key, note=body.note)

    sstore.update(fn)
    return holder["row"], holder["dup"]


def link_transaction(sub_id: str, transaction_id: str, refund_of: str | None = None,
                     idempotency_key: str | None = None) -> tuple[dict, bool]:
    txn = next((t for t in ts.load_transactions() if t.get("transaction_id") == transaction_id), None)
    if txn is None:
        raise NotFoundError("Transaction not found")
    if txn.get("category") == "Split" or txn.get("split_children"):
        raise UnprocessableError(SPLIT_MESSAGE)
    try:
        cents = to_cents(txn.get("amount"))
    except ValueError as exc:
        raise UnprocessableError("Transaction amount is not usable") from exc
    if cents == 0:
        raise UnprocessableError("Transaction amount is zero")
    kind = "payment" if cents > 0 else "refund"  # Plaid: positive = outflow, negative = refund
    if kind == "payment" and refund_of:
        raise UnprocessableError("refund_of is only valid for a refund transaction")
    when = date.fromisoformat(txn.get("authorized_date") or txn["date"])
    holder: dict = {}

    def fn(data: dict) -> None:
        sub = _find_sub(data, sub_id)
        for p in data["payments"]:
            if p.get("transaction_id") == transaction_id and not p["voided"]:
                if p["subscription_id"] != sub_id:
                    raise DuplicateLinkError("Transaction is already linked to another subscription")
                holder["row"], holder["dup"] = p, True
                return
        holder["row"], holder["dup"] = _build_payment(
            data, sub, kind=kind, amount_cents=abs(cents), currency=txn.get("iso_currency_code"), when=when,
            refund_of=refund_of, idempotency_key=idempotency_key, transaction_id=transaction_id)

    sstore.update(fn)
    log.info("transaction linked subscription=%s payment=%s", sub_id, holder["row"]["id"])
    return holder["row"], holder["dup"]


def void_payment(sub_id: str, payment_id: str, unlink: bool = False) -> dict:
    """Mark a payment voided. The row is kept; the transaction store is never touched."""
    holder: dict = {}

    def fn(data: dict) -> None:
        _find_sub(data, sub_id)
        row = next((p for p in data["payments"] if p["id"] == payment_id and p["subscription_id"] == sub_id),
                   None)
        if row is None:
            raise NotFoundError("Payment not found")
        if unlink and not row.get("transaction_id"):
            raise UnprocessableError("Payment is not linked to a transaction")
        if not row["voided"]:
            if row["kind"] == "payment" and any(
                    p["kind"] == "refund" and p["refund_of"] == payment_id and not p["voided"]
                    for p in data["payments"]):
                raise UnprocessableError("Void the refunds of this payment first")
            row["voided"] = True
            row["voided_at"] = _now()
        holder["row"] = row

    sstore.update(fn)
    return holder["row"]
