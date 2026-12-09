"""REST routes for the subscription tracker under /api/subscriptions."""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Response

import subscription_calculations as calc
import subscription_service as svc
import subscription_store as sstore
from api_security import require_same_origin
from encstore import StoreConflictError, StoreCorruptError, StoreKeyError
from subscription_models import LifecycleIn, LinkIn, PaymentIn, SubscriptionIn, SubscriptionPatch

router = APIRouter(prefix="/api/subscriptions", tags=["subscriptions"])
_guard = [Depends(require_same_origin)]
_STORAGE_MESSAGE = "Subscription storage is unavailable"


def _run(fn, *args, **kwargs):
    """Call a service function and translate its errors to HTTP errors."""
    try:
        return fn(*args, **kwargs)
    except svc.NotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (svc.VersionConflict, svc.DuplicateLinkError) as exc:
        raise HTTPException(409, str(exc)) from exc
    except (svc.InvalidTransition, svc.UnprocessableError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except StoreConflictError as exc:
        raise HTTPException(409, "Subscription storage changed; retry") from exc
    except (StoreCorruptError, StoreKeyError) as exc:
        raise HTTPException(503, _STORAGE_MESSAGE) from exc


@router.get("")
def list_subscriptions(q: str | None = Query(None, max_length=80), status: str | None = None,
                       category: str | None = None, archived: str = "false", sort: str = "service_name"):
    return _run(svc.list_subscriptions, q, status, category, archived, sort)


@router.post("", status_code=201, dependencies=_guard)
def create_subscription(body: SubscriptionIn):
    return _run(svc.create, body)


@router.get("/summary")
def summary(as_of: date | None = None):
    as_of = as_of or date.today()

    def build():
        data, _ = sstore.load()
        return {"as_of": as_of.isoformat(),
                "currencies": calc.summarize(data["subscriptions"], data["payments"], as_of)}

    return _run(build)


@router.get("/renewals")
def upcoming_renewals(days: int = Query(30, ge=1, le=366), as_of: date | None = None):
    as_of = as_of or date.today()

    def build():
        data, _ = sstore.load()
        return {"as_of": as_of.isoformat(), "days": days,
                "renewals": calc.renewals(data["subscriptions"], as_of, days)}

    return _run(build)


@router.get("/{sub_id}")
def get_subscription(sub_id: str):
    return _run(svc.get, sub_id)


@router.patch("/{sub_id}", dependencies=_guard)
def patch_subscription(sub_id: str, body: SubscriptionPatch):
    return _run(svc.patch, sub_id, body)


@router.post("/{sub_id}/lifecycle", dependencies=_guard)
def lifecycle(sub_id: str, body: LifecycleIn):
    return _run(svc.lifecycle, sub_id, body)


@router.post("/{sub_id}/archive", dependencies=_guard)
def archive(sub_id: str):
    return _run(svc.archive, sub_id)


@router.post("/{sub_id}/restore", dependencies=_guard)
def restore(sub_id: str):
    return _run(svc.restore, sub_id)


@router.get("/{sub_id}/history")
def history(sub_id: str):
    return _run(svc.history, sub_id)


@router.get("/{sub_id}/payments")
def list_payments(sub_id: str):
    return _run(svc.list_payments, sub_id)


def _payment_response(result: tuple[dict, bool], response: Response) -> dict:
    row, duplicate = result
    response.status_code = 200 if duplicate else 201
    return {**row, "duplicate": duplicate}


@router.post("/{sub_id}/payments", status_code=201, dependencies=_guard)
def add_payment(sub_id: str, body: PaymentIn, response: Response):
    return _payment_response(_run(svc.add_payment, sub_id, body), response)


@router.post("/{sub_id}/payments/link", status_code=201, dependencies=_guard)
def link_payment(sub_id: str, body: LinkIn, response: Response):
    result = _run(svc.link_transaction, sub_id, body.transaction_id, body.refund_of, body.idempotency_key)
    return _payment_response(result, response)


@router.post("/{sub_id}/payments/{payment_id}/void", dependencies=_guard)
def void_payment(sub_id: str, payment_id: str):
    return _run(svc.void_payment, sub_id, payment_id)


@router.post("/{sub_id}/payments/{payment_id}/unlink", dependencies=_guard)
def unlink_payment(sub_id: str, payment_id: str):
    return _run(svc.void_payment, sub_id, payment_id, True)
