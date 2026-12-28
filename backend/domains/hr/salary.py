"""Versioned Turkish wage calculation. Never infer an employee's opening tax base.

Scope: TRY, 2026-2027, ordinary private-sector 4/a employee, one monthly payment.
Sources and exclusions: docs/qa/hr-salary-agreements.md.

Each tax year has its own statutory parameter set (minimum wage, SGK premium
base ceiling, income-tax brackets). A year whose official income-tax brackets
are not published yet carries ``brackets=None``; the payroll then refuses to
calculate until the brackets are entered through the
``PAYROLL_TR_TAX_BRACKETS_<YEAR>`` setting. Values are never guessed.
"""

import json
import os
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

D = Decimal
CENT = D("0.01")
# Stored payroll rows keep this identifier for every statutory year so locked
# runs, exports and the accounting bridge keep matching old snapshots.
STATUTORY_MODE = "statutory_2026"


@dataclass(frozen=True)
class YearParams:
    year: int
    min_wage: Decimal  # monthly gross minimum wage (30 days)
    daily_ceiling: Decimal  # SGK daily premium base upper limit
    brackets: tuple | None  # ((upper or None, rate), ...) for GVK 103 wage income
    version: str

    @property
    def min_base(self):
        # Minimum wage income-tax base: gross minus 14% SGK and 1% unemployment.
        return (self.min_wage * D(".85")).quantize(CENT, rounding=ROUND_HALF_UP)


_BRACKETS_2026 = ((D(190000), D(".15")), (D(400000), D(".20")), (D(1500000), D(".27")), (D(5300000), D(".35")), (None, D(".40")))

YEAR_PARAMS = {
    # 2026: ÇSGB 2026 minimum wage, SGK 2026/2 circular, GİB 2026 tariff.
    2026: YearParams(2026, D("33030"), D("9909"), _BRACKETS_2026, "tr-2026-standard-4a-v2"),
    # 2027: Asgari Ücret Tespit Komisyonu 2026/1 (RG 25.12.2026, 33471): daily
    # 1.432,20 TL -> monthly 42.966 TL. SGK ceiling = 9 x daily lower limit
    # (5510 art. 82 as amended by 7566 art. 24) -> 12.889,80 TL/day.
    # Income-tax brackets: not published when this was written -> setting.
    2027: YearParams(2027, D("42966"), D("12889.80"), None, "tr-2027-standard-4a-v1"),
}
SUPPORTED_YEARS = tuple(sorted(YEAR_PARAMS))

# Backwards-compatible 2026 names.
MIN_WAGE = YEAR_PARAMS[2026].min_wage
DAILY_CEILING = YEAR_PARAMS[2026].daily_ceiling
MIN_BASE = YEAR_PARAMS[2026].min_base
VERSION = YEAR_PARAMS[2026].version


class TaxParamsMissing(ValueError):
    """Official parameters for the year are not available in code or settings."""


def brackets_setting_name(year):
    return f"PAYROLL_TR_TAX_BRACKETS_{year}"


def _parse_brackets(raw, year):
    """Parse ``[[190000, 0.15], ..., [null, 0.40]]`` from the year setting."""
    name = brackets_setting_name(year)
    try:
        rows = json.loads(raw)
        parsed = tuple((None if upper is None else D(str(upper)), D(str(rate))) for upper, rate in rows)
    except (ValueError, TypeError, ArithmeticError) as exc:
        raise TaxParamsMissing(f"{name} ayarı okunamadı; örnek: [[190000, 0.15], [400000, 0.20], [null, 0.40]]") from exc
    uppers = [u for u, _ in parsed[:-1]]
    if (
        len(parsed) < 2
        or parsed[-1][0] is not None
        or any(u is None or u <= 0 for u in uppers)
        or uppers != sorted(set(uppers))
        or any(not (D(0) < r < D(1)) for _, r in parsed)
    ):
        raise TaxParamsMissing(f"{name} ayarı geçersiz: artan üst sınırlar, son dilim null ve 0-1 arası oranlar olmalı")
    return parsed


def params_for(period_month):
    year = int(str(period_month)[:4])
    if year not in YEAR_PARAMS:
        raise TaxParamsMissing(f"{year} yılı bordro parametreleri tanımlı değil")
    params = YEAR_PARAMS[year]
    if params.brackets is None:
        raw = os.environ.get(brackets_setting_name(year), "").strip()
        if not raw:
            raise TaxParamsMissing(
                f"{year} gelir vergisi tarifesi henüz tanımlı değil. GİB'in yayımladığı ücret gelirleri "
                f"dilimlerini {brackets_setting_name(year)} ayarına girin; tahmini dilimle hesap yapılmaz"
            )
        params = YearParams(params.year, params.min_wage, params.daily_ceiling, _parse_brackets(raw, year), params.version)
    return params


def brackets_source(period_month):
    year = int(str(period_month)[:4])
    return "code" if YEAR_PARAMS.get(year) and YEAR_PARAMS[year].brackets is not None else f"setting:{brackets_setting_name(year)}"


# BES otomatik katılım çalışan katkı oranı (4632 s. Kanun ek m.2).
BES_RATE = D(".03")


def money(value):
    return D(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


class SalaryAgreement(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    unit: Literal["monthly", "hourly"]
    basis: Literal["gross", "net"]
    amount: Decimal = Field(gt=0, le=10000000, decimal_places=2)
    # Explicit period-bound inputs, not defaults masquerading as actual history.
    period_month: str = Field(pattern=r"^20(2[6-9])-(0[1-9]|1[0-2])$")
    opening_tax_base: Decimal = Field(ge=0, le=1000000000, decimal_places=2)
    opening_exemption_base: Decimal = Field(ge=0, le=400000, decimal_places=2)
    minimum_wage_exemption: bool
    insurance_days: int = Field(ge=1, le=30)
    paid_hours: Decimal = Field(gt=0, le=400, decimal_places=2)
    source_note: str = Field(min_length=3, max_length=300)
    standard_4a_confirmed: Literal[True]
    # 4632 s. Kanun ek m.2 BES otomatik katılım: çalışan katkı payı prime esas
    # kazancın %3'ü, net ücretten kesilir. Cayma halinde False yapılır.
    bes_auto_enrollment: bool = False

    @model_validator(mode="after")
    def check_context(self):
        year, month = int(self.period_month[:4]), int(self.period_month[-2:])
        if year not in YEAR_PARAMS:
            raise ValueError(f"{year} yılı bordro parametreleri tanımlı değil")
        min_base = YEAR_PARAMS[year].min_base
        if month == 1 and (self.opening_tax_base or self.opening_exemption_base):
            raise ValueError("Ocak açılış matrahları sıfır olmalı; önceki yıl taşınamaz")
        if self.opening_exemption_base > min_base * (month - 1):
            raise ValueError("Asgari ücret istisna matrahı önceki ayların üst sınırını aşıyor")
        if len(self.source_note.strip()) < 3:
            raise ValueError("Matrahın bordro/belge kaynağını belirtin")
        return self


def tariff(base, brackets=_BRACKETS_2026):
    """GVK103 wage (not non-wage) brackets, unrounded running tax."""
    total, lower = D(0), D(0)
    for upper, rate in brackets:
        taxable = max(D(0), min(base, upper) - lower) if upper is not None else max(D(0), base - lower)
        total += taxable * rate
        if upper is None or base <= upper:
            break
        lower = upper
    return total


def from_gross(gross, agreement):
    a = agreement
    p = params_for(a.period_month)
    min_wage, min_base, brackets = p.min_wage, p.min_base, p.brackets
    gross = money(gross)
    # Below-floor wages need employer-paid shortfall handling, not excess employee withholding.
    if gross < min_wage / 30 * a.insurance_days:
        raise ValueError("Brüt ücret SGK gün tabanının altında; ücret/gün bilgilerini kontrol edin")
    premium_base = min(gross, p.daily_ceiling * a.insurance_days)
    sgk, unemployment = money(premium_base * D(".14")), money(premium_base * D(".01"))
    base = gross - sgk - unemployment
    computed_tax = money(tariff(a.opening_tax_base + base, brackets) - tariff(a.opening_tax_base, brackets))
    exemption = D(0)
    if a.minimum_wage_exemption:
        exemption = min(computed_tax, money(tariff(a.opening_exemption_base + min_base, brackets) - tariff(a.opening_exemption_base, brackets)))
    income_tax = computed_tax - exemption
    stamp = money(max(D(0), gross - (min_wage if a.minimum_wage_exemption else 0)) * D(".00759"))
    statutory = sgk + unemployment + income_tax + stamp
    bes = money(premium_base * BES_RATE) if a.bes_auto_enrollment else D(0)
    deductions = statutory + bes
    employer_sgk = money(premium_base * D(".2175"))
    employer_unemployment = money(premium_base * D(".02"))
    return {
        "gross_pay": gross,
        "net_salary": gross - deductions,
        "net_before_bes": gross - statutory,
        "bes_contribution": bes,
        "sgk_employee": sgk,
        "unemployment": unemployment,
        "income_tax": income_tax,
        "stamp_tax": stamp,
        "total_deductions": deductions,
        "tax_deductions": statutory,
        "sgk_employer": employer_sgk,
        "unemployment_employer": employer_unemployment,
        "employer_contributions": employer_sgk + employer_unemployment,
        "employer_cost": gross + employer_sgk + employer_unemployment,
        "tax_calculation": {
            "version": p.version,
            "tax_year": p.year,
            "tax_brackets_source": brackets_source(a.period_month),
            "period_month": a.period_month,
            "opening_tax_base": a.opening_tax_base,
            "current_tax_base": base,
            "closing_tax_base": a.opening_tax_base + base,
            "opening_exemption_base": a.opening_exemption_base,
            "income_tax_before_exemption": computed_tax,
            "income_tax_exemption": exemption,
            "premium_base": premium_base,
            "insurance_days": a.insurance_days,
            "employer_scheme": "standard_4a_no_incentive",
            "bes_rate": BES_RATE if a.bes_auto_enrollment else D(0),
            "employer_sgk_rate": D(".2175"),
            "employer_unemployment_rate": D(".02"),
            "source_note": a.source_note,
        },
    }


def calculate(agreement):
    a = agreement
    target = money(a.amount * (a.paid_hours if a.unit == "hourly" else D(a.insurance_days) / 30))
    if a.basis == "gross":
        return from_gross(target, a)
    # Search cents, not floats; choose a gross giving the promised net to a cent.
    low = int(params_for(a.period_month).min_wage / 30 * a.insurance_days * 100)
    high = max(low, int(target * 300))
    if from_gross(D(low) / 100, a)["net_before_bes"] > target:
        raise ValueError("Net ücret SGK gün tabanının altında; ücret/gün bilgilerini kontrol edin")
    while low < high:
        mid = (low + high) // 2
        if from_gross(D(mid) / 100, a)["net_before_bes"] < target:
            low = mid + 1
        else:
            high = mid
    result = from_gross(D(low) / 100, a)
    if abs(result["net_before_bes"] - target) > CENT:
        raise ValueError("Net/brüt dönüşümü kuruş toleransında çözülemedi")
    return result


def json_values(value):
    """Decimal-safe wire/BSON projection; all calculations above remain Decimal."""
    if isinstance(value, D):
        return float(value)
    if isinstance(value, dict):
        return {k: json_values(v) for k, v in value.items()}
    if isinstance(value, list):
        return [json_values(v) for v in value]
    return value
