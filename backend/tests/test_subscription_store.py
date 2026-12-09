import hashlib
from pathlib import Path

import pytest

import subscription_store as sstore
import txn_store as ts
from encstore import StoreCorruptError
from subscription_models import Reimbursement

REAL_DATA_DIR = Path(__file__).resolve().parent.parent / "txn_data"


def test_missing_file_is_empty_with_all_collections():
    data, revision = sstore.load()
    assert data == {"subscriptions": [], "events": [], "payments": [], "reimbursements": []}
    assert revision == 0
    assert not sstore.store.path.exists()


def test_store_lives_in_patched_data_dir_and_is_encrypted():
    sstore.update(lambda d: d["subscriptions"].append({"id": "x", "service_name": "Example Video"}))
    path = sstore.store.path
    assert path.parent == ts.DATA_DIR
    assert path.name == "subscriptions.json.enc"
    assert b"Example Video" not in path.read_bytes()
    data, revision = sstore.load()
    assert data["subscriptions"][0]["id"] == "x" and revision == 1


def test_reimbursements_round_trip_without_touching_payments():
    payment = {"id": "p1", "amount_cents": 2000, "kind": "payment"}
    sstore.update(lambda d: d["payments"].append(dict(payment)))
    reimb = Reimbursement(id="r1", payment_id="p1", amount_cents=500, date="2026-03-01",
                          payer_label="Example Employer").model_dump(mode="json")
    sstore.update(lambda d: d["reimbursements"].append(reimb))
    data, _ = sstore.load()
    assert data["reimbursements"] == [reimb]
    assert data["payments"] == [payment]


def test_corrupt_file_raises_and_is_not_reset():
    path = sstore.store.path
    path.write_bytes(b"not an encrypted blob")
    with pytest.raises(StoreCorruptError):
        sstore.load()
    with pytest.raises(StoreCorruptError):
        sstore.update(lambda d: d["subscriptions"].append({"id": "y"}))
    assert path.read_bytes() == b"not an encrypted blob"


def _real_dir_state():
    """Existence, size, mtime_ns of every real data file, plus a hash of subscription store files."""
    state = {}
    if REAL_DATA_DIR.exists():
        for f in sorted(REAL_DATA_DIR.iterdir()):
            st = f.stat()
            digest = None
            if f.name.startswith("subscriptions.json"):
                digest = hashlib.sha256(f.read_bytes()).hexdigest()
            state[f.name] = (st.st_size, st.st_mtime_ns, digest)
    return state


def test_nothing_is_written_under_the_real_data_dir():
    before = _real_dir_state()
    sstore.update(lambda d: d["subscriptions"].append({"id": "z"}))
    assert ts.DATA_DIR != REAL_DATA_DIR
    assert _real_dir_state() == before
