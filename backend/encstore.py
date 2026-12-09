"""Versioned, atomic, encrypted JSON store.

On-disk format: Fernet-encrypted JSON envelope ``{schema_version, revision, data}``.
A missing file means "empty initial data"; a file that exists but cannot be read
raises and is never overwritten or reset. Paths and the key are resolved at call
time from ``txn_store`` (``DATA_DIR`` / ``_key``) so tests can redirect them.
"""
import copy
import json
import os
import shutil
import threading
import uuid
from collections.abc import Callable
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

import txn_store as ts

BACKUPS_KEPT = 5


class StoreError(Exception):
    """Base class for store failures."""


class StoreCorruptError(StoreError):
    """The store file exists but cannot be decrypted, parsed or understood."""


class StoreKeyError(StoreError):
    """The encryption key could not be obtained."""


class StoreConflictError(StoreError):
    """The store revision changed since the caller read it."""


class EncStore:
    def __init__(self, name: str, schema_version: int, initial: Callable[[], dict],
                 migrate: dict[int, Callable[[dict], dict]] | None = None):
        self.name = name
        self.schema_version = schema_version
        self.initial = initial
        self.migrate = migrate or {}
        self._lock = threading.RLock()

    # -- paths / crypto ------------------------------------------------------
    @property
    def path(self) -> Path:
        return Path(ts.DATA_DIR) / self.name

    def _fernet(self) -> Fernet:
        try:
            return Fernet(ts._key())
        except Exception as exc:
            raise StoreKeyError("Encryption key unavailable") from exc

    # -- read ----------------------------------------------------------------
    def _read(self) -> tuple[dict, int, bool]:
        """Return (data, revision, migrated). Never writes."""
        path = self.path
        if not path.exists():
            return copy.deepcopy(self.initial()), 0, False
        fernet = self._fernet()
        try:
            env = json.loads(fernet.decrypt(path.read_bytes()).decode("utf-8"))
            version, revision, data = env["schema_version"], env["revision"], env["data"]
            if (not isinstance(version, int) or not isinstance(revision, int)
                    or isinstance(version, bool) or isinstance(revision, bool)
                    or not isinstance(data, dict)):
                raise ValueError("bad envelope")
        except (InvalidToken, ValueError, KeyError, TypeError, OSError) as exc:
            raise StoreCorruptError(f"Store {self.name} is unreadable") from exc
        if version > self.schema_version:
            raise StoreCorruptError(f"Store {self.name} has a newer schema version")
        migrated = version < self.schema_version
        while version < self.schema_version:
            step = self.migrate.get(version)
            if step is None:
                raise StoreCorruptError(f"Store {self.name} has no migration from v{version}")
            data = step(data)
            version += 1
        return data, revision, migrated

    def load(self) -> tuple[dict, int]:
        with self._lock:
            data, revision, migrated = self._read()
            if migrated:
                revision = self._write(data, revision, had_file=True)
            return data, revision

    # -- write ---------------------------------------------------------------
    def update(self, fn: Callable[[dict], object], expected_revision: int | None = None) -> dict:
        with self._lock:
            data, revision, _ = self._read()
            if expected_revision is not None and expected_revision != revision:
                raise StoreConflictError(f"Store {self.name} revision changed")
            working = copy.deepcopy(data)
            fn(working)
            self._write(working, revision, had_file=self.path.exists())
            return working

    def _write(self, data: dict, revision: int, had_file: bool) -> int:
        path = self.path
        data_dir = path.parent
        data_dir.mkdir(parents=True, exist_ok=True)
        new_revision = revision + 1
        envelope = {"schema_version": self.schema_version, "revision": new_revision, "data": data}
        blob = self._fernet().encrypt(json.dumps(envelope).encode("utf-8"))
        for stale in data_dir.glob(f"{self.name}.*.tmp"):
            stale.unlink(missing_ok=True)
        tmp = data_dir / f"{self.name}.{uuid.uuid4().hex}.tmp"
        try:
            with open(tmp, "wb") as fh:
                fh.write(blob)
                fh.flush()
                os.fsync(fh.fileno())
            if had_file:
                self._backup(path, revision)
            os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return new_revision

    def _backup(self, path: Path, revision: int) -> None:
        backup_dir = path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup_dir / f"{self.name}.rev{revision:06d}.bak")
        backups = sorted(backup_dir.glob(f"{self.name}.rev*.bak"))
        for old in backups[:-BACKUPS_KEPT]:
            old.unlink(missing_ok=True)
