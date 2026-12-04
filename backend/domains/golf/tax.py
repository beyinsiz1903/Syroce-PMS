"""Golf course and cart VAT, using booked gross prices and dated property tariffs."""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from core.department_folio import money
from core.integrations.inclusive_vat import inclusive_line


class GolfTaxTariff(BaseModel):
    valid_from: date
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    green_vat_rate: Decimal = Field(ge=0, le=100, decimal_places=2)
    cart_vat_rate: Decimal = Field(ge=0, le=100, decimal_places=2)
    reference: str = Field(min_length=10, max_length=240)


def charge_accounts(booking):
    if booking.get("payer_accounts"):
        return booking["payer_accounts"]
    return [{"reservation_id": booking.get("reservation_id"), "amount": booking.get("price"),
             "cart_count": booking.get("cart_count", 0), "party_size": booking.get("party_size", 1),
             "green_total": booking.get("green_total"), "green_fee": booking.get("green_fee"), "cart_fee": booking.get("cart_fee")}]


def golf_breakdown(account, tariff):
    total = money(account["amount"])
    carts = account.get("cart_count", 0)
    cart = Decimal(0)
    if carts:
        if account.get("cart_fee") is None or account.get("green_fee") is None:
            raise HTTPException(409, "Saha ve araç bedelleri için rezervasyonun özgün fiyat dökümü gerekli")
        gross_cart = money(account["cart_fee"]) * carts
        gross_green = money(account["green_fee"]) * account.get("party_size", 1)
        if account.get("green_total") is not None:
            gross_green = money(account["green_total"])
        if total and not (gross_cart + gross_green):
            raise HTTPException(409, "Fiyat değişikliği için kaynak bedel dağılımı bulunamadı")
        if total:
            cart = (total * gross_cart / (gross_green + gross_cart)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    lines = [inclusive_line("green_fee", total - cart, tariff["green_vat_rate"])]
    if carts:
        lines.append(inclusive_line("cart_rental", cart, tariff["cart_vat_rate"]))
    vat = sum(money(row["vat"]) for row in lines)
    return {"tariff_id": tariff["id"], "valid_from": tariff["valid_from"], "reference": tariff["reference"],
            "currency": tariff["currency"], "lines": lines, "gross": float(total), "net": float(total - vat), "vat": float(vat)}


async def applicable_tariff(db, tenant, booking, day, session):
    if not day or not booking.get("course_id"):
        raise HTTPException(409, "Golf için kaynak saha ve açık iş günü gerekli")
    tariff = await db.golf_tax_tariffs.find_one(
        {"tenant_id": tenant, "course_id": booking["course_id"], "currency": booking["currency"], "valid_from": {"$lte": day}},
        {"_id": 0}, sort=[("valid_from", -1)], session=session)
    if not tariff:
        raise HTTPException(409, "Saha ve araç için iş gününde geçerli belgeli golf KDV tarifesi gerekli")
    return tariff


async def historical_breakdown(db, tenant, day, source, session):
    scope = {"tenant_id": tenant}
    source_key = str(source.get("source_golf_booking_id") or "")
    booking_id, _, player_id = source_key.partition(":")
    tee = await db.golf_tee_bookings.find_one({**scope, "id": booking_id, "status": "completed"}, {"_id": 0}, session=session)
    posting = await db.folio_postings.find_one({**scope, "reference": booking_id, "dedup_key": f"golf_module:{source_key}",
        "source": "golf_module", "posting_type": "CHARGE", "folio_charge_id": source["id"]}, {"_id": 0}, session=session)
    folio = await db.folios.find_one({**scope, "id": source["folio_id"]}, {"invoice_id": 1}, session=session)
    account = next((a for a in charge_accounts(tee) if (a.get("player_id") or "") == player_id), None) if tee else None
    if (not folio or folio.get("invoice_id") or not account or not posting or
        account.get("reservation_id") != source.get("booking_id") or posting.get("reservation_id") != account["reservation_id"] or
        posting.get("folio_id") != source["folio_id"] or (account.get("folio_id") and account["folio_id"] != source["folio_id"]) or
        tee.get("currency") != source.get("currency") or posting.get("currency") != source.get("currency") or
        money(account["amount"]) != money(source["total"]) or money(posting["amount"]) != money(source["total"])):
        raise HTTPException(409, "Golf turu, oyuncu, folyo ve masraf eşlemesi doğrulanamadı")
    tariff = await applicable_tariff(db, tenant, tee, day, session)
    return golf_breakdown(account, tariff), {"booking_id": tee["id"], "account": account, "posting": posting, "tariff": tariff}
