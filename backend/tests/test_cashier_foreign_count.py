"""Foreign cash in the drawer is counted in its own currency at shift close."""

import pytest
from fastapi import HTTPException

from domains.pms.cashier_router import _foreign_count, expected_cash_by_currency

SHIFT = {"transactions": [
    {"method": "cash", "direction": "in", "currency": "USD", "original_amount": 100, "amount": 3500},
    {"method": "cash", "direction": "in", "currency": "USD", "original_amount": 50, "amount": 1750},
    {"method": "cash", "direction": "out", "currency": "USD", "original_amount": 20, "amount": 700},
    {"method": "cash", "direction": "in", "currency": "EUR", "original_amount": 10, "amount": 380},
    {"method": "card", "direction": "in", "currency": "GBP", "original_amount": 99, "amount": 4000},
    {"method": "cash", "direction": "in", "currency": "TRY", "amount": 500},
]}


def test_expected_per_currency_uses_cash_only():
    expected = expected_cash_by_currency(SHIFT)
    assert expected == {"USD": {"expected_minor": 13000, "try_minor": 455000},
                        "EUR": {"expected_minor": 1000, "try_minor": 38000}}


def test_count_values_foreign_notes_at_booked_rate():
    detail, booked, counted = _foreign_count({"foreign_counts": {"USD": 130, "EUR": 5}}, SHIFT)
    assert booked == 493000
    assert detail["USD"]["difference"] == 0 and detail["USD"]["rate"] == 35.0
    assert detail["EUR"]["difference"] == -5.0
    assert counted == 455000 + 19000


def test_every_expected_currency_must_be_counted():
    with pytest.raises(HTTPException) as err:
        _foreign_count({"foreign_counts": {"USD": 130}}, SHIFT)
    assert err.value.status_code == 422 and "EUR" in err.value.detail


def test_unknown_currency_with_notes_is_refused():
    with pytest.raises(HTTPException):
        _foreign_count({"foreign_counts": {"USD": 130, "EUR": 10, "CHF": 5}}, SHIFT)


def test_without_foreign_count_close_stays_as_before():
    assert _foreign_count({}, SHIFT) == ({}, 0, 0)
