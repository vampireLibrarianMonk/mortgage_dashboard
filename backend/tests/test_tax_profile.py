"""Profile scoping for the Tax Planning & Research tab (documents, facts, summary,
reconciliation) and the one-time lazy upgrade of legacy untagged records.

Only synthetic profile ids are used. Isolation mirrors test_tax.py: the autouse
fixture repoints TAX_ROOT at the isolated tmp data dir.
"""
import copy

import pytest
from starlette.testclient import TestClient

import main
import txn_store as ts
from tax import storage
from tax.models import TaxFact

PDF_A = b"%PDF-1.7\n% profile A doc\n"
PDF_B = b"%PDF-1.7\n% profile B doc\n"
A = "prof-a"
B = "prof-b"


@pytest.fixture(autouse=True)
def isolated_tax(isolated_store, monkeypatch):
    monkeypatch.setattr(storage, "TAX_ROOT", isolated_store.DATA_DIR / "tax")


@pytest.fixture
def client():
    return TestClient(main.app)


def _fact(doc_id: str, code: str = "box_1_wages", value: float = 100.0) -> TaxFact:
    return TaxFact(tax_year=2025, document_id=doc_id, field_code=code, value=value)


# --- storage: tagging + filtering ------------------------------------------------

def test_add_document_tags_profile_and_filters_reads():
    doc_a, _ = storage.add_document(2025, "a.pdf", PDF_A, A)
    doc_b, _ = storage.add_document(2025, "b.pdf", PDF_B, B)
    assert doc_a.profile_id == A and doc_b.profile_id == B
    assert [d.id for d in storage.list_documents(2025, A)] == [doc_a.id]
    assert [d.id for d in storage.list_documents(2025, B)] == [doc_b.id]
    assert storage.get_document(2025, doc_a.id, B) is None
    assert storage.read_original(2025, doc_a.id, B) is None
    # None = unfiltered (scripts/tests): sees both.
    assert len(storage.list_documents(2025)) == 2


def test_delete_document_respects_profile():
    doc_a, _ = storage.add_document(2025, "a.pdf", PDF_A, A)
    assert storage.delete_document(2025, doc_a.id, B) is False
    assert storage.get_document(2025, doc_a.id, A) is not None
    assert storage.delete_document(2025, doc_a.id, A) is True


def test_same_bytes_under_other_profile_is_rejected():
    storage.add_document(2025, "a.pdf", PDF_A, A)
    with pytest.raises(storage.DocumentInOtherProfile):
        storage.add_document(2025, "copy.pdf", PDF_A, B)
    doc, created = storage.add_document(2025, "again.pdf", PDF_A, A)  # same profile: dedup
    assert created is False and doc.profile_id == A


def test_update_document_cannot_retag_profile():
    doc, _ = storage.add_document(2025, "a.pdf", PDF_A, A)
    updated = storage.update_document(2025, doc.id, profile_id=B, note="x")
    assert updated.profile_id == A and updated.note == "x"


def test_save_facts_tags_with_document_profile():
    doc, _ = storage.add_document(2025, "a.pdf", PDF_A, A)
    storage.save_facts(2025, doc.id, [_fact(doc.id)])
    assert [f.profile_id for f in storage.load_facts(2025, doc.id, A)] == [A]
    assert storage.load_facts(2025, doc.id, B) == []
    assert storage.load_all_facts(2025, B) == {}
    assert list(storage.load_all_facts(2025, A)) == [doc.id]


# --- routes -----------------------------------------------------------------------

def _upload(client, profile, name="a.pdf", data=PDF_A):
    return client.post(
        "/tax/2025/documents",
        params={"profile": profile} if profile else {},
        files={"file": (name, data, "application/pdf")},
    ).json()


def test_routes_no_profile_show_empty_template_and_block_writes(client):
    doc = _upload(client, A)["document"]
    assert client.get("/tax/2025/documents").json() == {"documents": []}
    assert client.get(f"/tax/2025/documents/{doc['id']}/raw").status_code == 404
    assert client.get(f"/tax/2025/documents/{doc['id']}").json()["ok"] is False
    assert client.get("/tax/2025/reconcile").json()["reconciliation"] is None
    summary = client.get("/tax/summary", params={"years": "2025"}).json()
    assert summary["years"][0]["has_documents"] is False
    # Writes need a profile and change nothing.
    assert _upload(client, None, "b.pdf", PDF_B)["ok"] is False
    assert client.delete(f"/tax/2025/documents/{doc['id']}").json()["ok"] is False
    assert client.post(f"/tax/2025/documents/{doc['id']}/extract", json={}).json()["ok"] is False
    assert len(storage.list_documents(2025)) == 1


def test_routes_second_profile_sees_nothing_of_first(client):
    doc = _upload(client, A)["document"]
    other = {"profile": B}
    assert client.get("/tax/2025/documents", params=other).json() == {"documents": []}
    assert client.get(f"/tax/2025/documents/{doc['id']}/raw", params=other).status_code == 404
    assert client.get(f"/tax/2025/documents/{doc['id']}/facts", params=other).json()["ok"] is False
    assert client.delete(f"/tax/2025/documents/{doc['id']}", params=other).json()["ok"] is False
    assert client.post(
        f"/tax/2025/documents/{doc['id']}/extract", params=other, json={}
    ).json()["ok"] is False
    mine = client.get("/tax/2025/documents", params={"profile": A}).json()["documents"]
    assert [d["id"] for d in mine] == [doc["id"]]
    assert mine[0]["profile_id"] == A


def test_routes_upload_of_other_profiles_file_is_refused(client):
    _upload(client, A)
    r = _upload(client, B)
    assert r["ok"] is False and "another profile" in r["error"]
    pre = client.post(
        "/tax/2025/documents/preview",
        params={"profile": B},
        files={"file": ("a.pdf", PDF_A, "application/pdf")},
    ).json()
    assert pre["ok"] is False


def test_summary_is_scoped_to_profile(client):
    storage.add_document(2025, "a.pdf", PDF_A, A)
    storage.add_document(2025, "b.pdf", PDF_B, B)
    summary_a = client.get("/tax/summary", params={"years": "2025", "profile": A}).json()
    summary_b = client.get("/tax/summary", params={"years": "2025", "profile": B}).json()
    assert summary_a["years"][0]["has_documents"] is True
    assert len(summary_a["years"][0]["documents"]) == 1
    assert len(summary_b["years"][0]["documents"]) == 1
    # A profile with no documents gets the empty skeleton.
    summary_c = client.get("/tax/summary", params={"years": "2025", "profile": "prof-c"}).json()
    assert summary_c["years"][0]["has_documents"] is False


# --- lazy upgrade of legacy (untagged) records ---------------------------------------

def _write_legacy(year: int = 2025):
    """Store records the way pre-profile versions did: no profile_id key."""
    doc, _ = storage.add_document(year, "legacy.pdf", PDF_A, A)
    index = storage._load_index(year)
    storage.save_facts(year, doc.id, [_fact(doc.id), _fact(doc.id, "box_2_fed_withholding", 5.0)])
    facts = storage._load_facts_index(year)
    for rec in index.values():
        rec.pop("profile_id")
    for rows in facts.values():
        for row in rows:
            row.pop("profile_id")
    ts._write_enc(storage._index_path(year), index)
    ts._write_enc(storage._facts_path(year), facts)
    return copy.deepcopy(index), copy.deepcopy(facts)


def test_lazy_upgrade_backfills_default_profile_preserving_fields():
    legacy_index, legacy_facts = _write_legacy()
    index = storage._load_index(2025)
    facts = storage._load_facts_index(2025)
    assert len(index) == len(legacy_index) == 1
    assert sum(len(v) for v in facts.values()) == sum(len(v) for v in legacy_facts.values()) == 2
    for doc_id, rec in index.items():
        assert rec.pop("profile_id") == storage.DEFAULT_TAX_PROFILE
        assert rec == legacy_index[doc_id]
    for doc_id, rows in facts.items():
        for row, old in zip(rows, legacy_facts[doc_id], strict=True):
            assert row.pop("profile_id") == storage.DEFAULT_TAX_PROFILE
            assert row == old
    # The pre-upgrade files were kept.
    year_dir = storage.TAX_ROOT / "2025"
    assert len(list(year_dir.glob("index.json.enc.pre-profile-*.bak"))) == 1
    assert len(list(year_dir.glob("facts.json.enc.pre-profile-*.bak"))) == 1


def test_lazy_upgrade_is_idempotent_and_never_retags():
    _write_legacy()
    storage._load_index(2025)
    storage._load_facts_index(2025)
    year_dir = storage.TAX_ROOT / "2025"
    before = {p.name: p.read_bytes() for p in year_dir.glob("*.enc")}
    baks = sorted(p.name for p in year_dir.glob("*.bak"))
    # Second load: no rewrite, no new backup.
    storage._load_index(2025)
    storage._load_facts_index(2025)
    assert {p.name: p.read_bytes() for p in year_dir.glob("*.enc")} == before
    assert sorted(p.name for p in year_dir.glob("*.bak")) == baks
    # Records written after the upgrade keep their own tag (incl. explicit null).
    untagged, _ = storage.add_document(2025, "n.pdf", PDF_B, None)
    assert untagged.profile_id is None
    assert storage._load_index(2025)[untagged.id]["profile_id"] is None
    assert storage.list_documents(2025, storage.DEFAULT_TAX_PROFILE)[0].original_filename == "legacy.pdf"


def test_legacy_records_visible_to_default_profile_only(client):
    _write_legacy()
    mine = client.get("/tax/2025/documents", params={"profile": storage.DEFAULT_TAX_PROFILE})
    assert len(mine.json()["documents"]) == 1
    assert client.get("/tax/2025/documents", params={"profile": B}).json() == {"documents": []}
    assert client.get("/tax/2025/documents").json() == {"documents": []}
