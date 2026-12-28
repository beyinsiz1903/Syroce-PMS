"""Kıdem tazminatı hesabı: resmi tavan tablosu ve ayrılma nedenine göre hak."""

from datetime import date

from domains.hr.router import TR_SEVERANCE_MONTHLY_CAPS, _calc_severance_tr, severance_monthly_cap_for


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
    assert "severance_monthly_cap" in r["note"]


def test_unknown_future_cap_does_not_block_salary_below_last_known_cap():
    r = _calc_severance_tr("2020-02-15", "2027-02-14", 50000, reason="retire")
    assert r.get("cap_unknown") is None
    assert r["daily_cap_applied"] is False
    assert r["severance_amount"] == round(7 * 50000, 2)


def test_tenant_monthly_cap_setting_wins():
    r = _calc_severance_tr("2015-01-01", "2027-02-15", 120000, reason="dismiss", monthly_cap=80000)
    assert r["monthly_cap"] == 80000
    assert r["cap_source"] == "tenant_settings.severance_monthly_cap"
    assert r["daily_cap_applied"] is True
