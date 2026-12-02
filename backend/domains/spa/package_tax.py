"""VAT-inclusive spa and dining allocations, in the native package currency."""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from fastapi import HTTPException

from core.integrations.operational_gl_valuation import digest


def _decimal(value, maximum):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or not 0 <= number <= maximum or number != number.quantize(Decimal(".01")):
            raise ValueError
        return number
    except (ValueError, TypeError, InvalidOperation):
        raise HTTPException(422, "Tutar veya KDV oranı geçersiz. En fazla iki ondalık hane kullanın.") from None


def inclusive_line(kind, gross, rate):
    gross = _decimal(gross, 10**9)
    rate = _decimal(rate, 100)
    net = (gross / (1 + rate / 100)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    return {"department": kind, "gross": float(gross), "net": float(net),
            "vat": float(gross - net), "vat_rate": str(rate)}


def package_breakdown(total, spa_gross, spa_rate, dining_rate):
    total = _decimal(total, 10**9)
    spa_gross = _decimal(spa_gross, 10**9)
    if not 0 < spa_gross < total:
        raise HTTPException(422, "Spa ve restoran brüt bedelleri pozitif olmalı ve paket tutarını karşılamalı")
    lines = [inclusive_line("spa", spa_gross, spa_rate), inclusive_line("dining", total - spa_gross, dining_rate)]
    return {"lines": lines, "gross": float(total),
            "net": float(sum(Decimal(str(line["net"])) for line in lines)),
            "vat": float(sum(Decimal(str(line["vat"])) for line in lines))}


async def active_tariff(db, tenant, package, currency, day, session=None):
    if not day:
        return None
    row = await db.spa_package_tariffs.find_one(
        {"tenant_id": tenant, "package_id": package["id"], "currency": currency, "valid_from": {"$lte": day}},
        {"_id": 0}, sort=[("valid_from", -1)], session=session)
    if row and row["gross"] == package["price"]:
        return row
    return None


def tariff_key(tenant, package_id, currency, valid_from: date):
    return digest([tenant, package_id, currency, valid_from.isoformat()])


def package_invoice_items(charge):
    tariff = charge.get("package_tax") or {}
    lines = tariff.get("lines") or []
    if (len(lines) != 2 or [row.get("department") for row in lines] != ["spa", "dining"]
        or not tariff.get("currency") or charge.get("currency") != tariff["currency"]):
        raise HTTPException(409, "Paket faturasından önce spa ve restoran vergi ayrımını doğrulayın")
    expected = package_breakdown(tariff["gross"], lines[0]["gross"], lines[0]["vat_rate"], lines[1]["vat_rate"])
    comp = charge.get("is_complimentary") and charge.get("complimentary_scope") == "full"
    if (any(tariff.get(key) != value for key, value in expected.items())
        or any(charge.get(field) != (0 if comp else expected[key])
               for field, key in (("total", "gross"), ("amount", "net"), ("vat_amount", "vat")))):
        raise HTTPException(409, "Paket vergisi ve folyo tutarları uyuşmuyor")
    return [{"description": f"{charge.get('description') or 'Paket'} · {label}", "category": row["department"],
             "quantity": 1, "unit_price": 0 if comp else row["net"], "vat_rate": float(row["vat_rate"]),
             "vat_amount": 0 if comp else row["vat"], "total": 0 if comp else row["gross"]}
            for row, label in zip(lines, ("Spa", "Restoran"), strict=True)]
