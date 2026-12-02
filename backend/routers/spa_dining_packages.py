"""SPA & Restaurant Dining Cross-Departmental Package Scheduler.

Manages spa + dining joint packages, schedules linked resource bookings,
performs cross-departmental conflict checking, and handles room folio posting.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core.booking_atomicity import with_resource_locks
from core.department_folio import post_source_charge
from core.security import get_current_user
from core.tenant_currency import get_tenant_currency
from core.tenant_db import get_system_db
from domains.spa.router import _check_conflict as _check_spa_conflict
from models.schemas import User
from modules.pms_core.role_permission_service import require_module_role, require_op

router = APIRouter(prefix="/api/spa-dining", tags=["SPA & Dining Scheduler"])

DEFAULT_PACKAGES = [
    {
        "id": "pkg_zen_dine",
        "name": "Zen & Dine Paketi",
        "spa_service_id": "massage_swedish",
        "spa_service_name": "İsveç Masajı 60dk",
        "spa_duration_minutes": 60,
        "dining_duration_minutes": 120,
        "gap_minutes": 30,
        "price": 3200.0,
        "description": "60 dakikalık İsveç masajı ve ardından restoranımızda gurme akşam yemeği.",
    },
    {
        "id": "pkg_royal_treatment",
        "name": "Royal Treatment Paketi",
        "spa_service_id": "massage_deep_tissue",
        "spa_service_name": "Derin Doku Masajı 90dk",
        "spa_duration_minutes": 90,
        "dining_duration_minutes": 120,
        "gap_minutes": 30,
        "price": 4000.0,
        "description": "90 dakikalık derin doku masajı ve ardından restoranımızda gurme akşam yemeği.",
    },
]


class PackageBookingRequest(BaseModel):
    package_id: str = Field(..., min_length=1, max_length=100)
    spa_therapist_id: str = Field(..., min_length=1, max_length=100)
    spa_room_id: str = Field(..., min_length=1, max_length=100)
    dining_outlet_id: str = Field(..., min_length=1, max_length=100)
    dining_table_number: str = Field(..., min_length=1, max_length=50)
    starts_at: str = Field(..., min_length=1, max_length=50)  # ISO 8601
    guest_name: str = Field(..., min_length=1, max_length=200)
    guest_phone: str | None = Field(None, max_length=50)
    reservation_id: str | None = Field(None, max_length=100)  # hotel booking reference
    charge_to_room: bool = False


async def _check_dining_conflict(tenant_id: str, outlet_id: str, table_number: str, start: datetime, end: datetime, session=None) -> str | None:
    db = get_system_db()
    table = await db.table_layouts.find_one({"table_number": table_number, "outlet_id": outlet_id, "tenant_id": tenant_id}, session=session)
    if not table:
        return "Masa bulunamadı"

    async for res in db.table_reservations.find({"tenant_id": tenant_id, "outlet_id": outlet_id, "table_number": table_number, "status": "confirmed"}, session=session):
        try:
            res_time = datetime.fromisoformat(res["reservation_time"].replace("Z", "+00:00"))
            res_end = res_time + timedelta(hours=2)  # Assume 2 hours dining reservation hold
            if res_time < end and res_end > start:
                return f"Masa çakışması: {res.get('guest_name')} (Saat: {res.get('reservation_time')})"
        except Exception:
            if res["reservation_time"] == start.isoformat():
                return "Masa çakışması (birebir eşleşme)"
    return None


async def _post_package_to_folio(db, tenant_id, booking, actor_id, session):
    result = await post_source_charge(db, tenant_id, {
        "kind": "spa_package", "id": booking["id"], "booking_id": booking["reservation_id"],
        "description": f"Paket: {booking['package_name']}", "gross": booking["total_price"],
        "currency": booking["currency"],
    }, actor_id, session=session)
    charge = result["charge"]
    posting = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "reservation_id": booking.get("reservation_id"),
        "folio_id": charge["folio_id"],
        "folio_charge_id": charge["id"],
        "transaction_code": "PKG",
        "description": f"Paket: {booking.get('package_name')}",
        "amount": charge["total"],
        "currency": str(booking.get("currency") or "TRY").upper(),
        "posting_type": "CHARGE",
        "posted_at": datetime.now(UTC).isoformat(),
        "source": "spa_dining_package_module",
        "reference": booking.get("id"),
        "dedup_key": f"spa_dining_package:{booking.get('id')}",
    }
    await db.folio_postings.insert_one(posting, session=session)
    return posting


async def _publish_package_posting(tenant_id, posting):
    # Best-effort Xchange publish
    try:
        from integrations.xchange.bus import bus
        from integrations.xchange.schemas import MessageType

        await bus.publish(
            tenant_id=tenant_id,
            message_type=MessageType.POSTING_CHARGE,
            payload={
                "posting_id": posting["id"],
                "reservation_id": posting["reservation_id"],
                "folio_id": posting["folio_id"],
                "posting_type": "CHARGE",
                "transaction_code": "PKG",
                "description": posting["description"],
                "amount": posting["amount"],
                "currency": posting["currency"],
                "posted_at": posting["posted_at"],
            },
        )
    except Exception:
        pass


from core.entitlements.enforcement import require_feature


@router.get("/packages")
async def list_packages(current_user: User = Depends(get_current_user), _feat=Depends(require_feature("spa", "cross_department_packages"))) -> dict:
    """Returns available SPA & Dining packages."""
    currency, _ = await get_tenant_currency(current_user.tenant_id)
    currency = str(currency or "TRY").upper()
    return {"packages": [{**package, "currency": currency} for package in DEFAULT_PACKAGES], "currency": currency}


@router.get("/resources")
async def package_resources(current_user: User = Depends(get_current_user),
                            _perm=Depends(require_module_role("frontdesk")),
                            _feat=Depends(require_feature("spa", "cross_department_packages"))):
    from core.scheduled_guest_services import timezone_for

    db = get_system_db()
    tid = current_user.tenant_id
    active = {"tenant_id": tid, "active": {"$ne": False}}
    projection = {"_id": 0, "id": 1, "name": 1}
    return {
        "timezone": str(await timezone_for(db, tid)),
        "therapists": await db.spa_therapists.find(active, projection).sort("name", 1).to_list(None),
        "rooms": await db.spa_rooms.find(active, projection).sort("name", 1).to_list(None),
        "tables": await db.table_layouts.find({"tenant_id": tid}, {"_id": 0, "outlet_id": 1, "table_number": 1}).sort("table_number", 1).to_list(None),
        "stays": await db.bookings.find({"tenant_id": tid, "status": {"$in": ["checked_in", "in_house"]}},
            {"_id": 0, "id": 1, "room_number": 1, "booking_number": 1}).sort("room_number", 1).to_list(None),
    }


@router.get("/bookings")
async def list_package_bookings(
    guest_name: str | None = Query(None),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
    _feat=Depends(require_feature("spa", "cross_department_packages")),
) -> dict:
    """List cross-departmental spa/dining bookings."""
    db = get_system_db()
    q = {"tenant_id": current_user.tenant_id}
    if guest_name:
        q["guest_name"] = guest_name

    bookings = await db.spa_dining_package_bookings.find(q, {"_id": 0}).sort("created_at", -1).to_list(500)
    tenant_currency, _ = await get_tenant_currency(current_user.tenant_id)
    tenant_currency = str(tenant_currency or "TRY").upper()
    for booking in bookings:
        booking["currency"] = str(booking.get("currency") or tenant_currency).upper()
    return {"bookings": bookings, "currency": tenant_currency}


@router.post("/bookings")
async def create_package_booking(
    payload: PackageBookingRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
    _feat=Depends(require_feature("spa", "cross_department_packages")),
):
    """Atomic cross-booking for SPA & Restoran table package."""
    db = get_system_db()
    tenant_id = current_user.tenant_id
    tenant_currency, _ = await get_tenant_currency(tenant_id)
    tenant_currency = str(tenant_currency or "TRY").upper()

    # 1. Resolve package
    pkg = next((p for p in DEFAULT_PACKAGES if p["id"] == payload.package_id), None)
    if not pkg:
        raise HTTPException(status_code=404, detail="Paket bulunamadı")

    # 2. Parse times
    try:
        spa_start = datetime.fromisoformat(payload.starts_at.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail="Geçersiz başlangıç zamanı formatı (ISO 8601 gerekli)")

    spa_end = spa_start + timedelta(minutes=pkg["spa_duration_minutes"])
    dining_start = spa_end + timedelta(minutes=pkg["gap_minutes"])
    dining_end = dining_start + timedelta(minutes=pkg["dining_duration_minutes"])

    booking_id = str(uuid.uuid4())
    spa_appt_id = str(uuid.uuid4())
    dining_res_id = str(uuid.uuid4())

    # Create Spa Appointment
    spa_appt = {
        "id": spa_appt_id,
        "tenant_id": tenant_id,
        "package_booking_id": booking_id,
        "service_id": pkg["spa_service_id"],
        "service_name": pkg["spa_service_name"],
        "therapist_id": payload.spa_therapist_id,
        "room_id": payload.spa_room_id,
        "guest_name": payload.guest_name,
        "guest_phone": payload.guest_phone,
        "starts_at": spa_start.isoformat(),
        "ends_at": spa_end.isoformat(),
        "price": float(pkg["price"] * 0.6),  # Attribution 60%
        "currency": tenant_currency,
        "status": "scheduled",
        "reservation_id": payload.reservation_id,
        "charge_to_room": payload.charge_to_room,
        "created_at": datetime.now(UTC).isoformat(),
    }

    # Create Dining Reservation
    dining_res = {
        "id": dining_res_id,
        "tenant_id": tenant_id,
        "outlet_id": payload.dining_outlet_id,
        "table_number": payload.dining_table_number,
        "guest_name": payload.guest_name,
        "party_size": 2,
        "reservation_time": dining_start.isoformat(),
        "status": "confirmed",
        "created_by": current_user.id,
        "created_at": datetime.now(UTC).isoformat(),
    }

    # Create linked Cross-Booking
    cross_booking = {
        "id": booking_id,
        "tenant_id": tenant_id,
        "package_id": payload.package_id,
        "package_name": pkg["name"],
        "spa_appointment_id": spa_appt_id,
        "dining_reservation_id": dining_res_id,
        "spa_start": spa_start.isoformat(),
        "dining_start": dining_start.isoformat(),
        "status": "confirmed",
        "total_price": pkg["price"],
        "currency": tenant_currency,
        "guest_name": payload.guest_name,
        "guest_phone": payload.guest_phone,
        "reservation_id": payload.reservation_id,
        "charge_to_room": payload.charge_to_room,
        "created_at": datetime.now(UTC).isoformat(),
    }
    if payload.charge_to_room and not payload.reservation_id:
        raise HTTPException(400, "Odaya paket satışı için rezervasyon seçilmelidir")

    await db.spa_locks.create_index([("tenant_id", 1), ("kind", 1), ("resource_id", 1)], unique=True, name="uniq_spa_lock")

    async def reserve(session):
        for collection, resource_id in ((db.spa_therapists, payload.spa_therapist_id), (db.spa_rooms, payload.spa_room_id)):
            resource = await collection.find_one({"tenant_id": tenant_id, "id": resource_id}, {"active": 1}, session=session)
            if not resource or resource.get("active") is False:
                raise HTTPException(409, "Seçilen terapist veya terapi odası kullanılamıyor")
        # Check the linked resources under the same locks used to reserve them.
        spa_err = await _check_spa_conflict(tenant_id=tenant_id, therapist_id=payload.spa_therapist_id, room_id=payload.spa_room_id, start=spa_start, end=spa_end, session=session)
        if spa_err:
            raise HTTPException(status_code=409, detail=f"SPA Kaynak Çakışması: {spa_err}")

        # b) Dining table conflict
        dining_err = await _check_dining_conflict(tenant_id=tenant_id, outlet_id=payload.dining_outlet_id, table_number=payload.dining_table_number, start=dining_start, end=dining_end, session=session)
        if dining_err:
            raise HTTPException(status_code=409, detail=f"Restoran Masa Çakışması: {dining_err}")

        posting = None
        if payload.charge_to_room:
            posting = await _post_package_to_folio(db, tenant_id, cross_booking, current_user.id, session)
            spa_appt["package_folio_charge_id"] = posting["folio_charge_id"]
        await db.spa_appointments.insert_one(dict(spa_appt), session=session)
        await db.table_reservations.insert_one(dict(dining_res), session=session)
        await db.spa_dining_package_bookings.insert_one(dict(cross_booking), session=session)
        # Set table layout status to reserved
        await db.table_layouts.update_one(
            {"table_number": payload.dining_table_number, "outlet_id": payload.dining_outlet_id, "tenant_id": tenant_id}, {"$set": {"status": "reserved", "reserved_for": payload.guest_name}}, session=session
        )

        return posting

    posting = await with_resource_locks(client=db.client, db=db, tenant_id=tenant_id, locks_collection="spa_locks",
        resources=[("therapist", payload.spa_therapist_id), ("room", payload.spa_room_id),
                   ("table", f"{payload.dining_outlet_id}:{payload.dining_table_number}"), ("booking", payload.reservation_id)],
        callback=reserve)
    if posting:
        await _publish_package_posting(tenant_id, posting)

    return {
        "success": True,
        "booking_id": booking_id,
        "spa_appointment_id": spa_appt_id,
        "dining_reservation_id": dining_res_id,
        "spa_time": f"{spa_start.isoformat()} -> {spa_end.isoformat()}",
        "dining_time": f"{dining_start.isoformat()} -> {dining_end.isoformat()}",
    }
