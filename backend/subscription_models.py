"""Pydantic models for the subscription tracker (money is integer cents)."""
from datetime import date
from enum import Enum
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CURRENCY_PATTERN = r"^[A-Z]{3}$"
_TEXT_FIELDS = ("service_name", "provider", "plan", "category", "subscriber", "payment_source", "notes")


class Status(str, Enum):
    active = "active"
    trial = "trial"
    paused = "paused"
    cancelled = "cancelled"
    expired = "expired"
    unknown = "unknown"


class AutoRenew(str, Enum):
    on = "on"
    off = "off"
    unknown = "unknown"


class Interval(str, Enum):
    weekly = "weekly"
    monthly = "monthly"
    quarterly = "quarterly"
    semiannual = "semiannual"
    annual = "annual"
    custom = "custom"


class Classification(str, Enum):
    mandatory = "mandatory"
    discretionary = "discretionary"
    unknown = "unknown"


class Access(str, Enum):
    yes = "yes"
    no = "no"
    unknown = "unknown"


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


def clean_text(value: str, allow_newlines: bool = False) -> str:
    """Strip and reject control characters."""
    value = value.strip()
    for ch in value:
        code = ord(ch)
        if code == 127 or (code < 32 and not (allow_newlines and ch in "\n\t")):
            raise ValueError("control characters are not allowed")
    return value


def validate_management_url(value: str) -> str:
    """Accept only plain http/https URLs without embedded credentials."""
    value = clean_text(value)
    if len(value) > 300:
        raise ValueError("URL is too long")
    if any(ch.isspace() for ch in value):
        raise ValueError("URL must not contain spaces")
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError as exc:
        raise ValueError("URL is not valid") from exc
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("URL must start with http:// or https://")
    if not parts.hostname:
        raise ValueError("URL must include a host")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URL must not contain credentials")
    return value


class SubscriptionIn(_Base):
    service_name: str = Field(min_length=1, max_length=80)
    provider: str | None = Field(default=None, max_length=80)
    plan: str | None = Field(default=None, max_length=80)
    category: str | None = Field(default=None, max_length=40)
    classification: Classification = Classification.unknown
    subscriber: str | None = Field(default=None, max_length=40)
    status: Status = Status.active
    auto_renew: AutoRenew = AutoRenew.unknown
    price_cents: int | None = Field(default=None, ge=0)
    currency: str = Field(default="USD", pattern=CURRENCY_PATTERN)
    interval: Interval = Interval.monthly
    custom_count: int | None = Field(default=None, ge=1)
    custom_unit: Literal["week", "month"] | None = None
    start_date: date | None = None
    cancellation_requested_on: date | None = None
    access_expires_on: date | None = None
    trial_ends_on: date | None = None
    next_renewal_date: date | None = None
    next_renewal_confidence: Literal["confirmed", "estimated"] | None = None
    payment_source: str | None = Field(default=None, max_length=40)
    management_url: str | None = None
    budget_mapping: Literal["tracked_only"] = "tracked_only"
    evidence_source: Literal["manual"] = "manual"
    notes: str | None = Field(default=None, max_length=500)

    @field_validator(*_TEXT_FIELDS)
    @classmethod
    def _text(cls, v, info):
        if v is None:
            return v
        v = clean_text(v, allow_newlines=info.field_name == "notes")
        if info.field_name == "service_name" and not v:
            raise ValueError("must not be empty")
        return v or None

    @field_validator("payment_source")
    @classmethod
    def _no_account_numbers(cls, v):
        if v is not None and sum(ch.isdigit() for ch in v) > 4:
            raise ValueError("use a masked label (at most 4 digits), not an account number")
        return v

    @field_validator("management_url")
    @classmethod
    def _url(cls, v):
        if v is None or not v.strip():
            return None
        return validate_management_url(v)

    @model_validator(mode="after")
    def _custom_interval(self):
        if self.interval == Interval.custom:
            if self.custom_count is None or self.custom_unit is None:
                raise ValueError("custom interval needs custom_count and custom_unit")
        else:
            self.custom_count = None
            self.custom_unit = None
        return self


class SubscriptionPatch(_Base):
    """Partial edit. Only fields that were sent change; null clears an optional field."""

    expected_version: int = Field(ge=1)
    service_name: str | None = None
    provider: str | None = None
    plan: str | None = None
    category: str | None = None
    classification: Classification | None = None
    subscriber: str | None = None
    auto_renew: AutoRenew | None = None
    price_cents: int | None = None
    currency: str | None = None
    interval: Interval | None = None
    custom_count: int | None = None
    custom_unit: Literal["week", "month"] | None = None
    start_date: date | None = None
    cancellation_requested_on: date | None = None
    access_expires_on: date | None = None
    trial_ends_on: date | None = None
    next_renewal_date: date | None = None
    next_renewal_confidence: Literal["confirmed", "estimated"] | None = None
    payment_source: str | None = None
    management_url: str | None = None
    notes: str | None = None


class LifecycleIn(_Base):
    action: Literal["cancel", "pause", "resume", "mark_expired", "reactivate", "start_trial", "verify"]
    effective_date: date | None = None
    access_expires_on: date | None = None
    trial_ends_on: date | None = None
    auto_renew: AutoRenew | None = None
    note: str | None = Field(default=None, max_length=200)
    expected_version: int | None = Field(default=None, ge=1)

    @field_validator("note")
    @classmethod
    def _note(cls, v):
        return None if v is None else (clean_text(v) or None)


class PaymentIn(_Base):
    kind: Literal["payment", "refund"] = "payment"
    amount_cents: int = Field(gt=0)
    currency: str | None = Field(default=None, pattern=CURRENCY_PATTERN)
    date: date
    refund_of: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=64)
    note: str | None = Field(default=None, max_length=200)

    @field_validator("note")
    @classmethod
    def _note(cls, v):
        return None if v is None else (clean_text(v) or None)


class LinkIn(_Base):
    transaction_id: str = Field(min_length=1, max_length=200)
    refund_of: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=64)


class Payment(_Base):
    id: str
    subscription_id: str
    kind: Literal["payment", "refund"]
    amount_cents: int = Field(gt=0)
    currency: str = Field(pattern=CURRENCY_PATTERN)
    date: date
    refund_of: str | None = None
    transaction_id: str | None = None
    idempotency_key: str | None = None
    source: Literal["manual", "transaction"] = "manual"
    verified: bool = False
    voided: bool = False
    voided_at: str | None = None
    note: str | None = None
    created_at: str


class Reimbursement(_Base):
    """Money paid back by a third party for a payment. Kept apart from payments:
    the payment row keeps the original gross spend. Stored only in V1 (no routes)."""

    id: str
    payment_id: str
    amount_cents: int = Field(gt=0)
    date: date
    payer_label: str | None = Field(default=None, max_length=40)


EVENT_TYPES = (
    "created", "price_change", "plan_change", "cancel", "pause", "resume", "mark_expired",
    "reactivate", "start_trial", "verify", "archive", "restore",
)


class LifecycleEvent(_Base):
    id: str
    subscription_id: str
    type: Literal[EVENT_TYPES]  # type: ignore[valid-type]
    effective_date: date | None = None
    at: str
    old: dict | None = None
    new: dict | None = None
    note: str | None = None
