from datetime import date

import pytest

import subscription_calculations as calc

TODAY = date(2026, 6, 15)


def S(**kw):
    base = {
        "id": "s1", "service_name": "Example", "status": "active", "auto_renew": "on", "price_cents": 2000,
        "currency": "USD", "interval": "monthly", "custom_count": None, "custom_unit": None,
        "access_expires_on": None, "trial_ends_on": None, "next_renewal_date": None,
        "next_renewal_confidence": None, "archived": False,
    }
    base.update(kw)
    return base


@pytest.mark.parametrize("sub,access,commit,display", [
    (S(), "yes", "yes", "Active"),
    (S(auto_renew="off"), "yes", "no", "Active"),
    (S(auto_renew="unknown"), "yes", "unknown", "Active"),
    (S(status="cancelled", auto_renew="off", access_expires_on="2026-08-01"), "yes", "no", "Ending soon"),
    (S(status="cancelled", auto_renew="off", access_expires_on="2026-06-15"), "yes", "no", "Ending soon"),
    (S(status="cancelled", auto_renew="off", access_expires_on="2026-06-14"), "no", "no", "Cancelled"),
    (S(status="cancelled", auto_renew="off"), "unknown", "no", "Cancelled"),
    (S(status="paused"), "unknown", "unknown", "Paused"),
    (S(status="paused", auto_renew="off"), "unknown", "no", "Paused"),
    (S(status="trial", trial_ends_on="2026-07-01"), "yes", "yes", "Trial"),
    (S(status="trial", auto_renew="off", trial_ends_on="2026-07-01"), "yes", "no", "Trial"),
    (S(status="expired", auto_renew="off"), "no", "no", "Expired"),
    (S(status="unknown"), "unknown", "unknown", "Unknown"),
])
def test_lifecycle_table(sub, access, commit, display):
    ev = calc.evaluate(sub, TODAY)
    assert (ev.current_access, ev.future_commitment, ev.display) == (access, commit, display)


def test_review_reasons():
    assert calc.evaluate(S(status="unknown"), TODAY).needs_review_reasons == ["status_unknown"]
    assert calc.evaluate(S(status="cancelled", auto_renew="off"), TODAY).needs_review_reasons == [
        "cancelled_no_expiry"]
    assert calc.evaluate(S(next_renewal_date="2026-06-01"), TODAY).needs_review_reasons == [
        "renewal_date_passed"]
    ended = calc.evaluate(S(status="trial", trial_ends_on="2026-06-01"), TODAY)
    assert ended.current_access == "unknown" and ended.needs_review_reasons == ["trial_ended"]
    assert calc.evaluate(S(), TODAY).needs_review_reasons == []


def test_trial_flags_potential_first_charge():
    assert calc.evaluate(S(status="trial"), TODAY).potential_first_charge is True
    assert calc.evaluate(S(status="trial", auto_renew="off"), TODAY).potential_first_charge is False


def test_sub_04_access_follows_expiry_date_without_mutation():
    sub = S(status="cancelled", auto_renew="off", access_expires_on="2026-06-30")
    before = dict(sub)
    assert calc.evaluate(sub, date(2026, 6, 30)).current_access == "yes"
    assert calc.evaluate(sub, date(2026, 7, 1)).current_access == "no"
    assert sub == before


def test_sub_06_monthly_plus_annual_run_rate():
    subs = [S(id="a", price_cents=2000), S(id="b", price_cents=12000, interval="annual")]
    usd = calc.summarize(subs, [], TODAY)["USD"]
    assert usd["monthly_run_rate_cents"] == 3000
    assert usd["annualized_cents"] == 36000


def test_annualized_rounds_once_from_exact_sum():
    # 3 weekly at 1 cent: 3 * 52/12 = 13 monthly exactly; annualized comes from the exact sum.
    subs = [S(id=str(i), price_cents=1, interval="weekly") for i in range(3)]
    usd = calc.summarize(subs, [], TODAY)["USD"]
    assert usd["monthly_run_rate_cents"] == 13
    assert usd["annualized_cents"] == 156
    one = calc.summarize([S(price_cents=1, interval="quarterly")], [], TODAY)["USD"]
    assert one["monthly_run_rate_cents"] == 0
    assert one["annualized_cents"] == 4


def test_sub_07_cancelled_annual_leaves_run_rate_and_keeps_payment():
    pay = {"id": "p1", "kind": "payment", "amount_cents": 12000, "currency": "USD", "date": "2026-02-01",
           "voided": False}
    subs = [S(id="a", price_cents=2000),
            S(id="b", price_cents=12000, interval="annual", status="cancelled", auto_renew="off",
              access_expires_on="2027-02-01")]
    usd = calc.summarize(subs, [pay], TODAY)["USD"]
    assert usd["monthly_run_rate_cents"] == 2000
    assert usd["current_access_count"] == 2
    assert usd["actual_ytd_cents"] == 12000


def test_run_rate_excludes_trial_off_unknown_paused_and_archived():
    subs = [S(id="1", status="trial"), S(id="2", auto_renew="off"), S(id="3", auto_renew="unknown"),
            S(id="4", status="paused"), S(id="5", archived=True), S(id="6", price_cents=None)]
    usd = calc.summarize(subs, [], TODAY)["USD"]
    assert usd["monthly_run_rate_cents"] == 0
    assert usd["incomplete"] == {"unknown_price": 1, "unknown_auto_renew": 1}


def test_sub_08_net_actual_with_refund_and_void():
    rows = [
        {"kind": "payment", "amount_cents": 2000, "voided": False},
        {"kind": "refund", "amount_cents": 500, "voided": False},
        {"kind": "payment", "amount_cents": 999, "voided": True},
    ]
    assert calc.net_actual_cents(rows) == 1500
    pay = [{"currency": "USD", "date": "2026-03-01", **r} for r in rows]
    assert calc.summarize([], pay, TODAY)["USD"]["actual_ytd_cents"] == 1500
    old = [{"currency": "USD", "date": "2025-12-31", **rows[0]}]
    assert calc.summarize([], old, TODAY) == {}


@pytest.mark.parametrize("anchor,interval,n,expected", [
    (date(2027, 1, 31), "monthly", 1, date(2027, 2, 28)),
    (date(2027, 1, 31), "monthly", 2, date(2027, 3, 31)),
    (date(2028, 1, 31), "monthly", 1, date(2028, 2, 29)),
    (date(2028, 2, 29), "annual", 1, date(2029, 2, 28)),
    (date(2028, 2, 29), "annual", 4, date(2032, 2, 29)),
    (date(2026, 12, 31), "quarterly", 1, date(2027, 3, 31)),
    (date(2026, 12, 31), "quarterly", 2, date(2027, 6, 30)),
    (date(2026, 8, 31), "semiannual", 1, date(2027, 2, 28)),
    (date(2026, 12, 25), "monthly", 2, date(2027, 2, 25)),
    (date(2026, 6, 1), "weekly", 2, date(2026, 6, 15)),
])
def test_sub_17_add_interval(anchor, interval, n, expected):
    assert calc.add_interval(anchor, interval, n) == expected


def test_sub_17_custom_intervals():
    assert calc.add_interval(date(2026, 1, 1), "custom", 2, 3, "week") == date(2026, 2, 12)
    assert calc.add_interval(date(2026, 1, 31), "custom", 1, 2, "month") == date(2026, 3, 31)
    with pytest.raises(ValueError):
        calc.add_interval(date(2026, 1, 1), "custom", 1, None, "week")
    with pytest.raises(ValueError):
        calc.add_interval(date(2026, 1, 1), "daily", 1)


def test_estimate_next_renewal():
    future = S(next_renewal_date="2026-07-01", next_renewal_confidence="confirmed")
    assert calc.estimate_next_renewal(future, TODAY) == (date(2026, 7, 1), "confirmed")
    rolled = S(next_renewal_date="2026-01-31")
    assert calc.estimate_next_renewal(rolled, TODAY) == (date(2026, 6, 30), "estimated")
    assert calc.estimate_next_renewal(S(), TODAY) is None
    assert calc.estimate_next_renewal(S(auto_renew="off", next_renewal_date="2026-07-01"), TODAY) is None
    assert calc.estimate_next_renewal(S(status="cancelled", next_renewal_date="2026-07-01"), TODAY) is None
    trial = S(status="trial", trial_ends_on="2026-06-20")
    assert calc.estimate_next_renewal(trial, TODAY) == (date(2026, 6, 20), "estimated")


def test_renewals_window_and_summary_count():
    subs = [S(id="a", service_name="B", next_renewal_date="2026-06-20"),
            S(id="b", service_name="A", next_renewal_date="2026-06-20", price_cents=500),
            S(id="c", next_renewal_date="2026-09-01"),
            S(id="d", next_renewal_date="2026-06-20", archived=True)]
    rows = calc.renewals(subs, TODAY, 30)
    assert [r["subscription_id"] for r in rows] == ["b", "a"]
    usd = calc.summarize(subs, [], TODAY)["USD"]
    assert usd["renewals_next_30"] == 2
    assert usd["renewals_next_30_cents"] == 2500


def test_sub_23_unknown_price_is_incomplete_not_zero_and_currencies_separate():
    subs = [S(id="a", price_cents=None), S(id="b", price_cents=1000),
            S(id="c", price_cents=900, currency="EUR")]
    out = calc.summarize(subs, [], TODAY)
    assert out["USD"]["monthly_run_rate_cents"] == 1000
    assert out["USD"]["incomplete"]["unknown_price"] == 1
    assert out["EUR"]["monthly_run_rate_cents"] == 900
    assert set(out) == {"USD", "EUR"}


def test_unknown_access_counted_separately():
    out = calc.summarize([S(status="unknown"), S(id="x", status="paused")], [], TODAY)["USD"]
    assert out["unknown_access_count"] == 2
    assert out["current_access_count"] == 0
    assert out["needs_review_count"] == 1
