import pytest
from starlette.testclient import TestClient

import main
import subscription_store as sstore
import txn_store as ts

BASE = "/api/subscriptions"
FOREIGN = {"Origin": "https://evil.example"}
CALC_BODY = {
    "house_purchase": {"home_price": 400000, "down_payment_value": 20, "down_payment_mode": "percent",
                       "closing_costs_value": 3, "closing_costs_mode": "percent",
                       "earnest_money_value": 1, "earnest_money_mode": "percent"},
    "loan_terms": {"loan_term_years": 30, "annual_interest_rate": 6.5, "start_month": 1, "start_year": 2026},
}


@pytest.fixture
def client():
    return TestClient(main.app)


def body(**kw):
    return {"service_name": "Example Video", "price_cents": 2000, "auto_renew": "on", **kw}


def make_sub(client, **kw):
    res = client.post(BASE, json=body(**kw))
    assert res.status_code == 201, res.text
    return res.json()


def test_sub_02_create_list_get_and_summary(client):
    sub = make_sub(client, plan="Basic")
    assert sub["version"] == 1 and sub["monthly_equivalent_cents"] == 2000
    assert sub["evaluation"]["display"] == "Active"
    assert client.get(BASE).json()[0]["id"] == sub["id"]
    assert client.get(f"{BASE}/{sub['id']}").json()["plan"] == "Basic"
    summary = client.get(f"{BASE}/summary", params={"as_of": "2026-06-15"}).json()
    assert summary["currencies"]["USD"]["monthly_run_rate_cents"] == 2000
    assert summary["currencies"]["USD"]["current_access_count"] == 1


def test_sub_06_summary_is_integer_cents(client):
    make_sub(client, service_name="Example A")
    make_sub(client, service_name="Example B", price_cents=12000, interval="annual")
    usd = client.get(f"{BASE}/summary").json()["currencies"]["USD"]
    assert usd["monthly_run_rate_cents"] == 3000 and usd["annualized_cents"] == 36000
    assert all(isinstance(v, int) for k, v in usd.items() if k != "incomplete")


def test_sub_03_and_05_cancel_then_reactivate_over_http(client):
    sub = make_sub(client, price_cents=12000, interval="annual")
    res = client.post(f"{BASE}/{sub['id']}/lifecycle", json={
        "action": "cancel", "effective_date": "2026-06-10", "access_expires_on": "2027-06-10"})
    assert res.status_code == 200
    assert res.json()["evaluation"]["display"] in ("Ending soon", "Cancelled")
    assert client.post(f"{BASE}/{sub['id']}/lifecycle", json={"action": "cancel"}).status_code == 422
    assert client.post(f"{BASE}/{sub['id']}/lifecycle", json={"action": "reactivate"}).status_code == 200
    types = [e["type"] for e in client.get(f"{BASE}/{sub['id']}/history").json()]
    assert types == ["created", "cancel", "reactivate"]


def test_sub_07_cancelled_annual_drops_from_run_rate_over_http(client):
    make_sub(client, service_name="Example A")
    annual = make_sub(client, service_name="Example B", price_cents=12000, interval="annual")
    client.post(f"{BASE}/{annual['id']}/payments", json={"amount_cents": 12000, "date": "2026-02-01"})
    client.post(f"{BASE}/{annual['id']}/lifecycle", json={"action": "cancel", "access_expires_on": "2099-01-01"})
    usd = client.get(f"{BASE}/summary", params={"as_of": "2026-06-15"}).json()["currencies"]["USD"]
    assert usd["monthly_run_rate_cents"] == 2000 and usd["actual_ytd_cents"] == 12000


def test_sub_09_link_transaction_twice_over_http(client, make_txn):
    ts.save_transactions([make_txn("t1", "Example Video", 20.0), make_txn(
        "sp", "Example Split", 9.0, category="Split", split_children=[{"id": "c", "amount": 9.0}])])
    sub = make_sub(client)
    first = client.post(f"{BASE}/{sub['id']}/payments/link", json={"transaction_id": "t1"})
    again = client.post(f"{BASE}/{sub['id']}/payments/link", json={"transaction_id": "t1"})
    assert (first.status_code, again.status_code) == (201, 200)
    assert first.json()["duplicate"] is False and again.json()["duplicate"] is True
    assert len(client.get(f"{BASE}/{sub['id']}/payments").json()) == 1
    other = make_sub(client, service_name="Example Other")
    assert client.post(f"{BASE}/{other['id']}/payments/link", json={"transaction_id": "t1"}).status_code == 409
    split = client.post(f"{BASE}/{sub['id']}/payments/link", json={"transaction_id": "sp"})
    assert split.status_code == 422 and "Split" in split.json()["detail"]
    assert client.post(f"{BASE}/{sub['id']}/payments/link", json={"transaction_id": "zz"}).status_code == 404
    pid = first.json()["id"]
    assert client.post(f"{BASE}/{sub['id']}/payments/{pid}/unlink").json()["voided"] is True
    assert client.post(f"{BASE}/{sub['id']}/payments/{pid}/void").status_code == 200


def test_sub_25_archive_restore_over_http(client):
    sub = make_sub(client)
    assert client.post(f"{BASE}/{sub['id']}/archive").json()["archived"] is True
    assert client.get(BASE).json() == []
    assert len(client.get(BASE, params={"archived": "all"}).json()) == 1
    assert client.post(f"{BASE}/{sub['id']}/archive").status_code == 422
    assert client.post(f"{BASE}/{sub['id']}/restore").json()["archived"] is False


def test_patch_version_conflict_is_409(client):
    sub = make_sub(client)
    ok = client.patch(f"{BASE}/{sub['id']}", json={"expected_version": 1, "notes": "hello"})
    assert ok.status_code == 200 and ok.json()["version"] == 2
    stale = client.patch(f"{BASE}/{sub['id']}", json={"expected_version": 1, "notes": "again"})
    assert stale.status_code == 409


def test_sub_20_unsafe_url_is_422_and_xss_text_is_returned_as_json_string(client):
    assert client.post(BASE, json=body(management_url="javascript:alert(1)")).status_code == 422
    payload = "<img src=x onerror=alert(1)>"
    sub = make_sub(client, service_name=payload, notes=payload)
    got = client.get(f"{BASE}/{sub['id']}")
    assert got.headers["content-type"].startswith("application/json")
    assert got.json()["service_name"] == payload and got.json()["notes"] == payload


def test_sub_20_foreign_origin_rejected_on_every_mutating_route(client):
    sub = make_sub(client)
    sid = sub["id"]
    calls = [
        ("post", BASE, body()),
        ("patch", f"{BASE}/{sid}", {"expected_version": 1}),
        ("post", f"{BASE}/{sid}/lifecycle", {"action": "verify"}),
        ("post", f"{BASE}/{sid}/archive", None),
        ("post", f"{BASE}/{sid}/restore", None),
        ("post", f"{BASE}/{sid}/payments", {"amount_cents": 100, "date": "2026-01-01"}),
        ("post", f"{BASE}/{sid}/payments/link", {"transaction_id": "t"}),
        ("post", f"{BASE}/{sid}/payments/p/void", None),
        ("post", f"{BASE}/{sid}/payments/p/unlink", None),
    ]
    for method, url, payload in calls:
        res = client.request(method, url, json=payload, headers=FOREIGN)
        assert res.status_code == 403, (method, url)
    assert len(client.get(BASE).json()) == 1
    assert client.get(BASE, headers=FOREIGN).status_code == 200
    same = client.post(BASE, json=body(service_name="Example Two"), headers={"Origin": "http://testserver"})
    assert same.status_code == 201


def test_sub_12_calculate_output_unchanged_by_subscriptions(client, make_txn):
    ts.save_transactions([make_txn("t1", "Example Video", 20.0)])
    before = client.post("/calculate", json=CALC_BODY)
    assert before.status_code == 200, before.text
    txn_bytes = ts.TXN_PATH.read_bytes()
    sub = make_sub(client)
    client.post(f"{BASE}/{sub['id']}/payments/link", json={"transaction_id": "t1"})
    assert client.post("/calculate", json=CALC_BODY).json() == before.json()
    assert ts.TXN_PATH.read_bytes() == txn_bytes


def test_sub_21_corrupt_store_is_503_with_fixed_message_and_file_unchanged(client):
    sub = make_sub(client)
    path = sstore.store.path
    path.write_bytes(b"garbage")
    for res in (client.get(BASE), client.get(f"{BASE}/{sub['id']}"), client.get(f"{BASE}/summary"),
                client.post(BASE, json=body()), client.post(f"{BASE}/{sub['id']}/archive")):
        assert res.status_code == 503
        assert res.json() == {"detail": "Subscription storage is unavailable"}
    assert path.read_bytes() == b"garbage"


def test_sub_21_key_failure_is_503(client, monkeypatch):
    sub = make_sub(client)

    def no_key():
        raise RuntimeError("no key")

    monkeypatch.setattr(ts, "_key", no_key)
    res = client.get(f"{BASE}/{sub['id']}")
    assert res.status_code == 503 and "no key" not in res.text


def test_not_found_and_wrong_method(client):
    assert client.get(f"{BASE}/nope").status_code == 404
    assert client.get(f"{BASE}/nope/history").status_code == 404
    assert client.post(f"{BASE}/nope/lifecycle", json={"action": "verify"}).status_code == 404
    assert client.delete(f"{BASE}/nope").status_code == 405
    assert client.post(f"{BASE}/summary").status_code == 405
    assert client.get("/api/x").status_code == 404
    assert client.get("/api/x").headers["content-type"].startswith("application/json")


def test_validation_errors_are_422(client):
    assert client.post(BASE, json={"service_name": ""}).status_code == 422
    assert client.post(BASE, json=body(price_cents=12.5)).status_code == 422
    assert client.post(BASE, json=body(extra="x")).status_code == 422
    assert client.get(BASE, params={"sort": "bogus"}).status_code == 422
    assert client.get(f"{BASE}/renewals", params={"days": 0}).status_code == 422


def test_renewals_payload(client):
    make_sub(client, service_name="Example A", next_renewal_date="2026-06-20", next_renewal_confidence="confirmed")
    make_sub(client, service_name="Example B", next_renewal_date="2026-12-01")
    res = client.get(f"{BASE}/renewals", params={"days": 30, "as_of": "2026-06-15"}).json()
    assert res["days"] == 30
    assert [(r["service_name"], r["date"], r["confidence"], r["price_cents"]) for r in res["renewals"]] == [
        ("Example A", "2026-06-20", "confirmed", 2000)]
    assert len(client.get(f"{BASE}/renewals", params={"days": 366, "as_of": "2026-06-15"}).json()["renewals"]) == 2


def test_payment_validation_over_http(client):
    sub = make_sub(client)
    pay = client.post(f"{BASE}/{sub['id']}/payments", json={"amount_cents": 2000, "date": "2026-06-01",
                                                            "idempotency_key": "k1"})
    assert pay.status_code == 201
    dup = client.post(f"{BASE}/{sub['id']}/payments", json={"amount_cents": 2000, "date": "2026-06-01",
                                                            "idempotency_key": "k1"})
    assert dup.status_code == 200 and dup.json()["duplicate"] is True
    refund = client.post(f"{BASE}/{sub['id']}/payments", json={
        "kind": "refund", "amount_cents": 500, "date": "2026-06-02", "refund_of": pay.json()["id"]})
    assert refund.status_code == 201
    assert client.post(f"{BASE}/{sub['id']}/payments", json={
        "kind": "refund", "amount_cents": 500, "date": "2026-06-02"}).status_code == 422
    assert client.get(f"{BASE}/{sub['id']}").json()["net_actual_cents"] == 1500
