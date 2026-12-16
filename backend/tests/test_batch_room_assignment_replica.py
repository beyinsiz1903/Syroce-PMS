"""Bulk arrivals preview, transaction safety and retry on a local replica set."""
import asyncio
import os
from datetime import date
from urllib.parse import urlparse
from uuid import uuid4

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

from modules.reservations.services.arrival_preparation import (
    CompleteArrivalPreparation,
    arrival_preparation,
    complete_arrival_preparation,
)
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
        booking("arrival-a", estimated_arrival_time="14:00"), booking("arrival-b"), booking("other-property", property_id="west"),
        booking("departing", status="checked_in", room_id="ready", check_in="2026-12-10", check_out="2026-12-12T12:00:00", estimated_departure_time="12:00"),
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
    assert [(r["booking_id"], r["room_id"]) for r in clean_only["rows"]] == [("arrival-a", None), ("arrival-b", None)]
    full = await preview_assignments(store, "hotel", DAY, True, "east")
    assert [(r["booking_id"], r["room_id"], r["room_ready"]) for r in full["rows"]] == [
        ("arrival-a", "ready", False), ("arrival-b", "dirty", False),
    ]
    assert full["rows"][0]["planned_turnover"] is True
    stricter = await preview_assignments(store, "hotel", DAY, True, "east", buffer_minutes=121)
    assert all(row["room_id"] != "ready" for row in stricter["rows"])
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


@pytest.mark.asyncio
async def test_arrival_board_handles_120_stays_and_scoped_room_preparation(store):
    await store.bookings.insert_many([
        booking(f"arrival-{index:03}", room_id="r101" if index == 0 else None,
            guest_id="guest" if index == 0 else None, guest_name="Private guest name",
            payment_status="partial", adults=2 if index == 0 else 1)
        for index in range(120)
    ] + [booking("outside-property", property_id="west")])
    await store.rooms.insert_many([room("r101", "101", status="out_of_service", housekeeping_status="clean"), room("r102", "102")])
    await store.guests.insert_one({"tenant_id": "hotel", "id": "guest",
        "room_preparation_preferences": {"pillow_type": "firm"}})
    await store.booking_guests.insert_one({"tenant_id": "hotel", "booking_id": "arrival-000", "guest_id": "companion"})
    await store.kbs_reports.insert_many([
        {"tenant_id": "hotel", "_kind": "queue_job", "booking_id": "arrival-000", "guest_id": "companion",
            "status": "done", "action": "checkin", "kbs_test": True},
        {"tenant_id": "hotel", "_kind": "queue_job", "booking_id": "arrival-000", "guest_id": "guest",
            "status": "done", "action": "checkin"},
    ])
    page = await arrival_preparation(store, "hotel", "east", DAY, 0, view_payment=True)
    remaining = await arrival_preparation(store, "hotel", "east", DAY, page["next_offset"])
    assert len(page["items"]) == 100 and len(remaining["items"]) == 20 and remaining["next_offset"] is None
    first = page["items"][0]
    assert (first["occupants_registered"], first["occupants_expected"], first["kbs_receipts"]) == (2, 2, 1)
    assert first["payment_status"] == "partial" and first["room_state"] == "notReady"
    assert remaining["items"][0]["payment_status"] is None
    hk = await arrival_preparation(store, "hotel", "east", DAY, 0, housekeeping=True)
    assert hk["items"] == [{"booking_id": "arrival-000", "room_id": "r101",
        "room_number": "101", "pillow_type": "firm", "completed": False}]
    proof = CompleteArrivalPreparation(room_id="r101", pillow_type="firm")
    assert (await complete_arrival_preparation(store, "hotel", "east", DAY, "arrival-000", proof, "worker"))["completed"]
    assert (await arrival_preparation(store, "hotel", "east", DAY, 0))["items"][0]["pillow_prepared"]
    await store.bookings.update_one({"id": "arrival-000"}, {"$set": {"room_id": "r102"}})
    updated = (await arrival_preparation(store, "hotel", "east", DAY, 0, housekeeping=True))["items"][0]
    assert updated["room_id"] == "r102" and not updated["completed"]


@pytest.mark.asyncio
async def test_chain_availability_uses_capacity_locks_and_pending_arrivals(store, monkeypatch):
    from modules.platform_scaling import multi_property_platform as platform

    async def chain(_user):
        return "home", [{"id": "home"}, {"id": "hotel", "property_name": "Linked Hotel", "currency": "EUR"}]

    monkeypatch.setattr(platform, "db", store)
    monkeypatch.setattr(platform, "_properties_for_transfer_user", chain)
    await store.rooms.insert_many([
        room("family", "1", capacity=4, base_price=90),
        room("blocked", "2", capacity=4, base_price=80),
        room("virtual", "3", capacity=4, is_virtual=True),
        room("small", "4", capacity=2, max_occupancy=4),
        room("legacy", "5", max_occupancy=4, base_price=100),
        room("outside", "6", capacity=4, tenant_id="other"),
    ])
    await store.room_night_locks.insert_one({"tenant_id": "hotel", "room_id": "blocked", "night_date": "2026-12-13"})
    await store.bookings.insert_one(booking("pending"))
    result = await platform.CentralReservationService().search_availability_cross_property(
        None, "2026-12-12", "2026-12-14", "standard", 4)
    assert result["properties"] == [{"property_id": "hotel", "property_name": "Linked Hotel",
        "available_rooms": 2, "room_types": ["Standard"], "pending_room_assignments": 1, "currency": "EUR",
        "min_rate": 90.0, "max_rate": 100.0}]


@pytest.mark.asyncio
async def test_chain_quote_uses_destination_guest_rate_and_requires_headquarters(store, monkeypatch):
    from fastapi import HTTPException, Request

    from models.schemas import User
    from modules.platform_scaling import chain_reservation as central

    monkeypatch.setattr(central, "get_system_db", lambda: store)
    await store.tenants.insert_many([
        {"id": "home", "chain_id": "independent-chain", "is_chain_headquarters": True, "contact_email": "hq@example.com"},
        {"id": "hotel", "chain_id": "independent-chain"},
        {"id": "outside", "chain_id": "different-chain"},
    ])
    await store.rooms.insert_one(room("sellable", "101", capacity=3))
    await store.guests.insert_many([
        {"id": "correct-destination-guest", "tenant_id": "hotel", "email": "guest@example.com"},
        {"id": "different-source-guest", "tenant_id": "home", "email": "guest@example.com"},
    ])
    await store.hotel_settings.insert_one({"tenant_id": "hotel", "currency": "EUR"})
    await store.revenue_settings.insert_one({"tenant_id": "hotel", "hurdle_rates": {"Standard": {"active": True, "bar": 110, "min_rate": 100}}})
    hq = User(id="actor", tenant_id="home", name="Chain HQ", role="admin", email="hq@example.com")
    draft = central.ChainBookingQuote(property_id="hotel", guest_email="guest@example.com", room_type="Standard",
        check_in="2026-12-12", check_out="2026-12-14", adults=2, children=1)
    with pytest.raises(HTTPException) as exc:
        await central.preview_chain_booking(hq.model_copy(update={"email": "desk@example.com"}), draft)
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        await central.preview_chain_booking(hq, draft.model_copy(update={"property_id": "outside"}))
    assert exc.value.status_code == 403

    quoted = await central.preview_chain_booking(hq, draft)
    assert (quoted["guest_id"], quoted["currency"], quoted["total_amount"]) == ("correct-destination-guest", "EUR", 220)
    arguments = {key: quoted[key] for key in ("guest_id", "room_id", "currency", "total_amount", "quote_hash")}
    confirm = central.ChainBookingCreate(**draft.model_dump(), **arguments)
    scope = {"type": "http", "headers": [(b"x-property-id", b"home"), (b"idempotency-key", b"one-confirmation")]}
    calls = []

    class NativeBookingService:
        async def create(self, booking, user, request):
            from modules.pms_core.revenue_booking_quote import accept_quote

            assert user.tenant_id == "hotel" and user.id == hq.id
            assert hq.tenant_id == "home"
            assert "x-property-id" not in request.headers and request.headers["idempotency-key"] == "one-confirmation"
            assert booking.guest_id == "correct-destination-guest" and booking.guests_count == 3
            assert booking.apply_revenue_pricing
            await accept_quote(store, user.tenant_id, booking.room_id, booking.check_in, booking.check_out, booking.currency,
                               booking.total_amount, booking.revenue_quote_hash)
            calls.append(booking)
            return {"id": "created-at-destination", "total_amount": booking.total_amount, "currency": booking.currency}

    monkeypatch.setattr(central, "CreateReservationService", NativeBookingService)
    with pytest.raises(HTTPException) as exc:
        await central.create_chain_booking(hq, confirm.model_copy(update={"guest_id": "different-source-guest"}), Request(scope))
    assert exc.value.status_code == 409 and not calls
    assert await central.create_chain_booking(hq, confirm, Request(scope)) == {
        "booking_id": "created-at-destination", "property_id": "hotel", "total_amount": 220, "currency": "EUR",
    }
    await store.revenue_settings.update_one({"tenant_id": "hotel"}, {"$set": {"hurdle_rates.Standard.bar": 120}})
    with pytest.raises(HTTPException) as exc:
        await central.create_chain_booking(hq, confirm, Request(scope))
    assert exc.value.status_code == 409 and len(calls) == 1


@pytest.mark.asyncio
async def test_arrival_queue_coordinates_reception_and_housekeeping_without_false_delivery(store, monkeypatch):
    from fastapi import HTTPException

    from models.schemas import User
    from routers import pms_room_queue as queue

    monkeypatch.setattr(queue, "db", store)
    east = User(id="reception", tenant_id="hotel", property_id="east", name="Desk", email="desk@example.com", role="admin")
    west = east.model_copy(update={"property_id": "west"})
    await store.tenant_settings.insert_one({"tenant_id": "hotel", "business_date": DAY.isoformat()})
    await store.bookings.insert_many([
        booking("waiting", room_id="r101", guest_id="vip", guest_name="Demo Guest"),
        booking("different-property", property_id="west", room_id="r201", guest_name="Another Guest"),
        booking("without-room", guest_name="Guest Without Room"),
    ])
    await store.rooms.insert_many([
        room("r101", "101", housekeeping_status="dirty"),
        room("r102", "102", housekeeping_status="clean"),
        room("r201", "201", property_id="west", housekeeping_status="dirty"),
    ])
    await store.guests.insert_one({"tenant_id": "hotel", "id": "vip", "vip_status": True})
    payload = queue.QueueArrival(booking_id="waiting")
    first, retry = await asyncio.gather(queue.add_to_room_queue(payload, east), queue.add_to_room_queue(payload, east))
    assert first == retry
    assert first["priority"] == 1
    assert await store.room_queue.count_documents({"booking_id": "waiting", "status": "waiting"}) == 1
    await queue.add_to_room_queue(queue.QueueArrival(booking_id="without-room"), east)
    await queue.add_to_room_queue(queue.QueueArrival(booking_id="different-property"), west)
    desk = (await queue.get_room_queue(user=east))["queue"]
    assert [(row["booking_id"], row["room_state"]) for row in desk] == [("waiting", "notReady"), ("without-room", "unassigned")]
    hk = (await queue.get_housekeeping_arrival_queue(east))["queue"]
    assert [row["room_number"] for row in hk] == ["101"]
    assert "guest_name" not in hk[0] and "informed_in_person" not in hk[0]
    assert (await arrival_preparation(store, "hotel", "east", DAY, 0))["items"][0]["queued"]

    queue_id = first["queue_id"]
    with pytest.raises(HTTPException) as exc:
        await queue.assign_queue_priority(queue_id, 2, west)
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        await queue.notify_guest_room_ready(queue_id, "101", False, east)
    assert exc.value.status_code == 422
    with pytest.raises(HTTPException) as exc:
        await queue.notify_guest_room_ready(queue_id, "101", True, east)
    assert exc.value.status_code == 409
    await store.rooms.update_one({"id": "r101"}, {"$set": {"housekeeping_status": "clean"}})
    await store.room_blocks.insert_one({
        "tenant_id": "hotel", "room_id": "r101", "status": "active", "start_date": DAY.isoformat(), "end_date": "2026-12-13",
    })
    assert (await queue.get_room_queue(user=east))["queue"][0]["room_state"] == "notReady"
    await store.room_blocks.update_one({"room_id": "r101"}, {"$set": {"status": "inactive"}})
    assert (await queue.get_room_queue(user=east))["queue"][0]["room_state"] == "ready"
    assert not (await queue.get_housekeeping_arrival_queue(east))["queue"]
    assert (await queue.notify_guest_room_ready(queue_id, "101", True, east))["informed_in_person"]
    await store.bookings.update_one({"id": "waiting"}, {"$set": {"room_id": "r102"}})
    moved = (await queue.get_room_queue(user=east))["queue"][0]
    assert moved["room_number"] == "102" and moved["wait_minutes"] >= 0 and not moved["informed_in_person"]
    await queue.remove_from_queue(queue_id, east)
    saved = await store.room_queue.find_one({"id": queue_id})
    assert saved["status"] == "cancelled" and saved["removed_by"] == east.id
    assert (await queue.add_to_room_queue(payload, east))["queue_id"] == queue_id
    await store.bookings.update_one({"id": "waiting"}, {"$set": {"status": "checked_in"}})
    assert [row["booking_id"] for row in (await queue.get_room_queue(user=east))["queue"]] == ["without-room"]


@pytest.mark.asyncio
async def test_preview_moves_flexible_stay_to_preserve_the_only_accessible_turnover_room(store):
    await store.rooms.insert_many([
        room("accessible", "101", status="occupied", amenities=["wheelchair"]),
        room("standard", "102", housekeeping_status="dirty"),
    ])
    await store.bookings.insert_many([
        booking("a-flexible", preferred_room_number="101", estimated_arrival_time="15:30"),
        booking("b-accessible", room_planning_preferences={
            "required_amenities": ["wheelchair"], "estimated_arrival_time": "15:30",
        }),
        booking("departing", status="checked_in", room_id="accessible", check_in="2026-12-08",
                check_out="2026-12-12", estimated_departure_time="14:00"),
    ])
    plan = await preview_assignments(store, "hotel", DAY, True, "east")
    assert [(row["booking_id"], row["room_id"]) for row in plan["rows"]] == [
        ("a-flexible", "standard"), ("b-accessible", "accessible"),
    ]
    assert plan["rows"][1]["planned_turnover"]
    assert plan["rows"][1]["matched_preferences"] == ["requiredAmenities"]
    await store.bookings.update_one({"id": "departing"}, {"$set": {"estimated_departure_time": "14:01"}})
    changed = await commit_assignment(store, store.client, "hotel", DAY,
        RoomSelection(booking_id="b-accessible", room_id="accessible"), "operator", True, "east")
    assert changed["status"] == "room_unavailable"
    assert await store.room_night_locks.count_documents({}) == 0
