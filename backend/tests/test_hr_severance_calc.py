"""Kıdem tazminatı hesabı: resmi tavan tablosu ve ayrılma nedenine göre hak."""

from datetime import date

from domains.hr.router import (
    TR_SEVERANCE_MONTHLY_CAPS,
    SeveranceCapPayload,
    _calc_severance_tr,
    _severance_cap_view,
    first_unpublished_severance_period,
    severance_half_year,
    severance_monthly_cap_for,
)


def test_cap_table_matches_official_csgb_values():
    assert severance_monthly_cap_for(date(2026, 3, 1)) == 64948.77
    assert severance_monthly_cap_for(date(2026, 12, 31)) == 73729.87
    assert severance_monthly_cap_for(date(2025, 7, 1)) == 53919.68
    assert severance_monthly_cap_for(date(2027, 1, 1)) is None
    assert TR_SEVERANCE_MONTHLY_CAPS[-1][1] == "2026-12-31"


def test_dismissal_below_cap_pays_full_30_day_gross():
    r = _calc_severance_tr("2021-01-01", "2025-12-31", 30000, reason="dismiss")
    assert r["entitlement"] == "due"
    assert r["daily_cap_applied"] is False
    assert r["years_of_service"] == 5.0
    assert r["severance_amount"] == 150000.0


def test_cap_in_force_on_last_day_is_applied():
    r = _calc_severance_tr("2016-07-01", "2026-06-30", 100000, reason="dismiss")
    assert r["daily_cap_applied"] is True
    assert r["monthly_cap"] == 64948.77
    assert r["severance_amount"] == round(10 * 64948.77, 2)

    later = _calc_severance_tr("2016-07-01", "2026-07-01", 100000, reason="dismiss")
    assert later["monthly_cap"] == 73729.87


def test_resignation_does_not_pay_by_default():
    r = _calc_severance_tr("2020-01-01", "2026-06-30", 40000, reason="resign")
    assert r["entitlement"] == "not_due"
    assert r["severance_amount"] == 0
    assert r["computed_amount"] > 0
    assert "elle girin" in r["note"]


def test_dismissal_for_article_25_ii_does_not_pay():
    r = _calc_severance_tr("2020-01-01", "2026-06-30", 40000, reason="dismiss", just_cause_article_25_ii=True)
    assert r["entitlement"] == "not_due"
    assert r["severance_amount"] == 0


def test_mutual_and_end_of_contract_are_flagged_for_review():
    for reason in ("mutual", "end_of_contract"):
        r = _calc_severance_tr("2020-01-01", "2026-06-30", 40000, reason=reason)
        assert r["entitlement"] == "review"
        assert r["severance_amount"] > 0
        assert "kontrol" in r["note"]


def test_less_than_one_year_pays_nothing():
    r = _calc_severance_tr("2026-01-02", "2026-12-31", 40000, reason="dismiss")
    assert r["severance_amount"] == 0


def test_unknown_future_cap_is_not_guessed_for_high_salary():
    r = _calc_severance_tr("2015-01-01", "2027-02-15", 120000, reason="dismiss")
    assert r["cap_unknown"] is True
    assert r["severance_amount"] == 0
    assert "severance_cap_periods" in r["note"] and "2027/1" in r["note"]


def test_unknown_future_cap_does_not_block_salary_below_last_known_cap():
    r = _calc_severance_tr("2020-02-15", "2027-02-14", 50000, reason="retire")
    assert r.get("cap_unknown") is None
    assert r["daily_cap_applied"] is False
    assert r["severance_amount"] == round(7 * 50000, 2)


def test_hotel_cap_applies_only_to_unpublished_period():
    periods = [{"period_start": "2027-01-01", "monthly_cap": 80000}]
    r = _calc_severance_tr("2015-01-01", "2027-02-15", 120000, reason="dismiss", cap_periods=periods)
    assert r["monthly_cap"] == 80000
    assert "2027/1" in r["cap_source"]
    assert r["daily_cap_applied"] is True
    # 2027/2 için ayar yok: tahmin yok, tutar hesaplanmaz.
    later = _calc_severance_tr("2015-01-01", "2027-08-15", 120000, reason="dismiss", cap_periods=periods)
    assert later["cap_unknown"] is True and later["severance_amount"] == 0


def test_hotel_cap_never_overrides_official_table():
    periods = [{"period_start": "2026-07-01", "monthly_cap": 1000}]
    r = _calc_severance_tr("2016-07-01", "2026-07-01", 100000, reason="dismiss", cap_periods=periods)
    assert r["monthly_cap"] == 73729.87
    assert r["cap_source"] == "ÇSGB kıdem tazminatı tavanı tablosu"


def test_first_unpublished_period_is_2027_1():
    assert first_unpublished_severance_period() == ("2027-01-01", "2027-06-30")
    assert severance_half_year(date(2027, 7, 1)) == ("2027-07-01", "2027-12-31")


def test_settings_view_shows_official_cap_not_old_default():
    view = _severance_cap_view({"severance_daily_cap": 1797.32}, date(2026, 12, 28))
    assert view["monthly_cap_estimate"] == 73729.87
    assert view["daily_cap"] == round(73729.87 / 30, 2)
    assert view["is_default"] is True
    assert view["pending_period"]["label"] == "2027/1"
    assert view["pending_period"]["monthly_cap"] is None
    assert view["legacy_daily_cap_ignored"] == 1797.32
    # 2027'de resmi tablo yokken yalnız otelin girdiği değer görünür.
    jan = _severance_cap_view({"severance_cap_periods": [{"period_start": "2027-01-01", "monthly_cap": 81000}]},
                              date(2027, 1, 10))
    assert jan["monthly_cap_estimate"] == 81000 and jan["is_default"] is False
    assert _severance_cap_view({}, date(2027, 1, 10))["daily_cap"] is None


def test_severance_cap_payload_accepts_only_half_year_starts():
    import pytest
    from pydantic import ValidationError

    assert SeveranceCapPayload(daily_cap=2700).period_start is None
    assert SeveranceCapPayload(monthly_cap=81000, period_start="2027-01-01").monthly_cap == 81000
    with pytest.raises(ValidationError):
        SeveranceCapPayload(monthly_cap=81000, period_start="2027-03-01")
