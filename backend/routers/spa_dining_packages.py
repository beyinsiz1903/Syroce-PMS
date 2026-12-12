"""SPA & Restaurant Dining Cross-Departmental Package Scheduler.

Manages spa + dining joint packages, schedules linked resource bookings,
performs cross-departmental conflict checking, and handles room folio posting.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StringConstraints
from pymongo.errors import DuplicateKeyError

from core.booking_atomicity import with_resource_locks
from core.business_date_service import ensure_business_date_initialized
from core.department_folio import post_source_charge
from core.guest_name_utils import canonical_guest_name
from core.mice_integrity import local_instant
from core.scheduled_guest_services import timezone_for
from core.security import get_current_user
from core.tenant_currency import get_tenant_currency
from core.tenant_db import get_system_db
from domains.pms.pos_fnb.reservation_store import ensure_calendar, reserve_table
from domains.pms.pos_fnb_router.kitchen_locations import booking_room_numbers
from domains.spa.package_allowances import ApplyAllowance, ShareAllowance, allowance_view, apply_allowance, package_record, share_allowance
from domains.spa.package_tax import active_tariff, package_breakdown, tariff_key
from domains.spa.router import _check_conflict as _check_spa_conflict
from models.schemas import User
from modules.pms_core.role_permission_service import require_module_role, require_op, require_role
from security.encrypted_lookup import decrypt_booking_doc, decrypt_guest_doc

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
    folio_id: str | None = Field(None, max_length=100)
    expected_tariff_id: str | None = Field(None, max_length=100)
    charge_to_room: bool = False


class PackageTariffIn(BaseModel):
    valid_from: date
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    spa_gross: Decimal = Field(gt=0, decimal_places=2)
    spa_vat_rate: Decimal = Field(ge=0, le=100, decimal_places=2)
    dining_vat_rate: Decimal = Field(ge=0, le=100, decimal_places=2)
    reference: str = Field(min_length=10, max_length=240)


async def _post_package_to_folio(db, tenant_id, booking, actor_id, session):
    result = await post_source_charge(db, tenant_id, {
        "kind": "spa_package", "id": booking["id"], "booking_id": booking["reservation_id"],
        "description": f"Paket: {booking['package_name']}", "gross": booking["total_price"],
        "currency": booking["currency"], "folio_id": booking.get("folio_id"),
        "tax": booking["package_tax"]["vat"], "package_tax": booking["package_tax"],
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
    db = get_system_db()
    state = await db.tenant_settings.find_one({"tenant_id": current_user.tenant_id}, {"business_date": 1}) or {}
    day = state.get("business_date")
    packages = [{**package, "currency": currency,
                 "tax_tariff": await active_tariff(db, current_user.tenant_id, package, currency, day)}
                for package in DEFAULT_PACKAGES]
    role = getattr(current_user.role, "value", current_user.role)
    from core.security import _is_super_admin
    admin = _is_super_admin(current_user) or role == "admin"
    return {"packages": packages, "currency": currency, "business_date": day,
            "can_manage_tariffs": admin or role == "finance", "can_schedule": admin or role in {"front_desk", "supervisor"}}


@router.post("/packages/{package_id}/tax-tariffs", status_code=201)
async def add_package_tariff(package_id: str, payload: PackageTariffIn, current_user: User = Depends(get_current_user),
                             _role=Depends(require_role("admin", "finance")),
                             _feat=Depends(require_feature("spa", "cross_department_packages"))):
    pkg = next((row for row in DEFAULT_PACKAGES if row["id"] == package_id), None)
    if not pkg:
        raise HTTPException(404, "Paket bulunamadı")
    currency, _ = await get_tenant_currency(current_user.tenant_id)
    if payload.currency != str(currency or "TRY").upper() or len(payload.reference.strip()) < 10:
        raise HTTPException(422, "Paket para birimini ve tarifenin dayanağını kontrol edin")
    breakdown = package_breakdown(pkg["price"], payload.spa_gross, payload.spa_vat_rate, payload.dining_vat_rate)
    key = tariff_key(current_user.tenant_id, package_id, payload.currency, payload.valid_from)
    row = {**breakdown, "id": key, "tenant_id": current_user.tenant_id, "package_id": package_id,
           "currency": payload.currency, "valid_from": payload.valid_from.isoformat(),
           "reference": payload.reference.strip(), "approved_by": current_user.id,
           "created_at": datetime.now(UTC).isoformat()}
    try:
        await get_system_db().spa_package_tariffs.insert_one({"_id": key, **row})
    except DuplicateKeyError:
        raise HTTPException(409, "Bu paket, para birimi ve başlangıç tarihi için kayıtlı tarife var") from None
    return row


@router.get("/resources")
async def package_resources(current_user: User = Depends(get_current_user),
                            _perm=Depends(require_module_role("frontdesk")),
                            _feat=Depends(require_feature("spa", "cross_department_packages"))):
    db = get_system_db()
    tid = current_user.tenant_id
    active = {"tenant_id": tid, "active": {"$ne": False}}
    projection = {"_id": 0, "id": 1, "name": 1}
    outlets = await db.pos_outlets.find(
        {"tenant_id": tid, "status": {"$nin": ["deleted", "inactive"]}, "is_active": {"$ne": False}},
        {"_id": 0, "id": 1, "outlet_name": 1, "name": 1},
    ).to_list(None)
    names = {row["id"]: row.get("outlet_name") or row.get("name") for row in outlets}
    tables = await db.table_layouts.find(
        {"tenant_id": tid, "outlet_id": {"$in": list(names)}},
        {"_id": 0, "id": 1, "outlet_id": 1, "table_number": 1, "outlet_name": 1},
    ).sort("table_number", 1).to_list(None)
    for table in tables:
        table["outlet_name"] = names[table["outlet_id"]] or table.get("outlet_name")
    stays = await db.bookings.find(
        {"tenant_id": tid, "status": {"$in": ["checked_in", "in_house"]}},
        {"_id": 0, "id": 1, "room_id": 1, "room_number": 1, "guest_name": 1, "guest_id": 1, "booking_number": 1},
    ).to_list(None)
    room_numbers = await booking_room_numbers(db, tid, stays)
    guest_ids = {stay["guest_id"] for stay in stays if stay.get("guest_id")}
    profiles = await db.guests.find({"tenant_id": tid, "id": {"$in": list(guest_ids)}},
        {"_id": 0, "id": 1, "name": 1, "full_name": 1, "first_name": 1, "last_name": 1}).to_list(len(guest_ids)) if guest_ids else []
    guests = {row["id"]: canonical_guest_name(decrypt_guest_doc(row)) for row in profiles}
    stay_options = []
    for entry in stays:
        stay = decrypt_booking_doc(entry)
        stay_options.append({"id": stay["id"], "booking_number": stay.get("booking_number"),
            "guest_name": guests.get(stay.get("guest_id")) or stay.get("guest_name"),
            "room_number": room_numbers.get(stay["id"]) or stay.get("room_number")})
    return {
        "timezone": str(await timezone_for(db, tid)),
        "therapists": await db.spa_therapists.find(active, projection).sort("name", 1).to_list(None),
        "rooms": await db.spa_rooms.find(active, projection).sort("name", 1).to_list(None),
        "tables": tables,
        "stays": sorted(stay_options, key=lambda stay: str(stay.get("room_number") or "")),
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
    zone = await timezone_for(db, tenant_id)
    try:
        spa_start = local_instant(payload.starts_at, str(zone)).astimezone(UTC)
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
        "pax": 2,
        "source": "spa_package",
        "package_booking_id": booking_id,
        "starts_at": dining_start.isoformat(),
        "duration_minutes": pkg["dining_duration_minutes"],
        "res_date": dining_start.astimezone(zone).date().isoformat(),
        "res_time": dining_start.astimezone(zone).strftime("%H:%M"),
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
    if payload.folio_id and not payload.charge_to_room:
        raise HTTPException(422, "Folyo seçimi yalnız odaya yansıtmada kullanılabilir")
    if payload.charge_to_room and not payload.reservation_id:
        raise HTTPException(400, "Odaya paket satışı için rezervasyon seçilmelidir")

    await ensure_calendar(db)

    async def reserve(session):
        state = await db.tenant_settings.find_one({"tenant_id": tenant_id}, {"business_date": 1}, session=session) or {}
        tariff = await active_tariff(db, tenant_id, pkg, tenant_currency, state.get("business_date"), session)
        if payload.expected_tariff_id and (not tariff or tariff["id"] != payload.expected_tariff_id):
            raise HTTPException(409, "Paket tarifesi değişti. Güncel tarifeyi görüp satışı tekrar onaylayın")
        if tariff:
            cross_booking["package_tax"] = tariff
            spa_appt["price"] = tariff["lines"][0]["gross"]
        elif payload.charge_to_room:
            raise HTTPException(409, "Bu iş günü için spa ve restoran KDV tarifesini muhasebeden tanımlayın")
        if payload.folio_id:
            cross_booking["folio_id"] = payload.folio_id
        for collection, resource_id in ((db.spa_therapists, payload.spa_therapist_id), (db.spa_rooms, payload.spa_room_id)):
            resource = await collection.find_one({"tenant_id": tenant_id, "id": resource_id}, {"active": 1}, session=session)
            if not resource or resource.get("active") is False:
                raise HTTPException(409, "Seçilen terapist veya terapi odası kullanılamıyor")
        # Check the linked resources under the same locks used to reserve them.
        spa_err = await _check_spa_conflict(tenant_id=tenant_id, therapist_id=payload.spa_therapist_id, room_id=payload.spa_room_id, start=spa_start, end=spa_end, session=session)
        if spa_err:
            raise HTTPException(status_code=409, detail=f"SPA Kaynak Çakışması: {spa_err}")

        table = await db.table_layouts.find_one(
            {"tenant_id": tenant_id, "outlet_id": payload.dining_outlet_id, "table_number": payload.dining_table_number},
            {"id": 1}, session=session,
        )
        outlet = await db.pos_outlets.find_one({"tenant_id": tenant_id, "id": payload.dining_outlet_id},
                                              {"status": 1, "is_active": 1}, session=session)
        if not table or not table.get("id") or not outlet or outlet.get("status") in {"deleted", "inactive"} or outlet.get("is_active") is False:
            raise HTTPException(409, "Seçilen restoran veya masa kullanılamıyor")
        dining_res["table_id"] = table["id"]
        await reserve_table(db, tenant_id, dining_res, zone, session)

        posting = None
        if payload.charge_to_room:
            posting = await _post_package_to_folio(db, tenant_id, cross_booking, current_user.id, session)
            spa_appt["package_folio_charge_id"] = posting["folio_charge_id"]
            cross_booking.update(folio_charge_id=posting["folio_charge_id"], posted_folio_id=posting["folio_id"])
        await db.spa_appointments.insert_one(dict(spa_appt), session=session)
        await db.spa_dining_package_bookings.insert_one(dict(cross_booking), session=session)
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


class DiningCancellationRequest(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=240)]


@router.post("/bookings/{booking_id}/cancel-dining")
async def cancel_package_meal(booking_id: str, payload: DiningCancellationRequest,
                              current_user: User = Depends(get_current_user),
                              _perm=Depends(require_op("manage_sales")),
                              _feat=Depends(require_feature("spa", "cross_department_packages"))):
    from domains.spa.dining_cancellation import cancel_dining
    return await cancel_dining(get_system_db(), current_user, booking_id, payload.reason.strip())

@router.get("/bookings/{booking_id}/allowance")
async def get_package_allowance(booking_id: str, user: User = Depends(get_current_user),
                                _perm=Depends(require_module_role("frontdesk")),
                                _feat=Depends(require_feature("spa", "cross_department_packages"))):
    db = get_system_db()
    day = (await ensure_business_date_initialized(db, user.tenant_id))["business_date"]
    record = await package_record(db, user.tenant_id, booking_id)
    return await allowance_view(db, user.tenant_id, record, day, include_services=True)


@router.post("/bookings/{booking_id}/allowance/share")
async def share_package_allowance(booking_id: str, body: ShareAllowance, user: User = Depends(get_current_user),
                                  _perm=Depends(require_op("manage_sales")),
                                  _feat=Depends(require_feature("spa", "cross_department_packages"))):
    return await share_allowance(get_system_db(), user.tenant_id, booking_id, user.id, body)


@router.post("/bookings/{booking_id}/allowance/use")
async def use_package_allowance(booking_id: str, body: ApplyAllowance, user: User = Depends(get_current_user),
                                _perm=Depends(require_op("manage_sales")),
                                _feat=Depends(require_feature("spa", "cross_department_packages"))):
    return await apply_allowance(get_system_db(), user.tenant_id, booking_id, user.id, body)
