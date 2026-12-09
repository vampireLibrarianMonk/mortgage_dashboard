import pytest
from fastapi import Depends, FastAPI
from starlette.testclient import TestClient

from api_security import require_same_origin

app = FastAPI()


@app.post("/m", dependencies=[Depends(require_same_origin)])
def _mutate():
    return {"ok": True}


@app.get("/g", dependencies=[Depends(require_same_origin)])
def _read():
    return {"ok": True}


@pytest.fixture
def client():
    return TestClient(app)


def test_same_origin_ok(client):
    r = client.post("/m", headers={"Origin": "http://testserver"})
    assert r.status_code == 200


@pytest.mark.parametrize("origin", ["http://localhost:5173", "http://localhost:5174"])
def test_dev_origin_ok(client, origin):
    assert client.post("/m", headers={"Origin": origin}).status_code == 200


def test_foreign_origin_rejected(client):
    r = client.post("/m", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert r.json() == {"detail": "Cross-origin request rejected"}


def test_null_origin_rejected(client):
    assert client.post("/m", headers={"Origin": "null"}).status_code == 403


def test_no_origin_ok(client):
    assert client.post("/m").status_code == 200


def test_cross_site_fetch_metadata_rejected(client):
    assert client.post("/m", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_same_origin_fetch_metadata_ok(client):
    assert client.post("/m", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200


def test_get_never_checked_when_not_applied():
    # The dependency is opt-in per route; routes without it are never checked.
    local = FastAPI()

    @local.get("/g")
    def _g():
        return {"ok": True}

    r = TestClient(local).get("/g", headers={"Origin": "http://evil.example"})
    assert r.status_code == 200
