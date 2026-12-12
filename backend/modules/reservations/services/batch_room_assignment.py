"""Preview and commit physical room assignments for arrivals."""
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

from core.atomic_booking import _night_dates
from core.booking_atomicity import with_resource_locks
from core.room_auto_assignment import find_auto_assignment_candidates, normalize_room_type

MAX_ARRIVALS = 100
ARRIVAL_STATUSES = ["confirmed", "guaranteed"]
NOT_READY_STATUSES = {"dirty", "cleaning", "cleaning_in_progress", "occupied"}


class RoomSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    booking_id: str = Field(min_length=1, max_length=128)
    room_id: str = Field(min_length=1, max_length=128)


class BatchAssignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    arrival_date: date
    include_not_ready: bool = False
    assignments: list[RoomSelection] = Field(min_length=1, max_length=MAX_ARRIVALS)


def arrival_query(tenant_id, day, property_id=None):
    window = {"$gte": day.isoformat(), "$lt": (day + timedelta(days=1)).isoformat() if day < date.max else "9999-12-31T~"}
    query = {
        "tenant_id": tenant_id,
        "$or": [{"check_in": window}, {"check_in": {"$in": [None, ""]}, "check_in_date": window}],
        "status": {"$in": ARRIVAL_STATUSES},
        "room_id": {"$in": [None, ""]},
    }
    if property_id:
        query["property_id"] = property_id
        if property_id in (tenant_id, "default"):
            query["property_id"] = {"$in": [None, "", tenant_id, "default"]}
    return query


def room_ready(room):
    status = str(room.get("housekeeping_status") or room.get("status") or "available").lower()
    return status not in NOT_READY_STATUSES


def stay_dates(booking):
    return (booking.get("check_in") or booking.get("check_in_date"), booking.get("check_out") or booking.get("check_out_date"))


def stay_nights(booking):
    check_in, check_out = stay_dates(booking)
    try:
        start, end = (date.fromisoformat(value[:10]) for value in (check_in, check_out))
        if 0 < (end - start).days <= 366:
            return _night_dates(check_in, check_out)
    except (KeyError, TypeError, ValueError):
        pass
    return []


async def candidates(database, tenant_id, booking, include_not_ready, session=None):
    property_id = booking.get("property_id") or "default"
    check_in, check_out = stay_dates(booking)
    rooms = await find_auto_assignment_candidates(
        database=database, tenant_id=tenant_id, property_id=None if property_id in ("default", tenant_id) else property_id,
        room_type=booking.get("room_type") or booking.get("room_type_id") or "",
        check_in=check_in[:10], check_out=check_out[:10],
        session=session, align_to_nights=True,
    )
    permitted = {property_id}
    if property_id in ("default", tenant_id):
        permitted.update({None, "", "default", tenant_id})
    rooms = [
        room for room in rooms
        if room.get("property_id") in permitted and (include_not_ready or room_ready(room))
    ]
    preferred = str(booking.get("preferred_room_number") or "")
    return sorted(rooms, key=lambda room: (not room_ready(room), str(room.get("room_number")) != preferred))


async def preview_assignments(database, tenant_id, day, include_not_ready, property_id=None, booking_id=None):
    query = arrival_query(tenant_id, day, property_id)
    if booking_id:
        query["id"] = booking_id
    bookings = await database.bookings.find(
        query, {"_id": 0, "id": 1, "check_in": 1, "check_out": 1, "check_in_date": 1, "check_out_date": 1,
                "room_type": 1, "room_type_id": 1,
                "property_id": 1, "preferred_room_number": 1, "group_id": 1, "group_block_id": 1},
    ).sort([("group_block_id", 1), ("group_id", 1), ("check_out", -1), ("check_out_date", -1), ("id", 1)]).limit(MAX_ARRIVALS + 1).to_list(None)
    reserved = set()
    shared_candidates = {}
    rows = []
    for booking in bookings[:MAX_ARRIVALS]:
        nights = stay_nights(booking)
        room_type = booking.get("room_type") or booking.get("room_type_id") or ""
        room = None
        if nights:
            cache_key = (booking.get("property_id"), normalize_room_type(room_type), nights[0], nights[-1],
                         booking.get("preferred_room_number"))
            if cache_key not in shared_candidates:
                shared_candidates[cache_key] = await candidates(database, tenant_id, booking, include_not_ready)
            for option in shared_candidates[cache_key]:
                keys = {(option["id"], night) for night in nights}
                if reserved.isdisjoint(keys):
                    reserved.update(keys)
                    room = option
                    break
        rows.append({"booking_id": booking["id"], "room_type": room_type, "status": (
            "proposed" if room else "no_available_room" if nights else "invalid_stay"
        ), "room_id": room["id"] if room else None, "room_number": (
            room.get("room_number") or room.get("name") or room["id"]
        ) if room else None, "room_ready": room_ready(room) if room else None})
    return {"rows": rows, "has_more": len(bookings) > MAX_ARRIVALS}


async def commit_assignment(database, client, tenant_id, day, selection, actor, include_not_ready, property_id=None):
    scope = {**arrival_query(tenant_id, day, property_id), "id": selection.booking_id}
    result = {"booking_id": selection.booking_id, "room_id": selection.room_id}

    async def commit(session):
        booking = await database.bookings.find_one(scope, session=session)
        if not booking:
            existing = await database.bookings.find_one(
                {key: value for key, value in scope.items() if key != "room_id"},
                {"room_id": 1, "room_number": 1}, session=session,
            )
            if existing and existing.get("room_id") == selection.room_id:
                return {**result, "status": "already_assigned", "room_number": existing.get("room_number")}
            return {**result, "status": "arrival_changed"}
        nights = stay_nights(booking)
        if not nights:
            return {**result, "status": "invalid_stay"}
        room = next((row for row in await candidates(database, tenant_id, booking, include_not_ready, session)
                     if row["id"] == selection.room_id), None)
        if not room:
            return {**result, "status": "room_unavailable"}
        now = datetime.now(UTC).isoformat()
        await database.room_night_locks.insert_many([
            {"tenant_id": tenant_id, "room_id": room["id"], "booking_id": booking["id"],
             "night_date": night, "lock_type": "booking", "created_at": now}
            for night in nights
        ], session=session)
        number = room.get("room_number") or room.get("name") or room["id"]
        check_in, check_out = stay_dates(booking)
        await database.bookings.update_one(scope, {"$set": {
            "room_id": room["id"], "room_number": number, "room_assigned_at": now,
            "check_in": check_in, "check_out": check_out,
            "room_assigned_by": actor, "allocation_source": "frontdesk_batch_assignment", "updated_at": now,
        }, "$unset": {"auto_assignment_reason": ""}}, session=session)
        await database.activity_log.insert_one({
            "id": str(uuid4()), "tenant_id": tenant_id, "type": "room_assignment", "booking_id": booking["id"],
            "room_id": room["id"], "room_number": number, "performed_by": actor, "timestamp": now,
            "source": "frontdesk_batch_assignment",
        }, session=session)
        return {**result, "status": "assigned", "room_number": number}

    try:
        return await with_resource_locks(
            client=client, db=database, tenant_id=tenant_id, locks_collection="reservation_financial_locks",
            resources=[("booking", selection.booking_id)], callback=commit,
        )
    except DuplicateKeyError:
        return {**result, "status": "room_unavailable"}
