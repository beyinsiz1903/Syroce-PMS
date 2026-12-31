"""Golf caddies, equipment rental and time-based green fee rules.

Rentals are recorded on a tee booking first and posted later, so a wrong
line can be cancelled before it reaches a folio. Posting uses the item's own
VAT rate; a rental never reuses the green fee tariff.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.booking_atomicity import with_resource_locks
from core.department_folio import money, post_source_charge
from core.integrations.inclusive_vat import inclusive_line
from core.security import get_current_user
from core.spa_mice_authz import require_catalog, require_finance, require_spa_ops
from core.tenant_db import get_system_db
from domains.golf.party import tee_booking_accounts
from models.schemas import User

router = APIRouter()

RENTAL_KINDS = ("caddie", "club_set", "shoes", "trolley", "buggy", "other")
_ACTIVE_BOOKING = ("confirmed", "checked_in", "completed")


def _hhmm(value: str | None) -> str | None:
    if value in (None, ""):
        return None
    try:
        return time.fromisoformat(value).strftime("%H:%M")
    except ValueError as exc:
        raise ValueError("Saat SS:DD biçiminde olmalı") from exc


# ─── Catalog ────────────────────────────────────────────────────
class RentalItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["caddie", "club_set", "shoes", "trolley", "buggy", "other"]
    price: Decimal = Field(ge=0, le=1000000, decimal_places=2)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    vat_rate: Decimal = Field(ge=0, le=100, decimal_places=2)
    stock: int | None = Field(default=None, ge=0, le=1000)
    active: bool = True


class CaddieIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    languages: list[str] = Field(default_factory=list, max_length=10)
    active: bool = True


def _public(row: dict) -> dict:
    return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in row.items() if k != "_id"}


@router.get("/rental-items")
async def list_rental_items(current_user: User = Depends(get_current_user)) -> dict:
    db = get_system_db()
    rows = await db.golf_rental_items.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("name", 1).to_list(500)
    return {"items": rows}


@router.post("/rental-items", status_code=201)
async def create_rental_item(body: RentalItemIn, current_user: User = Depends(get_current_user)) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    row = {"id": str(uuid.uuid4()), "tenant_id": current_user.tenant_id, **body.model_dump(mode="json"),
           "created_at": datetime.now(UTC).isoformat(), "created_by": current_user.username}
    await db.golf_rental_items.insert_one(dict(row))
    return _public(row)


@router.put("/rental-items/{item_id}")
async def update_rental_item(item_id: str, body: RentalItemIn, current_user: User = Depends(get_current_user)) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.golf_rental_items.update_one({"tenant_id": current_user.tenant_id, "id": item_id},
                                                {"$set": {**body.model_dump(mode="json"), "updated_at": datetime.now(UTC).isoformat()}})
    if not res.matched_count:
        raise HTTPException(404, "Kiralama kalemi bulunamadı")
    return {"ok": True}


@router.get("/caddies")
async def list_caddies(current_user: User = Depends(get_current_user)) -> dict:
    db = get_system_db()
    rows = await db.golf_caddies.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("name", 1).to_list(500)
    return {"caddies": rows}


@router.post("/caddies", status_code=201)
async def create_caddie(body: CaddieIn, current_user: User = Depends(get_current_user)) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    row = {"id": str(uuid.uuid4()), "tenant_id": current_user.tenant_id, **body.model_dump(),
           "created_at": datetime.now(UTC).isoformat()}
    await db.golf_caddies.insert_one(dict(row))
    row.pop("_id", None)
    return row


@router.put("/caddies/{caddie_id}")
async def update_caddie(caddie_id: str, body: CaddieIn, current_user: User = Depends(get_current_user)) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.golf_caddies.update_one({"tenant_id": current_user.tenant_id, "id": caddie_id}, {"$set": body.model_dump()})
    if not res.matched_count:
        raise HTTPException(404, "Caddie bulunamadı")
    return {"ok": True}


# ─── Rentals on a tee booking ───────────────────────────────────
class RentalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: str = Field(min_length=1, max_length=128)
    quantity: int = Field(default=1, ge=1, le=8)
    caddie_id: str | None = Field(default=None, max_length=128)
    reservation_id: str | None = Field(default=None, max_length=128)
    folio_id: str | None = Field(default=None, max_length=128)
    request_id: uuid.UUID


def rental_amounts(item: dict, quantity: int) -> dict:
    gross = money(Decimal(str(item["price"])) * quantity)
    line = inclusive_line("golf_rental", gross, item["vat_rate"])
    return {"gross": float(gross), "net": line["net"], "vat": line["vat"], "vat_rate": line["vat_rate"]}


async def _used_at_tee(db, tenant_id, tee_time, field, value, session):
    used = 0
    async for row in db.golf_rentals.find({"tenant_id": tenant_id, "tee_time": tee_time, field: value,
                                           "status": {"$in": ["open", "posted"]}}, {"quantity": 1}, session=session):
        used += int(row.get("quantity", 1))
    return used


@router.get("/bookings/{booking_id}/rentals")
async def list_rentals(booking_id: str, current_user: User = Depends(get_current_user)) -> dict:
    db = get_system_db()
    rows = await db.golf_rentals.find({"tenant_id": current_user.tenant_id, "booking_id": booking_id},
                                      {"_id": 0}).sort("created_at", 1).to_list(200)
    return {"rentals": rows}


async def _rental_account(db, tid, tee_booking, body, session) -> dict:
    """Find the one open folio for this rental; never pick between several."""
    accounts = [a for a in await tee_booking_accounts(db, tid, tee_booking, session)
                if a["reservation_id"] == body.reservation_id and body.folio_id in (None, a["folio_id"])]
    if not accounts:
        raise HTTPException(409, "Bu tee rezervasyonuna bağlı, aynı para biriminde açık bir oda hesabı bulunamadı")
    if len(accounts) > 1:
        raise HTTPException(409, "Misafirin birden fazla açık folyosu var. Kiralamanın yazılacağı folyoyu seçin")
    return accounts[0]


@router.get("/bookings/{booking_id}/accounts")
async def list_booking_accounts(booking_id: str, current_user: User = Depends(get_current_user)) -> dict:
    """Room accounts a rental on this tee booking can be written to."""
    require_spa_ops(current_user)
    db = get_system_db()
    booking = await db.golf_tee_bookings.find_one({"tenant_id": current_user.tenant_id, "id": booking_id}, {"_id": 0})
    if not booking:
        raise HTTPException(404, "Rezervasyon bulunamadı")
    return {"accounts": await tee_booking_accounts(db, current_user.tenant_id, booking)}


@router.post("/bookings/{booking_id}/rentals", status_code=201)
async def add_rental(booking_id: str, body: RentalIn, current_user: User = Depends(get_current_user)) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    tid = current_user.tenant_id
    booking = await db.golf_tee_bookings.find_one({"tenant_id": tid, "id": booking_id}, {"_id": 0})
    if not booking:
        raise HTTPException(404, "Rezervasyon bulunamadı")
    item = await db.golf_rental_items.find_one({"tenant_id": tid, "id": body.item_id}, {"_id": 0})
    if not item or item.get("active") is False:
        raise HTTPException(404, "Kiralama kalemi bulunamadı")
    if item["kind"] == "caddie" and not body.caddie_id:
        raise HTTPException(422, "Caddie hizmeti için caddie seçin")
    if item["kind"] != "caddie" and body.caddie_id:
        raise HTTPException(422, "Caddie yalnız caddie hizmetine atanır")
    if item["kind"] == "caddie" and body.quantity != 1:
        raise HTTPException(422, "Bir caddie satırı bir kişidir")
    if item.get("currency") != booking.get("currency"):
        raise HTTPException(409, "Kiralama ve tee rezervasyonu aynı para biriminde olmalı")
    if body.folio_id and not body.reservation_id:
        raise HTTPException(422, "Oda hesabı için rezervasyon ve folyo birlikte seçilmeli")
    request_key = str(body.request_id)
    resources = [("golf_booking", booking_id), ("golf_request", request_key),
                 ("golf_rental_item", f"{body.item_id}:{booking['tee_time']}")]
    if body.caddie_id:
        resources.append(("golf_caddie", f"{body.caddie_id}:{booking['tee_time']}"))

    async def commit(session):
        existing = await db.golf_rentals.find_one({"tenant_id": tid, "request_id": request_key}, {"_id": 0}, session=session)
        if existing:
            same_account = existing.get("reservation_id") == body.reservation_id and body.folio_id in (None, existing.get("folio_id"))
            if not same_account or (existing["booking_id"], existing["item_id"], existing["quantity"], existing.get("caddie_id")) != (
                    booking_id, body.item_id, body.quantity, body.caddie_id):
                raise HTTPException(409, "Aynı işlem numarasıyla farklı kiralama gönderildi")
            return existing
        current = await db.golf_tee_bookings.find_one({"tenant_id": tid, "id": booking_id}, session=session)
        if not current or current.get("status") not in ("confirmed", "checked_in"):
            raise HTTPException(409, "Kiralama yalnız onaylı veya giriş yapmış tee rezervasyonuna eklenir")
        account = await _rental_account(db, tid, current, body, session) if body.reservation_id else {}
        if item.get("stock") is not None:
            used = await _used_at_tee(db, tid, current["tee_time"], "item_id", body.item_id, session)
            if used + body.quantity > int(item["stock"]):
                raise HTTPException(409, f"{item['name']} bu tee saatinde yeterli değil ({used}/{item['stock']} kullanımda)")
        caddie_name = None
        if body.caddie_id:
            caddie = await db.golf_caddies.find_one({"tenant_id": tid, "id": body.caddie_id}, session=session)
            if not caddie or caddie.get("active") is False:
                raise HTTPException(404, "Caddie bulunamadı")
            if await _used_at_tee(db, tid, current["tee_time"], "caddie_id", body.caddie_id, session):
                raise HTTPException(409, "Caddie bu tee saatinde başka bir grupta")
            caddie_name = caddie["name"]
        row = {"id": str(uuid.uuid4()), "tenant_id": tid, "booking_id": booking_id, "course_id": current["course_id"],
               "tee_time": current["tee_time"], "item_id": body.item_id, "item_name": item["name"], "kind": item["kind"],
               "quantity": body.quantity, "caddie_id": body.caddie_id, "caddie_name": caddie_name,
               "unit_price": str(item["price"]), "currency": item["currency"], "vat_rate": str(item["vat_rate"]),
               **{f"amount_{k}": v for k, v in rental_amounts(item, body.quantity).items() if k != "vat_rate"},
               "reservation_id": account.get("reservation_id"), "folio_id": account.get("folio_id"),
               "status": "open", "request_id": request_key,
               "created_at": datetime.now(UTC).isoformat(), "created_by": current_user.username}
        await db.golf_rentals.insert_one(dict(row), session=session)
        row.pop("_id", None)
        return row

    return await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection="golf_locks",
                                     resources=resources, callback=commit)


@router.post("/bookings/{booking_id}/rentals/{rental_id}/cancel")
async def cancel_rental(booking_id: str, rental_id: str, current_user: User = Depends(get_current_user)) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    res = await db.golf_rentals.update_one(
        {"tenant_id": current_user.tenant_id, "id": rental_id, "booking_id": booking_id, "status": "open"},
        {"$set": {"status": "cancelled", "cancelled_at": datetime.now(UTC).isoformat(), "cancelled_by": current_user.username}})
    if not res.modified_count:
        raise HTTPException(409, "Yalnız henüz hesaba işlenmemiş kiralama iptal edilir")
    return {"ok": True}


@router.post("/bookings/{booking_id}/rentals/{rental_id}/post")
async def post_rental(booking_id: str, rental_id: str, current_user: User = Depends(get_current_user)) -> dict:
    """Write the rental to the guest folio or, for a walk-in, to an open sale."""
    require_finance(current_user)
    db = get_system_db()
    tid = current_user.tenant_id

    async def commit(session):
        rental = await db.golf_rentals.find_one({"tenant_id": tid, "id": rental_id, "booking_id": booking_id}, session=session)
        if not rental:
            raise HTTPException(404, "Kiralama bulunamadı")
        if rental["status"] == "posted":
            return {"ok": True, "replayed": True, "charge_id": rental.get("charge_id")}
        if rental["status"] != "open":
            raise HTTPException(409, "İptal edilmiş kiralama hesaba işlenemez")
        description = f"Golf kiralama: {rental['item_name']}" + (f" · {rental['caddie_name']}" if rental.get("caddie_name") else "") + f" x{rental['quantity']}"
        if rental.get("reservation_id"):
            posted = await post_source_charge(db, tid, {
                "kind": "golf_rental", "id": rental_id, "booking_id": rental["reservation_id"], "folio_id": rental["folio_id"],
                "description": description, "category": "golf", "gross": rental["amount_gross"],
                "currency": rental["currency"], "tax": rental["amount_vat"],
                "service_date": rental["tee_time"][:10],
            }, current_user.id, session=session)
            charge_id, target = posted["charge"]["id"], "folio"
        else:
            charge_id, target = await _walk_in_charge(db, tid, rental, description, current_user.username, session)
        changed = await db.golf_rentals.update_one({"tenant_id": tid, "id": rental_id, "status": "open"},
            {"$set": {"status": "posted", "charge_id": charge_id, "posted_to": target,
                      "posted_at": datetime.now(UTC).isoformat(), "posted_by": current_user.username}}, session=session)
        if changed.modified_count != 1:
            raise HTTPException(409, "Kiralama eşzamanlı değişti")
        return {"ok": True, "replayed": False, "charge_id": charge_id, "posted_to": target}

    result = await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection="golf_locks",
                                       resources=[("golf_rental", rental_id)], callback=commit)
    if not result.get("replayed"):
        from core.report_cache import invalidate_financial_report_caches

        invalidate_financial_report_caches(tid)
    return result


async def _walk_in_charge(db, tid, rental, description, actor, session):
    from core.business_date_service import stamp_open_business_date

    identity = f"golf-rental:{tid}:{rental['id']}"
    charge_id = str(uuid5(NAMESPACE_URL, identity))
    now = datetime.now(UTC).isoformat()
    charge = {"_id": identity, "id": charge_id, "tenant_id": tid, "source": "golf_rental", "source_golf_rental_id": rental["id"],
              "charge_category": "golf", "charge_type": "golf_rental", "quantity": rental["quantity"], "description": description,
              "amount": rental["amount_net"], "subtotal": rental["amount_net"], "total": rental["amount_gross"],
              "vat_amount": rental["amount_vat"], "tax_amount": 0, "tax_breakdown": {"vat": rental["amount_vat"]},
              "discount_amount": 0, "currency": rental["currency"], "voided": False, "posted_by": actor,
              "date": now, "posted_at": now}
    await stamp_open_business_date(db, tid, charge)
    await db.extra_charges.insert_one(charge, session=session)
    return charge_id, "walk_in"


# ─── Time-based green fee ───────────────────────────────────────
class PriceRuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    course_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=120)
    weekdays: list[int] = Field(default_factory=lambda: list(range(7)), min_length=1, max_length=7)
    start_time: str = "00:00"
    end_time: str = "23:59"
    date_from: date | None = None
    date_to: date | None = None
    mode: Literal["percent", "fixed"]
    value: Decimal = Field(ge=-100, le=1000000, decimal_places=2)
    priority: int = Field(default=0, ge=0, le=100)
    active: bool = True

    @field_validator("weekdays")
    @classmethod
    def _days(cls, value):
        if any(day not in range(7) for day in value):
            raise ValueError("Gün 0 (Pazartesi) ile 6 (Pazar) arasında olmalı")
        return sorted(set(value))

    @field_validator("start_time", "end_time")
    @classmethod
    def _clock(cls, value):
        return _hhmm(value)

    @model_validator(mode="after")
    def _check(self):
        if self.start_time >= self.end_time:
            raise ValueError("Bitiş saati başlangıçtan sonra olmalı")
        if self.date_from and self.date_to and self.date_to < self.date_from:
            raise ValueError("Bitiş tarihi başlangıçtan önce olamaz")
        if self.mode == "fixed" and self.value < 0:
            raise ValueError("Sabit ücret eksi olamaz")
        return self


def rule_matches(rule: dict, local_dt: datetime) -> bool:
    if rule.get("active") is False or local_dt.weekday() not in rule.get("weekdays", []):
        return False
    day = local_dt.date().isoformat()
    if rule.get("date_from") and day < rule["date_from"]:
        return False
    if rule.get("date_to") and day > rule["date_to"]:
        return False
    clock = local_dt.strftime("%H:%M")
    return rule["start_time"] <= clock < rule["end_time"] or (rule["end_time"] == "23:59" and clock == "23:59")


def pick_price_rule(rules: list[dict], local_dt: datetime) -> dict | None:
    matching = [rule for rule in rules if rule_matches(rule, local_dt)]
    if not matching:
        return None
    return sorted(matching, key=lambda rule: (-int(rule.get("priority", 0)), rule["name"], rule["id"]))[0]


def dynamic_green_fee(base, rule: dict | None) -> Decimal:
    base = money(base)
    if not rule:
        return base
    value = Decimal(str(rule["value"]))
    if rule["mode"] == "fixed":
        return money(value)
    fee = (base * (Decimal(100) + value) / Decimal(100)).quantize(Decimal(".01"))
    return money(max(fee, Decimal(0)))


async def apply_price_rules(db, tenant_id: str, course: dict, local_dt: datetime, session=None) -> dict:
    """Return the course with the green fee for this tee time.

    The member fee is a separate contract price and stays as entered.
    """
    rules = await db.golf_price_rules.find({"tenant_id": tenant_id, "course_id": course["id"], "active": True},
                                           {"_id": 0}, session=session).to_list(200)
    rule = pick_price_rule(rules, local_dt)
    if not rule:
        return course
    return {**course, "green_fee": float(dynamic_green_fee(course.get("green_fee", 0), rule)),
            "list_green_fee": course.get("green_fee", 0), "price_rule_id": rule["id"], "price_rule_name": rule["name"]}


@router.get("/price-rules")
async def list_price_rules(course_id: str | None = None, current_user: User = Depends(get_current_user)) -> dict:
    db = get_system_db()
    query = {"tenant_id": current_user.tenant_id, **({"course_id": course_id} if course_id else {})}
    rows = await db.golf_price_rules.find(query, {"_id": 0}).sort([("course_id", 1), ("priority", -1)]).to_list(500)
    return {"rules": rows}


@router.post("/price-rules", status_code=201)
async def create_price_rule(body: PriceRuleIn, current_user: User = Depends(get_current_user)) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    if not await db.golf_courses.find_one({"tenant_id": current_user.tenant_id, "id": body.course_id}, {"_id": 1}):
        raise HTTPException(404, "Saha bulunamadı")
    row = {"id": str(uuid.uuid4()), "tenant_id": current_user.tenant_id, **body.model_dump(mode="json"),
           "created_at": datetime.now(UTC).isoformat(), "created_by": current_user.username}
    await db.golf_price_rules.insert_one(dict(row))
    return _public(row)


@router.delete("/price-rules/{rule_id}")
async def delete_price_rule(rule_id: str, current_user: User = Depends(get_current_user)) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.golf_price_rules.update_one({"tenant_id": current_user.tenant_id, "id": rule_id},
                                               {"$set": {"active": False, "deactivated_at": datetime.now(UTC).isoformat()}})
    if not res.matched_count:
        raise HTTPException(404, "Fiyat kuralı bulunamadı")
    return {"ok": True}
