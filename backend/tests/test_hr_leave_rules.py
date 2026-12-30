"""Yıllık izin hakkı (İş K. m.53) ve iş günü sayımı (m.56) birim testleri."""

from datetime import date

import pytest

from domains.hr import leave_rules as lr


@pytest.mark.parametrize(
    "hire_date,days",
    [
        ("2026-01-10", 0),   # bir yılı dolmamış
        ("2025-06-01", 14),  # 1. yıl
        ("2021-01-01", 14),  # 5. yıl (5 dahil)
        ("2020-01-01", 20),  # 6. yıl
        ("2012-01-01", 20),  # 14. yıl
        ("2011-01-01", 26),  # 15. yıl
        ("1990-03-15", 26),
    ],
)
def test_statutory_days_by_seniority(hire_date, days):
    assert lr.statutory_annual_leave_days(hire_date, 2026) == days


def test_statutory_days_unknown_without_hire_date():
    assert lr.statutory_annual_leave_days(None, 2026) is None
    assert lr.statutory_annual_leave_days("", 2026) is None
    assert lr.statutory_annual_leave_days("bozuk", 2026) is None


@pytest.mark.parametrize("birth_date", ["1975-05-01", "2008-01-02"])
def test_age_floor_is_twenty_days(birth_date):
    # 50 yaş ve üstü ile 18 yaş ve altı en az 20 gün.
    assert lr.statutory_annual_leave_days("2024-01-01", 2026, birth_date) == 20


def test_age_floor_does_not_apply_between_19_and_49():
    assert lr.statutory_annual_leave_days("2024-01-01", 2026, "1990-01-01") == 14


def test_weekly_rest_and_public_holidays_are_not_counted():
    # Pzt 25 Mayıs 2026 tam, 26 Mayıs arefe yarım, 27–30 Kurban, 31 Pazar.
    assert lr.chargeable_leave_days("2026-05-25", "2026-05-31") == 1.5
    # 28 Ekim yarım gün, 29 Ekim tatil.
    assert lr.chargeable_leave_days("2026-10-26", "2026-10-30") == 3.5
    # Sıradan bir hafta: Pazar hariç 6 gün.
    assert lr.chargeable_leave_days("2026-09-07", "2026-09-13") == 6


def test_year_clipping():
    assert lr.chargeable_leave_days("2026-12-31", "2027-01-02", year=2026) == 1
    assert lr.chargeable_leave_days("2026-12-31", "2027-01-02", year=2027) == 1
    assert lr.chargeable_leave_days("2026-12-31", "2027-01-02", year=2028) == 0


def test_custom_weekly_rest_days():
    staff = {"weekly_off_days": [5, 6]}
    rest = lr.weekly_rest_days(staff)
    assert rest == frozenset({5, 6})
    assert lr.chargeable_leave_days("2026-09-07", "2026-09-13", rest_days=rest) == 5
    assert lr.weekly_rest_days({"weekly_off_days": ["x", 9]}) == lr.DEFAULT_WEEKLY_REST_DAYS
    assert lr.weekly_rest_days(None) == lr.DEFAULT_WEEKLY_REST_DAYS


def test_religious_holidays_present_for_known_years():
    h2027 = lr.public_holidays(2027)
    assert h2027[date(2027, 3, 8)] == 0.5   # Ramazan arefe
    assert h2027[date(2027, 3, 11)] == 1.0  # Ramazan 3. gün
    assert h2027[date(2027, 5, 19)] == 1.0  # Kurban 4. gün
    assert lr.has_holiday_calendar(2027) is True
    assert lr.has_holiday_calendar(2031) is False


@pytest.mark.parametrize(
    "balance,staff,expected",
    [
        ({"annual_entitlement": 14}, {"hire_date": "2019-01-01"}, (20, "statutory")),
        ({"annual_entitlement": 25}, {"hire_date": "2019-01-01"}, (25, "configured")),
        (None, {"hire_date": "2019-01-01"}, (20, "statutory")),
        ({"annual_entitlement": 1}, {}, (1, "configured")),
        (None, {}, (14, "default_missing_hire_date")),
        (None, {"hire_date": "2026-03-01"}, (0, "statutory")),
        ({"annual_entitlement": 5}, {"hire_date": "2026-03-01"}, (5, "configured")),
    ],
)
def test_annual_entitlement_source(balance, staff, expected):
    result = lr.annual_entitlement(balance, staff, 2026)
    assert (result["days"], result["source"]) == expected
