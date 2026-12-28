"""Spa & Wellness — services, therapists, treatment rooms, scheduling.

Goes well beyond the original 6-treatment template:
* Service catalog (categorized, taxable, commissionable)
* Therapist roster with specialties + working hours
* Treatment rooms with type/equipment
* Conflict-checked appointment scheduling (therapist AND room)
* Guest treatment history
* Charge-to-folio integration (writes a posting record + raises
  Xchange POSTING_CHARGE event so SAP/finance partners stay in sync)
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import AwareDatetime, BaseModel, Field

from cache_manager import cache as _cache
from cache_manager import cached as _cached
from core.booking_atomicity import (
    is_replica_set_unavailable,
    standalone_fallback_allowed,
    with_resource_locks,
)
from core.entitlements.enforcement import get_tenant_limit, require_feature
from core.entitlements.quota import QuotaExceededException, release_quota, reserve_quota
from core.security import get_current_user
from core.spa_mice_authz import require_catalog, require_finance, require_spa_ops
from core.tenant_db import get_system_db
from domains.spa.finance import router as finance_router
from models.schemas import User
from modules.pms_core.report_period import day_bounds, hotel_zone, instant_between, instant_value, parse_day
from shared_kernel.idempotency import (
    claim_idempotency,
    complete_idempotency,
    get_idempotency_key,
    release_idempotency,
)

router = APIRouter(prefix="/api/spa", tags=["spa"])

# ── One-time index bootstrap ────────────────────────────────────
_indexes_ready = False

# The parent router retains the canonical /api/spa prefix and authentication.
from domains.spa.health_forms import router as health_forms_router
from domains.spa.memberships import router as memberships_router
from domains.spa.retail import router as retail_router

router.include_router(finance_router)
router.include_router(memberships_router)
router.include_router(retail_router)
router.include_router(health_forms_router)


async def _ensure_indexes() -> None:
    global _indexes_ready
    if _indexes_ready:
        return
    db = get_system_db()
    try:
        await db.spa_appointments.create_index([("tenant_id", 1), ("therapist_id", 1), ("starts_at", 1)], name="spa_appt_therapist_time")
        await db.spa_appointments.create_index([("tenant_id", 1), ("room_id", 1), ("starts_at", 1)], name="spa_appt_room_time")
        await db.spa_appointments.create_index([("tenant_id", 1), ("guest_id", 1), ("starts_at", -1)], name="spa_appt_guest_time")
        await db.spa_appointments.create_index([("tenant_id", 1), ("status", 1), ("starts_at", 1)], name="spa_appt_status_time")
        await db.spa_services.create_index([("tenant_id", 1), ("category", 1)])
        await db.spa_therapists.create_index([("tenant_id", 1), ("active", 1)])
        await db.spa_rooms.create_index([("tenant_id", 1), ("active", 1)])
        await db.spa_locks.create_index([("tenant_id", 1), ("kind", 1), ("resource_id", 1)], unique=True, name="uniq_spa_lock")
        _indexes_ready = True
    except Exception as exc:  # noqa: BLE001
        import logging

        logging.getLogger("spa").warning("Index creation deferred: %s", exc)


# ── Catalog: Services ────────────────────────────────────────────
class ServiceIn(BaseModel):
    name: str
    category: str = "massage"  # massage / facial / body / hydro / nail / hair
    duration_minutes: int = Field(60, ge=10, le=480)
    price: float = Field(0, ge=0, le=1e9, allow_inf_nan=False)
    currency: str = "TRY"
    # Displayed SPA price is VAT-inclusive. None is unknown, never zero tax.
    tax_rate: float | None = Field(None, ge=0, le=1)
    description: str | None = None
    requires_room_type: str | None = None  # e.g. "wet_room"
    commission_rate: float = Field(0, ge=0, le=1)
    active: bool = True


def _invalidate_spa_services_cache(tenant_id: str) -> None:
    _cache.safe_invalidate(tenant_id, "spa_services")


# rbac-allow: cache-rbac — operasyonel servis listesi tüm rolelere açık (HK temizlik, FO upsell)
@router.get("/services")
@_cached(ttl=30, key_prefix="spa_services")
async def list_services(current_user: User = Depends(get_current_user)) -> dict:
    await _ensure_indexes()
    db = get_system_db()
    cur = db.spa_services.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("category", 1)
    items = [doc async for doc in cur]
    if not items:
        # Seed a sensible default catalog so demos have content immediately.
        # Seeding is a write — gate it on catalog role to keep RBAC honest.
        try:
            require_catalog(current_user)
        except HTTPException:
            return {"services": []}
        items = await _seed_default_catalog(current_user.tenant_id)
    return {"services": items}


async def _seed_default_catalog(tenant_id: str) -> list[dict]:
    db = get_system_db()
    seeds = [
        ("İsveç Masajı 60dk", "massage", 60, 1500),
        ("Derin Doku Masajı 90dk", "massage", 90, 2200),
        ("Sıcak Taş Terapisi", "massage", 75, 2000),
        ("Çiftler Masajı 90dk", "massage", 90, 3600),
        ("Hidratasyon Yüz Bakımı", "facial", 60, 1700),
        ("Anti-aging Yüz Bakımı", "facial", 75, 2300),
        ("Vücut Peelingi & Maske", "body", 75, 1900),
        ("Aromaterapi Banyo", "hydro", 45, 1100),
    ]
    docs = []
    for name, cat, dur, price in seeds:
        docs.append(
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tenant_id,
                "name": name,
                "category": cat,
                "duration_minutes": dur,
                "price": price,
                "currency": "TRY",
                "description": None,
                "requires_room_type": None,
                "commission_rate": 0.10,
                "active": True,
                "created_at": datetime.now(UTC).isoformat(),
            }
        )
    await db.spa_services.insert_many(docs)
    for d in docs:
        d.pop("_id", None)
    return docs


@router.post("/services")
async def create_service(
    body: ServiceIn,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        **body.model_dump(),
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.spa_services.insert_one(doc)
    doc.pop("_id", None)
    _invalidate_spa_services_cache(current_user.tenant_id)
    return doc


@router.put("/services/{service_id}")
async def update_service(
    service_id: str,
    body: ServiceIn,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.spa_services.update_one(
        {"id": service_id, "tenant_id": current_user.tenant_id},
        {"$set": {**body.model_dump(), "updated_at": datetime.now(UTC).isoformat()}},
    )
    if not res.matched_count:
        raise HTTPException(404, "Hizmet bulunamadı")
    _invalidate_spa_services_cache(current_user.tenant_id)
    return {"ok": True}


@router.delete("/services/{service_id}")
async def delete_service(
    service_id: str,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.spa_services.delete_one({"id": service_id, "tenant_id": current_user.tenant_id})
    if not res.deleted_count:
        raise HTTPException(404, "Hizmet bulunamadı")
    _invalidate_spa_services_cache(current_user.tenant_id)
    return {"ok": True}


# ── Therapists ──────────────────────────────────────────────────
class TherapistIn(BaseModel):
    name: str
    specialties: list[str] = Field(default_factory=list)  # service categories
    phone: str | None = None
    email: str | None = None
    working_days: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5, 6, 7])  # ISO 1=Mon
    work_start: str = "09:00"  # HH:MM
    work_end: str = "21:00"
    color: str = "#8b5cf6"
    active: bool = True


@router.get("/therapists")
async def list_therapists(current_user: User = Depends(get_current_user)) -> dict:
    db = get_system_db()
    cur = db.spa_therapists.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("name", 1)
    return {"therapists": [doc async for doc in cur]}


@router.post("/therapists")
async def create_therapist(
    request: Request,
    body: TherapistIn,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()

    idem_key = get_idempotency_key(request)
    lock_id = None
    if idem_key:
        claim = await claim_idempotency(
            db,
            tenant_id=current_user.tenant_id,
            scope="spa_therapist_create",
            idempotency_key=idem_key,
        )
        if claim["status"] == "replay":
            return claim["response"]
        elif claim["status"] == "in_flight":
            raise HTTPException(409, "Aynı Idempotency-Key ile başka bir istek işleniyor")
        lock_id = claim["lock_id"]

    try:
        limit = await get_tenant_limit(current_user.tenant_id, "spa", "therapists")
        therapist_id = str(uuid.uuid4())

        if limit is not None:
            try:
                await reserve_quota(current_user.tenant_id, "spa", "therapists", therapist_id, limit)
            except QuotaExceededException:
                raise HTTPException(status_code=403, detail="Maksimum terapist limitine ulaştınız. Lütfen paketinizi yükseltin.")

        doc = {
            "id": therapist_id,
            "tenant_id": current_user.tenant_id,
            **body.model_dump(),
            "created_at": datetime.now(UTC).isoformat(),
        }
        try:
            await db.spa_therapists.insert_one(doc)
        except Exception:
            if limit is not None:
                await release_quota(current_user.tenant_id, "spa", "therapists", therapist_id)
            raise
        doc.pop("_id", None)

        if lock_id:
            await complete_idempotency(db, lock_id, doc)

        return doc
    except Exception:
        if lock_id:
            await release_idempotency(db, lock_id)
        raise


@router.put("/therapists/{therapist_id}")
async def update_therapist(
    therapist_id: str,
    body: TherapistIn,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.spa_therapists.update_one(
        {"id": therapist_id, "tenant_id": current_user.tenant_id},
        {"$set": body.model_dump()},
    )
    if not res.matched_count:
        raise HTTPException(404, "Terapist bulunamadı")
    return {"ok": True}


@router.delete("/therapists/{therapist_id}")
async def delete_therapist(
    therapist_id: str,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.spa_therapists.delete_one({"id": therapist_id, "tenant_id": current_user.tenant_id})
    if res.deleted_count == 1:
        await release_quota(current_user.tenant_id, "spa", "therapists", therapist_id)
    return {"ok": True}


# ── Treatment rooms ─────────────────────────────────────────────
class TreatmentRoomIn(BaseModel):
    name: str
    room_type: str = "standard"  # standard / couples / wet_room / hammam / sauna
    capacity: int = Field(1, ge=1)
    equipment: list[str] = Field(default_factory=list)
    active: bool = True


@router.get("/rooms")
async def list_rooms(current_user: User = Depends(get_current_user)) -> dict:
    db = get_system_db()
    cur = db.spa_rooms.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("name", 1)
    return {"rooms": [doc async for doc in cur]}


@router.post("/rooms")
async def create_room(
    request: Request,
    body: TreatmentRoomIn,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()

    idem_key = get_idempotency_key(request)
    lock_id = None
    if idem_key:
        claim = await claim_idempotency(
            db,
            tenant_id=current_user.tenant_id,
            scope="spa_room_create",
            idempotency_key=idem_key,
        )
        if claim["status"] == "replay":
            return claim["response"]
        elif claim["status"] == "in_flight":
            raise HTTPException(409, "Aynı Idempotency-Key ile başka bir istek işleniyor")
        lock_id = claim["lock_id"]

    try:
        limit = await get_tenant_limit(current_user.tenant_id, "spa", "rooms")
        room_id = str(uuid.uuid4())

        if limit is not None:
            try:
                await reserve_quota(current_user.tenant_id, "spa", "rooms", room_id, limit)
            except QuotaExceededException:
                raise HTTPException(status_code=403, detail="Maksimum oda limitine ulaştınız. Lütfen paketinizi yükseltin.")

        doc = {
            "id": room_id,
            "tenant_id": current_user.tenant_id,
            **body.model_dump(),
            "created_at": datetime.now(UTC).isoformat(),
        }
        try:
            await db.spa_rooms.insert_one(doc)
        except Exception:
            if limit is not None:
                await release_quota(current_user.tenant_id, "spa", "rooms", room_id)
            raise
        doc.pop("_id", None)

        if lock_id:
            await complete_idempotency(db, lock_id, doc)

        return doc
    except Exception:
        if lock_id:
            await release_idempotency(db, lock_id)
        raise


@router.put("/rooms/{room_id}")
async def update_room(
    room_id: str,
    body: TreatmentRoomIn,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.spa_rooms.update_one(
        {"id": room_id, "tenant_id": current_user.tenant_id},
        {"$set": body.model_dump()},
    )
    if not res.matched_count:
        raise HTTPException(404, "Oda bulunamadı")
    return {"ok": True}


@router.delete("/rooms/{room_id}")
async def delete_room(
    room_id: str,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.spa_rooms.delete_one({"id": room_id, "tenant_id": current_user.tenant_id})
    if res.deleted_count == 1:
        await release_quota(current_user.tenant_id, "spa", "rooms", room_id)
    return {"ok": True}


# ── Appointments ────────────────────────────────────────────────
class AppointmentIn(BaseModel):
    service_id: str
    therapist_id: str | None = None  # optional → "first available"
    room_id: str | None = None  # optional → "first available"
    starts_at: datetime
    guest_id: str | None = None
    guest_name: str
    guest_phone: str | None = None
    reservation_id: str | None = None  # link to PMS reservation
    folio_id: str | None = None  # explicit target when the reservation has multiple windows
    notes: str | None = None
    charge_to_room: bool = False
    price_override: float | None = Field(None, ge=0, le=1e9, allow_inf_nan=False)


def _overlap(start_a: datetime, end_a: datetime, start_b: datetime, end_b: datetime) -> bool:
    return start_a < end_b and start_b < end_a


def _appointment_overlap(start: datetime, end: datetime) -> dict:
    start_value = {"$convert": {"input": "$starts_at", "to": "date", "onError": None, "onNull": None}}
    end_value = {"$convert": {"input": "$ends_at", "to": "date", "onError": None, "onNull": None}}
    # Keep the indexable upper bound broad enough for stored ISO offsets.
    latest_text = (end.astimezone(UTC) + timedelta(hours=14)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"$and": [
        {"$or": [{"starts_at": {"$lt": end}}, {"starts_at": {"$lt": latest_text}}]},
        {"$expr": {"$and": [
            {"$ne": [start_value, None]}, {"$lt": [start_value, end]}, {"$gt": [end_value, start]},
        ]}},
    ]}


async def _check_conflict(tenant_id: str, *, therapist_id: str | None, room_id: str | None, start: datetime, end: datetime, exclude_id: str | None = None, session=None) -> str | None:
    resources = [{"therapist_id": therapist_id}] if therapist_id else []
    if room_id:
        resources.append({"room_id": room_id})
    if not resources:
        return None
    db = get_system_db()
    q: dict[str, Any] = {
        "tenant_id": tenant_id,
        "status": {"$in": ["scheduled", "in_progress"]},
        "$or": resources,
        **_appointment_overlap(start, end),
    }
    if exclude_id:
        q["id"] = {"$ne": exclude_id}
    async for doc in db.spa_appointments.find(q, session=session):
        if therapist_id and doc.get("therapist_id") == therapist_id:
            return f"Terapist çakışması: {doc.get('guest_name')}"
        if room_id and doc.get("room_id") == room_id:
            return f"Oda çakışması: {doc.get('guest_name')}"
    return None


@router.get("/appointments")
async def list_appointments(
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    therapist_id: str | None = Query(None),
    status: str | None = Query(None),
    current_user: User = Depends(get_current_user),
    date: str | None = None,
) -> dict:
    db = get_system_db()
    q: dict[str, Any] = {"tenant_id": current_user.tenant_id}
    if therapist_id:
        q["therapist_id"] = therapist_id
    if status:
        q["status"] = status
    if date:
        zone = await hotel_zone(db, current_user.tenant_id)
        day = parse_day(date, "date")
        lower, upper = day_bounds(day, day, zone)
        q.update(instant_between("starts_at", lower, upper))
    elif date_from or date_to:
        rng: dict[str, Any] = {}
        if date_from:
            rng["$gte"] = date_from
        if date_to:
            rng["$lte"] = date_to
        q["starts_at"] = rng
    cur = db.spa_appointments.find(q, {"_id": 0, "finance_pending": 0}).sort("starts_at", 1).limit(500)
    return {"appointments": [doc async for doc in cur]}


# A guest who walks in is often recorded while the treatment has already begun.
_PAST_START_GRACE = timedelta(minutes=60)


def _ensure_not_past(start: datetime) -> None:
    if start < datetime.now(UTC) - _PAST_START_GRACE:
        raise HTTPException(422, "Randevu saati geçmişte olamaz. Tarih ve saati kontrol edin.")


@router.post("/appointments")
async def create_appointment(
    body: AppointmentIn,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_spa_ops(current_user)
    await _ensure_indexes()
    db = get_system_db()
    tenant_id = current_user.tenant_id

    service = await db.spa_services.find_one({"id": body.service_id, "tenant_id": tenant_id})
    if not service:
        raise HTTPException(404, "Hizmet bulunamadı")
    if service.get('tax_rate') is None:
        raise HTTPException(409, 'Randevu oluşturmadan önce hizmetin KDV oranını tanımlayın; geçmiş randevuların vergisi tahmin edilmez')
    if body.charge_to_room:
        if not body.reservation_id:
            raise HTTPException(422, 'Odaya aktarım için otel rezervasyonu gerekli')
        booking = await db.bookings.find_one({'tenant_id': tenant_id, 'id': body.reservation_id}, {'_id': 0})
        if not booking:
            raise HTTPException(404, 'Bağlı otel rezervasyonu bulunamadı')
        if booking.get('status') not in {'confirmed', 'guaranteed', 'checked_in', 'in_house'}:
            raise HTTPException(409, 'Bu konaklamaya SPA randevusu bağlanamaz')
        if str(service.get('currency') or 'TRY').upper() != str(booking.get('currency') or 'TRY').upper():
            raise HTTPException(409, 'SPA hizmeti ve rezervasyon para birimi farklı')

    starts = body.starts_at if body.starts_at.tzinfo else body.starts_at.replace(tzinfo=UTC)
    _ensure_not_past(starts)
    ends = starts + timedelta(minutes=service["duration_minutes"])

    therapist_id = body.therapist_id
    room_id = body.room_id
    zone = await hotel_zone(db, tenant_id)

    if therapist_id:
        therapist = await db.spa_therapists.find_one({"id": therapist_id, "tenant_id": tenant_id, "active": {"$ne": False}})
        if not therapist:
            raise HTTPException(422, "Aktif bir terapist seçin.")
        if not _on_shift(therapist, starts, ends, zone):
            raise _off_shift_error(therapist)

    # ── Auto-pick (best-effort outside the lock; final check is atomic) ──
    if not therapist_id:
        async for t in db.spa_therapists.find({"tenant_id": tenant_id, "active": True}):
            if not _on_shift(t, starts, ends, zone):
                continue
            if service["category"] in (t.get("specialties") or []) or not t.get("specialties"):
                if not await _check_conflict(tenant_id, therapist_id=t["id"], room_id=None, start=starts, end=ends):
                    therapist_id = t["id"]
                    break
        if not therapist_id:
            raise HTTPException(409, "Uygun terapist bulunamadı. Başka bir saat seçin.")
    if not room_id:
        req_type = service.get("requires_room_type")
        async for r in db.spa_rooms.find({"tenant_id": tenant_id, "active": True}):
            if req_type and r.get("room_type") != req_type:
                continue
            if not await _check_conflict(tenant_id, therapist_id=None, room_id=r["id"], start=starts, end=ends):
                room_id = r["id"]
                break
        if not room_id:
            raise HTTPException(409, "Uygun oda bulunamadı. Başka bir saat seçin.")

    appt = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "service_id": body.service_id,
        "service_name": service["name"],
        "service_category": service["category"],
        "therapist_id": therapist_id,
        "room_id": room_id,
        "starts_at": starts.isoformat(),
        "ends_at": ends.isoformat(),
        "duration_minutes": service["duration_minutes"],
        "price": body.price_override if body.price_override is not None else service["price"],
        "currency": service.get("currency", "TRY"),
        "tax_rate": service.get("tax_rate"),
        "guest_id": body.guest_id,
        "guest_name": body.guest_name,
        "guest_phone": body.guest_phone,
        "reservation_id": body.reservation_id,
        "folio_id": body.folio_id,
        "notes": body.notes,
        "charge_to_room": body.charge_to_room,
        "status": "scheduled",
        "created_at": datetime.now(UTC).isoformat(),
        "created_by": current_user.username,
    }

    # ── Atomic conflict re-check + insert under per-resource locks ──
    async def _do_insert(session) -> dict:
        conflict = await _check_conflict(
            tenant_id,
            therapist_id=therapist_id,
            room_id=room_id,
            start=starts,
            end=ends,
            session=session,
        )
        if conflict:
            raise HTTPException(409, conflict)
        await db.spa_appointments.insert_one(appt, session=session)
        return appt

    try:
        await with_resource_locks(
            client=db.client,
            db=db,
            tenant_id=tenant_id,
            locks_collection="spa_locks",
            resources=[("therapist", therapist_id), ("room", room_id)],
            callback=_do_insert,
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        if not is_replica_set_unavailable(exc):
            raise
        if not standalone_fallback_allowed():
            # Production-safe default: refuse rather than risk a race.
            raise HTTPException(
                status_code=503,
                detail=("Rezervasyon servisi şu anda atomik garanti sağlayamıyor (Mongo replica set gerekli)."),
            )
        # Dev opt-in: best-effort non-tx fallback.
        conflict = await _check_conflict(
            tenant_id,
            therapist_id=therapist_id,
            room_id=room_id,
            start=starts,
            end=ends,
        )
        if conflict:
            raise HTTPException(409, conflict)
        await db.spa_appointments.insert_one(appt)

    appt.pop("_id", None)
    return appt


class AppointmentScheduleUpdate(BaseModel):
    starts_at: AwareDatetime | None = None
    therapist_id: str | None = Field(None, min_length=1, max_length=128)


@router.patch("/appointments/{appt_id}/schedule")
async def reschedule_appointment(
    appt_id: str,
    body: AppointmentScheduleUpdate,
    current_user: User = Depends(get_current_user),
) -> dict:
    require_spa_ops(current_user)
    if body.starts_at is None and body.therapist_id is None:
        raise HTTPException(422, "Yeni bir saat veya terapist seçin.")
    await _ensure_indexes()
    db = get_system_db()
    tenant_id = current_user.tenant_id
    scope = {"id": appt_id, "tenant_id": tenant_id}
    schedule_fields = ("therapist_id", "room_id", "starts_at", "ends_at")
    original = await db.spa_appointments.find_one(scope, dict.fromkeys(schedule_fields, 1))
    if not original:
        raise HTTPException(404, "Randevu bulunamadı")

    therapist_id = body.therapist_id or original.get("therapist_id")
    room_id = original.get("room_id")
    zone = await hotel_zone(db, tenant_id)
    from shared_kernel.audit_helper import audit_log

    async def update_schedule(session) -> dict:
        current = await db.spa_appointments.find_one(scope, session=session)
        if not current:
            raise HTTPException(404, "Randevu bulunamadı")
        if current.get("status") != "scheduled" or current.get("finance_pending"):
            raise HTTPException(409, "Yalnızca henüz başlamamış ve finans işlemi beklemeyen randevular yeniden planlanabilir.")
        if any(current.get(field) != original.get(field) for field in schedule_fields):
            raise HTTPException(409, "Randevunun planı değişti. Listeyi yenileyip tekrar deneyin.")

        old_start = instant_value(current.get("starts_at"))
        old_end = instant_value(current.get("ends_at"))
        if old_start is None or old_end is None or old_end <= old_start:
            raise HTTPException(409, "Randevunun mevcut başlangıç veya bitiş saati doğrulanamadı.")
        start = body.starts_at.astimezone(UTC) if body.starts_at else old_start
        if start != old_start:
            _ensure_not_past(start)
        end = start + (old_end - old_start)
        update = {}
        therapist = await db.spa_therapists.find_one(
            {"id": therapist_id, "tenant_id": tenant_id, "active": {"$ne": False}}, session=session,
        )
        if therapist_id != current.get("therapist_id") and not therapist:
            raise HTTPException(422, "Aktif bir terapist seçin.")
        if therapist and (start != old_start or therapist_id != current.get("therapist_id")) and not _on_shift(therapist, start, end, zone):
            raise _off_shift_error(therapist)
        if therapist_id != current.get("therapist_id"):
            specialties = therapist.get("specialties")
            category = current.get("service_category")
            if specialties and category and category not in specialties:
                raise HTTPException(422, "Seçilen terapist bu hizmet kategorisi için tanımlı değil.")
            update["therapist_id"] = therapist_id
        if start != old_start:
            update.update(starts_at=start.isoformat(), ends_at=end.isoformat())
        if not update:
            return {"id": appt_id, "therapist_id": therapist_id, "starts_at": old_start, "ends_at": old_end}

        conflict = await _check_conflict(
            tenant_id, therapist_id=therapist_id, room_id=room_id,
            start=start, end=end, exclude_id=appt_id, session=session,
        )
        if conflict:
            raise HTTPException(409, conflict)
        await db.spa_appointments.update_one(
            scope, {"$set": {**update, "updated_at": datetime.now(UTC).isoformat()}}, session=session,
        )
        await audit_log(
            actor_id=current_user.id, tenant_id=tenant_id, entity_type="spa_appointment",
            entity_id=appt_id, action="spa_appointment_rescheduled",
            metadata={
                "previous_starts_at": old_start.isoformat(), "starts_at": start.isoformat(),
                "previous_therapist_id": current.get("therapist_id"), "therapist_id": therapist_id,
                "room_id": room_id,
            },
            session=session, require_chain=True,
        )
        return {"id": appt_id, "therapist_id": therapist_id, "starts_at": start, "ends_at": end}

    return await with_resource_locks(
        client=db.client, db=db, tenant_id=tenant_id, locks_collection="spa_locks",
        resources=[("therapist", therapist_id), ("room", room_id), ("appointment", appt_id)],
        callback=update_schedule,
    )


class StatusUpdate(BaseModel):
    status: str  # scheduled / in_progress / completed / no_show / cancelled


@router.post("/appointments/{appt_id}/status")
async def change_status(
    appt_id: str,
    body: StatusUpdate,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_spa_ops(current_user)
    if body.status == "completed":
        require_finance(current_user)  # folio-impacting transition
    if body.status not in _SPA_TRANSITIONS:
        raise HTTPException(400, "Geçersiz durum")
    db = get_system_db()
    appt = await db.spa_appointments.find_one({"id": appt_id, "tenant_id": current_user.tenant_id})
    if not appt:
        raise HTTPException(404, "Randevu bulunamadı")
    if body.status == 'completed' and not appt.get('charge_to_room'):
        # Mongo must have this collection before the completion transaction.
        await db.extra_charges.create_index([('tenant_id', 1), ('source_spa_appointment_id', 1)])
    from shared_kernel.audit_helper import audit_log

    tid = current_user.tenant_id

    async def transition(session):
        current = await db.spa_appointments.find_one({'id': appt_id, 'tenant_id': tid}, session=session)
        if not current:
            raise HTTPException(404, 'Randevu bulunamadı')
        old = current.get('status', 'scheduled')
        if current.get('finance_pending'):
            raise HTTPException(409, 'Bekleyen SPA finans işlemini aynı istekle tamamlayın')
        if current.get('package_allowance_charge_id') and body.status in {'cancelled', 'no_show'}:
            raise HTTPException(409, 'Paket hakkı işlenmiş randevunun iptalinden önce hak ve folyo kaydını düzeltin')
        if body.status not in _SPA_TRANSITIONS.get(old, set()):
            raise HTTPException(409, f'Geçersiz geçiş: {old} → {body.status}')
        if old == 'scheduled' and body.status in {'in_progress', 'completed'}:
            from domains.spa.health_forms import ensure_form_for_start

            await ensure_form_for_start(db, tid, current, session=session)
        update = {'status': body.status, 'updated_at': datetime.now(UTC).isoformat()}
        posted = None
        if body.status == 'completed':
            update['completed_at'] = update['updated_at']
            if current.get('package_allowance_use_id'):
                update['folio_charge_id'] = current.get('package_allowance_charge_id')
            elif current.get('package_folio_charge_id'):
                update['folio_charge_id'] = current['package_folio_charge_id']
            elif current.get('charge_to_room'):
                posted = await _post_to_folio(tid, {**current, **update}, session=session,
                    actor_id=current_user.id, actor_name=current_user.name)
                update['folio_charge_id'] = posted['charge']['id']
                update['folio_id'] = posted['charge']['folio_id']
            else:
                from domains.spa.external_charge import post_external_charge

                update['external_charge_id'] = await post_external_charge(db, tid, {**current, **update},
                    session=session, actor=current_user.name)
                from domains.spa.voucher_ledger import settle_for_appointment

                await settle_for_appointment(db, tid, current, update['external_charge_id'], session=session)
        elif body.status in {'cancelled', 'no_show'}:
            from domains.spa.voucher_ledger import release_for_appointment

            await release_for_appointment(db, tid, current, session=session, reason=body.status)
        changed = await db.spa_appointments.update_one({'id': appt_id, 'tenant_id': tid, 'status': old}, {'$set': update}, session=session)
        if changed.modified_count != 1:
            raise HTTPException(409, 'SPA durumu eşzamanlı değişti; folyo aktarımı geri alındı')
        await audit_log(actor_id=current_user.id, tenant_id=tid, entity_type='reservation' if current.get('reservation_id') else 'spa_appointment',
            entity_id=current.get('reservation_id') or appt_id, action='spa_status_changed',
            metadata={'source_spa_appointment_id': appt_id, 'from_status': old, 'to_status': body.status,
                'external_charge_id': update.get('external_charge_id'),
                'reason': current.get('notes'), 'actor_name': current_user.name}, session=session, require_chain=True)
        return {'ok': True, 'status': body.status, 'posted': posted}

    result = await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection='spa_locks',
        resources=[('appointment', appt_id), ('booking', appt.get('reservation_id'))], callback=transition)
    if result['posted']:
        from core.report_cache import invalidate_financial_report_caches

        invalidate_financial_report_caches(tid)
        await _publish_posting(tid, result['posted'])
    return {key: value for key, value in result.items() if key != 'posted'}


# Allowed status transitions (defensive workflow guard).
_SPA_TRANSITIONS: dict[str, set[str]] = {
    "scheduled": {"in_progress", "completed", "no_show", "cancelled"},
    "in_progress": {"completed", "cancelled"},
    "completed": set(),
    "no_show": set(),
    "cancelled": set(),
}


async def _post_to_folio(tenant_id: str, appt: dict, *, session=None, actor_id=None, actor_name=None):
    from domains.spa.folio import post_charge

    db = get_system_db()
    if session is not None:
        return await post_charge(db, tenant_id, appt, actor_id, actor_name, session=session)
    async def post(s):
        return await post_charge(db, tenant_id, appt, actor_id, actor_name, session=s)
    result = await with_resource_locks(client=db.client, db=db, tenant_id=tenant_id, locks_collection='spa_locks',
        resources=[('appointment', appt['id']), ('booking', appt.get('reservation_id'))], callback=post)
    await _publish_posting(tenant_id, result)
    return result


async def _publish_posting(tenant_id, result):
    if result.get('replayed'):
        return
    posting = result['posting']
    # Best-effort Xchange publish (don't fail the spa workflow on bus error)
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
                "transaction_code": "SPA",
                "description": posting["description"],
                "amount": posting["amount"],
                "currency": posting["currency"],
                "posted_at": posting["posted_at"],
            },
            message_id=f"spa-{posting['id']}",
        )
    except Exception as exc:  # noqa: BLE001
        import logging

        logging.getLogger("spa").warning("Xchange POSTING_CHARGE publish failed (best-effort): %s", exc)


@router.delete("/appointments/{appt_id}")
async def delete_appointment(
    appt_id: str,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    tid = current_user.tenant_id
    from shared_kernel.audit_helper import audit_log

    async def remove(session):
        query = {'id': appt_id, 'tenant_id': tid}
        appt = await db.spa_appointments.find_one(query, session=session)
        if not appt:
            raise HTTPException(404, 'Randevu bulunamadı')
        # Completion and deletion share the same lock/transaction: neither a
        # concurrent checkout nor a stale terminal may orphan the revenue source.
        if appt.get('status') not in {'scheduled', 'cancelled', 'no_show'} or appt.get('folio_charge_id'):
            raise HTTPException(409, 'Başlatılmış veya tamamlanmış SPA hizmeti silinemez. İşlem geçmişi korunur.')
        charge = await db.folio_charges.find_one({'tenant_id': tid, 'source_spa_appointment_id': appt_id}, {'_id': 1}, session=session)
        posting = await db.folio_postings.find_one({'tenant_id': tid, 'source': 'spa_module', 'reference': appt_id}, {'_id': 1}, session=session)
        # A voided/transferred legacy charge still has a historical source.
        if charge or posting:
            raise HTTPException(409, 'Mali hareketi bulunan SPA randevusu silinemez. İşlem geçmişi korunur.')
        external = await db.extra_charges.find_one({'tenant_id': tid, 'source_spa_appointment_id': appt_id}, session=session)
        payment = await db.payments.find_one({'tenant_id': tid, 'source_spa_appointment_id': appt_id}, session=session)
        if external or payment or appt.get('finance_pending'):
            raise HTTPException(409, 'Dış misafir SPA satış/tahsilat geçmişi silinemez')
        from domains.spa.voucher_ledger import release_for_appointment

        await release_for_appointment(db, tid, appt, session=session, reason='deleted')
        deleted = await db.spa_appointments.delete_one(query, session=session)
        if deleted.deleted_count != 1:
            raise HTTPException(409, 'SPA randevusu değişti; listeyi yenileyin.')
        await audit_log(actor_id=current_user.id, tenant_id=tid, entity_type='spa_appointment',
            entity_id=appt_id, action='spa_appointment_deleted',
            metadata={'from_status': appt['status'], 'actor_name': current_user.name}, session=session, require_chain=True)
        return {'ok': True}

    return await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection='spa_locks',
        resources=[('appointment', appt_id)], callback=remove)


# ── Guest history ───────────────────────────────────────────────
_HISTORY_FIELDS = {"_id": 0, "id": 1, "guest_id": 1, "guest_name": 1, "starts_at": 1,
                   "service_name": 1, "service_category": 1, "status": 1, "price": 1, "currency": 1}


@router.get("/guests/history/search")
async def search_guest_history(
    q: str = Query(..., min_length=2, max_length=100),
    current_user: User = Depends(get_current_user),
    _feat=Depends(require_feature("spa", "guest_history")),
) -> dict:
    require_spa_ops(current_user)
    name = q.strip()
    if len(name) < 2 or "\x00" in name:
        return {"appointments": []}
    # Legacy and external appointments may have no PMS guest ID. Return the
    # matching appointments individually so a shared name never joins guests.
    rows = get_system_db().spa_appointments.find(
        {"tenant_id": current_user.tenant_id,
         "guest_name": {"$regex": "^" + re.escape(name), "$options": "i"}},
        _HISTORY_FIELDS,
    ).sort("starts_at", -1).limit(50)
    return {"appointments": [row async for row in rows]}


@router.get("/guests/{guest_id}/history")
async def guest_history(
    guest_id: str,
    current_user: User = Depends(get_current_user),
    _feat=Depends(require_feature("spa", "guest_history")),
) -> dict:
    require_spa_ops(current_user)
    from modules.pms_core.report_money import add_amount, rounded_totals, single_amount

    db = get_system_db()
    cur = (
        db.spa_appointments.find(
            {"tenant_id": current_user.tenant_id, "guest_id": guest_id},
            _HISTORY_FIELDS,
        )
        .sort("starts_at", -1)
        .limit(50)
    )
    items = [doc async for doc in cur]
    completed = [a for a in items if a.get("status") == "completed"]
    values: dict = {}
    for a in completed:
        if a.get("currency"):
            add_amount(values, a["currency"], a.get("price") or 0)
    return {
        "appointments": items,
        "total_visits": len(completed),
        "total_spend": single_amount(values) if all(a.get("currency") for a in completed) else None,
        "service_value_by_currency": rounded_totals(values),
        "favorite_category": _most_common([a.get("service_category") for a in completed]),
    }


def _most_common(items: list[Any]) -> Any:
    counts: dict[Any, int] = {}
    for x in items:
        if x is None:
            continue
        counts[x] = counts.get(x, 0) + 1
    return max(counts.items(), key=lambda kv: kv[1])[0] if counts else None


# ── Daily summary (dashboard) ───────────────────────────────────
@router.get("/daily-summary")
async def daily_summary(
    date: str | None = Query(None),
    current_user: User = Depends(get_current_user),
) -> dict:
    from modules.pms_core.report_money import add_amount, rounded_totals, single_amount
    from modules.pms_core.report_period import local_today

    db = get_system_db()
    # The hotel's local calendar day; ISO-text and BSON start times both count.
    zone = await hotel_zone(db, current_user.tenant_id)
    day = parse_day(date, "date") if date else local_today(zone, datetime.now(UTC))
    lower, upper = day_bounds(day, day, zone)
    cur = db.spa_appointments.find(
        {"tenant_id": current_user.tenant_id, **instant_between("starts_at", lower, upper)},
        {"_id": 0},
    )
    items = [d async for d in cur]
    by_status: dict[str, int] = {}
    completed = {a['id']: a for a in items if a.get('status') == 'completed'}
    revenue: dict = {}
    catalog_value: dict = {}
    complimentary: dict = {}
    unposted_value: dict = {}
    unposted_count = 0
    charges = await db.folio_charges.find({'tenant_id': current_user.tenant_id,
        'source_spa_appointment_id': {'$in': list(completed)}}, {'_id': 0}).to_list(None) if completed else []
    external_charges = await db.extra_charges.find({'tenant_id': current_user.tenant_id,
        'source': 'spa_external', 'source_spa_appointment_id': {'$in': list(completed)}}, {'_id': 0}).to_list(None) if completed else []
    charges.extend(external_charges)
    known_sources = {row['source_spa_appointment_id'] for row in charges}
    # Include transferred parts (same source appointment, other room), but
    # never count a voided charge or substitute its original catalog price.
    for row in charges:
        if row.get('voided'):
            continue
        appt = completed[row['source_spa_appointment_id']]
        code = row.get('currency') or appt.get('currency') or 'TRY'
        add_amount(revenue, code, row['total'])
        if row.get('is_complimentary'):
            add_amount(complimentary, code, row.get('complimentary_original_amount') or 0)
    for a in items:
        status = a.get("status") or "unknown"
        by_status[status] = by_status.get(status, 0) + 1
        if status == "completed":
            add_amount(catalog_value, a.get('currency') or 'TRY', a.get('price') or 0)
            if a['id'] not in known_sources:
                unposted_count += 1
                add_amount(unposted_value, a.get('currency') or 'TRY', a.get('price') or 0)
    by_currency = rounded_totals(revenue)
    return {
        "date": day.isoformat(),
        "timezone": str(zone),
        "total": len(items),
        "by_status": by_status,
        # Per currency, never added across currencies; the scalar only when
        # every completed appointment is in one currency (else null).
        "revenue_by_currency": by_currency,
        "revenue": single_amount(revenue),
        'revenue_basis': 'active_folio_and_external_spa_charges_for_completed_appointments',
        'catalog_value_by_currency': rounded_totals(catalog_value),
        'complimentary_value_by_currency': rounded_totals(complimentary),
        'unposted_value_by_currency': rounded_totals(unposted_value),
        'unposted_appointments': unposted_count,
        'revenue_complete': unposted_count == 0,
    }


# ── v97: Resource scheduling depth — availability grid + waitlist ──
# Opera Cloud parity gap'inden gelen iki eksik:
# 1) Real-time terapist+oda müsaitlik penceresi (dashboard rezervasyon UX'i)
# 2) Slot dolu ise misafiri kuyruğa al, slot açıldıkça öneri ver


def _therapist_shifts(therapist: dict, day: date, zone: ZoneInfo) -> list[tuple[datetime, datetime]]:
    try:
        start = time.fromisoformat(therapist.get("work_start") or "09:00")
        end = time.fromisoformat(therapist.get("work_end") or "21:00")
    except (TypeError, ValueError):
        return []
    if start == end or start.tzinfo or end.tzinfo:
        return []
    working_days = therapist.get("working_days")
    shifts = []
    for shift_day in (day - timedelta(days=1), day):
        if working_days is not None and shift_day.isoweekday() not in working_days:
            continue
        end_day = shift_day + timedelta(days=1) if end < start else shift_day
        shifts.append((datetime.combine(shift_day, start, zone).astimezone(UTC),
                       datetime.combine(end_day, end, zone).astimezone(UTC)))
    return shifts


def _on_shift(therapist: dict, start: datetime, end: datetime, zone: ZoneInfo) -> bool:
    """True when [start, end) fits inside one of the therapist's shifts."""
    local_day = start.astimezone(zone).date()
    return any(shift_start <= start and end <= shift_end for shift_start, shift_end in _therapist_shifts(therapist, local_day, zone))


def _off_shift_error(therapist: dict) -> HTTPException:
    hours = f"{therapist.get('work_start') or '09:00'}-{therapist.get('work_end') or '21:00'}"
    return HTTPException(409, f"Terapist bu saatte çalışmıyor (çalışma saati {hours}). Başka bir saat veya terapist seçin.")


@router.get("/availability")
async def availability_grid(
    date: str = Query(..., description="YYYY-MM-DD"),
    service_id: str | None = Query(None),
    slot_minutes: int = Query(30, ge=15, le=120),
    current_user: User = Depends(get_current_user),
    _feat=Depends(require_feature("spa", "advanced_availability")),
) -> dict:
    """Find shifts and compatible rooms that can cover the full service."""
    db = get_system_db()
    tenant_id = current_user.tenant_id
    day = parse_day(date)
    zone = await hotel_zone(db, tenant_id)
    lower, upper = day_bounds(day, day, zone)
    scope = {"tenant_id": tenant_id, "active": True}
    service = {}
    if service_id:
        service = await db.spa_services.find_one({"id": service_id, "tenant_id": tenant_id, "active": {"$ne": False}})
        if not service:
            raise HTTPException(404, "Aktif SPA hizmeti bulunamadı")

    duration = int(service.get("duration_minutes") or slot_minutes)
    category = service.get("category")
    therapists = [
        row async for row in db.spa_therapists.find(scope, {"_id": 0})
        if not category or not row.get("specialties") or category in row["specialties"]
    ]
    room_type = service.get("requires_room_type")
    room_scope = {**scope, **({"room_type": room_type} if room_type else {})}
    rooms = [row async for row in db.spa_rooms.find(room_scope, {"_id": 0, "id": 1, "name": 1})]
    shifts = {row["id"]: _therapist_shifts(row, day, zone) for row in therapists}
    windows = [(start, end) for spans in shifts.values() for start, end in spans if start < upper and end > lower]
    busy: dict[tuple[str, str], list[tuple[datetime, datetime]]] = {}
    if windows:
        appointments = db.spa_appointments.find(
            {"tenant_id": tenant_id, "status": {"$in": ["scheduled", "in_progress", "completed"]},
             **_appointment_overlap(lower, max(end for _, end in windows))},
            {"_id": 0, "room_id": 1, "therapist_id": 1, "starts_at": 1, "ends_at": 1},
        )
        async for appointment in appointments:
            start = instant_value(appointment.get("starts_at"))
            end = instant_value(appointment.get("ends_at"))
            if start and end:
                for field in ("therapist_id", "room_id"):
                    if appointment.get(field):
                        busy.setdefault((field, appointment[field]), []).append((start, end))

    def is_free(field, resource_id, start, end):
        return not any(_overlap(start, end, busy_start, busy_end)
                       for busy_start, busy_end in busy.get((field, resource_id), ()))

    slots: list[dict[str, Any]] = []
    cur_t = max(lower, min((start for start, _ in windows), default=upper))
    last_start = min(upper, max((end for _, end in windows), default=upper))
    while cur_t < last_start:
        slot_end = cur_t + timedelta(minutes=duration)
        free_rooms = [room for room in rooms if is_free("room_id", room["id"], cur_t, slot_end)]
        therapist_slots: list[dict[str, Any]] = []
        for t in therapists:
            tid = t["id"]
            on_shift = any(start <= cur_t and slot_end <= end for start, end in shifts[tid])
            available = bool(free_rooms) and on_shift and is_free("therapist_id", tid, cur_t, slot_end)
            therapist_slots.append(
                {
                    "therapist_id": tid,
                    "therapist_name": t.get("name"),
                    "color": t.get("color"),
                    "available": available,
                }
            )
        slots.append(
            {
                "starts_at": cur_t.isoformat(),
                "ends_at": slot_end.isoformat(),
                "therapists": therapist_slots,
                "rooms": free_rooms,
                "any_available": any(s["available"] for s in therapist_slots),
            }
        )
        cur_t += timedelta(minutes=slot_minutes)

    total_cells = len(slots) * len(therapists)
    avail_cells = sum(1 for s in slots for ts in s["therapists"] if ts["available"])
    available_slots = sum(1 for slot in slots if slot["any_available"])
    return {
        "date": day.isoformat(),
        "timezone": str(zone),
        "duration_minutes": duration,
        "therapists": [{"id": t["id"], "name": t.get("name"), "color": t.get("color")} for t in therapists],
        "slots": slots,
        "stats": {
            "total_slots": len(slots),
            "any_available_slots": available_slots,
            "available_slots": available_slots,
            "total_cells": total_cells,
            "available_cells": avail_cells,
            "utilization_pct": round((1 - avail_cells / total_cells) * 100, 1) if total_cells else 0,
        },
    }


# ── Waitlist ─────────────────────────────────────────────────────
class WaitlistEntryIn(BaseModel):
    service_id: str
    guest_name: str
    guest_phone: str | None = None
    guest_id: str | None = None
    preferred_date: str  # YYYY-MM-DD
    preferred_window: str = "any"  # any / morning / afternoon / evening
    therapist_id: str | None = None  # opsiyonel tercih
    notes: str | None = None


@router.get("/waitlist")
async def list_waitlist(
    date: str | None = Query(None),
    current_user: User = Depends(get_current_user),
    _feat=Depends(require_feature("spa", "advanced_availability")),
) -> dict:
    db = get_system_db()
    q: dict[str, Any] = {"tenant_id": current_user.tenant_id, "status": {"$in": ["waiting", "notified"]}}
    if date:
        q["preferred_date"] = date
    cur = db.spa_waitlist.find(q, {"_id": 0}).sort("created_at", 1).limit(200)
    return {"waitlist": [d async for d in cur]}


@router.post("/waitlist")
async def add_to_waitlist(
    body: WaitlistEntryIn,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
    _feat=Depends(require_feature("spa", "advanced_availability")),
) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    svc = await db.spa_services.find_one({"id": body.service_id, "tenant_id": current_user.tenant_id})
    if not svc:
        raise HTTPException(404, "Hizmet bulunamadı")
    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        **body.model_dump(),
        "service_name": svc.get("name"),
        "duration_minutes": svc.get("duration_minutes"),
        "status": "waiting",
        "created_at": datetime.now(UTC).isoformat(),
        "created_by": current_user.username,
    }
    await db.spa_waitlist.insert_one(doc)
    doc.pop("_id", None)
    return doc


@router.delete("/waitlist/{entry_id}")
async def remove_waitlist(
    entry_id: str,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
    _feat=Depends(require_feature("spa", "advanced_availability")),
) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    res = await db.spa_waitlist.delete_one({"id": entry_id, "tenant_id": current_user.tenant_id})
    if not res.deleted_count:
        raise HTTPException(404, "Bekleme listesi kaydı bulunamadı")
    return {"ok": True}


# ── v97 architect-DL: Waitlist update (full CRUD) ──────────────
class WaitlistUpdate(BaseModel):
    status: str | None = None  # waiting / notified / fulfilled / cancelled
    preferred_window: str | None = None
    therapist_id: str | None = None
    notes: str | None = None


_WAITLIST_STATUSES = {"waiting", "notified", "fulfilled", "cancelled"}


@router.patch("/waitlist/{entry_id}")
async def update_waitlist(
    entry_id: str,
    body: WaitlistUpdate,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
    _feat=Depends(require_feature("spa", "advanced_availability")),
) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    if body.status is not None and body.status not in _WAITLIST_STATUSES:
        raise HTTPException(400, f"Geçersiz durum: {body.status}")
    update = dict(body.model_dump(exclude_none=True).items())
    if not update:
        raise HTTPException(400, "Güncellenecek alan yok")
    update["updated_at"] = datetime.now(UTC).isoformat()
    res = await db.spa_waitlist.update_one(
        {"id": entry_id, "tenant_id": current_user.tenant_id},
        {"$set": update},
    )
    if not res.matched_count:
        raise HTTPException(404, "Bekleme listesi kaydı bulunamadı")
    return {"ok": True, **update}
