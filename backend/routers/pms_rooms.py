"""
PMS Rooms Router — Extracted from routers/pms.py (Stage 1 decomposition)
Room CRUD, bulk operations, CSV import, image upload.
"""

import csv
import io
import logging
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from modules.pms_core.role_permission_service import require_op  # v101 DW

logger = logging.getLogger(__name__)

from core.channel_mapping_issues import is_mapping_hold
from core.database import db
from core.helpers import require_module
from core.pagination import PaginationParams, paginate
from core.security import get_current_user
from models.enums import CompanyStatus
from models.schemas import Room, RoomCreate, User
from modules.pms_core.room_occupancy import guest_in_room

UPLOAD_DIR = Path(os.environ.get("UPLOAD_DIR", str(Path(__file__).resolve().parent.parent / "uploads")))

router = APIRouter(prefix="/api", tags=["pms"])


def _room_limit(tenant: dict | None) -> int | None:
    """Otelin oda üst sınırı; tanımlı değilse sınır yok.

    ``total_rooms`` yalnız bulut paketlerinde (yönetim panelinden otel
    açılırken) yazılır. Otele kurulan sistemde ya da eski kayıtlarda alan
    yoktur; önceden bu durumda sessizce 50 oda sınırı uygulanıyordu.
    """
    raw = (tenant or {}).get("total_rooms")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


async def _room_limit_state(db, tenant_id: str) -> tuple[int | None, int]:
    tenant = await db.tenants.find_one({"id": tenant_id}, {"_id": 0, "total_rooms": 1}) or {}
    current = await db.rooms.count_documents({"tenant_id": tenant_id, "is_active": True})
    return _room_limit(tenant), current


def _ensure_room_capacity(max_rooms: int | None, current_rooms: int, adding: int) -> None:
    if max_rooms is not None and current_rooms + adding > max_rooms:
        raise HTTPException(status_code=400, detail=f"Oda limitinizi aştınız! Mevcut paketiniz en fazla {max_rooms} odaya izin veriyor.")


def _invalidate_room_list_caches(tenant_id: str) -> None:
    """Drop room-list snapshots after a room configuration mutation."""
    if not tenant_id or not all(ch.isalnum() or ch in {"-", "_"} for ch in tenant_id):
        return
    try:
        from redis_cache import redis_cache

        if redis_cache:
            redis_cache.clear_pattern(f"rooms:{tenant_id}:*")
    except Exception:
        logger.debug("pms_rooms: redis room cache invalidation failed", exc_info=True)
    try:
        from cache_warmer import cache_warmer

        if cache_warmer:
            cache_warmer.invalidate(f"rooms:{tenant_id}")
    except Exception:
        logger.debug("pms_rooms: warmed room cache invalidation failed", exc_info=True)


# ── Local models ──


class RoomCsvImportResponse(BaseModel):
    created: int
    skipped: int
    errors: int
    skipped_room_numbers: list[str] = []
    error_rows: list[dict[str, Any]] = []


class RoomBulkRangeRequest(BaseModel):
    """Create many rooms quickly using a numeric range.

    Supports:
    - prefix (optional): e.g. "A" -> A101, A102 ...
    - start/end inclusive
    """

    prefix: str | None = None
    start_number: int
    end_number: int
    floor: int
    room_type: str
    capacity: int = Field(2, ge=1, le=100)
    base_price: float = Field(0, ge=0, le=1e9)
    amenities: list[str] = []
    view: str | None = None
    bed_type: str | None = None


class RoomBulkTemplateRequest(BaseModel):
    """Create N rooms based on a template.

    Supports prefix + starting number to auto-generate unique room_number values.
    """

    prefix: str | None = None
    start_number: int = 1
    count: int
    floor: int
    room_type: str
    capacity: int = Field(2, ge=1, le=100)
    base_price: float = Field(0, ge=0, le=1e9)
    amenities: list[str] = []
    view: str | None = None
    bed_type: str | None = None


class RoomBulkCreateResponse(BaseModel):
    created: int
    skipped: int


class RoomBulkDeleteRequest(BaseModel):
    """Soft-delete many rooms in one request.

    Supports:
    - ids: explicit room ids
    - room_numbers: explicit room numbers
    - prefix + start/end numeric range

    Safety:
    - requires confirm_text == 'DELETE'
    - blocks rooms with active/checked_in bookings in date range
    """

    ids: list[str] | None = None
    room_numbers: list[str] | None = None

    prefix: str | None = None
    start_number: int | None = None
    end_number: int | None = None

    confirm_text: str


class RoomBulkDeleteResponse(BaseModel):
    to_delete: int
    deleted: int
    blocked: int
    blocked_rooms: list[str] = []
    deleted_room_numbers: list[str] = []

    rooms: list[Room] = []
    skipped_room_numbers: list[str] = []


# ── Routes ──


@router.post("/pms/rooms", response_model=Room)
async def create_room(
    room_data: RoomCreate,
    current_user: User = Depends(get_current_user),
    _perm: None = Depends(require_op("manage_rooms")),
    _: None = Depends(require_module("pms")),
):
    from core.database import db

    max_rooms, current_rooms = await _room_limit_state(db, current_user.tenant_id)
    _ensure_room_capacity(max_rooms, current_rooms, 1)
    # Toplu ekleme ve CSV aktarımı aynı numarayı atlıyordu; tek oda ekleme
    # ise ikinci bir "301" yaratıyordu (takvim ve kat hizmetlerinde çift oda).
    duplicate = await db.rooms.find_one(
        {"tenant_id": current_user.tenant_id, "room_number": room_data.room_number,
         "$or": [{"is_active": True}, {"is_active": {"$exists": False}}]},
        {"_id": 1},
    )
    if duplicate:
        raise HTTPException(status_code=409, detail=f"{room_data.room_number} numaralı oda zaten var.")
    room = Room(tenant_id=current_user.tenant_id, **room_data.model_dump())
    room_dict = room.model_dump()
    room_dict["created_at"] = room_dict["created_at"].isoformat()
    await db.rooms.insert_one(room_dict)
    _invalidate_room_list_caches(current_user.tenant_id)
    return room


# Average cleaning estimates in minutes — must match
# modules/pms_core/auto_housekeeping_service.py:CLEANING_TIMES
_CLEANING_ESTIMATE_BY_TYPE = {
    "Standard": 30,
    "Deluxe": 40,
    "Suite": 55,
    "Presidential": 75,
    "default": 35,
}


def _hk_estimate_for(room: dict) -> int:
    return _CLEANING_ESTIMATE_BY_TYPE.get(
        room.get("room_type") or "default",
        _CLEANING_ESTIMATE_BY_TYPE["default"],
    )


async def _enrich_rooms_with_housekeeping(tenant_id: str, rooms: list[dict], *, refresh_status: bool = False) -> list[dict]:
    """Aktif housekeeping görevlerinden gerçek süre/personel/ilerleme bilgisini
    her oda için `housekeeping` subdoc'una ekler. Mobil HK uygulaması
    `/api/housekeeping/start-cleaning/{room_id}` çağırdığında oda belgesinde
    `current_task_id` + `cleaning_started_at` set edilir; burada o görevi
    okuyup canlı durum çıkarıyoruz. Cache'lenmemeli — anlık gösterim için.
    """
    # Cached room snapshots can predate a mobile task completion (which writes
    # housekeeping_status/room_status) or a maintenance block. Refresh these
    # operational fields (including DND) in one tenant-scoped read, without mutating the cache
    # itself or including guest/financial data.
    rooms = [dict(room) for room in rooms]
    status_fields = ("status", "room_status", "housekeeping_status", "hk_status")
    if refresh_status:
        room_ids = [room["id"] for room in rooms if room.get("id")]
        if room_ids:
            fields = (*status_fields, "dnd", "cleaning_started_at", "current_task_id", "assigned_cleaner")
            projection = {"_id": 0, "id": 1, **dict.fromkeys(fields, 1)}
            current_by_id = {
                room["id"]: room
                async for room in db.rooms.find({
                    "tenant_id": tenant_id,
                    "id": {"$in": room_ids},
                    "$and": [
                        {"$or": [{"is_active": True}, {"is_active": {"$exists": False}}]},
                        {"$or": [{"is_virtual": False}, {"is_virtual": {"$exists": False}}]},
                    ],
                }, projection)
            }
            # A cache hit must not resurrect deleted, inactive or virtual rooms.
            rooms = [room for room in rooms if room.get("id") in current_by_id]
            for room in rooms:
                current = current_by_id[room["id"]]
                for field in fields:
                    if field in current:
                        room[field] = current[field]
                    else:
                        room.pop(field, None)

    target_rooms = [r for r in rooms if any(r.get(field) in ("dirty", "cleaning") for field in status_fields)]
    if not target_rooms:
        return rooms

    # Aktif task'ları tek sorguda topla (room_id veya current_task_id)
    task_ids = {r.get("current_task_id") for r in target_rooms if r.get("current_task_id")}
    room_ids = {r.get("id") for r in target_rooms if r.get("id")}

    tasks_by_room: dict[str, dict] = {}
    if task_ids or room_ids:
        # Aktif statü filtresi her iki branch'e de uygulanır — odanın
        # `current_task_id` alanı bayatlamış (completed/cancelled task'a
        # işaret ediyor) olabilir; bu durumda bayat görevi seçip yanlış
        # ilerleme göstermeyi önlüyoruz.
        active_statuses = ["pending", "in_progress"]
        or_conds: list[dict] = []
        if task_ids:
            or_conds.append(
                {
                    "id": {"$in": list(task_ids)},
                    "status": {"$in": active_statuses},
                }
            )
        if room_ids:
            or_conds.append(
                {
                    "room_id": {"$in": list(room_ids)},
                    "status": {"$in": active_statuses},
                }
            )
        cursor = db.housekeeping_tasks.find(
            {"tenant_id": tenant_id, "$or": or_conds},
            {
                "_id": 0,
                "id": 1,
                "room_id": 1,
                "status": 1,
                "started_at": 1,
                "estimated_minutes": 1,
                "assigned_to": 1,
                "assigned_to_name": 1,
                "priority": 1,
                "task_type": 1,
            },
        )
        async for t in cursor:
            rid = t.get("room_id")
            if not rid:
                continue
            existing = tasks_by_room.get(rid)
            # in_progress'i pending'e tercih et
            if existing is None or (existing.get("status") != "in_progress" and t.get("status") == "in_progress"):
                tasks_by_room[rid] = t

    now = datetime.now(UTC)
    for room in target_rooms:
        rid = room.get("id")
        task = tasks_by_room.get(rid) if rid else None
        estimated = _hk_estimate_for(room)
        hk: dict[str, Any] = {
            "state": "waiting",  # waiting | in_progress
            "estimated_minutes": estimated,
            "elapsed_minutes": None,
            "progress_pct": None,
            "started_at": None,
            "assigned_to_name": room.get("assigned_cleaner"),
            "task_id": room.get("current_task_id"),
            "task_type": None,
            "priority": None,
        }
        if task:
            hk["task_id"] = task.get("id") or hk["task_id"]
            hk["task_type"] = task.get("task_type")
            hk["assigned_to_name"] = task.get("assigned_to_name") or task.get("assigned_to") or hk["assigned_to_name"]
            hk["estimated_minutes"] = task.get("estimated_minutes") or estimated
            hk["priority"] = task.get("priority")
            started_raw = task.get("started_at") or room.get("cleaning_started_at")
            if task.get("status") == "in_progress" and started_raw:
                try:
                    started_dt = started_raw if isinstance(started_raw, datetime) else datetime.fromisoformat(str(started_raw).replace("Z", "+00:00"))
                    if started_dt.tzinfo is None:
                        started_dt = started_dt.replace(tzinfo=UTC)
                    elapsed = max(0.0, (now - started_dt).total_seconds() / 60.0)
                    hk["state"] = "in_progress"
                    hk["started_at"] = started_dt.isoformat()
                    hk["elapsed_minutes"] = round(elapsed, 1)
                    if hk["estimated_minutes"]:
                        pct = (elapsed / hk["estimated_minutes"]) * 100.0
                        hk["progress_pct"] = round(min(100.0, max(0.0, pct)), 1)
                except (ValueError, TypeError):
                    pass
        elif any(room.get(field) == "cleaning" for field in status_fields) and room.get("cleaning_started_at"):
            # Task kaydı yoksa bile oda alanından çıkar
            try:
                started_raw = room["cleaning_started_at"]
                started_dt = started_raw if isinstance(started_raw, datetime) else datetime.fromisoformat(str(started_raw).replace("Z", "+00:00"))
                if started_dt.tzinfo is None:
                    started_dt = started_dt.replace(tzinfo=UTC)
                elapsed = max(0.0, (now - started_dt).total_seconds() / 60.0)
                hk["state"] = "in_progress"
                hk["started_at"] = started_dt.isoformat()
                hk["elapsed_minutes"] = round(elapsed, 1)
                if estimated:
                    hk["progress_pct"] = round(min(100.0, (elapsed / estimated) * 100.0), 1)
            except (ValueError, TypeError):
                pass
        room["housekeeping"] = hk

    return rooms


@router.get("/pms/rooms")
async def get_rooms(
    p: PaginationParams = Depends(paginate(default_limit=500, max_limit=2000)),
    status: str | None = None,
    room_type: str | None = None,
    view: str | None = None,
    amenity: str | None = None,
    search: str | None = None,
    include_virtual: bool = False,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """Get rooms with pagination - Optimized for large properties (550+ rooms)"""
    limit, offset = p.limit, p.offset

    # For small queries with filters, skip cache. NOTE: `search` MUST be in this
    # guard — otherwise a search request would be served the cached FULL list and
    # the room_number filter below would be silently ignored (global search bug).
    use_cache = offset == 0 and not status and not room_type and not view and not amenity and not search and not include_virtual and limit >= 100

    # Try Redis cache first (FASTEST!) - only for full list
    if use_cache:
        try:
            from redis_cache import redis_cache

            if redis_cache:
                cache_key = f"rooms:{current_user.tenant_id}:limit{limit}:nv"
                cached = redis_cache.get(cache_key)
                if cached and len(cached) >= limit:
                    # Filter virtual from cached data
                    base = [r for r in cached if not r.get("is_virtual")]
                    enriched = await _enrich_rooms_with_housekeeping(current_user.tenant_id, base, refresh_status=True)
                    if len(enriched) == len(base):
                        return enriched
        except Exception:
            logger.debug("pms_rooms: redis cache read failed", exc_info=True)

        # Check pre-warmed cache second
        from cache_warmer import cache_warmer

        if cache_warmer:
            cached_data = cache_warmer.get_cached(f"rooms:{current_user.tenant_id}", require_complete=True)
            # A short cached list proves only its warm-time count. Bulk room
            # inserts can append inventory before that snapshot expires, so
            # only a fresh DB page may establish pagination completion.
            if cached_data is not None and len(cached_data) >= limit:
                # Process cached data quickly
                rooms = []
                for cached_room in cached_data[:limit]:  # Apply limit to cached data
                    room = dict(cached_room)
                    # Skip virtual rooms
                    if room.get("is_virtual"):
                        continue
                    # Ensure tenant_id is present
                    if "tenant_id" not in room:
                        room["tenant_id"] = current_user.tenant_id

                    if "floor" in room and isinstance(room["floor"], str):
                        try:
                            room["floor"] = int(room["floor"])
                        except Exception:
                            room["floor"] = 1
                    elif "floor" not in room:
                        room["floor"] = 1

                    if "capacity" not in room and "max_occupancy" in room:
                        room["capacity"] = room["max_occupancy"]
                    elif "capacity" not in room:
                        room["capacity"] = 2

                    rooms.append(room)
                enriched = await _enrich_rooms_with_housekeeping(current_user.tenant_id, rooms, refresh_status=True)
                if len(enriched) == len(rooms):
                    return enriched
                # A deleted room must not turn a full first page into a short
                # page; mobile readers use that boundary to prove completion.
                cache_warmer.invalidate(f"rooms:{current_user.tenant_id}")

    # Build query with filters
    # Backward compatible: old room docs may not have is_active field.
    active_cond = {"$or": [{"is_active": True}, {"is_active": {"$exists": False}}]}
    base_conds = [active_cond]
    if not include_virtual:
        base_conds.append({"$or": [{"is_virtual": False}, {"is_virtual": {"$exists": False}}]})
    query = {
        "tenant_id": current_user.tenant_id,
        "$and": base_conds,
    }
    if status:
        query["status"] = status
    if room_type:
        query["room_type"] = room_type
    if view:
        query["view"] = view
    if amenity:
        query["amenities"] = amenity
    if search and search.strip():
        # Global search / oda-no araması: room_number üzerinde tenant-scoped
        # anchored prefix (case-insensitive). Anchored `^` regex (tenant_id,
        # room_number) index'ini kullanabilir; escape ile regex-injection yok.
        import re as _re

        safe_s = _re.escape(search.strip().replace("\x00", ""))
        query["room_number"] = {"$regex": f"^{safe_s}", "$options": "i"}

    # Fallback: Ultra-minimal projection with pagination
    # cleaning_started_at/current_task_id/assigned_cleaner: HK enrichment için
    projection = {
        "_id": 0,
        "id": 1,
        "room_number": 1,
        "room_type": 1,
        "status": 1,
        "room_status": 1,
        "housekeeping_status": 1,
        "hk_status": 1,
        "dnd": 1,
        "floor": 1,
        "capacity": 1,
        "max_occupancy": 1,
        "base_price": 1,
        "tenant_id": 1,
        "amenities": 1,
        "view": 1,
        "bed_type": 1,
        "images": 1,
        "is_virtual": 1,
        "cleaning_started_at": 1,
        "current_task_id": 1,
        "assigned_cleaner": 1,
        "stress_seed": 1,
        "stress_prefix": 1,
        "room_move_target": 1,
    }
    # F8A tur-13 fix: stable sort by `_id` is REQUIRED for deterministic
    # pagination. Without it, MongoDB's `skip(offset).limit(limit)` can return
    # non-stable ordering after delete+insert cycles (storage engine recycles
    # slots) — paginated callers (e.g. e2e stress `fetchAllByPrefix` with 3
    # pages × 200 to cover 560 rooms) can MISS docs that landed in the last
    # batch (extras with `room_move_target=True`), even when no concurrent
    # writes occur. Symptom in CI: seed inserts 60 extras → fetch returns 0
    # extras → setup precondition `fetchedExtras>=50` FAIL. `_id` is the only
    # collection-wide unique index always present, so it's the safest sort key.
    rooms_raw = await db.rooms.find(query, projection).sort("_id", 1).skip(offset).limit(limit).to_list(limit)

    # Fix field mapping
    rooms = []
    for room in rooms_raw:
        # Convert floor to int if it's string
        if "floor" in room and isinstance(room["floor"], str):
            try:
                room["floor"] = int(room["floor"])
            except Exception:
                room["floor"] = 1
        elif "floor" not in room:
            room["floor"] = 1

        # Map max_occupancy to capacity if needed
        if "capacity" not in room and "max_occupancy" in room:
            room["capacity"] = room["max_occupancy"]
        elif "capacity" not in room:
            room["capacity"] = 2

        rooms.append(room)

    # Cache result in Redis for 30 seconds (only for full lists)
    # NOT: HK enrichment cache'lenmez — anlık değişen alanlar (started_at,
    # elapsed) için her okuyuşta canlı hesaplanır.
    if use_cache:
        try:
            from redis_cache import redis_cache

            if redis_cache:
                cache_key = f"rooms:{current_user.tenant_id}:limit{limit}:nv"
                redis_cache.set(cache_key, rooms, ttl=30)
        except Exception:
            logger.debug("pms_rooms: redis cache write failed", exc_info=True)

    return await _enrich_rooms_with_housekeeping(current_user.tenant_id, rooms)


@router.post("/pms/rooms/bulk/range", response_model=RoomBulkCreateResponse)
async def bulk_create_rooms_range(
    payload: RoomBulkRangeRequest,
    current_user: User = Depends(get_current_user),
    _perm: None = Depends(require_op("manage_rooms")),
    _: None = Depends(require_module("pms")),
):
    from core.database import db

    max_rooms, current_rooms = await _room_limit_state(db, current_user.tenant_id)
    _ensure_room_capacity(max_rooms, current_rooms, max(0, payload.end_number - payload.start_number + 1))
    if payload.end_number < payload.start_number:
        raise HTTPException(status_code=400, detail="end_number start_number'dan kucuk olamaz")
    if payload.end_number - payload.start_number + 1 > 2000:
        raise HTTPException(status_code=400, detail="Tek seferde maksimum 2000 oda olusturabilirsiniz")

    prefix = (payload.prefix or "").strip()

    created_rooms: list[Room] = []
    skipped: list[str] = []

    existing = await db.rooms.find(
        {"tenant_id": current_user.tenant_id},
        {"_id": 0, "room_number": 1},
    ).to_list(5000)
    existing_numbers = {r.get("room_number") for r in existing if r.get("room_number")}

    docs = []
    for n in range(payload.start_number, payload.end_number + 1):
        room_number = f"{prefix}{n}"
        if room_number in existing_numbers:
            skipped.append(room_number)
            continue

        room = Room(
            tenant_id=current_user.tenant_id,
            room_number=room_number,
            room_type=payload.room_type,
            floor=payload.floor,
            capacity=payload.capacity,
            base_price=payload.base_price,
            amenities=payload.amenities,
            view=payload.view,
            bed_type=payload.bed_type,
        )
        room_dict = room.model_dump()
        room_dict["created_at"] = room_dict["created_at"].isoformat()
        docs.append(room_dict)
        created_rooms.append(room)

    if docs:
        await db.rooms.insert_many(docs)

    return RoomBulkCreateResponse(
        created=len(created_rooms),
        skipped=len(skipped),
        rooms=created_rooms,
        skipped_room_numbers=skipped,
    )


@router.post("/pms/rooms/bulk/template", response_model=RoomBulkCreateResponse)
async def bulk_create_rooms_template(
    payload: RoomBulkTemplateRequest,
    current_user: User = Depends(get_current_user),
    _perm: None = Depends(require_op("manage_rooms")),
    _: None = Depends(require_module("pms")),
):
    from core.database import db

    max_rooms, current_rooms = await _room_limit_state(db, current_user.tenant_id)
    _ensure_room_capacity(max_rooms, current_rooms, max(0, payload.count))
    if payload.count <= 0:
        raise HTTPException(status_code=400, detail="count 0'dan buyuk olmali")
    if payload.count > 2000:
        raise HTTPException(status_code=400, detail="Tek seferde maksimum 2000 oda olusturabilirsiniz")

    prefix = (payload.prefix or "").strip()

    existing = await db.rooms.find(
        {"tenant_id": current_user.tenant_id},
        {"_id": 0, "room_number": 1},
    ).to_list(5000)
    existing_numbers = {r.get("room_number") for r in existing if r.get("room_number")}

    created_rooms: list[Room] = []
    skipped: list[str] = []
    docs = []

    current = payload.start_number
    created_count = 0
    safety = 0
    while created_count < payload.count:
        safety += 1
        if safety > payload.count + 5000:
            raise HTTPException(status_code=400, detail="Oda numarasi uretiminde cok fazla cakisma olustu")

        room_number = f"{prefix}{current}"
        current += 1

        if room_number in existing_numbers:
            skipped.append(room_number)
            continue

        room = Room(
            tenant_id=current_user.tenant_id,
            room_number=room_number,
            room_type=payload.room_type,
            floor=payload.floor,
            capacity=payload.capacity,
            base_price=payload.base_price,
            amenities=payload.amenities,
            view=payload.view,
            bed_type=payload.bed_type,
        )
        room_dict = room.model_dump()
        room_dict["created_at"] = room_dict["created_at"].isoformat()
        docs.append(room_dict)
        created_rooms.append(room)
        existing_numbers.add(room_number)
        created_count += 1

    if docs:
        await db.rooms.insert_many(docs)

    return RoomBulkCreateResponse(
        created=len(created_rooms),
        skipped=len(skipped),
        rooms=created_rooms,
        skipped_room_numbers=skipped,
    )


@router.post("/pms/rooms/bulk/delete", response_model=RoomBulkDeleteResponse)
async def bulk_delete_rooms(
    payload: RoomBulkDeleteRequest,
    current_user: User = Depends(get_current_user),
    _perm: None = Depends(require_op("manage_rooms")),
    _: None = Depends(require_module("pms")),
):
    # Permission: super_admin only

    if (payload.confirm_text or "").strip().upper() != "DELETE":
        raise HTTPException(status_code=400, detail="Silme islemini onaylamak icin 'DELETE' yazmalisiniz")

    target_ids = set(payload.ids or [])
    target_numbers = {rn.strip() for rn in (payload.room_numbers or []) if rn and rn.strip()}

    if payload.start_number is not None or payload.end_number is not None:
        if payload.start_number is None or payload.end_number is None:
            raise HTTPException(status_code=400, detail="Range icin start_number ve end_number zorunlu")
        if payload.end_number < payload.start_number:
            raise HTTPException(status_code=400, detail="end_number start_number'dan kucuk olamaz")
        if payload.end_number - payload.start_number + 1 > 2000:
            raise HTTPException(status_code=400, detail="Tek seferde maksimum 2000 oda silebilirsiniz")

        prefix = (payload.prefix or "").strip()
        for n in range(payload.start_number, payload.end_number + 1):
            target_numbers.add(f"{prefix}{n}")

    if not target_ids and not target_numbers:
        raise HTTPException(status_code=400, detail="Silinecek oda secilmedi")

    query: dict[str, Any] = {
        "tenant_id": current_user.tenant_id,
        "$or": [{"is_active": True}, {"is_active": {"$exists": False}}],
    }
    or_clauses = []
    if target_ids:
        or_clauses.append({"id": {"$in": list(target_ids)}})
    if target_numbers:
        or_clauses.append({"room_number": {"$in": list(target_numbers)}})
    if or_clauses:
        query["$or"] = or_clauses

    rooms = await db.rooms.find(query, {"_id": 0, "id": 1, "room_number": 1}).to_list(5000)

    room_ids = [r["id"] for r in rooms]
    if not room_ids:
        return RoomBulkDeleteResponse(to_delete=0, deleted=0, blocked=0)

    active_bookings = await db.bookings.find(
        {
            "tenant_id": current_user.tenant_id,
            "room_id": {"$in": room_ids},
            "status": {"$in": ["confirmed", "checked_in"]},
            "is_active": True,
        },
        {"_id": 0, "room_id": 1},
    ).to_list(5000)

    blocked_room_ids = {b.get("room_id") for b in active_bookings if b.get("room_id")}

    to_delete_rooms = [r for r in rooms if r["id"] not in blocked_room_ids]
    blocked_rooms = [r["room_number"] for r in rooms if r["id"] in blocked_room_ids]

    now = datetime.now(UTC).isoformat()

    deleted_numbers: list[str] = []
    if to_delete_rooms:
        ids_to_delete = [r["id"] for r in to_delete_rooms]
        deleted_numbers = [r["room_number"] for r in to_delete_rooms]
        await db.rooms.update_many(
            {"tenant_id": current_user.tenant_id, "id": {"$in": ids_to_delete}},
            {"$set": {"is_active": False, "deleted_at": now}},
        )

    return RoomBulkDeleteResponse(
        to_delete=len(rooms),
        deleted=len(to_delete_rooms),
        blocked=len(blocked_rooms),
        blocked_rooms=blocked_rooms,
        deleted_room_numbers=deleted_numbers,
    )


@router.post("/pms/rooms/import-csv", response_model=RoomCsvImportResponse)
async def import_rooms_csv(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    _perm: None = Depends(require_op("manage_rooms")),
    _: None = Depends(require_module("pms")),
):
    from core.database import db

    max_rooms, current_rooms = await _room_limit_state(db, current_user.tenant_id)

    # CSV rows limit safety
    MAX_ROWS = 2000

    if not (file.filename or "").lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Lutfen .csv dosyasi yukleyin")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="CSV dosyasi bos")
    if len(content) > 2 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="CSV dosyasi cok buyuk (max 2MB)")

    decoded = content.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(decoded))

    required = {"room_number", "room_type", "floor", "capacity", "base_price"}
    header = {h.strip() for h in (reader.fieldnames or []) if h}
    missing = sorted(required - header)
    if missing:
        raise HTTPException(status_code=400, detail=f"Eksik kolonlar: {', '.join(missing)}")

    existing = await db.rooms.find(
        {"tenant_id": current_user.tenant_id},
        {"_id": 0, "room_number": 1},
    ).to_list(10000)
    existing_numbers = {r.get("room_number") for r in existing if r.get("room_number")}

    created = 0
    skipped_numbers: list[str] = []
    error_rows: list[dict[str, Any]] = []
    docs = []

    for idx, row in enumerate(reader, start=2):  # header is row 1
        if idx > MAX_ROWS + 1:
            break

        try:
            room_number = (row.get("room_number") or "").strip()
            if not room_number:
                raise ValueError("room_number bos")

            if room_number in existing_numbers:
                skipped_numbers.append(room_number)
                continue

            room_type = (row.get("room_type") or "standard").strip() or "standard"
            floor = int((row.get("floor") or "1").strip() or 1)
            capacity = int((row.get("capacity") or "2").strip() or 2)
            base_price = float((row.get("base_price") or "0").strip() or 0)
            if not 1 <= capacity <= 100:
                raise ValueError("kapasite 1-100 arasinda olmali")
            if not 0 <= base_price <= 1e9:
                raise ValueError("fiyat negatif olamaz")

            view_val = (row.get("view") or "").strip() or None
            bed_type = (row.get("bed_type") or "").strip() or None

            amenities_raw = (row.get("amenities") or "").strip()
            amenities = [a.strip() for a in amenities_raw.split("|") if a.strip()] if amenities_raw else []

            room = Room(
                tenant_id=current_user.tenant_id,
                room_number=room_number,
                room_type=room_type,
                floor=floor,
                capacity=capacity,
                base_price=base_price,
                amenities=amenities,
                view=view_val,
                bed_type=bed_type,
            )
            # Sınır, oda listeye eklenmeden önce denetlenir; önceden fazla
            # oda önce eklenip sonra hata satırı yazıldığı için sınır aşılıyordu.
            if max_rooms is not None and current_rooms + created + 1 > max_rooms:
                raise HTTPException(status_code=400, detail=f"Oda limitinizi aştınız! Mevcut paketiniz en fazla {max_rooms} odaya izin veriyor. Sadece ilk {created} oda eklenecek kapasite var.")
            room_dict = room.model_dump()
            room_dict["created_at"] = room_dict["created_at"].isoformat()
            docs.append(room_dict)
            existing_numbers.add(room_number)
            created += 1
        except Exception as e:
            error_rows.append({"row_number": idx, "error": str(e)})

    if docs:
        await db.rooms.insert_many(docs)

    return RoomCsvImportResponse(
        created=created,
        skipped=len(skipped_numbers),
        errors=len(error_rows),
        skipped_room_numbers=skipped_numbers,
        error_rows=error_rows[:50],
    )


@router.post("/pms/rooms/{room_id}/images")
async def upload_room_images(
    room_id: str,
    files: list[UploadFile] = File(...),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    room = await db.rooms.find_one({"id": room_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not room:
        raise HTTPException(status_code=404, detail="Room not found")

    room_folder = UPLOAD_DIR / current_user.tenant_id / "rooms" / room_id
    room_folder.mkdir(parents=True, exist_ok=True)

    from security.upload_validator import MAX_IMAGE_BYTES, validate_image_bytes

    saved_urls: list[str] = []
    for f in files:
        # Read with defensive cap, then magic-bytes verify.
        # validate_image_bytes rejects SVG/PDF/spoofed-MIME polyglots, returns
        # canonical (content_type, ext) derived from the real decoded format.
        file_content = await f.read(MAX_IMAGE_BYTES + 1)
        safe_ct, safe_ext = validate_image_bytes(file_content, max_bytes=MAX_IMAGE_BYTES, field_label="Gorsel")

        filename = f"{uuid.uuid4().hex}{safe_ext}"
        dest = room_folder / filename

        if not file_content:
            continue
        if len(file_content) > 10 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="Image too large (max 10MB)")

        dest.write_bytes(file_content)
        url = f"/api/uploads/{current_user.tenant_id}/rooms/{room_id}/{filename}"
        saved_urls.append(url)

    if not saved_urls:
        return {"success": True, "uploaded": 0, "images": room.get("images", [])}

    await db.rooms.update_one({"id": room_id, "tenant_id": current_user.tenant_id}, {"$push": {"images": {"$each": saved_urls}}})

    updated = await db.rooms.find_one({"id": room_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    return {"success": True, "uploaded": len(saved_urls), "images": updated.get("images", [])}


_ROOM_UPDATE_ALLOWED = {
    "room_number",
    "floor",
    "room_type",
    "capacity",
    "view",
    "bed_type",
    "amenities",
    "status",
    "price",
    "base_rate",
    "base_price",
    "max_occupancy",
    "max_adults",
    "max_children",
    "is_active",
    "notes",
    "smoking",
    "accessible",
    "connecting_room_id",
    "images",
    "name",
    "description",
}
_ROOM_VALID_STATUS = {"available", "occupied", "dirty", "cleaning", "inspected", "maintenance", "out_of_order"}


@router.put("/pms/rooms/{room_id}")
async def update_room(
    room_id: str,
    updates: dict[str, Any],
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v101 DW
):
    if not isinstance(updates, dict):
        raise HTTPException(status_code=400, detail="Gecersiz guncelleme verisi")
    # Sadece izinli alanlari ele al — mass-assignment ve gecersiz status'u DB'ye yazmasin
    safe = {k: v for k, v in updates.items() if k in _ROOM_UPDATE_ALLOWED}
    for field, max_length in {
        "room_number": 50,
        "room_type": 120,
        "view": 120,
        "bed_type": 80,
    }.items():
        if field not in safe:
            continue
        if safe[field] is None and field in {"view", "bed_type"}:
            continue
        normalized = str(safe[field]).strip()
        if field in {"room_number", "room_type"} and not normalized:
            raise HTTPException(status_code=422, detail=f"{field} bos olamaz")
        if len(normalized) > max_length:
            raise HTTPException(status_code=422, detail=f"{field} en fazla {max_length} karakter olabilir")
        safe[field] = normalized or None
    for field, minimum in {"floor": 0, "capacity": 1}.items():
        if field not in safe:
            continue
        value = safe[field]
        if isinstance(value, bool):
            raise HTTPException(status_code=422, detail=f"{field} sayi olmali")
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=f"{field} sayi olmali")
        if parsed < minimum:
            raise HTTPException(status_code=422, detail=f"{field} en az {minimum} olmali")
        safe[field] = parsed
    if "status" in safe and safe["status"] not in _ROOM_VALID_STATUS:
        raise HTTPException(status_code=422, detail=f"Gecersiz oda durumu: izinli={sorted(_ROOM_VALID_STATUS)}")
    if "price" in safe:
        try:
            if float(safe["price"]) < 0:
                raise HTTPException(status_code=422, detail="price negatif olamaz")
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="price sayi olmali")
    if "base_rate" in safe:
        try:
            if float(safe["base_rate"]) < 0:
                raise HTTPException(status_code=422, detail="base_rate negatif olamaz")
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="base_rate sayi olmali")
    if "base_price" in safe:
        try:
            if float(safe["base_price"]) < 0:
                raise HTTPException(status_code=422, detail="base_price negatif olamaz")
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="base_price sayi olmali")
    if not safe:
        raise HTTPException(status_code=400, detail="Guncellenecek izinli alan yok")
    if "room_number" in safe:
        duplicate = await db.rooms.find_one(
            {
                "tenant_id": current_user.tenant_id,
                "room_number": safe["room_number"],
                "id": {"$ne": room_id},
                "$or": [{"is_active": True}, {"is_active": {"$exists": False}}],
            },
            {"_id": 0, "id": 1},
        )
        if duplicate:
            raise HTTPException(status_code=409, detail="Bu oda numarasi zaten kullaniliyor")
    if safe.get("status", "occupied") != "occupied" and await guest_in_room(db, current_user.tenant_id, room_id):
        current = await db.rooms.find_one({"id": room_id, "tenant_id": current_user.tenant_id}, {"_id": 0, "status": 1})
        if (current or {}).get("status") != safe["status"]:
            raise HTTPException(status_code=409, detail="Odada misafir var; oda durumu çıkış yapılmadan değiştirilemez")
        safe.pop("status")
        if not safe:
            return await db.rooms.find_one({"id": room_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    result = await db.rooms.update_one(
        {"id": room_id, "tenant_id": current_user.tenant_id},
        {"$set": safe},
    )
    # If matched_count is 0 the room either doesn't exist or belongs to another
    # tenant. Either way we must NOT read back without a tenant filter, otherwise
    # an attacker could fetch a foreign tenant's room document by id.
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Oda bulunamadi")
    room_doc = await db.rooms.find_one({"id": room_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not room_doc:
        raise HTTPException(status_code=404, detail="Oda bulunamadi")
    _invalidate_room_list_caches(current_user.tenant_id)
    return room_doc


@router.get("/pms/companies")
async def get_pms_companies(
    search: str | None = None,
    status: CompanyStatus | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v103 DX alias drift fix
):
    """Get all companies - PMS module alias."""
    query = {"tenant_id": current_user.tenant_id}

    if status:
        query["status"] = status

    if search:
        import re as _re

        safe_s = _re.escape(search.replace("\x00", ""))
        query["$or"] = [
            {"name": {"$regex": safe_s, "$options": "i"}},
            {"corporate_code": {"$regex": safe_s, "$options": "i"}},
        ]

    companies = await db.companies.find(query, {"_id": 0}).to_list(1000)
    return companies


# ── Virtual Rooms ──

VIRTUAL_ROOM_PREFIX = "V-"

ROOM_TYPE_VIRTUAL_MAP = {
    "Standard": "V-STD",
    "standard": "V-STD",
    "Deluxe": "V-DLX",
    "Superior": "V-SUP",
    "Suite": "V-STE",
    "Junior Suite": "V-JST",
    "Family": "V-FAM",
}


@router.post("/pms/rooms/virtual/seed")
async def seed_virtual_rooms(
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """Create one virtual room per room type for no-show assignments."""
    tenant_id = current_user.tenant_id

    # Get unique room types from existing rooms
    pipeline = [
        {"$match": {"tenant_id": tenant_id, "$or": [{"is_active": True}, {"is_active": {"$exists": False}}]}},
        {"$group": {"_id": "$room_type"}},
    ]
    type_docs = await db.rooms.aggregate(pipeline).to_list(50)
    room_types = [t["_id"] for t in type_docs if t["_id"]]

    created = []
    skipped = []
    for rt in room_types:
        vnum = ROOM_TYPE_VIRTUAL_MAP.get(rt, f"V-{rt[:3].upper()}")
        exists = await db.rooms.find_one(
            {"tenant_id": tenant_id, "room_number": vnum, "is_virtual": True},
        )
        if exists:
            skipped.append(vnum)
            continue

        room_doc = {
            "id": str(uuid.uuid4()),
            "tenant_id": tenant_id,
            "room_number": vnum,
            "room_type": rt,
            "floor": 0,
            "capacity": 99,
            "base_price": 0,
            "status": "available",
            "amenities": [],
            "is_virtual": True,
            "is_active": True,
            "created_at": datetime.now(UTC).isoformat(),
        }
        await db.rooms.insert_one({**room_doc})
        created.append(vnum)

    return {"created": created, "skipped": skipped, "total": len(created)}


@router.get("/pms/rooms/virtual")
async def get_virtual_rooms(
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """List all virtual rooms for this tenant."""
    rooms = await db.rooms.find(
        {"tenant_id": current_user.tenant_id, "is_virtual": True},
        {"_id": 0},
    ).to_list(50)
    return rooms


class NoShowVirtualRequest(BaseModel):
    booking_id: str
    charge_first_night: bool = False
    no_show_reason: str | None = None  # misafir_gelmedi, iptal_gec_islendi, overbooking


@router.post("/pms/bookings/no-show-virtual")
async def no_show_to_virtual_room(
    req: NoShowVirtualRequest,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """Mark booking as no-show and assign to virtual room of matching type."""
    tenant_id = current_user.tenant_id
    booking = await db.bookings.find_one({"id": req.booking_id, "tenant_id": tenant_id}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadi")

    if is_mapping_hold(booking):
        raise HTTPException(status_code=409, detail={"code": "CHANNEL_MAPPING_REQUIRED", "message": "Eşleştirme bekleyen kanal kaydına No-Show uygulanamaz. Önce kaynak durumunu ve oda/fiyat eşleştirmesini inceleyin."})

    if booking.get("status") not in ("confirmed", "guaranteed", "no_show"):
        raise HTTPException(
            status_code=400,
            detail=f"Bu durumdaki rezervasyona no-show islemi yapilamaz: {booking.get('status')}",
        )

    room_type = booking.get("room_type", "Standard")
    vnum = ROOM_TYPE_VIRTUAL_MAP.get(room_type, f"V-{room_type[:3].upper()}")

    # Find or create virtual room
    virtual_room = await db.rooms.find_one(
        {"tenant_id": tenant_id, "room_number": vnum, "is_virtual": True},
        {"_id": 0},
    )
    if not virtual_room:
        virtual_room = {
            "id": str(uuid.uuid4()),
            "tenant_id": tenant_id,
            "room_number": vnum,
            "room_type": room_type,
            "floor": 0,
            "capacity": 99,
            "base_price": 0,
            "status": "available",
            "amenities": [],
            "is_virtual": True,
            "is_active": True,
            "created_at": datetime.now(UTC).isoformat(),
        }
        await db.rooms.insert_one({**virtual_room})

    # Release previously assigned room if any — v109 round-9 IDOR.
    old_room_id = booking.get("room_id")
    if old_room_id and not await guest_in_room(db, current_user.tenant_id, old_room_id):
        await db.rooms.update_one(
            {"id": old_room_id, "tenant_id": current_user.tenant_id},
            {"$set": {"status": "available", "current_booking_id": None}},
        )

    # Update booking
    VALID_REASONS = {"misafir_gelmedi", "iptal_gec_islendi", "overbooking"}
    reason = req.no_show_reason if req.no_show_reason in VALID_REASONS else "misafir_gelmedi"

    update_fields = {
        "room_id": virtual_room["id"],
        "status": "no_show",
        "no_show_at": datetime.now(UTC).isoformat(),
        "no_show_processed_by": current_user.name,
        "no_show_reason": reason,
    }
    await db.bookings.update_one(
        {"id": req.booking_id, "tenant_id": current_user.tenant_id},  # v109 round-9 IDOR
        {"$set": update_fields},
    )

    return {
        "message": "No-show islemi tamamlandi ve sanal odaya atandi",
        "booking_id": req.booking_id,
        "virtual_room": vnum,
        "virtual_room_id": virtual_room["id"],
        "no_show_reason": reason,
    }
