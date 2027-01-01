"""Public web-booking engine backed by the hotel's real PMS inventory."""

import logging
import uuid
from datetime import UTC, date, datetime
from html import escape

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core.atomic_booking import BookingConflictError, create_booking_atomic, release_booking_nights
from core.database import db
from core.development_tenant import is_development_tenant
from core.email import send_email
from core.stay_overlap import stay_overlap_filter
from core.tenant_db import get_current_tenant_id, tenant_context
from core.utils import generate_folio_number
from models.schemas import Folio, FolioType
from modules.pms_core.report_period import first_sellable_day
from security.auth_throttle import WBE_BOOKING_IP, client_ip, enforce
from security.guest_write import encrypt_guest_insert

router = APIRouter(prefix="/api/wbe", tags=["WBE Public"])
logger = logging.getLogger("routers.wbe_public")

ACTIVE_STATUSES = ["confirmed", "guaranteed", "checked_in", "pending"]
MAX_NIGHTS = 90
UNSELLABLE_ROOM_STATUSES = {"maintenance", "out_of_order", "out_of_service", "blocked"}


class RoomAvailabilityOut(BaseModel):
    room_type_id: str
    name: str
    description: str = ""
    capacity: int
    available_count: int
    price_per_night: float
    total_price: float
    currency: str = "TRY"
    image_url: str | None = None
    amenities: list[str] = Field(default_factory=list)


class WBEBookingRequest(BaseModel):
    room_type_id: str
    check_in: date
    check_out: date
    adults: int = Field(1, ge=1, le=20)
    children: int = Field(0, ge=0, le=20)
    guest_name: str = Field(min_length=2, max_length=160)
    guest_email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
    guest_phone: str = Field(min_length=5, max_length=40)
    special_requests: str | None = Field(None, max_length=1000)


class WBEBookingResponse(BaseModel):
    booking_id: str
    confirmation_number: str
    status: str
    total_price: float
    currency: str = "TRY"
    receipt_submitted: bool


async def _submit_booking_receipt(booking: dict, hotel_name: str) -> dict:
    pnr = booking["confirmation_code"]
    amount = format(booking["total_amount"], ",.2f").translate(str.maketrans(",.", ".,"))
    lines = [
        f"{hotel_name} — Ön rezervasyon talebiniz alındı.",
        f"PNR: {pnr}",
        f"Giriş: {date.fromisoformat(booking['check_in'][:10]):%d.%m.%Y}",
        f"Çıkış: {date.fromisoformat(booking['check_out'][:10]):%d.%m.%Y}",
        f"Toplam: {amount} {booking['currency']}",
    ]
    result = await send_email(
        booking["guest_email"], f"Ön rezervasyon teyidi — {pnr}",
        "".join(f"<p>{escape(line)}</p>" for line in lines),
        text="\n".join(lines), sensitive=True,
    )
    return {
        "submitted": bool(result.get("sent") and result.get("id")),
        "provider": result.get("provider"), "provider_message_id": result.get("id"),
    }


def _stay_bounds(check_in: date, check_out: date) -> tuple[str, str, int]:
    if check_in >= check_out:
        raise HTTPException(status_code=400, detail="Çıkış tarihi giriş tarihinden sonra olmalıdır.")
    return f"{check_in.isoformat()}T00:00:00", f"{check_out.isoformat()}T00:00:00", (check_out - check_in).days


async def _bookable_stay(tenant_id: str, check_in: date, check_out: date) -> tuple[str, str, int]:
    """Stays the hotel can still sell: not in the past, not endless."""
    start, end, nights = _stay_bounds(check_in, check_out)
    if check_in < await first_sellable_day(db, tenant_id):
        raise HTTPException(status_code=400, detail="Giriş tarihi geçmiş bir gün olamaz.")
    if nights > MAX_NIGHTS:
        raise HTTPException(status_code=400, detail=f"Web sayfasından en fazla {MAX_NIGHTS} gece rezervasyon yapılabilir.")
    return start, end, nights


async def _public_tenant(tenant_id: str) -> dict:
    tenant = await db.tenants.find_one({"id": tenant_id}, {"_id": 0})
    modules = (tenant or {}).get("modules") or {}
    closed = modules.get("booking_engine") is False and not is_development_tenant(tenant)
    if not tenant or closed or tenant.get("subscription_status") not in {None, "active", "trial"}:
        raise HTTPException(status_code=404, detail="Rezervasyon sayfası kullanıma açık değil.")
    return tenant


async def _booking_page_tenant(tenant_id: str):
    current = get_current_tenant_id()
    if current and current != tenant_id:
        raise HTTPException(status_code=403, detail="Yetkisiz işlem")
    tenant = await _public_tenant(tenant_id)
    with tenant_context(tenant_id):
        yield tenant


async def _sellable_rooms(tenant_id: str, room_type: str | None = None) -> list[dict]:
    query = {"tenant_id": tenant_id}
    if room_type:
        query["room_type"] = room_type
    rooms = await db.rooms.find(query, {"_id": 0}).to_list(2000)
    return [
        room for room in rooms
        if room.get("is_active") is not False
        and str(room.get("status") or "").lower() not in UNSELLABLE_ROOM_STATUSES
    ]


def _room_kind(room: dict) -> str:
    # Revenue plan keys use the same precedence as the PMS booking quote.
    return str(room.get("room_type_id") or room.get("type_id") or room.get("room_type") or room.get("type") or "").strip()


async def _revenue_settings(tenant_id: str) -> dict:
    return await db.revenue_settings.find_one({"tenant_id": tenant_id}, {"_id": 0}) or {}


async def _wbe_price(tenant_id: str, room: dict, check_in: date, check_out: date, settings: dict, fallback_currency: str):
    """Web fiyatını PMS ile aynı kaynaktan üretir.

    Oda tipi için gelir planı (gün fiyatı veya aktif BAR/taban) varsa PMS
    rezervasyon teklifi (``quote``) kullanılır; böylece web ve resepsiyon aynı
    gecelik fiyatı, en az geceyi ve tarih kısıtlarını görür. Plan yoksa odanın
    taban fiyatı kullanılır, tarih kısıtları yine uygulanır. Satılamıyorsa
    ``None`` döner.
    """
    from modules.pms_core.revenue_booking_quote import quote, restriction_violations

    kind = _room_kind(room)
    has_plan = kind in (settings.get("day_pricing") or {}) or bool(((settings.get("hurdle_rates") or {}).get(kind) or {}).get("active"))
    if has_plan:
        hotel = await db.hotel_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "currency": 1}) or {}
        currency = str(hotel.get("currency") or fallback_currency).upper()
        try:
            result = await quote(db, tenant_id, room.get("id"), check_in.isoformat(), check_out.isoformat(), currency)
        except HTTPException:
            return None
        total = float(result["total_amount"])
        nights = len(result["daily_rates"]) or 1
        return {"total": round(total, 2), "per_night": round(total / nights, 2), "currency": currency, "daily_rates": result["daily_rates"], "source": "revenue_plan"}
    violations, min_stay = restriction_violations((settings.get("restrictions") or {}).get(kind) or [], check_in, check_out)
    nights = (check_out - check_in).days
    if violations or (min_stay and nights < min_stay):
        return None
    price = float(room.get("base_price") or 0)
    if price <= 0:
        return None
    return {"total": round(price * nights, 2), "per_night": price, "currency": fallback_currency, "daily_rates": None, "source": "room_base_price"}


async def _has_conflict(tenant_id: str, room_id: str, start: str, end: str) -> bool:
    return bool(await db.bookings.count_documents({
        "tenant_id": tenant_id,
        "room_id": room_id,
        "status": {"$in": ACTIVE_STATUSES},
        **stay_overlap_filter(start, end),
    }))


@router.get("/{tenant_id}/availability", response_model=list[RoomAvailabilityOut])
async def get_availability(
    tenant_id: str, check_in: date, check_out: date, adults: int = 1, children: int = 0,
    tenant: dict = Depends(_booking_page_tenant),
):
    start, end, _nights = await _bookable_stay(tenant_id, check_in, check_out)
    if adults < 1 or children < 0 or adults + children > 20:
        raise HTTPException(status_code=400, detail="Misafir sayısı geçersiz.")
    currency = tenant.get("currency") or "TRY"
    party_size = adults + children
    grouped: dict[str, dict] = {}

    settings = await _revenue_settings(tenant_id)
    for room in await _sellable_rooms(tenant_id):
        capacity = int(room.get("capacity") or 2)
        if capacity < party_size:
            continue
        price = await _wbe_price(tenant_id, room, check_in, check_out, settings, currency)
        if price is None:
            continue
        room_type = str(room.get("room_type") or "Standart")
        entry = grouped.setdefault(room_type, {
            "room_type_id": room_type,
            "name": room.get("room_type_display_name") or room_type,
            "description": room.get("description") or "",
            "capacity": capacity,
            "available_count": 0,
            "price_per_night": price["per_night"],
            "total_price": price["total"],
            "currency": price["currency"],
            "image_url": room.get("image_url") or (room.get("images") or [None])[0],
            "amenities": room.get("amenities") or [],
        })
        entry["capacity"] = max(entry["capacity"], capacity)
        if price["total"] < entry["total_price"]:
            entry.update(price_per_night=price["per_night"], total_price=price["total"], currency=price["currency"])
        if not await _has_conflict(tenant_id, room.get("id"), start, end):
            entry["available_count"] += 1

    return [RoomAvailabilityOut(**entry) for entry in grouped.values() if entry["available_count"] > 0]


@router.post("/{tenant_id}/book", response_model=WBEBookingResponse)
async def create_booking(
    tenant_id: str, req: WBEBookingRequest, request: Request, tenant: dict = Depends(_booking_page_tenant),
):
    await enforce(WBE_BOOKING_IP, f"ip:{client_ip(request)}", "rezervasyon isteği")
    start, end, _nights = await _bookable_stay(tenant_id, req.check_in, req.check_out)
    settings = await _revenue_settings(tenant_id)
    fallback_currency = tenant.get("currency") or "TRY"
    priced = []
    for room in await _sellable_rooms(tenant_id, req.room_type_id):
        if int(room.get("capacity") or 2) < req.adults + req.children:
            continue
        price = await _wbe_price(tenant_id, room, req.check_in, req.check_out, settings, fallback_currency)
        if price is not None:
            priced.append((room, price))
    if not priced:
        raise HTTPException(status_code=404, detail="Seçilen oda tipi bu tarihlerde satışa açık değil.")

    # The guest saw the lowest price of the type; book the cheapest free room at that price.
    priced.sort(key=lambda item: item[1]["total"])
    selected = price = None
    for room, room_price in priced:
        if not await _has_conflict(tenant_id, room.get("id"), start, end):
            selected, price = room, room_price
            break
    if not selected:
        raise HTTPException(status_code=409, detail="Seçilen tarihler için müsait oda kalmadı.")

    total_price = price["total"]
    currency = price["currency"]
    guest_id = str(uuid.uuid4())
    booking_id = str(uuid.uuid4())
    confirmation = f"WEB-{datetime.now(UTC).strftime('%y%m%d')}-{booking_id[:6].upper()}"
    now = datetime.now(UTC).isoformat()
    guest_doc = encrypt_guest_insert({
        "id": guest_id,
        "tenant_id": tenant_id,
        "name": req.guest_name.strip(),
        "email": req.guest_email.strip().lower(),
        "phone": req.guest_phone.strip(),
        "created_at": now,
    })
    booking_doc = {
        "id": booking_id,
        "tenant_id": tenant_id,
        "guest_id": guest_id,
        "guest_name": req.guest_name.strip(),
        "guest_email": req.guest_email.strip().lower(),
        "guest_phone": req.guest_phone.strip(),
        "room_id": selected.get("id"),
        "room_number": selected.get("room_number") or "",
        "room_type": req.room_type_id,
        "check_in": f"{req.check_in.isoformat()}T14:00:00",
        "check_out": f"{req.check_out.isoformat()}T11:00:00",
        "adults": req.adults,
        "children": req.children,
        "guests_count": req.adults + req.children,
        "status": "pending",
        "payment_status": "pending",
        "total_amount": total_price,
        "balance": total_price,
        "daily_rates": price["daily_rates"],
        "rate_source": price["source"],
        "currency": currency,
        "channel": "web",
        "source_channel": "web_booking_engine",
        "origin": "wbe",
        "confirmation_code": confirmation,
        "special_requests": req.special_requests,
        "created_at": now,
        "updated_at": now,
    }

    await db.guests.insert_one(guest_doc)
    try:
        await create_booking_atomic(tenant_id=tenant_id, booking_doc=booking_doc)
    except BookingConflictError as exc:
        await db.guests.delete_one({"id": guest_id, "tenant_id": tenant_id})
        raise HTTPException(status_code=409, detail="Oda az önce başka bir rezervasyona ayrıldı; lütfen yeniden arayın.") from exc
    except Exception:
        await db.guests.delete_one({"id": guest_id, "tenant_id": tenant_id})
        raise

    try:
        folio = Folio(
            id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            booking_id=booking_id,
            folio_number=await generate_folio_number(tenant_id),
            folio_type=FolioType.GUEST,
            guest_id=guest_id,
        )
        await db.folios.insert_one(folio.model_dump(mode="json"))
    except Exception:
        # A public booking without a folio is not operationally usable. Release
        # the atomic room-night claim before deleting its owner record.
        await release_booking_nights(tenant_id, booking_id, reason="wbe_folio_create_failed")
        await db.bookings.delete_one({"id": booking_id, "tenant_id": tenant_id})
        await db.guests.delete_one({"id": guest_id, "tenant_id": tenant_id})
        raise

    # Once the stay and folio exist, a mail outage must not prompt a second booking.
    try:
        receipt = await _submit_booking_receipt(booking_doc, tenant.get("property_name") or "Otel")
    except Exception:
        logger.exception("WBE receipt submission failed booking=%s", booking_id)
        receipt = {"submitted": False}

    try:
        await db.audit_logs.insert_one({
            "tenant_id": tenant_id,
            "action": "wbe_booking_created",
            "target_id": booking_id,
            "details": {"confirmation": confirmation, "room_type": req.room_type_id, "receipt": receipt},
            "created_at": now,
        })
    except Exception:
        # The booking has already committed atomically. Do not ask the guest to
        # retry and create a duplicate merely because observability is degraded.
        logger.exception("WBE audit write failed tenant=%s booking=%s", tenant_id, booking_id)

    return WBEBookingResponse(
        booking_id=booking_id,
        confirmation_number=confirmation,
        receipt_submitted=receipt["submitted"],
        status="pending",
        total_price=total_price,
        currency=currency,
    )
