"""Book a verified sibling property's live rate for a guest already registered there."""

from datetime import date
from typing import Annotated

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator

from core.room_auto_assignment import UNSELLABLE_ROOM_STATUSES, find_auto_assignment_candidates, normalize_room_type
from core.tenant_db import get_system_db, tenant_context
from models.schemas import BookingCreate
from modules.pms_core.chain_access import resolve_chain_properties, tenant_id_from_document
from modules.pms_core.revenue_booking_quote import quote
from modules.reservations.services.create_reservation_service import CreateReservationService
from security.encrypted_lookup import build_guest_pii_query


class ChainBookingQuote(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    property_id: str = Field(min_length=1, max_length=128)
    guest_email: EmailStr
    room_type: str = Field(min_length=1, max_length=100)
    check_in: date
    check_out: date
    adults: Annotated[int, Field(ge=1, le=50)]
    children: Annotated[int, Field(ge=0, le=50)] = 0

    @model_validator(mode="after")
    def validate_stay(self):
        if not 1 <= (self.check_out - self.check_in).days <= 365:
            raise ValueError("Konaklama 1–365 gece olmalıdır")
        return self


class ChainBookingCreate(ChainBookingQuote):
    room_id: str = Field(min_length=1, max_length=128)
    guest_id: str = Field(min_length=1, max_length=128)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    quote_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    total_amount: float = Field(gt=0, le=365_000_000_000)


async def _booking_target(user, property_id, database):
    own, properties = await resolve_chain_properties(user, require_headquarters=True, system_db=database)
    if property_id == tenant_id_from_document(own) or not any(tenant_id_from_document(prop) == property_id for prop in properties):
        raise HTTPException(403, "Hedef tesis yetkili zincir kapsamı dışında")


async def _target_guest(database, body):
    candidates = await database.guests.find({
        "tenant_id": body.property_id, "id": {"$type": "string"},
        "archived": {"$ne": True}, "status": {"$ne": "deleted"},
        **build_guest_pii_query("email", str(body.guest_email).strip().lower()),
    }, {"_id": 0, "id": 1}).limit(2).to_list(2)
    if len(candidates) != 1:
        raise HTTPException(409, "Bu e-posta hedef tesiste tek bir etkin misafir kartıyla eşleşmeli")
    return candidates[0]["id"]


def _room_capacity(room):
    try:
        return int(room.get("capacity") or room.get("max_occupancy") or 2)
    except (ValueError, TypeError):
        return 0


async def preview_chain_booking(user, body: ChainBookingQuote):
    database = get_system_db()
    await _booking_target(user, body.property_id, database)
    guest_id = await _target_guest(database, body)
    room_options = await find_auto_assignment_candidates(
        database=database, tenant_id=body.property_id, property_id=None, room_type=body.room_type,
        check_in=body.check_in.isoformat(), check_out=body.check_out.isoformat(), align_to_nights=True,
    )
    room = next((option for option in room_options if _room_capacity(option) >= body.adults + body.children), None)
    if not room:
        raise HTTPException(409, "Hedef tesiste tüm konaklamaya uygun oda kalmadı")
    settings = await database.hotel_settings.find_one({"tenant_id": body.property_id}, {"_id": 0, "currency": 1}) or {}
    currency = settings.get("currency")
    if not isinstance(currency, str) or len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        raise HTTPException(409, "Hedef tesis için kayıtlı fiyat para birimi gerekli")
    rate = await quote(database, body.property_id, room["id"], body.check_in.isoformat(), body.check_out.isoformat(), currency)
    return {**rate, "room_number": room.get("room_number"), "guest_id": guest_id}


async def create_chain_booking(user, body: ChainBookingCreate, request: Request):
    database = get_system_db()
    await _booking_target(user, body.property_id, database)
    if await _target_guest(database, body) != body.guest_id:
        raise HTTPException(409, "Hedef tesisin misafir kartı değişti. Teklifi yenileyin.")
    room = await database.rooms.find_one({
        "tenant_id": body.property_id, "id": body.room_id, "is_active": {"$ne": False},
        "is_virtual": {"$ne": True}, "deleted_at": None,
    }, {"_id": 0, "status": 1, "room_type": 1, "capacity": 1, "max_occupancy": 1})
    if (not room or str(room.get("status") or "").strip().casefold() in UNSELLABLE_ROOM_STATUSES
            or normalize_room_type(room.get("room_type")) != normalize_room_type(body.room_type)
            or _room_capacity(room) < body.adults + body.children):
        raise HTTPException(409, "Seçili oda veya kapasite değişti. Teklifi yenileyin.")
    # The source user's authorization and the target property were verified above.
    # Strip any source-property header before reusing the ordinary booking service.
    headers = [(key, value) for key, value in request.scope["headers"] if key.lower() != b"x-property-id"]
    scoped_request = Request({**request.scope, "headers": headers})
    actor = user.model_copy(update={"tenant_id": body.property_id, "property_id": body.property_id})
    booking = BookingCreate(
        room_id=body.room_id, guest_id=body.guest_id, check_in=body.check_in.isoformat(), check_out=body.check_out.isoformat(),
        adults=body.adults, children=body.children, guests_count=body.adults + body.children,
        total_amount=body.total_amount, currency=body.currency, origin="chain_frontdesk",
        apply_revenue_pricing=True, revenue_quote_hash=body.quote_hash,
    )
    with tenant_context(body.property_id):
        created = await CreateReservationService().create(booking, actor, scoped_request)
    return {"booking_id": created["id"], "property_id": body.property_id, "total_amount": created["total_amount"], "currency": created["currency"]}
