"""
bookings

Auto-split sub-router (shared imports/classes inlined).
"""

"""
Department-Specific Endpoints Router
Front Office, Housekeeping Manager, Finance, Revenue, F&B, Maintenance,
Sales, HR, IT/Security department dashboards.
Extracted from server.py for modularity.
"""
import logging

from modules.pms_core.role_permission_service import require_module_role  # v97 DW

logger = logging.getLogger(__name__)
import uuid
from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.security import HTTPBearer

from core.atomic_booking import BookingConflictError, assign_room_atomic
from core.booking_atomicity import is_replica_set_unavailable
from core.business_date_service import ensure_business_date_initialized
from core.database import client, db
from core.reservation_mutability import ensure_reservation_mutable
from core.security import get_current_user
from core.tenant_db import get_system_db
from models.schemas import User, _ensure_hotel_context
from modules.pms_core.role_permission_service import RolePermissionService
from modules.reservations.services.arrival_preparation import arrival_preparation
from modules.reservations.services.batch_room_assignment import (
    BatchAssignmentRequest,
    arrival_query,
    commit_assignment,
    preview_assignments,
)
from modules.reservations.services.room_planning import RoomPlanningPreferences
from shared_kernel.idempotency import begin_idempotency, get_idempotency_key

_role_perm = RolePermissionService()


def _enforce(role: str, op: str):
    """Bug CU (v60) — Departments/Reports/Rates/POS RBAC zorunlu."""
    _role_perm.enforce_permission(getattr(role, "role", role), op, getattr(role, "granted_permissions", None))


try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side  # noqa: F401
except ImportError:
    Workbook = None

try:
    from cache_manager import cache, cached
except ImportError:
    cache = None  # type: ignore

    def cached(ttl=300, key_prefix=""):
        def decorator(func):
            return func

        return decorator


security = HTTPBearer()


# ==================== DEPARTMENT-SPECIFIC ENDPOINTS ====================

# rbac-allow: cache-rbac — FO dashboard operasyonel, hotel staff geneli görür (FO/HK/manager/admin)

# rbac-allow: cache-rbac — HK dashboard operasyonel, FO/HK/manager/admin görür


# NOTE: /ai/dashboard/briefing duplicate removed (R10b) — canonical implementation
# lives in `domains/ai/endpoints.py::get_daily_briefing` with @cached(ttl=300) and
# parallel `_asyncio.gather` over 4 collections.


# rbac-allow: cache-rbac — booking için müsait odalar operasyonel (FO/HK/manager)


# rbac-allow: cache-rbac — HK aktif temizlik timer'ları operasyonel (HK/FO/manager)


# rbac-allow: cache-rbac — task kanban operasyonel cross-role (FO/HK/maintenance/manager)

router = APIRouter(prefix="/api", tags=["departments"])


@router.get("/pms/arrivals/preparation")
async def get_arrival_preparation(
    arrival_date: date,
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
):
    _ensure_hotel_context(current_user)
    _enforce(current_user, "checkin")
    try:
        _enforce(current_user, "view_folio")
        view_payment = True
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        view_payment = False
    return await arrival_preparation(
        db, current_user.tenant_id, getattr(current_user, "property_id", None),
        arrival_date, offset, view_payment=view_payment,
    )


@router.get("/pms/arrivals/room-assignment")
async def preview_arrival_room_assignment(
    arrival_date: date,
    include_not_ready: bool = False,
    booking_id: str | None = None,
    offset: int = Query(0, ge=0, le=10000),
    turnover_buffer_minutes: int = Query(90, ge=0, le=360),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
):
    _ensure_hotel_context(current_user)
    result = await preview_assignments(db, current_user.tenant_id, arrival_date, include_not_ready,
                                      getattr(current_user, "property_id", None), booking_id,
                                      offset=offset, buffer_minutes=turnover_buffer_minutes)
    if booking_id:
        booking = await db.bookings.find_one(
            {**arrival_query(current_user.tenant_id, arrival_date, getattr(current_user, "property_id", None)), "id": booking_id},
            {"_id": 0, "room_planning_preferences": 1},
        )
        result["room_planning_preferences"] = (booking or {}).get("room_planning_preferences") or {}
    return result


@router.put("/pms/arrivals/{booking_id}/room-planning-preferences")
async def save_arrival_room_planning_preferences(
    booking_id: str,
    arrival_date: date,
    body: RoomPlanningPreferences,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
):
    _ensure_hotel_context(current_user)
    _enforce(current_user, "edit_booking")
    tenant_id = current_user.tenant_id
    active = await ensure_business_date_initialized(db, tenant_id)
    if arrival_date < date.fromisoformat(active["business_date"]):
        raise HTTPException(409, "Geçmiş varış günü için oda tercihleri değiştirilemez.")
    scope = {**arrival_query(tenant_id, arrival_date, getattr(current_user, "property_id", None)), "id": booking_id}
    preferences = body.model_dump(mode="json")
    result = await db.bookings.update_one(scope, {"$set": {
        "room_planning_preferences": preferences,
        "room_planning_updated_by": current_user.id,
        "room_planning_updated_at": datetime.now(UTC).isoformat(),
    }})
    if not result.matched_count:
        raise HTTPException(409, "Rezervasyon değişti veya oda atandı. Rezervasyonu yenileyin.")
    return preferences


@router.post("/pms/arrivals/room-assignment")
async def apply_arrival_room_assignment(
    body: BatchAssignmentRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
):
    _ensure_hotel_context(current_user)
    tenant_id = current_user.tenant_id
    if len({row.booking_id for row in body.assignments}) != len(body.assignments):
        raise HTTPException(422, "Bir rezervasyon yalnızca bir kez seçilebilir")
    active = await ensure_business_date_initialized(db, tenant_id)
    if body.arrival_date < date.fromisoformat(active["business_date"]):
        raise HTTPException(409, "Geçmiş varış gününe oda atanamaz")
    lock_index = (await get_system_db().room_night_locks.index_information()).get("ux_room_night", {})
    if not lock_index.get("unique") or lock_index.get("key") != [("tenant_id", 1), ("room_id", 1), ("night_date", 1)]:
        raise HTTPException(503, "Oda çakışma kontrolü şu anda kullanılamıyor")
    try:
        results = [
            await commit_assignment(db, client, tenant_id, body.arrival_date, row, current_user.email,
                                    body.include_not_ready, getattr(current_user, "property_id", None),
                                    buffer_minutes=body.turnover_buffer_minutes)
            for row in body.assignments
        ]
    except Exception as exc:
        if is_replica_set_unavailable(exc):
            raise HTTPException(503, "Oda atama işlemi şu anda kullanılamıyor") from exc
        raise
    return {"rows": results}


# ── POST /bookings/{booking_id}/assign-room ──
@router.post("/bookings/{booking_id}/assign-room")
async def assign_room_to_booking(
    booking_id: str,
    room_assignment: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Assign a specific room to a booking"""
    room_id = room_assignment.get("room_id")
    room_number = room_assignment.get("room_number")
    notes = room_assignment.get("notes", "")

    # Get booking
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": current_user.tenant_id})

    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")
    await ensure_reservation_mutable(db, current_user.tenant_id, booking)

    # Get room
    room = await db.rooms.find_one({"id": room_id, "tenant_id": current_user.tenant_id})

    if not room:
        raise HTTPException(status_code=404, detail="Room not found")

    # Atomic room-night claim (overbooking guard). Replaces the previous
    # non-atomic count-then-update pre-check (TOCTOU race + incomplete overlap
    # query that missed fully-nested bookings + never wrote room_night_locks).
    check_in = booking.get("check_in")
    check_out = booking.get("check_out")
    if not check_in or not check_out:
        raise HTTPException(status_code=400, detail="Booking has no check-in/check-out dates")

    try:
        await assign_room_atomic(
            tenant_id=current_user.tenant_id,
            booking_id=booking_id,
            room_id=room_id,
            check_in=check_in,
            check_out=check_out,
        )
    except BookingConflictError as exc:
        raise HTTPException(status_code=400, detail=f"Room {room_number} is not available for this period") from exc

    # Update booking — v109 round-9 IDOR: scope by tenant.
    await db.bookings.update_one(
        {"id": booking_id, "tenant_id": current_user.tenant_id},
        {
            "$set": {
                "room_id": room_id,
                "room_number": room_number,
                "room_type": room.get("room_type"),
                "room_assigned_at": datetime.now(UTC).isoformat(),
                "room_assigned_by": current_user.email,
                "room_assignment_notes": notes,
            }
        },
    )

    # Log activity
    await db.activity_log.insert_one(
        {
            "id": str(uuid.uuid4()),
            "tenant_id": current_user.tenant_id,
            "type": "room_assignment",
            "booking_id": booking_id,
            "room_id": room_id,
            "room_number": room_number,
            "performed_by": current_user.email,
            "notes": notes,
            "timestamp": datetime.now(UTC).isoformat(),
        }
    )

    return {"success": True, "message": f"Room {room_number} assigned successfully", "booking_id": booking_id, "room_number": room_number, "assigned_at": datetime.now(UTC).isoformat()}


# ── GET /bookings/{booking_id}/available-rooms ──
def _parse_availability_datetime(value, field_name: str) -> datetime:
    """Parse booking/query datetimes without weakening the turnover boundary."""
    if isinstance(value, datetime):
        return value
    if not value:
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}") from exc


def _resolve_availability_window(booking: dict, requested_check_in=None, requested_check_out=None):
    """Use the attempted reservation window when the conflict dialog supplies it."""
    check_in = _parse_availability_datetime(requested_check_in or booking.get("check_in"), "check_in")
    check_out = _parse_availability_datetime(requested_check_out or booking.get("check_out"), "check_out")
    if check_out <= check_in:
        raise HTTPException(status_code=400, detail="check_out must be after check_in")
    return check_in, check_out


@router.get("/bookings/{booking_id}/available-rooms")
@cached(ttl=120, key_prefix="booking_available_rooms")  # Cache for 2 min
async def get_available_rooms_for_booking(
    booking_id: str,
    check_in: str | None = None,
    check_out: str | None = None,
    current_user: User = Depends(get_current_user),
):
    """Get rooms available in the attempted half-open stay window [in, out)."""
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": current_user.tenant_id})

    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    check_in, check_out = _resolve_availability_window(booking, check_in, check_out)
    requested_type = booking.get("room_type", "standard")

    # Fetch all real rooms (skip "V-..." virtual no-show placeholder rooms).
    blocked_statuses = {"out_of_service", "maintenance", "blocked"}
    # Skip "V-..." virtual no-show placeholder rooms and any room whose
    # number starts with formula-injection characters (= @ + -) — these are
    # not real rooms and would not be valid move targets.
    all_rooms = await db.rooms.find(
        {
            "tenant_id": current_user.tenant_id,
            "room_number": {"$not": {"$regex": r"^(V-|[=@+\-])", "$options": "i"}},
            "status": {"$nin": list(blocked_statuses)},
        }
    ).to_list(1000)

    # Single query to find every room_id that conflicts in this date range,
    # instead of one count_documents per room (N+1 → 2 queries).
    conflicting_cursor = db.bookings.find(
        {
            "tenant_id": current_user.tenant_id,
            "id": {"$ne": booking_id},
            "status": {"$in": ["confirmed", "guaranteed", "checked_in"]},
            # Half-open interval overlap: [existing_in, existing_out) intersects
            # [requested_in, requested_out).  Equality at the boundary is free,
            # so a room checking out today can receive a new arrival today.
            "check_in": {"$lt": check_out.isoformat()},
            "check_out": {"$gt": check_in.isoformat()},
        },
        {"room_id": 1},
    )
    conflicting_ids = {doc["room_id"] async for doc in conflicting_cursor if doc.get("room_id")}

    booking_rate = booking.get("rate") or 0
    requested_type_lower = (requested_type or "").lower()
    available_rooms = []
    for room in all_rooms:
        if room["id"] in conflicting_ids:
            continue
        room_price = room.get("price_per_night") or 0
        available_rooms.append(
            {
                "id": room["id"],
                "room_number": room["room_number"],
                "room_type": room["room_type"],
                "floor": room.get("floor", 1),
                "status": room.get("status"),
                "price_per_night": room_price,
                "is_same_type": (room.get("room_type") or "").lower() == requested_type_lower,
                "is_upgrade": room_price > booking_rate,
                "amenities": room.get("amenities", []),
            }
        )

    # Sort: same type first, then by floor
    available_rooms.sort(key=lambda x: (not x["is_same_type"], x["floor"]))

    return {
        "available_rooms": available_rooms,
        "total_available": len(available_rooms),
        "requested_type": requested_type,
        "booking_dates": {"check_in": check_in.isoformat(), "check_out": check_out.isoformat()},
    }


# ── POST /bookings/walk-in-quick ──
@router.post("/bookings/walk-in-quick")
async def create_walk_in_booking(data: dict, http_request: Request, current_user: User = Depends(get_current_user)):
    """Quick walk-in booking creation"""
    _enforce(current_user, "walk_in")  # Bug CU

    # Idempotency-Key request-replay (additive: no-op without the header).
    guard, replay = await begin_idempotency(
        db,
        http_request,
        tenant_id=current_user.tenant_id,
        scope="departments.walk_in_quick",
        payload=data,
    )
    if replay is not None:
        return replay

    booking_id = str(uuid.uuid4())
    # Deterministic guest id under an Idempotency-Key so a crash-and-retry reuses
    # the same guest instead of orphaning a new one (mirrors pms quick-booking).
    idem_key = get_idempotency_key(http_request)
    if idem_key:
        guest_id = str(uuid.uuid5(uuid.NAMESPACE_OID, f"{current_user.tenant_id}:walkin-quick:{idem_key}"))
    else:
        guest_id = str(uuid.uuid4())

    # Create guest (find-or-insert so a deterministic retry doesn't duplicate it)
    from security.guest_write import encrypt_guest_insert

    existing_guest = await db.guests.find_one({"id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0, "id": 1})
    if existing_guest is None:
        await db.guests.insert_one(
            encrypt_guest_insert(
                {
                    "id": guest_id,
                    "tenant_id": current_user.tenant_id,
                    "name": data["guest_name"],
                    "phone": data["guest_phone"],
                    "email": data.get("guest_email"),
                    "id_number": data.get("guest_id_number", ""),
                    "id_type": data.get("guest_id_type", ""),
                    "nationality": data.get("guest_nationality", ""),
                    "birth_date": data.get("guest_birth_date", ""),
                    "date_of_birth": data.get("guest_birth_date", ""),
                    "gender": data.get("guest_gender", ""),
                    "birth_place": data.get("guest_birth_place", ""),
                    "document_expiry_date": data.get("guest_document_expiry_date", ""),
                    "scanned_via_quick_id": bool(data.get("guest_id_number")),
                    "created_at": datetime.now(UTC).isoformat(),
                }
            )
        )

    # Find available room
    available_room = await db.rooms.find_one({"tenant_id": current_user.tenant_id, "room_type": data["room_type"], "current_status": "available"})

    if not available_room:
        # No durable booking yet (guest is deterministic/reused) -> release so
        # the same key can be retried once a room frees up.
        await guard.release()
        raise HTTPException(status_code=400, detail="No rooms available")

    # Create booking (atomic overbooking check)
    from core.atomic_booking import BookingConflictError, create_booking_atomic

    try:
        await create_booking_atomic(
            tenant_id=current_user.tenant_id,
            booking_doc={
                "id": booking_id,
                "tenant_id": current_user.tenant_id,
                "guest_id": guest_id,
                "room_id": available_room["id"],
                "check_in": data["check_in"],
                "check_out": data["check_out"],
                "adults": data["adults"],
                "status": "confirmed",
                "source": "walk-in",
                "created_at": datetime.now(UTC).isoformat(),
            },
        )
    except BookingConflictError as e:
        # Atomic insert failed -> no booking persisted -> safe to release.
        await guard.release()
        # Structured 409 detail so frontend conflict dialog can render
        # (mirrors create_reservation_service / multi-room handler).
        raise HTTPException(
            status_code=409,
            detail={
                "message": str(e),
                "conflicting_booking_id": getattr(e, "conflicting_booking_id", None),
                "conflict_type": getattr(e, "conflict_type", "booking"),
                "conflict_window": {
                    "room_id": available_room["id"],
                    "check_in": data["check_in"],
                    "check_out": data["check_out"],
                },
            },
        )

    result = {"booking_id": booking_id, "room_number": available_room["room_number"]}
    await guard.complete(result)
    return result
