"""Bulk arrivals preview, transaction safety and retry on a local replica set."""
import asyncio
import os
from datetime import date
from urllib.parse import urlparse
from uuid import uuid4

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

from modules.reservations.services.batch_room_assignment import RoomSelection, commit_assignment, preview_assignments

DAY = date(2026, 12, 12)


@pytest_asyncio.fixture
async def store():
    uri = os.getenv("POS_TEST_MONGO_URI")
    assert uri and urlparse(uri).hostname in {"localhost", "127.0.0.1"}, "Explicit local replica set required"
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    database = client[f"batch_arrivals_{uuid4().hex}"]
    try:
        await database.room_night_locks.create_index(
            [("tenant_id", 1), ("room_id", 1), ("night_date", 1)], name="ux_room_night", unique=True,
        )
        await database.reservation_financial_locks.create_index(
            [("tenant_id", 1), ("kind", 1), ("resource_id", 1)], unique=True,
        )
        yield database
    finally:
        await client.drop_database(database.name)
        client.close()


def booking(booking_id, **overrides):
    return {"tenant_id": "hotel", "property_id": "east", "id": booking_id, "status": "confirmed",
            "check_in": "2026-12-12T14:00:00", "check_out": "2026-12-14T12:00:00",
            "room_type": "Standard", "room_id": None, **overrides}


def room(room_id, number, **overrides):
    return {"tenant_id": "hotel", "property_id": "east", "id": room_id, "room_number": number,
            "room_type": "Standard", "status": "available", **overrides}


async def assign(store, booking_id, room_id):
    return await commit_assignment(store, store.client, "hotel", DAY,
                                   RoomSelection(booking_id=booking_id, room_id=room_id), "operator", False, "east")


@pytest.mark.asyncio
async def test_preview_scopes_property_and_proposes_distinct_rooms_across_entire_stay(store):
    await store.bookings.insert_many([
        booking("arrival-a"), booking("arrival-b"), booking("other-property", property_id="west"),
        booking("departing", status="checked_in", room_id="ready", check_in="2026-12-10", check_out="2026-12-12T12:00:00"),
        booking("scope-excluded", tenant_id="other"),
        booking("legacy-overlap", room_id="legacy-busy", check_in=None, check_out=None,
                check_in_date="2026-12-13", check_out_date="2026-12-14"),
    ])
    await store.rooms.insert_many([
        room("ready", "101", housekeeping_status="clean"),
        room("dirty", "102", housekeeping_status="dirty"),
        room("blocked", "103"), room("legacy-busy", "104"), room("wrong-property", "99", property_id="west"),
    ])
    await store.room_night_locks.insert_one({
        "tenant_id": "hotel", "room_id": "blocked", "night_date": "2026-12-13", "booking_id": "maintenance",
    })
    clean_only = await preview_assignments(store, "hotel", DAY, False, "east")
    assert [(r["booking_id"], r["room_id"]) for r in clean_only["rows"]] == [("arrival-a", "ready"), ("arrival-b", None)]
    full = await preview_assignments(store, "hotel", DAY, True, "east")
    assert [(r["booking_id"], r["room_id"], r["room_ready"]) for r in full["rows"]] == [
        ("arrival-a", "ready", True), ("arrival-b", "dirty", False),
    ]
    assert (await store.bookings.find_one({"id": "arrival-a"}))["room_id"] is None
    assert (await assign(store, "arrival-b", "wrong-property"))["status"] == "room_unavailable"


@pytest.mark.asyncio
async def test_parallel_operators_only_assign_once_and_retry_preserves_room_nights(store):
    await store.bookings.insert_many([booking("arrival-a"), booking("arrival-b")])
    await store.rooms.insert_one(room("ready", "101"))
    results = await asyncio.gather(assign(store, "arrival-a", "ready"), assign(store, "arrival-b", "ready"))
    assert {r["status"] for r in results} == {"assigned", "room_unavailable"}
    winner = next(r for r in results if r["status"] == "assigned")
    assert (await assign(store, winner["booking_id"], "ready"))["status"] == "already_assigned"
    assert await store.room_night_locks.count_documents({"booking_id": winner["booking_id"]}) == 2
    assert await store.activity_log.count_documents({"type": "room_assignment"}) == 1

@pytest.mark.asyncio
async def test_legacy_group_arrivals_use_the_original_stay_dates(store):
    await store.bookings.insert_one(booking("group-legacy", group_id="group-a", check_in=None, check_out=None,
                                            check_in_date="2026-12-12", check_out_date="2026-12-14"))
    await store.rooms.insert_one(room("ready", "101"))
    plan = await preview_assignments(store, "hotel", DAY, False, "east")
    assert plan["rows"][0]["room_id"] == "ready"
    assert (await assign(store, "group-legacy", "ready"))["status"] == "assigned"
    persisted = await store.bookings.find_one({"id": "group-legacy"})
    assert (persisted["check_in"], persisted["check_out"]) == ("2026-12-12", "2026-12-14")
