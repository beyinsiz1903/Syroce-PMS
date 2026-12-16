"""Preview and commit physical room assignments for arrivals."""
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

from core.atomic_booking import _night_dates
from core.booking_atomicity import with_resource_locks
from core.room_auto_assignment import UNSELLABLE_ROOM_STATUSES, find_auto_assignment_candidates, normalize_room_type
from modules.reservations.services.room_planning import (
    load_preference_inputs,
    preference_policy,
    room_preference_matches,
    turnover_is_safe,
)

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
    turnover_buffer_minutes: int = Field(default=90, ge=0, le=360)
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
    room_status = str(room.get("status") or "available").strip().casefold()
    housekeeping_status = str(room.get("housekeeping_status") or room_status).strip().casefold()
    return room_status not in UNSELLABLE_ROOM_STATUSES and room_status != "occupied" and housekeeping_status not in NOT_READY_STATUSES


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


async def candidates(database, tenant_id, booking, include_not_ready, session=None, *, policy=None, buffer_minutes=90):
    property_id = booking.get("property_id") or "default"
    check_in, check_out = stay_dates(booking)
    if policy is None:
        profiles, online = await load_preference_inputs(database, tenant_id, [booking], session)
        policy = preference_policy(booking, profiles.get(booking.get("guest_id")), online.get(booking["id"]))
    rooms = await find_auto_assignment_candidates(
        database=database, tenant_id=tenant_id, property_id=None if property_id in ("default", tenant_id) else property_id,
        room_type=booking.get("room_type") or booking.get("room_type_id") or "",
        check_in=check_in[:10], check_out=check_out[:10],
        session=session, align_to_nights=True,
    )
    permitted = {property_id}
    if property_id in ("default", tenant_id):
        permitted.update({None, "", "default", tenant_id})
    party = booking.get("guests_count") or ((booking.get("adults") or 0) + (booking.get("children") or 0))
    rooms = [
        room for room in rooms
        if room.get("property_id") in permitted and (include_not_ready or room_ready(room))
        and (room.get("capacity") is None or room["capacity"] >= party)
    ]
    room_ids = [room["id"] for room in rooms]
    arrivals_by_room = {}
    if room_ids:
        kwargs = {"session": session} if session is not None else {}
        occupants = await database.bookings.find(
            {"tenant_id": tenant_id, "room_id": {"$in": room_ids}, "status": {"$in": ["checked_in", "in_house"]}},
            {"_id": 0, "room_id": 1, "check_out": 1, "check_out_date": 1, "estimated_departure_time": 1, "check_out_time": 1},
            **kwargs,
        ).to_list(None)
        for occupant in occupants:
            arrivals_by_room.setdefault(occupant["room_id"], []).append(occupant)
    matched = []
    for room in rooms:
        turnover = room["id"] in arrivals_by_room or room.get("status") == "occupied"
        if turnover:
            stays = arrivals_by_room.get(room["id"], [])
            if not include_not_ready or len(stays) != 1 or not turnover_is_safe(stays[0], policy, check_in[:10], buffer_minutes):
                continue
        reasons = room_preference_matches(room, policy)
        if reasons is not None:
            matched.append({
                **room, **({"status": "occupied"} if turnover else {}),
                "matched_preferences": reasons, "planned_turnover": turnover,
            })
    preferred = str(booking.get("preferred_room_number") or "")
    return sorted(matched, key=lambda room: (
        not room_ready(room), str(room.get("room_number")) != preferred, -len(room["matched_preferences"]),
    ))


def _place_arrival(booking_id, options_by_booking, assignments, owners, visited):
    # Every arrival begins on the same night. A room may serve one of
    # these stays, after eligibility has been checked for its entire stay.
    options = [room for room in options_by_booking[booking_id] if room["id"] not in visited]
    for room in options:
        if room["id"] not in owners:
            assignments[booking_id] = room
            owners[room["id"]] = booking_id
            return True
    # Keep existing preferences unless a reassignment makes room for
    # another arrival. Search alternative rooms before giving up.
    for room in options:
        room_id = room["id"]
        if room_id in visited:
            continue
        visited.add(room_id)
        if _place_arrival(owners[room_id], options_by_booking, assignments, owners, visited):
            assignments[booking_id] = room
            owners[room_id] = booking_id
            return True
    return False


async def preview_assignments(
    database, tenant_id, day, include_not_ready, property_id=None, booking_id=None, *, offset=0, buffer_minutes=90,
):
    query = arrival_query(tenant_id, day, property_id)
    if booking_id:
        query["id"] = booking_id
    bookings = await database.bookings.find(
        query, {"_id": 0, "id": 1, "check_in": 1, "check_out": 1, "check_in_date": 1, "check_out_date": 1,
                "room_type": 1, "room_type_id": 1,
                "property_id": 1, "preferred_room_number": 1, "group_id": 1, "group_block_id": 1, "guest_id": 1,
                "estimated_arrival_time": 1, "room_planning_preferences": 1, "adults": 1, "children": 1, "guests_count": 1},
    ).sort([("group_block_id", 1), ("group_id", 1), ("check_out", -1), ("check_out_date", -1), ("id", 1)]).skip(offset).limit(MAX_ARRIVALS + 1).to_list(None)
    profiles, online = await load_preference_inputs(database, tenant_id, bookings[:MAX_ARRIVALS])
    shared_candidates = {}
    group_floors = {}
    options_by_booking = {}
    assignments = {}
    owners = {}
    valid_stays = set()
    for booking in bookings[:MAX_ARRIVALS]:
        nights = stay_nights(booking)
        if nights:
            valid_stays.add(booking["id"])
            policy = preference_policy(booking, profiles.get(booking.get("guest_id")), online.get(booking["id"]))
            cache_key = (booking.get("property_id"), normalize_room_type(booking.get("room_type") or booking.get("room_type_id")), nights[0], nights[-1],
                         booking.get("preferred_room_number"), booking.get("guests_count"),
                         booking.get("adults"), booking.get("children"), tuple(policy.values()))
            if cache_key not in shared_candidates:
                shared_candidates[cache_key] = await candidates(
                    database, tenant_id, booking, include_not_ready, policy=policy, buffer_minutes=buffer_minutes,
                )
            group = booking.get("group_block_id") or booking.get("group_id")
            options = shared_candidates[cache_key]
            if group in group_floors and not booking.get("preferred_room_number"):
                options = sorted(options, key=lambda option: (
                    not room_ready(option), -len(option["matched_preferences"]), option.get("floor") != group_floors[group],
                ))
            booking_id = booking["id"]
            options_by_booking[booking_id] = options
            if _place_arrival(booking_id, options_by_booking, assignments, owners, set()):
                room = assignments[booking_id]
                if group and room.get("floor") is not None:
                    group_floors.setdefault(group, room["floor"])
    rows = []
    for booking in bookings[:MAX_ARRIVALS]:
        room = assignments.get(booking["id"])
        room_type = booking.get("room_type") or booking.get("room_type_id") or ""
        rows.append({"booking_id": booking["id"], "room_type": room_type, "status": (
            "proposed" if room else "no_available_room" if booking["id"] in valid_stays else "invalid_stay"
        ), "room_id": room["id"] if room else None, "room_number": (
            room.get("room_number") or room.get("name") or room["id"]
        ) if room else None, "room_ready": room_ready(room) if room else None,
            "matched_preferences": room["matched_preferences"] if room else [],
            "planned_turnover": bool(room and room["planned_turnover"])})
    return {"rows": rows, "has_more": len(bookings) > MAX_ARRIVALS, "next_offset": offset + MAX_ARRIVALS}


async def commit_assignment(
    database, client, tenant_id, day, selection, actor, include_not_ready, property_id=None, *, buffer_minutes=90,
):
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
        room = next((row for row in await candidates(
                     database, tenant_id, booking, include_not_ready, session, buffer_minutes=buffer_minutes)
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
