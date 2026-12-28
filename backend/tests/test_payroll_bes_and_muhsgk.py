"""BES otomatik katılım kesintisi ve MUHSGK çalışma tablosu satırları."""

from decimal import Decimal as D

import domains.hr.router as hr
from domains.accounting.payroll_lines import detailed_payroll_lines
from domains.hr.salary import SalaryAgreement, calculate, from_gross, json_values

MAPPING = {"wage_expense_code": "770", "employer_expense_code": "770.02", "net_payable_code": "335",
           "withholding_payable_code": "360", "sgk_payable_code": "361", "advance_receivable_code": "196",
           "other_deductions_code": "369"}


def agreement(**changes):
    data = {
        "unit": "monthly", "basis": "gross", "amount": "50000", "period_month": "2026-03",
        "opening_tax_base": "80000", "opening_exemption_base": "56143.80", "minimum_wage_exemption": True,
        "insurance_days": 30, "paid_hours": 225, "source_note": "Şubat bordrosu kapanışı",
        "standard_4a_confirmed": True,
    }
    data.update(changes)
    return SalaryAgreement(**data)


def test_bes_is_three_percent_of_premium_base_and_reduces_net_only():
    without = from_gross(50000, agreement())
    with_bes = from_gross(50000, agreement(bes_auto_enrollment=True))
    assert with_bes["bes_contribution"] == D("1500.00")
    assert with_bes["income_tax"] == without["income_tax"]
    assert with_bes["tax_deductions"] == without["tax_deductions"]
    assert with_bes["net_salary"] == without["net_salary"] - D("1500.00")
    assert with_bes["net_before_bes"] == without["net_salary"]
    assert with_bes["employer_cost"] == without["employer_cost"]


def test_bes_uses_capped_premium_base():
    a = agreement(bes_auto_enrollment=True, amount="500000")
    r = from_gross(500000, a)
    assert r["bes_contribution"] == (r["tax_calculation"]["premium_base"] * D(".03")).quantize(D(".01"))
    assert r["tax_calculation"]["premium_base"] < 500000


def test_net_agreement_targets_net_before_bes():
    r = calculate(agreement(basis="net", amount="40000", bes_auto_enrollment=True))
    assert r["net_before_bes"] == D("40000.00")
    assert r["net_salary"] == D("40000.00") - r["bes_contribution"]


def test_old_agreements_without_bes_field_still_validate():
    assert agreement().bes_auto_enrollment is False


def test_journal_balances_with_bes_on_other_deductions_account():
    row = from_gross(50000, agreement(bes_auto_enrollment=True))
    row.update(calculation_mode="statutory_2026", line_items=[])
    row = json_values(row)
    run = {"summary": {"total_gross": 50000, "total_net": row["net_salary"]}, "rows": [row]}
    lines = detailed_payroll_lines(run, MAPPING)
    by_code = {x["account_code"]: x for x in lines}
    assert by_code["369"]["credit"] == 1500.0
    assert round(sum(x.get("credit", 0) for x in lines), 2) == round(sum(x.get("debit", 0) for x in lines), 2)
    lines2 = detailed_payroll_lines(run, {**MAPPING, "bes_payable_code": "369.01"})
    assert {x["account_code"] for x in lines2} >= {"369.01"}


def test_muhsgk_rows_from_locked_snapshot():
    row = json_values(from_gross(50000, agreement(bes_auto_enrollment=True, insurance_days=28)))
    row.update(staff_id="s1", staff_name="Ali Veli", calculation_mode="statutory_2026", sgk_days=28)
    legacy = {"staff_id": "s2", "staff_name": "Eski", "calculation_mode": "legacy_approximate", "gross_pay": 1000}
    staff = {"s1": {"id": "s1", "national_id": "10000000146"}, "s2": {"id": "s2"}}
    rows = hr.build_muhsgk_worksheet_rows({"rows": [row, legacy]}, staff)
    first, second = rows
    assert first["tckn"] == "10000000146"
    assert (first["document_type"], first["law_no"]) == ("01", "00000")
    assert first["insurance_days"] == 28 and first["missing_days"] == 2
    assert "eksik gün nedeni" in first["note"]
    assert first["premium_base"] == row["tax_calculation"]["premium_base"]
    assert first["bes"] == 1500.0
    assert first["cumulative_tax_base"] == row["tax_calculation"]["closing_tax_base"]
    assert second["wage"] is None and "TC kimlik no eksik" in second["note"] and "beyana alınamaz" in second["note"]
