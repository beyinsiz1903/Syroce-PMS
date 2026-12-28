"""2027 payroll parameters and carrying monthly agreements into new months."""

from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import domains.hr.router as hr
from domains.hr.salary import (
    STATUTORY_MODE,
    SalaryAgreement,
    TaxParamsMissing,
    brackets_setting_name,
    calculate,
    from_gross,
    json_values,
    params_for,
)

BRACKETS_2026_SHAPE = "[[190000, 0.15], [400000, 0.20], [1500000, 0.27], [5300000, 0.35], [null, 0.40]]"


def agreement(**changes):
    data = {
        "unit": "monthly",
        "basis": "gross",
        "amount": "42966",
        "period_month": "2027-01",
        "opening_tax_base": 0,
        "opening_exemption_base": 0,
        "minimum_wage_exemption": True,
        "insurance_days": 30,
        "paid_hours": 225,
        "source_note": "QA 2027 opening",
        "standard_4a_confirmed": True,
    }
    data.update(changes)
    return SalaryAgreement(**data)


def test_2027_statutory_constants():
    from domains.hr.salary import YEAR_PARAMS

    p = YEAR_PARAMS[2027]
    # Asgari Ücret Tespit Komisyonu 2026/1: 1.432,20 TL/day -> 42.966 TL/month.
    assert p.min_wage == D("42966") == D("1432.20") * 30
    # ÇSGB announced net minimum wage equals the exempt minimum wage base.
    assert p.min_base == D("36521.10")
    # 5510 art. 82 (7566 art. 24): ceiling = 9 x daily lower limit.
    assert p.daily_ceiling == D("1432.20") * 9 == D("12889.80")


def test_2027_without_published_brackets_refuses_instead_of_guessing(monkeypatch):
    monkeypatch.delenv(brackets_setting_name(2027), raising=False)
    with pytest.raises(TaxParamsMissing, match="PAYROLL_TR_TAX_BRACKETS_2027"):
        calculate(agreement())


@pytest.mark.parametrize("raw", ["not json", "[[100, 0.15]]", "[[200, 0.15], [100, 0.2], [null, 0.4]]", "[[100, 1.5], [null, 0.4]]"])
def test_invalid_bracket_setting_rejected(monkeypatch, raw):
    monkeypatch.setenv(brackets_setting_name(2027), raw)
    with pytest.raises(TaxParamsMissing):
        params_for("2027-01")


def test_2027_minimum_wage_with_configured_brackets(monkeypatch):
    monkeypatch.setenv(brackets_setting_name(2027), BRACKETS_2026_SHAPE)
    r = calculate(agreement())
    assert r["gross_pay"] == D("42966")
    assert r["sgk_employee"] == D("6015.24")
    assert r["unemployment"] == D("429.66")
    assert r["income_tax"] == r["stamp_tax"] == 0
    assert r["net_salary"] == D("36521.10")  # ÇSGB 2027 net minimum wage
    assert r["tax_calculation"]["tax_year"] == 2027
    assert r["tax_calculation"]["tax_brackets_source"] == "setting:PAYROLL_TR_TAX_BRACKETS_2027"


def test_2027_sgk_ceiling(monkeypatch):
    monkeypatch.setenv(brackets_setting_name(2027), BRACKETS_2026_SHAPE)
    r = calculate(agreement(amount=500000))
    assert r["tax_calculation"]["premium_base"] == D("386694.00")
    assert r["sgk_employee"] == D("54137.16")


def test_2027_below_minimum_wage_rejected(monkeypatch):
    monkeypatch.setenv(brackets_setting_name(2027), BRACKETS_2026_SHAPE)
    with pytest.raises(ValueError, match="taban"):
        from_gross(33030, agreement())


def test_2026_unchanged():
    a = agreement(amount=33030, period_month="2026-01")
    r = calculate(a)
    assert r["net_salary"] == D("28075.50")
    assert r["tax_calculation"]["version"] == "tr-2026-standard-4a-v2"
    assert r["tax_calculation"]["tax_brackets_source"] == "code"


def _patch_sources(monkeypatch, staff, base_month, locked_run=None, leaves=None):
    async def staff_rows():
        yield staff

    monkeypatch.setattr(
        hr,
        "db",
        SimpleNamespace(
            staff_members=SimpleNamespace(find=Mock(side_effect=lambda *a: staff_rows())),
            payroll_runs=SimpleNamespace(find_one=AsyncMock(return_value=locked_run)),
        ),
    )
    monkeypatch.setattr(hr, "_build_payroll", AsyncMock(return_value=(base_month, [])))
    monkeypatch.setattr(hr, "_payroll_collect_overtime", AsyncMock(return_value={}))
    monkeypatch.setattr(hr, "_payroll_collect_leaves", AsyncMock(return_value=leaves or {}))
    monkeypatch.setattr(hr, "_payroll_collect_advances", AsyncMock(return_value={}))
    monkeypatch.setattr(hr, "_get_payroll_tax_rates", AsyncMock(return_value=hr.TR_PAYROLL_TAX_RATES_DEFAULT))


@pytest.mark.asyncio
async def test_january_2027_rolls_monthly_agreement_forward(monkeypatch):
    monkeypatch.setenv(brackets_setting_name(2027), BRACKETS_2026_SHAPE)
    dec = agreement(amount=60000, period_month="2026-12", opening_tax_base=600000, opening_exemption_base=D("28075.50") * 11)
    staff = {"id": "s1", "tenant_id": "qa", "name": "QA", "active": True, "salary_agreement": json_values(dec.model_dump())}
    _patch_sources(monkeypatch, staff, "2027-01")
    _, rows, summary = await hr._build_payroll_v2("qa", "2027-01")
    assert summary["staff_count"] == 1
    row = rows[0]
    assert row["calculation_mode"] == STATUTORY_MODE
    assert row["agreement_rolled_forward"] is True
    assert row["tax_calculation"]["opening_tax_base"] == 0
    assert row["tax_calculation"]["tax_year"] == 2027
    expected = calculate(agreement(amount=60000))
    assert row["net_salary"] == float(expected["net_salary"])
    assert hr._payroll_statutory_issues(rows) == []


@pytest.mark.asyncio
async def test_january_2027_without_brackets_still_lists_staff_with_reason(monkeypatch):
    monkeypatch.delenv(brackets_setting_name(2027), raising=False)
    dec = agreement(amount=60000, period_month="2026-12", opening_tax_base=600000, opening_exemption_base=D("28075.50") * 11)
    staff = {"id": "s1", "tenant_id": "qa", "name": "QA", "active": True, "salary_agreement": json_values(dec.model_dump())}
    _patch_sources(monkeypatch, staff, "2027-01")
    _, rows, _ = await hr._build_payroll_v2("qa", "2027-01")
    assert len(rows) == 1
    assert "PAYROLL_TR_TAX_BRACKETS_2027" in rows[0]["agreement_issue"]
    assert rows[0]["calculation_mode"] == "legacy_approximate"


@pytest.mark.asyncio
async def test_mid_year_roll_forward_uses_locked_previous_month(monkeypatch):
    monkeypatch.setenv(brackets_setting_name(2027), BRACKETS_2026_SHAPE)
    jan = agreement(amount=60000)
    jan_result = json_values(calculate(jan))
    locked = {"id": "run-jan", "rows": [{"staff_id": "s1", "calculation_mode": STATUTORY_MODE, "salary_agreement": json_values(jan.model_dump()), **jan_result}]}
    staff = {"id": "s1", "tenant_id": "qa", "name": "QA", "active": True, "salary_agreement": json_values(jan.model_dump())}
    _patch_sources(monkeypatch, staff, "2027-02", locked_run=locked)
    _, rows, _ = await hr._build_payroll_v2("qa", "2027-02")
    calc = rows[0]["tax_calculation"]
    assert rows[0]["calculation_mode"] == STATUTORY_MODE
    assert calc["opening_tax_base"] == jan_result["tax_calculation"]["closing_tax_base"]
    assert calc["opening_exemption_base"] == 36521.10
    query = hr.db.payroll_runs.find_one.call_args.args[0]
    assert query == {"tenant_id": "qa", "period_month": "2027-01", "status": "locked", "rows.staff_id": "s1"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case,reason",
    [
        ("leave", "izin"),
        ("hired", "işe başlamış"),
        ("hourly", "Saatlik"),
        ("no_locked", "kilitli"),
    ],
)
async def test_uncertain_roll_forward_stays_visible_and_blocked(monkeypatch, case, reason):
    monkeypatch.setenv(brackets_setting_name(2027), BRACKETS_2026_SHAPE)
    a = agreement(amount=60000)
    staff = {"id": "s1", "tenant_id": "qa", "name": "QA", "active": True}
    leaves = None
    if case == "hourly":
        a = agreement(unit="hourly", amount=300, paid_hours=200)
    if case == "leave":
        leaves = {"s1": {"paid_days": 2, "unpaid_days": 0, "requests": 1}}
    if case == "hired":
        staff["hire_date"] = "2027-02-10"
    staff["salary_agreement"] = json_values(a.model_dump())
    _patch_sources(monkeypatch, staff, "2027-02", leaves=leaves)
    _, rows, _ = await hr._build_payroll_v2("qa", "2027-02")
    if case == "hourly":
        # Hourly staff without attendance have no pay row to show.
        assert rows == []
        return
    assert rows[0]["calculation_mode"] == "legacy_approximate"
    assert reason in rows[0]["agreement_issue"]
    assert reason in hr._payroll_statutory_issues(rows)[0]
