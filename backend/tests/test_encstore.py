import json
import os
import threading
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

import encstore
import txn_store as ts
from encstore import EncStore, StoreConflictError, StoreCorruptError, StoreKeyError


def make_store(version=1, migrate=None):
    return EncStore("test_store.json.enc", version, lambda: {"items": [], "n": 0}, migrate)


def test_missing_file_gives_initial_and_revision_zero():
    s = make_store()
    data, rev = s.load()
    assert data == {"items": [], "n": 0}
    assert rev == 0
    assert not s.path.exists()


def test_round_trip_and_not_plaintext():
    s = make_store()
    s.update(lambda d: d["items"].append("synthetic-item-marker"))
    data, rev = s.load()
    assert data["items"] == ["synthetic-item-marker"]
    assert rev == 1
    assert b"synthetic-item-marker" not in s.path.read_bytes()


def test_file_created_under_patched_data_dir_only():
    s = make_store()
    s.update(lambda d: d.update(n=1))
    assert s.path.parent == Path(ts.DATA_DIR)
    real = Path(encstore.__file__).resolve().parent / "txn_data" / s.name
    assert not real.exists()


def test_failed_replace_leaves_original_intact(monkeypatch):
    s = make_store()
    s.update(lambda d: d.update(n=1))
    before = s.path.read_bytes()

    def boom(*a, **k):
        raise OSError("disk full")

    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", boom)
        with pytest.raises(OSError):
            s.update(lambda d: d.update(n=2))
    assert s.path.read_bytes() == before
    assert list(s.path.parent.glob("*.tmp")) == []
    assert s.load()[0]["n"] == 1


def test_corrupt_bytes_raise_and_are_unchanged():
    s = make_store()
    s.path.write_bytes(b"not a fernet token")
    with pytest.raises(StoreCorruptError):
        s.load()
    with pytest.raises(StoreCorruptError):
        s.update(lambda d: d.update(n=1))
    assert s.path.read_bytes() == b"not a fernet token"


def test_valid_token_with_bad_envelope_is_corrupt():
    s = make_store()
    s.path.write_bytes(Fernet(ts._key()).encrypt(b'{"unexpected": 1}'))
    before = s.path.read_bytes()
    with pytest.raises(StoreCorruptError):
        s.load()
    assert s.path.read_bytes() == before


def test_wrong_key_is_corrupt_and_file_unchanged(monkeypatch):
    s = make_store()
    s.update(lambda d: d.update(n=1))
    before = s.path.read_bytes()
    other = Fernet.generate_key()
    monkeypatch.setattr(ts, "_key", lambda: other)
    with pytest.raises(StoreCorruptError):
        s.load()
    assert s.path.read_bytes() == before


def test_key_failure_raises_key_error(monkeypatch):
    s = make_store()

    def no_key():
        raise RuntimeError("vault locked")

    monkeypatch.setattr(ts, "_key", no_key)
    with pytest.raises(StoreKeyError):
        s.update(lambda d: d.update(n=1))
    assert not s.path.exists()


def test_future_schema_raises():
    newer = make_store(version=2)
    newer.update(lambda d: d.update(n=1))
    before = newer.path.read_bytes()
    older = make_store(version=1)
    with pytest.raises(StoreCorruptError):
        older.load()
    assert older.path.read_bytes() == before


def test_migration_runs_and_persists():
    v0 = make_store(version=0)
    v0.update(lambda d: d.update(n=5))
    v1 = make_store(version=1, migrate={0: lambda d: {**d, "migrated": True}})
    data, rev = v1.load()
    assert data["migrated"] is True and data["n"] == 5
    assert rev == 2
    env = json.loads(Fernet(ts._key()).decrypt(v1.path.read_bytes()))
    assert env["schema_version"] == 1
    assert env["revision"] == 2


def test_missing_migration_step_is_corrupt():
    make_store(version=0).update(lambda d: d.update(n=1))
    with pytest.raises(StoreCorruptError):
        make_store(version=1).load()


def test_revision_conflict():
    s = make_store()
    s.update(lambda d: d.update(n=1))
    _, rev = s.load()
    s.update(lambda d: d.update(n=2), expected_revision=rev)
    with pytest.raises(StoreConflictError):
        s.update(lambda d: d.update(n=3), expected_revision=rev)
    assert s.load()[0]["n"] == 2


def test_update_works_on_copy_so_failed_fn_changes_nothing():
    s = make_store()
    s.update(lambda d: d.update(n=1))

    def bad(d):
        d["n"] = 99
        raise RuntimeError("abort")

    with pytest.raises(RuntimeError):
        s.update(bad)
    assert s.load()[0]["n"] == 1


def test_backup_rotation_keeps_five():
    s = make_store()
    for i in range(9):
        s.update(lambda d, i=i: d.update(n=i))
    backups = sorted((Path(ts.DATA_DIR) / "backups").glob("test_store.json.enc.rev*.bak"))
    assert len(backups) == 5
    assert backups[-1].name.endswith("rev000008.bak")
    assert backups[0].name.endswith("rev000004.bak")


def test_leftover_tmp_ignored_and_removed():
    s = make_store()
    s.update(lambda d: d.update(n=1))
    stale = s.path.parent / f"{s.name}.deadbeef.tmp"
    stale.write_bytes(b"junk")
    assert s.load()[0]["n"] == 1
    s.update(lambda d: d.update(n=2))
    assert not stale.exists()


def test_concurrent_updates_do_not_lose_writes():
    s = make_store()
    errors = []

    def work():
        try:
            s.update(lambda d: d.update(n=d["n"] + 1))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    data, rev = s.load()
    assert data["n"] == 8
    assert rev == 8
