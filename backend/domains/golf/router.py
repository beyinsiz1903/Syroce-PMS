"""Golf module — courses, tee-times, players, bookings, scoring.

Mirrors the Spa module's resource-scheduling pattern:
* Course catalog (par, holes, slope/rating, hole-by-hole length)
* Tee-time grid (configurable interval) with capacity per slot
* Player roster (handicaps, member tier)
* Conflict-checked tee bookings (slot capacity + duplicate-player guard)
* Folio charge integration (charge-to-room when guest is staying)
* Daily summary for ops dashboard

Atomic-by-design via spa-style per-resource lock.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, time, timedelta
from datetime import date as calendar_date
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from cache_manager import cache as _cache
from cache_manager import cached as _cached
from core.booking_atomicity import (
    is_replica_set_unavailable,
    standalone_fallback_allowed,
    with_resource_locks,
)
from core.department_folio import money, post_source_charge
from core.integrations.operational_gl_valuation import digest
from core.scheduled_guest_services import timezone_for
from core.security import get_current_user
from core.spa_mice_authz import require_catalog, require_finance, require_spa_ops
from core.tenant_db import get_system_db
from domains.golf.extras import apply_price_rules
from domains.golf.extras import router as extras_router
from domains.golf.party import PlayerAccount, player_green_fee, price_player_accounts
from domains.golf.scoring import router as scoring_router
from domains.golf.tax import GolfTaxTariff, applicable_tariff, charge_accounts, golf_breakdown
from models.schemas import User
from modules.pms_core.role_permission_service import require_role

router = APIRouter(prefix="/api/golf", tags=["golf"])
router.include_router(scoring_router)
router.include_router(extras_router)

_indexes_ready = False


async def _ensure_indexes() -> None:
    global _indexes_ready
    if _indexes_ready:
        return
    db = get_system_db()
    try:
        await db.golf_tee_bookings.create_index([("tenant_id", 1), ("course_id", 1), ("tee_time", 1)], name="golf_book_course_time")
        await db.golf_tee_bookings.create_index([("tenant_id", 1), ("guest_id", 1), ("tee_time", -1)], name="golf_book_guest_time")
        await db.golf_tee_bookings.create_index([("tenant_id", 1), ("status", 1), ("tee_time", 1)], name="golf_book_status_time")
        await db.golf_tee_bookings.create_index(
            [("tenant_id", 1), ("tournament_id", 1), ("status", 1)], name="golf_book_tournament_status",
        )
        await db.golf_tournament_scores.create_index([("tenant_id", 1), ("tournament_id", 1)])
        await db.golf_courses.create_index([("tenant_id", 1), ("active", 1)])
        await db.golf_players.create_index([("tenant_id", 1), ("guest_id", 1)], name="golf_player_guest")
        await db.golf_locks.create_index([("tenant_id", 1), ("kind", 1), ("resource_id", 1)], unique=True, name="uniq_golf_lock")
        _indexes_ready = True
    except Exception as exc:
        import logging

        logging.getLogger("golf").warning("Index creation deferred: %s", exc)


# ─── Courses ────────────────────────────────────────────────────
class CourseIn(BaseModel):
    name: str
    holes: int = Field(18, ge=9, le=36)
    par: int = Field(72, ge=27, le=144)
    course_rating: float = Field(72.0, ge=50, le=85)
    slope_rating: int = Field(113, ge=55, le=155)
    tee_interval_minutes: int = Field(10, ge=5, le=30)
    slot_capacity: int = Field(4, ge=1, le=8)  # players per tee
    open_time: str = "07:00"
    close_time: str = "18:00"
    green_fee: float = Field(0, ge=0, allow_inf_nan=False)
    member_green_fee: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    cart_fee: float = Field(0, ge=0)
    currency: str = "TRY"
    description: str | None = None
    active: bool = True


class CourseScorecard(BaseModel):
    pars: list[int] = Field(min_length=9, max_length=36)
    stroke_indexes: list[int] = Field(min_length=9, max_length=36)


@router.put("/courses/{course_id}/scorecard")
async def set_course_scorecard(course_id: str, body: CourseScorecard, user: User = Depends(get_current_user)):
    require_catalog(user)
    db = get_system_db()
    scope = {"id": course_id, "tenant_id": user.tenant_id}
    course = await db.golf_courses.find_one(scope)
    if not course:
        raise HTTPException(404, "Saha bulunamadı")
    holes = course["holes"]
    if (len(body.pars) != holes or sum(body.pars) != course["par"]
        or any(not 3 <= value <= 6 for value in body.pars)
        or sorted(body.stroke_indexes) != list(range(1, holes + 1))):
        raise HTTPException(422, "Delik parları saha parını, vuruş sırası ise her deliği bir kez kapsamalı")
    await db.golf_courses.update_one(scope, {"$set": {"scorecard": body.model_dump()}})
    _invalidate_courses_cache(user.tenant_id)
    return {"success": True}


def _invalidate_courses_cache(tenant_id: str) -> None:
    _cache.safe_invalidate(tenant_id, "golf_courses")


@router.get("/courses/{course_id}/tax-status", dependencies=[Depends(require_role("admin", "finance"))])
async def golf_tax_status(course_id: str, current_user: User = Depends(get_current_user)):
    db = get_system_db()
    scope = {"tenant_id": current_user.tenant_id}
    course = await db.golf_courses.find_one({**scope, "id": course_id})
    if not course:
        raise HTTPException(404, "Saha bulunamadı")
    settings = await db.tenant_settings.find_one(scope, {"business_date": 1}) or {}
    day = settings.get("business_date")
    if not day:
        raise HTTPException(409, "Açık iş günü doğrulanamadı")
    tariff = await db.golf_tax_tariffs.find_one({**scope, "course_id": course_id, "currency": course["currency"],
        "valid_from": {"$lte": day}}, {"_id": 0}, sort=[("valid_from", -1)])
    pending = await db.folio_charges.find({**scope, "business_date": day, "charge_category": "golf",
        "vat_amount": None, "tax_amount": None, "voided": {"$ne": True}, "source_golf_booking_id": {"$type": "string"}},
        {"_id": 0, "id": 1, "total": 1, "currency": 1, "charge_category": 1, "description": 1, "source_golf_booking_id": 1}).to_list(None)
    booking_ids = {row["source_golf_booking_id"].partition(":")[0] for row in pending}
    ids = await db.golf_tee_bookings.distinct("id", {**scope, "course_id": course_id, "id": {"$in": list(booking_ids)}})
    applicable = [row for row in pending if row["source_golf_booking_id"].partition(":")[0] in ids]
    return {"business_date": day, "tariff": tariff, "pending": applicable}


@router.post("/courses/{course_id}/tax-tariffs", status_code=201, dependencies=[Depends(require_role("admin", "finance"))])
async def add_golf_tariff(course_id: str, payload: GolfTaxTariff, current_user: User = Depends(get_current_user)):
    db = get_system_db()
    tenant = current_user.tenant_id
    course = await db.golf_courses.find_one({"tenant_id": tenant, "id": course_id})
    if not course:
        raise HTTPException(404, "Saha bulunamadı")
    if payload.currency != course.get("currency") or len(payload.reference.strip()) < 10:
        raise HTTPException(422, "Saha para birimi ve tarife dayanağını doğrulayın")
    row = payload.model_dump(mode="json")
    row["reference"] = row["reference"].strip()
    row["green_vat_rate"] = format(payload.green_vat_rate.normalize(), "f")
    row["cart_vat_rate"] = format(payload.cart_vat_rate.normalize(), "f")
    key = digest([tenant, course_id, row["currency"], row["valid_from"]])
    row.update(id=key, tenant_id=tenant, course_id=course_id, recorded_by=current_user.id,
               recorded_at=datetime.now(UTC).isoformat())
    try:
        await db.golf_tax_tariffs.insert_one({"_id": key, **row})
    except DuplicateKeyError:
        existing = await db.golf_tax_tariffs.find_one({"_id": key, "tenant_id": tenant}, {"_id": 0})
        if existing and all(existing.get(field) == row[field] for field in payload.model_dump()):
            return existing
        raise HTTPException(409, "Bu saha ve tarihte onaylanmış farklı tarife var") from None
    return row


@router.get("/courses")
@_cached(ttl=300, key_prefix="golf_courses")
async def list_courses(current_user: User = Depends(get_current_user)) -> dict:
    await _ensure_indexes()
    db = get_system_db()
    cur = db.golf_courses.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("name", 1)
    items = [d async for d in cur]
    if not items:
        try:
            require_catalog(current_user)
        except HTTPException:
            return {"courses": []}
        items = await _seed_default_course(current_user.tenant_id)
    return {"courses": items}


async def _seed_default_course(tenant_id: str) -> list[dict]:
    db = get_system_db()
    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "name": "Resort Championship Course",
        "holes": 18,
        "par": 72,
        "course_rating": 72.4,
        "slope_rating": 132,
        "tee_interval_minutes": 10,
        "slot_capacity": 4,
        "open_time": "07:00",
        "close_time": "18:00",
        "green_fee": 1800,
        "cart_fee": 600,
        "currency": "TRY",
        "description": "Resort üzerindeki şampiyona kursu",
        "active": True,
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.golf_courses.insert_one(doc)
    doc.pop("_id", None)
    return [doc]


@router.post("/courses")
async def create_course(
    body: CourseIn,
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
    await db.golf_courses.insert_one(doc)
    doc.pop("_id", None)
    _invalidate_courses_cache(current_user.tenant_id)
    return doc


@router.put("/courses/{course_id}")
async def update_course(
    course_id: str,
    body: CourseIn,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    values = body.model_dump()
    if "member_green_fee" not in body.model_fields_set:
        values.pop("member_green_fee")
    res = await db.golf_courses.update_one(
        {"id": course_id, "tenant_id": current_user.tenant_id},
        {"$set": {**values, "updated_at": datetime.now(UTC).isoformat()}},
    )
    if not res.matched_count:
        raise HTTPException(404, "Kurs bulunamadı")
    _invalidate_courses_cache(current_user.tenant_id)
    return {"ok": True}


@router.delete("/courses/{course_id}")
async def delete_course(
    course_id: str,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.golf_courses.delete_one({"id": course_id, "tenant_id": current_user.tenant_id})
    if not res.deleted_count:
        raise HTTPException(404, "Kurs bulunamadı")
    _invalidate_courses_cache(current_user.tenant_id)
    return {"ok": True}


# ─── Players ────────────────────────────────────────────────────
class PlayerIn(BaseModel):
    name: str
    guest_id: str | None = None
    handicap: float = Field(28.0, ge=-10, le=54)
    member_tier: str = "guest"  # guest / member / vip / pro
    phone: str | None = None
    email: str | None = None


@router.get("/players")
async def list_players(
    q: str | None = Query(None, max_length=100),
    current_user: User = Depends(get_current_user),
) -> dict:
    db = get_system_db()
    filt: dict[str, Any] = {"tenant_id": current_user.tenant_id}
    if q and len(q) >= 2:
        import re as _re

        rx = {"$regex": _re.escape(q), "$options": "i"}
        filt["$or"] = [{"name": rx}, {"email": rx}, {"phone": rx}]
    cur = db.golf_players.find(filt, {"_id": 0}).sort("name", 1).limit(200)
    return {"players": [d async for d in cur]}


@router.post("/players")
async def create_player(
    body: PlayerIn,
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
    await db.golf_players.insert_one(doc)
    doc.pop("_id", None)
    return doc


@router.put("/players/{player_id}")
async def update_player(
    player_id: str,
    body: PlayerIn,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.golf_players.update_one(
        {"id": player_id, "tenant_id": current_user.tenant_id},
        {"$set": body.model_dump()},
    )
    if not res.matched_count:
        raise HTTPException(404, "Oyuncu bulunamadı")
    return {"ok": True}


# ─── Tee sheet (availability grid) ──────────────────────────────
def _course_hours(course, day, zone):
    try:
        opens = datetime.combine(day, time.fromisoformat(course.get("open_time", "07:00")), zone)
        closes = datetime.combine(day, time.fromisoformat(course.get("close_time", "18:00")), zone)
    except (TypeError, ValueError) as exc:
        raise HTTPException(409, "Saha açılış ve kapanış saatlerini kontrol edin") from exc
    if closes <= opens:
        raise HTTPException(409, "Saha kapanışı açılıştan sonra olmalıdır")
    return opens.astimezone(UTC), closes.astimezone(UTC)


def _tee_period(start, end):
    # Clients historically saved ISO strings with different offsets. Keep an
    # indexed range, then compare the actual instants inside that short range.
    instant = {"$convert": {"input": "$tee_time", "to": "date", "onError": None, "onNull": None}}
    return {
        "tee_time": {"$gte": (start.date() - timedelta(days=1)).isoformat(),
                     "$lt": (end.date() + timedelta(days=2)).isoformat()},
        "$expr": {"$and": [{"$gte": [instant, start]}, {"$lt": [instant, end]}]},
    }


@router.get("/room-accounts")
async def list_room_accounts(current_user: User = Depends(get_current_user)):
    require_spa_ops(current_user)
    db = get_system_db()
    tenant = current_user.tenant_id
    stays = {row["id"]: row async for row in db.bookings.find(
        {"tenant_id": tenant, "status": {"$in": ["checked_in", "in_house"]}},
        {"_id": 0, "id": 1, "room_id": 1, "room_number": 1, "booking_number": 1, "guest_id": 1, "currency": 1},
    )}
    rooms = {r["id"]: r.get("room_number") async for r in db.rooms.find(
        {"tenant_id": tenant, "id": {"$in": [s["room_id"] for s in stays.values() if s.get("room_id")]}},
        {"_id": 0, "id": 1, "room_number": 1},
    )}
    accounts = []
    async for folio in db.folios.find({"tenant_id": tenant, "booking_id": {"$in": list(stays)}, "status": "open"},
                                      {"_id": 0, "id": 1, "booking_id": 1, "folio_number": 1, "currency": 1, "folio_type": 1}):
        stay = stays[folio["booking_id"]]
        if folio.get("folio_type") not in (None, "guest") or folio.get("currency") != stay.get("currency"):
            continue
        accounts.append({"folio_id": folio["id"], "reservation_id": stay["id"], "guest_id": stay.get("guest_id"),
                         "room_number": stay.get("room_number") or rooms.get(stay.get("room_id")),
                         "booking_number": stay.get("booking_number"), "folio_number": folio.get("folio_number"),
                         "currency": folio.get("currency")})
    accounts.sort(key=lambda a: (str(a["room_number"] or ""), str(a["folio_number"] or a["folio_id"])))
    return {"accounts": accounts}


@router.get("/tee-sheet")
async def tee_sheet(
    course_id: str = Query(...),
    date: str = Query(..., description="YYYY-MM-DD"),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Return all tee slots for a course on a date with current bookings.

    Slot capacity comes from the course; a slot with N players where N >=
    capacity is full. Front-end renders this as a grid (hour x slot).
    """
    db = get_system_db()
    course = await db.golf_courses.find_one({"id": course_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not course:
        raise HTTPException(404, "Kurs bulunamadı")

    try:
        day = datetime.fromisoformat(date).date()
    except ValueError:
        raise HTTPException(400, "Geçersiz tarih (YYYY-MM-DD bekleniyor)")

    interval = int(course["tee_interval_minutes"])
    capacity = int(course["slot_capacity"])
    zone = await timezone_for(db, current_user.tenant_id)
    slot_start, slot_end_day = _course_hours(course, day, zone)

    slots: list[dict[str, Any]] = []
    cur_t = slot_start
    while cur_t < slot_end_day:
        slots.append(
            {
                "tee_time": cur_t.isoformat(),
                "capacity": capacity,
                "booked": 0,
                "bookings": [],
            }
        )
        cur_t += timedelta(minutes=interval)

    by_time = {s["tee_time"]: s for s in slots}

    cur = db.golf_tee_bookings.find(
        {
            "tenant_id": current_user.tenant_id,
            "course_id": course_id,
            **_tee_period(slot_start, slot_end_day),
            "status": {"$in": ["confirmed", "checked_in", "completed"]},
        },
        {"_id": 0},
    )
    async for b in cur:
        slot = by_time.get(datetime.fromisoformat(b["tee_time"]).astimezone(UTC).isoformat())
        if slot:
            slot["booked"] += int(b.get("party_size", 1))
            slot["bookings"].append(
                {
                    "id": b.get("id"),
                    "lead_player": b.get("lead_player"),
                    "party_size": b.get("party_size", 1),
                    "status": b.get("status"),
                }
            )

    full_count = sum(1 for s in slots if s["booked"] >= s["capacity"])
    return {
        "course": {"id": course_id, "name": course["name"], "tee_interval": interval, "capacity": capacity},
        "date": date,
        "slots": slots,
        "stats": {
            "total_slots": len(slots),
            "full_slots": full_count,
            "available_slots": len(slots) - full_count,
            "utilization_pct": round(full_count / len(slots) * 100, 1) if slots else 0,
        },
    }


# ─── Tee-time bookings ──────────────────────────────────────────
class TournamentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    day: calendar_date
    course_ids: list[str] = Field(min_length=1, max_length=64)
    request_id: uuid.UUID
    scoring_mode: Literal["gross", "net", "stableford"] = "gross"


@router.get("/tournaments")
async def list_tournaments(current_user: User = Depends(get_current_user)):
    db = get_system_db()
    rows = db.golf_tournaments.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("day", -1)
    return {"tournaments": await rows.to_list(500)}


@router.post("/tournaments", status_code=201)
async def create_tournament(body: TournamentIn, current_user: User = Depends(get_current_user)):
    require_catalog(current_user)
    db = get_system_db()
    tid = current_user.tenant_id
    courses = sorted(set(body.course_ids))
    if len(courses) != len(body.course_ids):
        raise HTTPException(422, "Bir saha yalnız bir kez seçilebilir")
    found = await db.golf_courses.count_documents({"tenant_id": tid, "id": {"$in": courses}, "active": {"$ne": False}})
    if found != len(courses):
        raise HTTPException(409, "Turnuva için etkin saha seçin")
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"golf-tournament:{tid}:{body.request_id}"))
    event = {"id": key, "tenant_id": tid, "name": body.name.strip(), "day": body.day.isoformat(), "course_ids": courses}
    if body.scoring_mode != "gross":
        event["scoring_mode"] = body.scoring_mode
    if body.scoring_mode == "stableford":
        existing = await db.golf_tournaments.find_one({"_id": key, "tenant_id": tid}, {"_id": 0})
        if existing:
            if {k: existing[k] for k in event if k in existing} != event:
                raise HTTPException(409, "İşlem numarası başka bir turnuva için kullanıldı")
            return existing
        event["scorecards"] = {}
        async for course in db.golf_courses.find({"tenant_id": tid, "id": {"$in": courses}}):
            card = course.get("scorecard") or {}
            pars, indexes = card.get("pars") or [], card.get("stroke_indexes") or []
            if len(pars) != course["holes"] or sum(pars) != course["par"] or sorted(indexes) != list(range(1, course["holes"] + 1)):
                raise HTTPException(409, "Stableford için her sahanın delik kartı tanımlı olmalı")
            event["scorecards"][course["id"]] = card
    try:
        await db.golf_tournaments.update_one({"_id": key}, {"$setOnInsert": event}, upsert=True)
    except DuplicateKeyError:
        pass  # A concurrent request inserted the same deterministic key.
    saved = await db.golf_tournaments.find_one({"_id": key, "tenant_id": tid}, {"_id": 0})
    if saved != event:
        raise HTTPException(409, "İşlem numarası başka bir turnuva için kullanıldı")
    return event


class TeeBookingIn(BaseModel):
    tournament_id: str | None = None
    course_id: str
    tee_time: datetime
    lead_player: str
    party_size: int = Field(1, ge=1, le=8)
    player_ids: list[str] = Field(default_factory=list)
    guest_id: str | None = None  # PMS guest if hotel-staying
    reservation_id: str | None = None
    cart_count: int = Field(0, ge=0, le=4)
    notes: str | None = None
    charge_to_room: bool = False
    price_override: float | None = None
    payer_accounts: list[PlayerAccount] = Field(default_factory=list, max_length=8)
    expected_price: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    request_id: uuid.UUID | None = None


@router.get("/bookings")
async def list_bookings(
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    course_id: str | None = Query(None),
    status: str | None = Query(None),
    current_user: User = Depends(get_current_user),
    tournament_id: str | None = None,
    individual: bool = False,
) -> dict:
    db = get_system_db()
    q: dict[str, Any] = {"tenant_id": current_user.tenant_id}
    if tournament_id:
        q["tournament_id"] = tournament_id
    if individual:
        if tournament_id:
            raise HTTPException(422, "Tekil rezervasyon filtresi turnuvayla birlikte kullanılamaz")
        q.update({"tournament_id": None, "payer_accounts.0": {"$exists": False}})
    if course_id:
        q["course_id"] = course_id
    if status:
        q["status"] = status
    if date_from or date_to:
        zone = await timezone_for(db, current_user.tenant_id)
        try:
            lower = datetime.combine(calendar_date.fromisoformat(date_from), time.min, zone).astimezone(UTC) if date_from else None
            upper = datetime.combine(calendar_date.fromisoformat(date_to) + timedelta(days=1), time.min, zone).astimezone(UTC) if date_to else None
        except ValueError as exc:
            raise HTTPException(422, "Geçersiz çizelge tarihi") from exc
        if lower and upper:
            q.update(_tee_period(lower, upper))
        else:
            op = "$gte" if lower else "$lt"
            q["$expr"] = {op: [{"$convert": {"input": "$tee_time", "to": "date", "onError": None, "onNull": None}}, lower or upper]}
    cur = db.golf_tee_bookings.find(q, {"_id": 0}).sort("tee_time", 1).limit(500)
    return {"bookings": [d async for d in cur]}


async def _slot_has_capacity(tenant_id: str, course_id: str, tee_time_iso: str, party_size: int, capacity: int, exclude_id: str | None = None, session=None) -> tuple[bool, int]:
    db = get_system_db()
    q: dict[str, Any] = {
        "tenant_id": tenant_id,
        "course_id": course_id,
        **_tee_period(datetime.fromisoformat(tee_time_iso), datetime.fromisoformat(tee_time_iso) + timedelta(milliseconds=1)),
        "status": {"$in": ["confirmed", "checked_in", "completed"]},
    }
    if exclude_id:
        q["id"] = {"$ne": exclude_id}
    booked = 0
    async for d in db.golf_tee_bookings.find(q, {"party_size": 1}, session=session):
        booked += int(d.get("party_size", 1))
    return (booked + party_size <= capacity), booked


async def _player_double_booked(
    tenant_id: str,
    tee_time_iso: str,
    player_ids: list[str],
    guest_id: str | None,
    exclude_id: str | None = None,
    session=None,
) -> str | None:
    """Aynı oyuncu / aynı PMS misafirinin aynı tee saatinde başka bir
    rezervasyonda olmadığından emin ol. Çakışma varsa açıklayıcı
    mesaj döner; aksi halde None.
    """
    db = get_system_db()
    or_clauses: list[dict[str, Any]] = []
    if player_ids:
        or_clauses.append({"player_ids": {"$in": player_ids}})
    if guest_id:
        or_clauses.append({"guest_id": guest_id})
    if not or_clauses:
        return None
    q: dict[str, Any] = {
        "tenant_id": tenant_id,
        **_tee_period(datetime.fromisoformat(tee_time_iso), datetime.fromisoformat(tee_time_iso) + timedelta(milliseconds=1)),
        "status": {"$in": ["confirmed", "checked_in", "completed"]},
        "$or": or_clauses,
    }
    if exclude_id:
        q["id"] = {"$ne": exclude_id}
    doc = await db.golf_tee_bookings.find_one(q, session=session)
    if not doc:
        return None
    return f"Oyuncu çakışması: {doc.get('lead_player') or guest_id} aynı tee saatinde başka bir rezervasyonda ({doc.get('course_name')})"


@router.get("/price-quote")
async def price_quote(
    course_id: str = Query(...),
    tee_time: datetime = Query(...),
    party_size: int = Query(1, ge=1, le=8),
    cart_count: int = Query(0, ge=0, le=8),
    player_ids: list[str] = Query(default_factory=list),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Server price for a tee time, so the screen sends the fee the booking will use."""
    db = get_system_db()
    tenant_id = current_user.tenant_id
    course = await db.golf_courses.find_one({"id": course_id, "tenant_id": tenant_id}, {"_id": 0})
    if not course:
        raise HTTPException(404, "Kurs bulunamadı")
    zone = await timezone_for(db, tenant_id)
    requested = (tee_time if tee_time.tzinfo else tee_time.replace(tzinfo=UTC)).astimezone(UTC)
    priced = await apply_price_rules(db, tenant_id, course, requested.astimezone(zone))
    base = money(priced.get("green_fee", 0))
    roster = []
    if player_ids:
        roster = await db.golf_players.find({"tenant_id": tenant_id, "id": {"$in": player_ids}}, {"_id": 0}).to_list(len(player_ids))
    green = base * party_size + sum(player_green_fee(priced, player) - base for player in roster)
    total = green + money(priced.get("cart_fee", 0)) * cart_count
    return {"green_fee": float(base), "list_green_fee": float(money(course.get("green_fee", 0))),
            "price_rule": {"id": priced["price_rule_id"], "name": priced["price_rule_name"]} if priced.get("price_rule_id") else None,
            "green_total": float(green), "price": float(total), "currency": course.get("currency", "TRY")}


@router.post("/bookings")
async def create_booking(
    body: TeeBookingIn,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_spa_ops(current_user)
    await _ensure_indexes()
    db = get_system_db()
    tenant_id = current_user.tenant_id

    course = await db.golf_courses.find_one({"id": body.course_id, "tenant_id": tenant_id})
    if not course:
        raise HTTPException(404, "Kurs bulunamadı")

    interval = int(course["tee_interval_minutes"])

    original = body.tee_time
    requested = (original if original.tzinfo else original.replace(tzinfo=UTC)).astimezone(UTC)
    zone = await timezone_for(db, tenant_id)
    opens, closes = _course_hours(course, requested.astimezone(zone).date(), zone)
    if not opens <= requested < closes or course.get("active") is False:
        raise HTTPException(409, "Seçilen tee saati saha çalışma saatleri dışında")
    step = timedelta(minutes=interval)
    tee = opens + ((requested - opens) // step) * step
    tee_iso = tee.isoformat()
    accounts = body.payer_accounts
    player_ids = [a.player_id for a in accounts] if accounts else body.player_ids
    fingerprint = None
    if body.request_id:
        excluded = set() if body.tournament_id else {"tournament_id"}
        fingerprint = hashlib.sha256(body.model_dump_json(exclude=excluded).encode()).hexdigest()
    if accounts:
        if (not body.request_id or requested != tee or body.party_size != len(accounts) or
                not body.charge_to_room or body.price_override is not None or body.reservation_id or
                sum(a.cart_count for a in accounts) != body.cart_count or
                (body.player_ids and body.player_ids != player_ids)):
            raise HTTPException(422, "Oyuncu sayısı, tee saati ve kişi bazında kiralamaları kontrol edin")

    booking = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "course_id": body.course_id,
        "course_name": course["name"],
        "green_fee": course.get("green_fee", 0), "cart_fee": course.get("cart_fee", 0),
        "tee_time": tee_iso,
        "lead_player": body.lead_player,
        "party_size": body.party_size,
        "player_ids": player_ids,
        "cart_count": body.cart_count,
        "guest_id": body.guest_id,
        "reservation_id": body.reservation_id,
        "notes": body.notes,
        "charge_to_room": body.charge_to_room,
        "price": (body.price_override if body.price_override is not None else (course.get("green_fee", 0) * body.party_size + course.get("cart_fee", 0) * body.cart_count)),
        "currency": course.get("currency", "TRY"),
        "status": "confirmed",
        "created_at": datetime.now(UTC).isoformat(),
        "created_by": current_user.username,
    }

    async def _do_insert(session) -> dict:
        if body.request_id:
            existing = await db.golf_tee_bookings.find_one(
                {"tenant_id": tenant_id, "request_id": str(body.request_id)}, {"_id": 0}, session=session)
            if existing:
                if existing.get("request_fingerprint") != fingerprint:
                    raise HTTPException(409, "Aynı işlem numarasıyla farklı golf rezervasyonu gönderildi")
                return existing
            booking.update(request_id=str(body.request_id), request_fingerprint=fingerprint)
        current_course = await db.golf_courses.find_one({"id": body.course_id, "tenant_id": tenant_id}, session=session)
        if not current_course or current_course.get("active") is False or current_course.get("currency") != course.get("currency"):
            raise HTTPException(409, "Saha bilgileri değişti. Tee çizelgesini yenileyin")
        if not body.tournament_id and body.price_override is None:
            current_course = await apply_price_rules(db, tenant_id, current_course, tee.astimezone(zone), session)
            if current_course.get("price_rule_id"):
                booking.update(price_rule_id=current_course["price_rule_id"], price_rule_name=current_course["price_rule_name"],
                               list_green_fee=current_course["list_green_fee"])
        capacity = int(current_course["slot_capacity"])
        current_open, current_close = _course_hours(current_course, requested.astimezone(zone).date(), zone)
        current_step = timedelta(minutes=int(current_course["tee_interval_minutes"]))
        if not current_open <= requested < current_close or current_open + ((requested - current_open) // current_step) * current_step != tee:
            raise HTTPException(409, "Saha çizelgesi değişti. Tee saatini yeniden seçin")
        ok, booked_now = await _slot_has_capacity(
            tenant_id,
            body.course_id,
            tee_iso,
            body.party_size,
            capacity,
            session=session,
        )
        if not ok:
            raise HTTPException(409, f"Tee slot dolu ({booked_now}/{capacity} oyuncu kayıtlı)")
        # Aynı oyuncu/misafir aynı saatte başka bir bookingda mı?
        clash = await _player_double_booked(
            tenant_id,
            tee_iso,
            player_ids,
            body.guest_id,
            session=session,
        )
        if clash:
            raise HTTPException(409, clash)
        if body.tournament_id:
            event = await db.golf_tournaments.find_one({"tenant_id": tenant_id, "id": body.tournament_id}, session=session)
            if not event or body.course_id not in event["course_ids"] or tee.astimezone(zone).date().isoformat() != event["day"]:
                raise HTTPException(409, "Tee saati turnuvanın gününe ve sahasına ait olmalı")
            if len(player_ids) != body.party_size or not body.request_id or requested != tee or body.price_override is not None:
                raise HTTPException(422, "Turnuva için kayıtlı oyuncu ve çizelgedeki kesin tee saati gerekir")
            booking["tournament_id"] = event["id"]
        if len(set(player_ids)) != len(player_ids) or len(player_ids) > body.party_size:
            raise HTTPException(422, "Oyuncu listesi ve grup büyüklüğü uyuşmuyor")
        if accounts:
            rows = await price_player_accounts(db, tenant_id, current_course, accounts, session)
            booking.update(payer_accounts=rows, lead_player=rows[0]["player_name"],
                           price=round(sum(row["amount"] for row in rows), 2))
        else:
            base = money(current_course.get("green_fee", 0))
            green_total = base * body.party_size
            cart = money(current_course.get("cart_fee", 0))
            if player_ids and (current_course.get("member_green_fee") is not None or body.tournament_id):
                roster = await db.golf_players.find({"tenant_id": tenant_id, "id": {"$in": player_ids}}, session=session).to_list(len(player_ids))
                if len(roster) != len(player_ids):
                    raise HTTPException(409, "Seçilen oyuncu saha kataloğunda bulunamadı")
                green_total += sum(player_green_fee(current_course, player) - base for player in roster)
                if len(roster) == 1:
                    booking["lead_player"] = roster[0]["name"]
            booking.update(green_fee=float(base), green_total=float(green_total), cart_fee=float(cart),
                           price=body.price_override if body.price_override is not None else float(green_total + cart * body.cart_count))
        if body.expected_price is not None and money(body.expected_price) != money(booking["price"]):
            raise HTTPException(409, "Saha tarifesi değişti. Güncel fiyatı kontrol edin")
        await db.golf_tee_bookings.insert_one(dict(booking), session=session)
        return booking

    # Lock per (course, tee-time) to serialize concurrent bookings
    resources = [("tee_slot", f"{body.course_id}:{tee_iso}")]
    resources.extend(("golf_player_time", f"{pid}:{tee_iso}") for pid in sorted(set(player_ids)))
    if body.request_id:
        resources.append(("golf_request", str(body.request_id)))
    try:
        booking = await with_resource_locks(
            client=db.client,
            db=db,
            tenant_id=tenant_id,
            locks_collection="golf_locks",
            resources=resources,
            callback=_do_insert,
        )
    except HTTPException:
        raise
    except Exception as exc:
        if not is_replica_set_unavailable(exc):
            raise
        if accounts or body.request_id or not standalone_fallback_allowed():
            raise HTTPException(
                status_code=503,
                detail=("Golf rezervasyon servisi şu anda atomik garanti sağlayamıyor (Mongo replica set gerekli)."),
            )
        booking = await _do_insert(None)

    booking.pop("_id", None)
    return booking


class GolfStatusUpdate(BaseModel):
    status: str  # confirmed / checked_in / completed / no_show / cancelled


_GOLF_TRANSITIONS: dict[str, set[str]] = {
    "confirmed": {"checked_in", "no_show", "cancelled"},
    "checked_in": {"completed", "cancelled"},
    "completed": set(),
    "no_show": set(),
    "cancelled": set(),
}


@router.post("/bookings/{booking_id}/status")
async def change_booking_status(
    booking_id: str,
    body: GolfStatusUpdate,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_spa_ops(current_user)
    if body.status == "completed":
        require_finance(current_user)  # folio-impacting
    db = get_system_db()
    bk = await db.golf_tee_bookings.find_one({"id": booking_id, "tenant_id": current_user.tenant_id})
    if not bk:
        raise HTTPException(404, "Rezervasyon bulunamadı")
    cur_status = bk.get("status", "confirmed")
    if body.status not in _GOLF_TRANSITIONS.get(cur_status, set()):
        raise HTTPException(409, f"Geçersiz geçiş: {cur_status} → {body.status}")

    update = {"status": body.status, "updated_at": datetime.now(UTC).isoformat()}
    if body.status == "checked_in":
        update["checked_in_at"] = datetime.now(UTC).isoformat()
    if body.status == "completed":
        update["completed_at"] = datetime.now(UTC).isoformat()

    if body.status == "completed" and bk.get("charge_to_room") and (bk.get("reservation_id") or bk.get("payer_accounts")):
        await _post_to_folio(current_user.tenant_id, bk, actor_id=current_user.id, status_update=update)
        return {"ok": True, "status": "completed"}

    res = await db.golf_tee_bookings.update_one(
        {"id": booking_id, "tenant_id": current_user.tenant_id, "status": cur_status},
        {"$set": update},
    )
    if res.modified_count == 0:
        latest = await db.golf_tee_bookings.find_one({"id": booking_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
        return {"ok": True, "status": latest.get("status") if latest else body.status, "idempotent": True}
    return {"ok": True, "status": body.status}


@router.delete("/bookings/{booking_id}")
async def delete_booking(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    key = {"id": booking_id, "tenant_id": current_user.tenant_id}
    res = await db.golf_tee_bookings.delete_one({**key, "status": {"$ne": "completed"}, "folio_posted_at": None})
    if not res.deleted_count:
        if await db.golf_tee_bookings.find_one(key, {"_id": 1}):
            raise HTTPException(409, "Tamamlanmış veya folyoya işlenmiş golf rezervasyonu silinemez")
        raise HTTPException(404, "Rezervasyon bulunamadı")
    return {"ok": True}


async def _post_to_folio(tenant_id: str, bk: dict, *, actor_id=None, status_update=None) -> None:
    """Commit all player charges, integration references and completion together."""
    from shared_kernel.pos_idem import ensure_compound_unique

    db = get_system_db()
    await ensure_compound_unique(
        db.folio_postings, [("tenant_id", 1), ("dedup_key", 1)],
        partial_filter={"dedup_key": {"$type": "string"}}, name="uniq_folio_postings_dedup",
    )
    accounts = charge_accounts(bk)

    async def post(session):
        writes = []
        tariff = None
        for account in accounts:
            charge_id = bk["id"]
            description = f"Golf: {bk.get('course_name')} ({bk.get('party_size')} oyuncu)"
            if account.get("player_id"):
                charge_id = f"{bk['id']}:{account['player_id']}"
                description = f"Golf: {bk.get('course_name')} · {account['player_name']} · araba: {account['cart_count']}"
            dedup_key = f"golf_module:{charge_id}"
            previous = await db.folio_postings.find_one(
                {"tenant_id": tenant_id, "dedup_key": dedup_key}, session=session)
            if previous:
                continue
            if tariff is None:
                settings = await db.tenant_settings.find_one({"tenant_id": tenant_id}, session=session) or {}
                tariff = await applicable_tariff(db, tenant_id, bk, settings.get("business_date"), session)
            breakdown = golf_breakdown(account, tariff)
            result = await post_source_charge(db, tenant_id, {
                "kind": "golf", "id": charge_id, "booking_id": account["reservation_id"],
                **({"folio_id": account["folio_id"]} if account.get("folio_id") else {}),
                "gross": float(account["amount"]), "currency": bk.get("currency", "TRY"),
                "description": description, "tax": breakdown["vat"], "golf_tax": breakdown,
            }, actor_id or bk.get("created_by") or "golf", session=session)
            charge = result["charge"]
            if account.get("folio_id") and charge["folio_id"] != account["folio_id"]:
                raise HTTPException(409, "Folyo yönlendirmesi seçilen oyuncu hesabıyla çakışıyor")
            row = {
                "id": str(uuid.uuid4()), "tenant_id": tenant_id, "reservation_id": account["reservation_id"],
                "folio_id": charge["folio_id"], "folio_charge_id": charge["id"], "transaction_code": "GOLF",
                "description": description, "amount": charge["total"], "currency": bk.get("currency", "TRY"),
                "posting_type": "CHARGE", "posted_at": datetime.now(UTC).isoformat(), "source": "golf_module",
                "reference": bk["id"], "dedup_key": dedup_key,
            }
            if account.get("player_id"):
                row["player_id"] = account["player_id"]
            await db.folio_postings.insert_one(dict(row), session=session)
            writes.append(row)
        if status_update is not None:
            changed = await db.golf_tee_bookings.update_one(
                {"id": bk["id"], "tenant_id": tenant_id, "status": bk["status"]},
                {"$set": {**status_update, "folio_posted_at": status_update["completed_at"]}}, session=session,
            )
            if changed.matched_count != 1:
                raise HTTPException(409, "Golf rezervasyonu değişti. Tee çizelgesini yenileyin.")
        return writes

    resources = [("booking", bid) for bid in sorted({a["reservation_id"] for a in accounts})]
    postings = await with_resource_locks(client=db.client, db=db, tenant_id=tenant_id,
        locks_collection="folio_locks", resources=resources, callback=post)
    for posting in postings:
        await _publish_golf_posting(tenant_id, posting)


async def _publish_golf_posting(tenant_id, posting):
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
                "transaction_code": "GOLF",
                "description": posting["description"],
                "amount": posting["amount"],
                "currency": posting["currency"],
                "posted_at": posting["posted_at"],
            },
            message_id=f"golf-{posting['id']}",
        )
    except Exception as exc:
        import logging

        logging.getLogger("golf").warning("Xchange POSTING_CHARGE publish failed (best-effort): %s", exc)


# ─── Daily summary ──────────────────────────────────────────────
@router.get("/daily-summary")
async def daily_summary(
    date: str | None = Query(None),
    current_user: User = Depends(get_current_user),
) -> dict:
    db = get_system_db()
    zone = await timezone_for(db, current_user.tenant_id)
    target = date or datetime.now(zone).date().isoformat()
    start = datetime.fromisoformat(target).replace(tzinfo=zone)
    cur = db.golf_tee_bookings.find(
        {
            "tenant_id": current_user.tenant_id,
            **_tee_period(start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)),
        },
        {"_id": 0},
    )
    items = [d async for d in cur]
    by_status: dict[str, int] = {}
    revenue = 0.0
    rounds_played = 0
    for b in items:
        by_status[b["status"]] = by_status.get(b["status"], 0) + 1
        if b["status"] == "completed":
            revenue += float(b.get("price", 0))
            rounds_played += int(b.get("party_size", 1))
    return {
        "date": target,
        "total": len(items),
        "rounds_played": rounds_played,
        "by_status": by_status,
        "revenue": round(revenue, 2),
    }


# ── v97 architect-DL: Explicit folio-post endpoint ─────────────
# Status='completed' geçişinde dahili _post_to_folio çağrılır; ancak
# operatör elle bir bookingı folyoya basmak isteyebilir (örn. paket
# satışı, geç ücretlendirme). Bu uç idempotent: aynı booking için
# ikinci posting reddedilir.
class FolioPostIn(BaseModel):
    amount_override: float | None = None


@router.post("/bookings/{booking_id}/folio-post")
async def post_booking_to_folio(
    booking_id: str,
    body: FolioPostIn = FolioPostIn(),
    current_user: User = Depends(get_current_user),
    _perm: object = None,
) -> dict:
    require_finance(current_user)  # folio-impacting
    db = get_system_db()
    bk = await db.golf_tee_bookings.find_one({"id": booking_id, "tenant_id": current_user.tenant_id})
    if not bk:
        raise HTTPException(404, "Rezervasyon bulunamadı")
    if bk.get("payer_accounts"):
        raise HTTPException(409, "Oyuncu hesapları tur tamamlanırken birlikte işlenir")
    if not bk.get("reservation_id"):
        raise HTTPException(400, "Rezervasyon bir oda hesabına bağlı değil")

    # Idempotency — aynı booking için folyoda posting var mı?
    existing = await db.folio_postings.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "reference": booking_id,
            "transaction_code": "GOLF",
        }
    )
    if existing:
        raise HTTPException(409, "Bu rezervasyon için folyo postingi zaten mevcut")

    if body.amount_override is not None:
        bk = {**bk, "price": body.amount_override}
    await _post_to_folio(current_user.tenant_id, bk, actor_id=current_user.id)
    await db.golf_tee_bookings.update_one(
        {"id": booking_id, "tenant_id": current_user.tenant_id},
        {"$set": {"folio_posted_at": datetime.now(UTC).isoformat()}},
    )
    return {"ok": True, "amount": float(bk.get("price", 0)), "currency": bk.get("currency", "TRY")}
