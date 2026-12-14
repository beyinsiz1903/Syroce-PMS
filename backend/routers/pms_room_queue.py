"""Early arrival waiting list used by reception and housekeeping."""

from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core.business_date_service import ensure_business_date_initialized
from core.database import db
from core.security import get_current_user
from models.schemas import User, _ensure_hotel_context
from modules.pms_core.role_permission_service import require_module_role, require_op
from modules.reservations.services.arrival_queue import (
    active_queue_selection,
    add_arrival_to_queue,
    assigned_room_states,
    get_active_arrival_queue,
    queue_booking_scope,
    queue_stay_scope,
)
from security.guest_data_visibility import protect_guest_row

router = APIRouter(prefix="/api", tags=["pms-room-queue"])


class QueueArrival(BaseModel):
    booking_id: str = Field(min_length=1, max_length=128)
    priority: int | None = Field(default=None, ge=1, le=10)


async def _day(user):
    _ensure_hotel_context(user)
    state = await ensure_business_date_initialized(db, user.tenant_id)
    return date.fromisoformat(state["business_date"])


@router.post("/rooms/queue/add")
async def add_to_room_queue(
    body: QueueArrival,
    user: User = Depends(get_current_user),
    _permission=Depends(require_op("checkin")),
):
    _ensure_hotel_context(user)
    return await add_arrival_to_queue(
        db, user.tenant_id, getattr(user, "property_id", None), body.booking_id, body.priority, user.id,
    )


@router.get("/rooms/queue/list")
async def get_room_queue(
    status: str = "waiting",
    user: User = Depends(get_current_user),
    _permission=Depends(require_op("view_business_date")),
):
    day = await _day(user)
    prop = getattr(user, "property_id", None)
    queue = [protect_guest_row(item, user) for item in await get_active_arrival_queue(db, user.tenant_id, prop, day, status=status)]
    scope = queue_booking_scope(user.tenant_id, prop, day)
    rooms = {
        "tenant_id": user.tenant_id, "status": "available", "housekeeping_status": "clean",
        "is_active": {"$ne": False}, "is_virtual": {"$ne": True},
    }
    if "property_id" in scope:
        rooms["property_id"] = scope["property_id"]
    return {
        "queue": queue, "queue_length": len(queue), "business_date": day.isoformat(),
        "available_rooms": await db.rooms.count_documents(rooms),
        "recommendations": [
            {"queue_entry": entry, "suggested_room": {"room_number": entry["room_number"], "room_type": entry["room_type"]}}
            for entry in queue if entry["room_state"] == "ready"
        ][:10],
    }


@router.get("/housekeeping/arrival-queue")
async def get_housekeeping_arrival_queue(
    user: User = Depends(get_current_user),
    _permission=Depends(require_module_role("housekeeping")),
):
    day = await _day(user)
    queue = await get_active_arrival_queue(db, user.tenant_id, getattr(user, "property_id", None), day, housekeeping=True)
    return {"queue": queue, "queue_length": len(queue), "business_date": day.isoformat()}


@router.post("/rooms/queue/assign-priority")
async def assign_queue_priority(
    queue_id: str,
    priority: Annotated[int, Query(ge=1, le=10)],
    user: User = Depends(get_current_user),
    _permission=Depends(require_op("checkin")),
):
    day = await _day(user)
    row, _, _ = await active_queue_selection(db, user.tenant_id, getattr(user, "property_id", None), day, queue_id)
    result = await db.room_queue.update_one(
        {**queue_stay_scope(user.tenant_id, day), "id": row["id"]},
        {"$set": {"priority": priority, "priority_updated_at": datetime.now(UTC), "priority_updated_by": user.id}},
    )
    if not result.matched_count:
        raise HTTPException(409, "Bekleme kaydı değişti. Listeyi yenileyin.")
    return {"success": True, "queue_id": queue_id, "new_priority": priority}


@router.post("/rooms/queue/notify-guest")
async def notify_guest_room_ready(
    queue_id: str,
    room_number: str,
    in_person: bool = False,
    user: User = Depends(get_current_user),
    _permission=Depends(require_op("checkin")),
):
    """Record that reception informed the guest in person."""
    day = await _day(user)
    row, booking, scope = await active_queue_selection(db, user.tenant_id, getattr(user, "property_id", None), day, queue_id)
    if not in_person:
        raise HTTPException(422, "Misafire yüz yüze bilgi verildiğini onaylayın.")
    states = await assigned_room_states(db, scope, day, [booking])
    room = states.get(booking["id"])
    if not room or not room["ready"] or str(room.get("room_number") or "") != room_number:
        raise HTTPException(409, "Atanmış oda değişti veya girişe hazır değil.")
    if (row.get("handover") or {}).get("room_id") == room["id"]:
        return {"success": True, "room_number": room_number, "informed_in_person": True}
    result = await db.room_queue.update_one(
        {**queue_stay_scope(user.tenant_id, day), "id": row["id"]},
        {"$set": {"handover": {"room_id": room["id"], "by": user.id, "at": datetime.now(UTC)}}},
    )
    if not result.matched_count:
        raise HTTPException(409, "Bekleme kaydı değişti. Listeyi yenileyin.")
    return {"success": True, "room_number": room_number, "informed_in_person": True}


@router.delete("/rooms/queue/{queue_id}")
async def remove_from_queue(
    queue_id: str,
    user: User = Depends(get_current_user),
    _permission=Depends(require_op("checkin")),
):
    day = await _day(user)
    row, _, _ = await active_queue_selection(db, user.tenant_id, getattr(user, "property_id", None), day, queue_id)
    result = await db.room_queue.update_many(
        {**queue_stay_scope(user.tenant_id, day), "booking_id": row["booking_id"]},
        {"$set": {"status": "cancelled", "removed_at": datetime.now(UTC), "removed_by": user.id}},
    )
    if not result.matched_count:
        raise HTTPException(409, "Bekleme kaydı değişti. Listeyi yenileyin.")
    return {"success": True}
