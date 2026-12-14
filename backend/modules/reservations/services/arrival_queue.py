"""Reception wait list and the room readiness shared with housekeeping."""

from datetime import UTC, date, datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from common.legacy_data_normalization import parse_utc_datetime
from modules.reservations.services.batch_room_assignment import arrival_query, room_ready, stay_dates

QUEUE_FIELDS = {
    "_id": 0, "id": 1, "booking_id": 1, "priority": 1, "added_at": 1, "business_date": 1, "handover": 1,
}


def queue_booking_scope(tenant_id, property_id, day=None):
    # The legacy add endpoint can record a future arrival. The live board
    # only surfaces arrivals for the open business day.
    scope = arrival_query(tenant_id, day or date.today(), property_id)
    scope.pop("room_id")
    if day is None:
        scope.pop("$or")
    return scope


def queue_stay_scope(tenant_id, day):
    return {"tenant_id": tenant_id, "business_date": {"$in": [None, day.isoformat()]}, "status": "waiting"}


async def queued_arrival_ids(database, tenant_id, day, booking_ids):
    if not booking_ids:
        return set()
    rows = database.room_queue.find(
        {**queue_stay_scope(tenant_id, day), "booking_id": {"$in": booking_ids}},
        {"_id": 0, "booking_id": 1},
    )
    return {row["booking_id"] async for row in rows}


async def add_arrival_to_queue(database, tenant_id, property_id, booking_id, priority, actor_id):
    booking = await database.bookings.find_one(
        {**queue_booking_scope(tenant_id, property_id), "id": booking_id},
        {"_id": 0, "id": 1, "guest_id": 1, "check_in": 1, "check_in_date": 1, "check_out": 1, "check_out_date": 1},
    )
    if not booking:
        raise HTTPException(404, "Bekleyen rezervasyon bulunamadı.")
    try:
        day = date.fromisoformat(str(stay_dates(booking)[0])[:10])
    except ValueError:
        raise HTTPException(409, "Rezervasyonun varış tarihi geçersiz.") from None
    scope = {**queue_stay_scope(tenant_id, day), "booking_id": booking_id}
    existing = await database.room_queue.find_one(scope, QUEUE_FIELDS, sort=[("added_at", 1), ("id", 1)])
    if existing:
        return {"success": True, "queue_id": existing["id"], "priority": existing.get("priority", 5)}
    if priority is None:
        guest = await database.guests.find_one(
            {"tenant_id": tenant_id, "id": booking.get("guest_id")}, {"_id": 0, "vip_status": 1, "loyalty_tier": 1},
        ) if booking.get("guest_id") else None
        guest = guest or {}
        priority = 1 if guest.get("vip_status") else 2 if guest.get("loyalty_tier") in {"gold", "platinum"} else 5

    queue_id = str(uuid5(NAMESPACE_URL, f"syroce-arrival-queue:{tenant_id}:{booking_id}:{day.isoformat()}"))
    identity = {"_id": queue_id, "tenant_id": tenant_id, "booking_id": booking_id}
    row = {
        "id": queue_id, "business_date": day.isoformat(), "status": "waiting", "priority": priority,
        "added_at": datetime.now(UTC), "added_by": actor_id,
    }
    try:
        await database.room_queue.update_one(
            {**identity, "status": {"$ne": "waiting"}},
            {"$set": row, "$unset": {"handover": "", "removed_at": "", "removed_by": ""}},
            upsert=True,
        )
    except DuplicateKeyError:
        # Two desks can queue the same arrival at once. Preserve the first
        # operator's timestamp and priority when the second request retries.
        existing = await database.room_queue.find_one(identity, QUEUE_FIELDS)
        if not existing:
            raise
        return {"success": True, "queue_id": existing["id"], "priority": existing.get("priority", 5)}
    return {"success": True, "queue_id": queue_id, "priority": priority}


async def assigned_room_states(database, scope, day, bookings):
    tenant_id = scope["tenant_id"]
    ids = list({booking["room_id"] for booking in bookings if booking.get("room_id")})
    if not ids:
        return {}
    room_scope = {
        "tenant_id": tenant_id, "id": {"$in": ids}, "is_virtual": {"$ne": True}, "is_active": {"$ne": False},
    }
    if "property_id" in scope:
        room_scope["property_id"] = scope["property_id"]
    rooms = {room["id"]: room async for room in database.rooms.find(
        room_scope, {"_id": 0, "id": 1, "room_number": 1, "status": 1, "housekeeping_status": 1},
    )}
    occupied = {row["room_id"] async for row in database.bookings.find(
        {"tenant_id": tenant_id, "room_id": {"$in": ids}, "status": {"$in": ["checked_in", "in_house"]}},
        {"_id": 0, "room_id": 1},
    )}
    blocks = {row["room_id"] async for row in database.room_blocks.find({
        "tenant_id": tenant_id, "room_id": {"$in": ids}, "status": "active",
        "start_date": {"$lt": (day + timedelta(days=1)).isoformat()},
        "$or": [{"end_date": {"$gt": day.isoformat()}}, {"end_date": None}],
        "allow_sell": {"$ne": True},
    }, {"_id": 0, "room_id": 1})}
    locked = {}
    async for row in database.room_night_locks.find(
        {"tenant_id": tenant_id, "room_id": {"$in": ids}, "night_date": day.isoformat()},
        {"_id": 0, "room_id": 1, "booking_id": 1},
    ):
        locked.setdefault(row["room_id"], set()).add(row.get("booking_id"))

    states = {}
    for booking in bookings:
        room_id = booking.get("room_id")
        room = rooms.get(room_id)
        if not room:
            continue
        ready = room_ready(room) and room_id not in occupied and room_id not in blocks and not (
            locked.get(room_id, set()) - {booking["id"]}
        )
        states[booking["id"]] = {**room, "ready": ready}
    return states


async def get_active_arrival_queue(database, tenant_id, property_id, day, *, housekeeping=False, status="waiting"):
    scope = queue_booking_scope(tenant_id, property_id, day)
    fields = {"_id": 0, "id": 1, "room_id": 1, "room_type": 1}
    if not housekeeping:
        fields["guest_name"] = 1
    bookings = {booking["id"]: booking async for booking in database.bookings.find(scope, fields)}
    if not bookings:
        return []
    queue = await database.room_queue.find(
        {**queue_stay_scope(tenant_id, day), "booking_id": {"$in": list(bookings)}, "status": status}, QUEUE_FIELDS,
    ).sort([("priority", 1), ("added_at", 1), ("id", 1)]).to_list(None)
    states = await assigned_room_states(database, scope, day, [bookings[row["booking_id"]] for row in queue])
    now = datetime.now(UTC)
    result = {}
    for row in queue:
        booking_id = row["booking_id"]
        booking = bookings[booking_id]
        room = states.get(booking_id)
        if housekeeping and (not room or room["ready"]):
            continue
        added_at = parse_utc_datetime(row.get("added_at"))
        item = {
            "id": row["id"], "booking_id": booking_id, "priority": row.get("priority", 5),
            "room_number": room.get("room_number") if room else None, "room_type": booking.get("room_type"),
            "room_state": "ready" if room and room["ready"] else "notReady" if booking.get("room_id") else "unassigned",
            "wait_minutes": max(0, int((now - added_at).total_seconds()) // 60) if added_at else None,
        }
        if not housekeeping:
            item["guest_name"] = booking.get("guest_name")
            handover = row.get("handover") or {}
            item["informed_in_person"] = bool(room and room["ready"] and handover.get("room_id") == room["id"])
        result.setdefault(booking_id, item)
    return list(result.values())


async def active_queue_selection(database, tenant_id, property_id, day, queue_id):
    row = await database.room_queue.find_one({**queue_stay_scope(tenant_id, day), "id": queue_id}, QUEUE_FIELDS)
    if not row:
        raise HTTPException(404, "Bekleme kaydı bulunamadı.")
    scope = queue_booking_scope(tenant_id, property_id, day)
    booking = await database.bookings.find_one({**scope, "id": row["booking_id"]}, {"_id": 0, "id": 1, "room_id": 1})
    if not booking:
        raise HTTPException(404, "Bu rezervasyon artık bekleme listesinde değil.")
    return row, booking, scope
