"""Encrypted, versioned storage for subscriptions, events, payments and reimbursements."""
from collections.abc import Callable

from encstore import EncStore

SCHEMA_VERSION = 1

store = EncStore(
    "subscriptions.json.enc",
    schema_version=SCHEMA_VERSION,
    initial=lambda: {"subscriptions": [], "events": [], "payments": [], "reimbursements": []},
)


def load() -> tuple[dict, int]:
    """Return (data, revision). A missing file is empty data; an unreadable file raises."""
    return store.load()


def update(fn: Callable[[dict], object], expected_revision: int | None = None) -> dict:
    """Run fn(data) on a copy and persist atomically."""
    return store.update(fn, expected_revision)
