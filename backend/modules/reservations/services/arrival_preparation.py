"""Arrival readiness and housekeeping completion within the operator’s property scope."""

from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from modules.reservations.services.batch_room_assignment import (
    MAX_ARRIVALS,
    arrival_query,
    room_ready,
)
from modules.reservations.services.room_planning import load_preference_inputs, preference_policy


class CompleteArrivalPreparation(BaseModel):
    room_id: str = Field(min_length=1, max_length=128)
    pillow_type: Literal["soft", "firm", "hypoallergenic", "feather"]


async def arrival_preparation(database, tenant_id, property_id, day, offset, *, view_payment=False, housekeeping=False):
    scope = arrival_query(tenant_id, day, property_id)
    if housekeeping:
        scope["room_id"] = {"$nin": [None, ""], "$exists": True}
    else:
        scope.pop("room_id")
    projection = dict.fromkeys((
        "id", "guest_id", "guest_name", "room_id", "room_type", "group_id", "group_block_id",
        "adults", "children", "kbs_reported", "kbs_test", "estimated_arrival_time",
        "room_planning_preferences", "arrival_prep_completion",
    ), 1)
    if view_payment:
        projection["payment_status"] = 1
    projection["_id"] = 0
    bookings = await database.bookings.find(scope, projection).sort([
        ("estimated_arrival_time", 1), ("group_block_id", 1), ("group_id", 1), ("id", 1),
    ]).skip(offset).limit(MAX_ARRIVALS + 1).to_list(None)
    more = len(bookings) > MAX_ARRIVALS
    bookings = bookings[:MAX_ARRIVALS]
    ids = [booking["id"] for booking in bookings]
    if not ids:
        return {"items": [], "next_offset": None}
    room_scope = {
        "tenant_id": tenant_id, "id": {"$in": list({booking["room_id"] for booking in bookings if booking.get("room_id")})},
        "is_virtual": {"$ne": True},
    }
    if "property_id" in scope:
        room_scope["property_id"] = scope["property_id"]
    rooms = {room["id"]: room async for room in database.rooms.find(
        room_scope, {"_id": 0, "id": 1, "room_number": 1, "status": 1, "housekeeping_status": 1, "is_active": 1},
    )}
    profiles, online = await load_preference_inputs(database, tenant_id, bookings)
    if housekeeping:
        return {
            "items": [
                item for booking in bookings
                if (room := rooms.get(booking.get("room_id")))
                and room.get("is_active") is not False
                and (item := housekeeping_item(booking, room, profiles, online, day))
            ],
            "next_offset": offset + len(bookings) if more else None,
        }

    occupied = {row.get("room_id") async for row in database.bookings.find(
        {"tenant_id": tenant_id, "room_id": room_scope["id"], "status": {"$in": ["checked_in", "in_house"]}}, {"_id": 0, "room_id": 1},
    )}
    people = {b["id"]: {b["guest_id"]} if b.get("guest_id") else set() for b in bookings}
    receipts = {
        b["id"]: {b["guest_id"]} if b.get("guest_id") and b.get("kbs_reported") and not b.get("kbs_test") else set()
        for b in bookings
    }
    async for row in database.booking_guests.find(
        {"tenant_id": tenant_id, "booking_id": {"$in": ids}, "checkout_date": None},
        {"_id": 0, "booking_id": 1, "guest_id": 1},
    ):
        if row.get("guest_id"):
            people[row["booking_id"]].add(row["guest_id"])
    async for row in database.kbs_reports.find(
        {"tenant_id": tenant_id, "booking_id": {"$in": ids}, "_kind": "queue_job",
         "action": "checkin", "status": "done", "kbs_test": {"$ne": True}},
        {"_id": 0, "booking_id": 1, "guest_id": 1},
    ):
        if row.get("guest_id") in people[row["booking_id"]]:
            receipts[row["booking_id"]].add(row["guest_id"])

    items = []
    for booking in bookings:
        booking_id = booking["id"]
        room_id = booking.get("room_id")
        room = rooms.get(room_id)
        intake = online.get(booking_id)
        profile = profiles.get(booking.get("guest_id"))
        policy = preference_policy(booking, profile, intake)
        eta = policy["arrival_time"]
        state = "unassigned"
        if room_id:
            state = "ready" if room and room.get("is_active") is not False and room_ready(room) and room_id not in occupied else "notReady"
        items.append({
            "booking_id": booking_id, "guest_name": booking.get("guest_name"),
            "room_type": booking.get("room_type"), "room_number": room.get("room_number") if room else None,
            "room_state": state, "group_id": booking.get("group_block_id") or booking.get("group_id"),
            "arrival_time": f"{eta // 60:02d}:{eta % 60:02d}" if eta is not None else None,
            "pillow_type": policy["pillow_type"] if policy["pillow_type"] in {"soft", "firm", "hypoallergenic", "feather"} else None,
            "online_precheck": intake is not None, "occupants_registered": len(people[booking_id]),
            "occupants_expected": max(1, (booking.get("adults") or 0) + (booking.get("children") or 0)),
            "kbs_receipts": len(receipts[booking_id]),
            "payment_status": booking.get("payment_status") if view_payment else None,
            "pillow_prepared": bool(room and (item := housekeeping_item(booking, room, profiles, online, day)) and item["completed"]),
        })
    return {"items": items, "next_offset": offset + len(bookings) if more else None}


def housekeeping_item(booking, room, profiles, online, day):
    policy = preference_policy(booking, profiles.get(booking.get("guest_id")), online.get(booking["id"]))
    pillow = policy["pillow_type"]
    if pillow not in {"soft", "firm", "hypoallergenic", "feather"}:
        return None
    completion = booking.get("arrival_prep_completion") or {}
    return {
        "booking_id": booking["id"], "room_id": room["id"], "room_number": room.get("room_number"),
        "pillow_type": pillow, "completed": all((
            completion.get("room_id") == room["id"],
            completion.get("pillow_type") == pillow,
            completion.get("day") == day.isoformat(),
        )),
    }


async def complete_arrival_preparation(database, tenant_id, property_id, day, booking_id, body, actor_id):
    scope = {**arrival_query(tenant_id, day, property_id), "id": booking_id, "room_id": body.room_id}
    booking = await database.bookings.find_one(scope, {
        "_id": 0, "id": 1, "guest_id": 1, "arrival_prep_completion": 1,
    })
    room_scope = {"tenant_id": tenant_id, "id": body.room_id, "is_active": {"$ne": False}, "is_virtual": {"$ne": True}}
    if "property_id" in scope:
        room_scope["property_id"] = scope["property_id"]
    room = await database.rooms.find_one(room_scope, {"_id": 0, "id": 1, "room_number": 1})
    if not booking or not room:
        raise HTTPException(409, "Oda veya varış kaydı değişti. Listeyi yenileyin.")
    profiles, online = await load_preference_inputs(database, tenant_id, [booking])
    item = housekeeping_item(booking, room, profiles, online, day)
    if not item or item["pillow_type"] != body.pillow_type:
        raise HTTPException(409, "Misafir tercihi değişti. Listeyi yenileyin.")
    if not item["completed"]:
        result = await database.bookings.update_one(
            {**scope, "guest_id": booking.get("guest_id"), "arrival_prep_completion": booking.get("arrival_prep_completion")},
            {"$set": {"arrival_prep_completion": {
                "room_id": room["id"], "pillow_type": body.pillow_type, "day": day.isoformat(),
                "completed_at": datetime.now(UTC).isoformat(), "completed_by": actor_id,
            }}},
        )
        if not result.matched_count:
            raise HTTPException(409, "Varış hazırlığı değişti. Listeyi yenileyin.")
    return {**item, "completed": True}
