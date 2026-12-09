import threading
from datetime import date

import pytest

import subscription_service as svc
import subscription_store as sstore
import txn_store as ts
from encstore import StoreCorruptError, StoreKeyError
from subscription_models import LifecycleIn, PaymentIn, SubscriptionIn, SubscriptionPatch

TODAY = date(2026, 6, 15)


def new(**kw):
    return svc.create(SubscriptionIn(**{"service_name": "Example Video", "price_cents": 2000,
                                        "auto_renew": "on", **kw}))


def act(sub_id, action, **kw):
    return svc.lifecycle(sub_id, LifecycleIn(action=action, **kw), TODAY)


def pay(sub_id, amount=2000, kind="payment", **kw):
    return svc.add_payment(sub_id, PaymentIn(kind=kind, amount_cents=amount, date="2026-06-01", **kw))


def events(sub_id):
    return svc.history(sub_id)


def test_sub_02_create_and_reload():
    created = new(plan="Basic")
    fetched = svc.get(created["id"], TODAY)
    assert fetched["service_name"] == "Example Video" and fetched["plan"] == "Basic"
    assert fetched["version"] == 1 and fetched["archived"] is False
    assert fetched["monthly_equivalent_cents"] == 2000
    assert [r["id"] for r in svc.list_subscriptions(as_of=TODAY)] == [created["id"]]
    assert [e["type"] for e in events(created["id"])] == ["created"]


def test_sub_03_cancel_before_expiry_keeps_access_and_history():
    sub = new(price_cents=12000, interval="annual", start_date="2026-02-01", next_renewal_date="2027-02-01")
    before = events(sub["id"])
    out = act(sub["id"], "cancel", effective_date="2026-06-10", access_expires_on="2027-02-01")
    assert out["status"] == "cancelled" and out["auto_renew"] == "off"
    assert out["cancellation_requested_on"] == "2026-06-10"
    assert out["evaluation"]["display"] == "Ending soon"
    assert out["evaluation"]["current_access"] == "yes"
    assert out["evaluation"]["future_commitment"] == "no"
    after = events(sub["id"])
    assert after[:len(before)] == before and after[-1]["type"] == "cancel"
    assert after[-1]["old"]["status"] == "active" and after[-1]["new"]["status"] == "cancelled"


def test_sub_05_reactivate_preserves_history_and_adds_event():
    sub = new()
    act(sub["id"], "cancel", effective_date="2026-06-01", access_expires_on="2026-06-30")
    pay(sub["id"])
    out = act(sub["id"], "reactivate", auto_renew="on")
    assert out["status"] == "active" and out["auto_renew"] == "on"
    assert out["cancellation_requested_on"] is None and out["access_expires_on"] is None
    assert [e["type"] for e in events(sub["id"])] == ["created", "cancel", "reactivate"]
    assert len(svc.list_payments(sub["id"])) == 1


def test_reactivate_without_choice_leaves_auto_renew_unknown():
    sub = new()
    act(sub["id"], "cancel")
    assert act(sub["id"], "reactivate")["auto_renew"] == "unknown"


def test_sub_07_cancelled_annual_leaves_run_rate_and_payment():
    monthly = new(service_name="Example A")
    annual = new(service_name="Example B", price_cents=12000, interval="annual")
    pay(annual["id"], 12000)
    act(annual["id"], "cancel", access_expires_on="2027-01-01")
    data, _ = sstore.load()
    import subscription_calculations as calc
    usd = calc.summarize(data["subscriptions"], data["payments"], TODAY)["USD"]
    assert usd["monthly_run_rate_cents"] == 2000
    assert usd["actual_ytd_cents"] == 12000
    assert monthly["id"] != annual["id"]


def test_invalid_transitions_rejected():
    sub = new()
    with pytest.raises(svc.InvalidTransition):
        act(sub["id"], "resume")
    with pytest.raises(svc.InvalidTransition):
        act(sub["id"], "reactivate")
    act(sub["id"], "cancel")
    with pytest.raises(svc.InvalidTransition):
        act(sub["id"], "cancel")
    with pytest.raises(svc.InvalidTransition):
        act(sub["id"], "pause")
    assert svc.get(sub["id"], TODAY)["status"] == "cancelled"


def test_pause_resume_expire_trial_verify():
    sub = new()
    assert act(sub["id"], "pause")["status"] == "paused"
    assert act(sub["id"], "resume")["status"] == "active"
    verified = act(sub["id"], "verify", effective_date="2026-06-14")
    assert verified["last_verified"] == "2026-06-14" and verified["status"] == "active"
    expired = act(sub["id"], "mark_expired", effective_date="2026-06-15")
    assert expired["status"] == "expired" and expired["access_expires_on"] == "2026-06-15"
    trial = act(sub["id"], "start_trial", trial_ends_on="2026-07-01", auto_renew="on")
    assert trial["status"] == "trial" and trial["trial_ends_on"] == "2026-07-01"
    assert trial["evaluation"]["potential_first_charge"] is True


def test_patch_requires_current_version_and_logs_price_and_plan_changes():
    sub = new(plan="Basic")
    out = svc.patch(sub["id"], SubscriptionPatch(expected_version=1, price_cents=2500, plan="Plus"), TODAY)
    assert out["version"] == 2 and out["price_cents"] == 2500
    with pytest.raises(svc.VersionConflict):
        svc.patch(sub["id"], SubscriptionPatch(expected_version=1, notes="stale"), TODAY)
    hist = events(sub["id"])
    price = next(e for e in hist if e["type"] == "price_change")
    assert price["old"]["price_cents"] == 2000 and price["new"]["price_cents"] == 2500
    plan = next(e for e in hist if e["type"] == "plan_change")
    assert plan["old"] == {"plan": "Basic"} and plan["new"] == {"plan": "Plus"}
    cleared = svc.patch(sub["id"], SubscriptionPatch(expected_version=2, plan=None), TODAY)
    assert cleared["plan"] is None


def test_patch_validation_error_leaves_record_unchanged():
    sub = new()
    with pytest.raises(svc.UnprocessableError):
        svc.patch(sub["id"], SubscriptionPatch(expected_version=1, management_url="javascript:alert(1)"), TODAY)
    with pytest.raises(svc.UnprocessableError):
        svc.patch(sub["id"], SubscriptionPatch(expected_version=1, currency="usd"), TODAY)
    assert svc.get(sub["id"], TODAY)["version"] == 1


def test_not_found():
    with pytest.raises(svc.NotFoundError):
        svc.get("nope")
    with pytest.raises(svc.NotFoundError):
        act("nope", "verify")
    with pytest.raises(svc.NotFoundError):
        svc.list_payments("nope")


def test_sub_08_payment_and_refund_net():
    sub = new()
    p, dup = pay(sub["id"], 2000)
    assert dup is False
    pay(sub["id"], 500, kind="refund", refund_of=p["id"])
    out = svc.get(sub["id"], TODAY)
    assert out["net_actual_cents"] == 1500
    assert out["last_payment_date"] == "2026-06-01"
    assert out["next_renewal"] is None


def test_refund_rules():
    sub = new()
    p, _ = pay(sub["id"], 2000)
    with pytest.raises(svc.UnprocessableError):
        pay(sub["id"], 100, kind="refund")
    with pytest.raises(svc.UnprocessableError):
        pay(sub["id"], 100, kind="refund", refund_of="missing")
    with pytest.raises(svc.UnprocessableError):
        pay(sub["id"], 2001, kind="refund", refund_of=p["id"])
    pay(sub["id"], 1500, kind="refund", refund_of=p["id"])
    with pytest.raises(svc.UnprocessableError):
        pay(sub["id"], 600, kind="refund", refund_of=p["id"])
    with pytest.raises(svc.UnprocessableError):
        pay(sub["id"], 100, refund_of=p["id"])
    with pytest.raises(svc.UnprocessableError):
        svc.void_payment(sub["id"], p["id"])
    with pytest.raises(svc.UnprocessableError):
        pay(sub["id"], 100, currency="EUR")


def test_sub_09_duplicate_idempotency_key_creates_one_payment():
    sub = new()
    first, d1 = pay(sub["id"], idempotency_key="retry-1")
    second, d2 = pay(sub["id"], idempotency_key="retry-1")
    assert (d1, d2) == (False, True) and first["id"] == second["id"]
    assert len(svc.list_payments(sub["id"])) == 1


def seed_txns(make_txn, *extra):
    ts.save_transactions([make_txn("t1", "Example Video", 20.0), make_txn("t2", "Example Video", -5.0),
                          *extra])


def test_sub_09_link_same_transaction_twice(make_txn):
    seed_txns(make_txn)
    a = new(service_name="Example A")
    b = new(service_name="Example B")
    first, d1 = svc.link_transaction(a["id"], "t1")
    again, d2 = svc.link_transaction(a["id"], "t1")
    assert (d1, d2) == (False, True) and first["id"] == again["id"]
    assert first["amount_cents"] == 2000 and first["source"] == "transaction" and first["verified"] is True
    assert len(svc.list_payments(a["id"])) == 1
    with pytest.raises(svc.DuplicateLinkError):
        svc.link_transaction(b["id"], "t1")
    assert svc.list_payments(b["id"]) == []


def test_link_negative_transaction_is_refund_and_unlink_frees_it(make_txn):
    seed_txns(make_txn)
    a = new(service_name="Example A")
    b = new(service_name="Example B")
    p, _ = svc.link_transaction(a["id"], "t1")
    with pytest.raises(svc.UnprocessableError):
        svc.link_transaction(a["id"], "t2")
    refund, _ = svc.link_transaction(a["id"], "t2", refund_of=p["id"])
    assert refund["kind"] == "refund" and refund["amount_cents"] == 500
    assert svc.get(a["id"], TODAY)["net_actual_cents"] == 1500
    svc.void_payment(a["id"], refund["id"])
    voided = svc.void_payment(a["id"], p["id"], unlink=True)
    assert voided["voided"] is True and len(svc.list_payments(a["id"])) == 2
    relinked, dup = svc.link_transaction(b["id"], "t1")
    assert dup is False and relinked["subscription_id"] == b["id"]


def test_unlink_requires_a_linked_payment():
    sub = new()
    p, _ = pay(sub["id"])
    with pytest.raises(svc.UnprocessableError):
        svc.void_payment(sub["id"], p["id"], unlink=True)
    with pytest.raises(svc.NotFoundError):
        svc.void_payment(sub["id"], "missing")


def test_link_unknown_transaction_404(make_txn):
    seed_txns(make_txn)
    sub = new()
    with pytest.raises(svc.NotFoundError):
        svc.link_transaction(sub["id"], "nope")


def test_sub_10_split_parent_rejected_and_no_payment_created(make_txn):
    parent = make_txn("sp", "Example Split", 30.0, category="Split", split_children=[
        {"id": "c1", "amount": 20.0, "category": "Subscriptions"},
        {"id": "c2", "amount": 10.0, "category": "Groceries"},
    ])
    seed_txns(make_txn, parent)
    sub = new()
    with pytest.raises(svc.UnprocessableError, match="Split transactions cannot be linked in V1"):
        svc.link_transaction(sub["id"], "sp")
    assert svc.list_payments(sub["id"]) == []
    assert sstore.load()[0]["payments"] == []


def test_sub_12_tracked_only_leaves_transaction_store_untouched(make_txn):
    seed_txns(make_txn)
    before = ts.TXN_PATH.read_bytes()
    sub = new()
    svc.link_transaction(sub["id"], "t1")
    pay(sub["id"])
    act(sub["id"], "cancel")
    svc.void_payment(sub["id"], svc.list_payments(sub["id"])[0]["id"])
    assert ts.TXN_PATH.read_bytes() == before
    assert sub["budget_mapping"] == "tracked_only"


def test_sub_18_corrupt_store_raises_and_is_not_reset():
    sub = new()
    path = sstore.store.path
    path.write_bytes(b"garbage")
    with pytest.raises(StoreCorruptError):
        svc.list_subscriptions()
    with pytest.raises(StoreCorruptError):
        svc.create(SubscriptionIn(service_name="Example Two"))
    with pytest.raises(StoreCorruptError):
        svc.get(sub["id"])
    assert path.read_bytes() == b"garbage"


def test_sub_18_key_unavailable_raises_and_file_unchanged(monkeypatch):
    sub = new()
    path = sstore.store.path
    original = path.read_bytes()

    def no_key():
        raise RuntimeError("credential manager unavailable")

    monkeypatch.setattr(ts, "_key", no_key)
    with pytest.raises(StoreKeyError):
        svc.get(sub["id"])
    with pytest.raises(StoreKeyError):
        act(sub["id"], "cancel")
    assert path.read_bytes() == original


def test_sub_19_concurrent_creates_all_land():
    errors = []

    def worker(i):
        try:
            svc.create(SubscriptionIn(service_name=f"Example {i}"))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    rows = svc.list_subscriptions()
    assert sorted(r["service_name"] for r in rows) == sorted(f"Example {i}" for i in range(8))
    assert len(sstore.load()[0]["events"]) == 8


def test_sub_19_concurrent_patches_with_stale_version_conflict():
    sub = new()
    results = []

    def worker(i):
        try:
            svc.patch(sub["id"], SubscriptionPatch(expected_version=1, notes=f"n{i}"), TODAY)
            results.append("ok")
        except svc.VersionConflict:
            results.append("conflict")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("ok") == 1 and results.count("conflict") == 5
    assert svc.get(sub["id"], TODAY)["version"] == 2


def test_sub_25_archive_and_restore_keep_history_and_payments():
    sub = new()
    pay(sub["id"])
    archived = svc.archive(sub["id"], TODAY)
    assert archived["archived"] is True and archived["status"] == "active"
    assert svc.list_subscriptions(as_of=TODAY) == []
    assert len(svc.list_subscriptions(archived="true", as_of=TODAY)) == 1
    assert len(svc.list_subscriptions(archived="all", as_of=TODAY)) == 1
    with pytest.raises(svc.InvalidTransition):
        svc.archive(sub["id"])
    restored = svc.restore(sub["id"], TODAY)
    assert restored["archived"] is False
    with pytest.raises(svc.InvalidTransition):
        svc.restore(sub["id"])
    assert [e["type"] for e in events(sub["id"])] == ["created", "archive", "restore"]
    assert len(svc.list_payments(sub["id"])) == 1


def test_list_filters_and_sorts():
    a = new(service_name="Beta Music", category="Media", price_cents=500, next_renewal_date="2026-07-02")
    b = new(service_name="Alpha Cloud", category="Tools", price_cents=12000, interval="annual",
            next_renewal_date="2026-06-20")
    c = new(service_name="Gamma Club", status="unknown", auto_renew="unknown")
    names = lambda **kw: [r["service_name"] for r in svc.list_subscriptions(as_of=TODAY, **kw)]  # noqa: E731
    assert names() == ["Alpha Cloud", "Beta Music", "Gamma Club"]
    assert names(q="music") == ["Beta Music"]
    assert names(category="tools") == ["Alpha Cloud"]
    assert names(status="unknown") == ["Gamma Club"]
    assert names(status="needs_review") == ["Gamma Club"]
    assert names(sort="next_renewal") == ["Alpha Cloud", "Beta Music", "Gamma Club"]
    assert names(sort="price") == ["Beta Music", "Alpha Cloud", "Gamma Club"]
    assert names(sort="status")[-1] == "Gamma Club"
    act(a["id"], "cancel", access_expires_on="2026-12-31")
    assert names(status="ending_soon") == ["Beta Music"]
    with pytest.raises(svc.UnprocessableError):
        svc.list_subscriptions(sort="bogus")
    with pytest.raises(svc.UnprocessableError):
        svc.list_subscriptions(archived="maybe")
    assert b["id"] != c["id"]
