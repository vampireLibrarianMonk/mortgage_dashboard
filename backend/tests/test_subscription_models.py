import pytest
from pydantic import ValidationError

from subscription_models import LifecycleIn, PaymentIn, SubscriptionIn, SubscriptionPatch


def make(**kw):
    return SubscriptionIn(**{"service_name": "Example Video", **kw})


def test_defaults_are_tracked_only_manual_unknowns():
    s = make()
    assert s.budget_mapping == "tracked_only"
    assert s.evidence_source == "manual"
    assert s.auto_renew.value == "unknown"
    assert s.price_cents is None
    assert s.currency == "USD"


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "data:text/html,hi", "ftp://example.com/x", "//example.com",
    "https://" + "name:" + "word@example.com/a", "https:///nohost", "https://exa mple.com", "https://example.com:99999",
])
def test_sub_20_unsafe_urls_rejected(url):
    with pytest.raises(ValidationError):
        make(management_url=url)


def test_safe_urls_accepted_and_blank_is_none():
    assert make(management_url="https://example.com/account?x=1").management_url == "https://example.com/account?x=1"
    assert make(management_url="http://example.com").management_url == "http://example.com"
    assert make(management_url="  ").management_url is None
    with pytest.raises(ValidationError):
        make(management_url="https://example.com/" + "a" * 300)


@pytest.mark.parametrize("cur", ["usd", "US", "USDD", "12A", ""])
def test_bad_currency_rejected(cur):
    with pytest.raises(ValidationError):
        make(currency=cur)


def test_negative_or_float_price_rejected():
    with pytest.raises(ValidationError):
        make(price_cents=-1)
    with pytest.raises(ValidationError):
        make(price_cents=12.5)
    assert make(price_cents=0).price_cents == 0


def test_text_rules():
    with pytest.raises(ValidationError):
        make(service_name="   ")
    with pytest.raises(ValidationError):
        make(service_name="a" * 81)
    with pytest.raises(ValidationError):
        make(service_name="bad\x00name")
    with pytest.raises(ValidationError):
        make(plan="line\nbreak")
    with pytest.raises(ValidationError):
        make(notes="x" * 501)
    assert make(notes="a\nb").notes == "a\nb"
    assert make(service_name="  Padded  ").service_name == "Padded"


def test_script_text_is_kept_verbatim():
    assert make(service_name="<script>alert(1)</script>").service_name == "<script>alert(1)</script>"


def test_payment_source_must_be_masked_label():
    assert make(payment_source="Card ending 1234").payment_source == "Card ending 1234"
    with pytest.raises(ValidationError):
        make(payment_source="4111111111111111")
    with pytest.raises(ValidationError):
        make(payment_source="x" * 41)


def test_custom_interval_rules():
    with pytest.raises(ValidationError):
        make(interval="custom")
    with pytest.raises(ValidationError):
        make(interval="custom", custom_count=0, custom_unit="week")
    with pytest.raises(ValidationError):
        make(interval="custom", custom_count=2, custom_unit="day")
    ok = make(interval="custom", custom_count=2, custom_unit="month")
    assert (ok.custom_count, ok.custom_unit) == (2, "month")
    assert make(interval="monthly", custom_count=3, custom_unit="week").custom_count is None


def test_extra_and_forced_fields_rejected():
    with pytest.raises(ValidationError):
        make(unknown_field=1)
    with pytest.raises(ValidationError):
        make(budget_mapping="new_expense")
    with pytest.raises(ValidationError):
        make(evidence_source="transaction")


def test_patch_requires_version_and_tracks_set_fields():
    with pytest.raises(ValidationError):
        SubscriptionPatch(plan="x")
    p = SubscriptionPatch(expected_version=1, plan=None)
    assert p.model_fields_set == {"expected_version", "plan"}


def test_lifecycle_and_payment_models():
    with pytest.raises(ValidationError):
        LifecycleIn(action="delete")
    with pytest.raises(ValidationError):
        PaymentIn(amount_cents=0, date="2026-01-01")
    with pytest.raises(ValidationError):
        PaymentIn(amount_cents=1.5, date="2026-01-01")
    assert PaymentIn(amount_cents=500, date="2026-01-01").kind == "payment"
