"""The room grid and check-in must agree on vacant room readiness."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from routers.hotel_services_pkg import housekeeping_settings as hk
from routers.hotel_services_pkg._common import RoomStatusUpdate
from tests.test_pos_final_consistency_replica import db as db


@pytest.fixture
def user():
    return SimpleNamespace(tenant_id="t", name="Operator", tenant_type="hotel")


@pytest.fixture
def wired(db, monkeypatch):
    monkeypatch.setattr(hk, "db", db)
    monkeypatch.setattr(hk, "_ensure_hotel_context", lambda *_: None)
    monkeypatch.setattr(hk, "_invalidate_housekeeping", lambda *_: None)
    monkeypatch.setattr("websocket_server.broadcast_room_status_update", AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize("initial,owner,new,expected", [
    ("dirty", None, "clean", "available"), ("dirty", None, "inspected", "inspected"),
    ("available", None, "cleaning", "cleaning"), ("inspected", None, "dirty", "dirty"),
    ("available", None, "out_of_order", "out_of_order"),
    ("occupied", "guest", "inspected", "occupied"),
    ("dirty", "guest", "clean", "dirty"),
    # Arıza kaydı kalmamış bakım odası temizlenince satışa döner.
    ("maintenance", None, "clean", "available"),
    # Elle arızalı yapılan odayı temizlik açmaz.
    ("out_of_order", None, "clean", "out_of_order"),
])
async def test_grid_updates_readiness_without_releasing_occupancy_or_a_block(db, wired, user, initial, owner, new, expected):
    await db.rooms.insert_many([
        {"id": "r", "tenant_id": "t", "room_number": "101", "status": initial, "current_booking_id": owner},
        {"id": "r", "tenant_id": "other", "status": "dirty"},
    ])
    await hk.update_room_housekeeping_status("r", RoomStatusUpdate(status=new), user, None)
    room = await db.rooms.find_one({"tenant_id": "t"})
    assert room["status"] == expected and room["current_booking_id"] == owner
    assert room["housekeeping_status"] == room["hk_status"] == new
    assert (await db.rooms.find_one({"tenant_id": "other"}))["status"] == "dirty"


@pytest.mark.asyncio
@pytest.mark.parametrize("bulk", [False, True])
async def test_grid_rejects_cleaning_when_occupancy_changed_during_the_action(db, wired, user, monkeypatch, bulk):
    await db.rooms.insert_one({"id": "r", "tenant_id": "t", "status": "available", "current_booking_id": None})
    original = type(db.rooms).update_one

    async def race(self, query, update, *args, **kwargs):
        if self.name == "rooms" and "housekeeping_status" in update.get("$set", {}):
            await original(self, {"id": "r", "tenant_id": "t"}, {"$set": {"status": "occupied", "current_booking_id": "new-guest"}})
        return await original(self, query, update, *args, **kwargs)

    monkeypatch.setattr(type(db.rooms), "update_one", race)
    if bulk:
        result = await hk.bulk_update_room_status(["r"], "clean", user, None)
        assert result == {"success": False, "updated_count": 0, "conflicted_room_ids": ["r"]}
    else:
        with pytest.raises(HTTPException) as rejected:
            await hk.update_room_housekeeping_status("r", RoomStatusUpdate(status="clean"), user, None)
        assert rejected.value.status_code == 409
    room = await db.rooms.find_one({"tenant_id": "t"})
    assert "housekeeping_status" not in room
    assert room["status"] == "occupied" and room["current_booking_id"] == "new-guest"
    assert await db.housekeeping_log.count_documents({}) == 0


@pytest.mark.asyncio
async def test_bulk_keeps_occupied_and_blocked_rooms_and_ignores_foreign_ids(db, wired, user):
    await db.rooms.insert_many([
        {"id": "vacant", "tenant_id": "t", "status": "dirty"},
        {"id": "busy", "tenant_id": "t", "status": "occupied", "current_booking_id": "guest"},
        {"id": "blocked", "tenant_id": "t", "status": "out_of_order"},
        {"id": "foreign", "tenant_id": "other", "status": "dirty"},
    ])
    # An open work order keeps the blocked room out of sale.
    await db.maintenance_work_orders.insert_one({"id": "w", "tenant_id": "t", "room_id": "blocked", "status": "in_progress"})
    result = await hk.bulk_update_room_status(["vacant", "busy", "blocked", "foreign"], "inspected", user, None)
    assert result == {"success": True, "updated_count": 3, "conflicted_room_ids": []}
    rooms = {row["id"]: row async for row in db.rooms.find({})}
    assert rooms["vacant"]["status"] == "inspected" and rooms["busy"]["status"] == "occupied"
    assert rooms["blocked"]["status"] == "out_of_order" and rooms["foreign"]["status"] == "dirty"


@pytest.mark.asyncio
async def test_single_room_stays_blocked_while_a_fault_is_open(db, wired, user):
    await db.rooms.insert_one({"id": "r", "tenant_id": "t", "room_number": "104", "status": "maintenance"})
    await db.tasks.insert_one({"id": "f", "tenant_id": "t", "room_id": "r", "department": "maintenance", "status": "open"})
    result = await hk.update_room_housekeeping_status("r", RoomStatusUpdate(status="clean"), user, None)
    room = await db.rooms.find_one({"tenant_id": "t"})
    assert room["status"] == "maintenance" and room["housekeeping_status"] == "clean"
    assert result["room_status"] == "maintenance" and result["room_status_note"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bulk", [False, True])
async def test_grid_rejects_unknown_status_without_writing(db, wired, user, bulk):
    await db.rooms.insert_one({"id": "r", "tenant_id": "t", "status": "dirty"})
    with pytest.raises(HTTPException) as rejected:
        if bulk:
            await hk.bulk_update_room_status(["r"], "anything", user, None)
        else:
            await hk.update_room_housekeeping_status("r", RoomStatusUpdate(status="anything"), user, None)
    assert rejected.value.status_code == 422
    assert "housekeeping_status" not in await db.rooms.find_one({"tenant_id": "t"})


@pytest.mark.asyncio
async def test_replayed_room_status_does_not_duplicate_log_or_timestamp(db, wired, user):
    await db.rooms.insert_one({"id": "r", "tenant_id": "t", "status": "dirty"})
    await hk.update_room_housekeeping_status("r", RoomStatusUpdate(status="cleaning"), user, None)
    before = await db.rooms.find_one({"tenant_id": "t", "id": "r"})
    result = await hk.update_room_housekeeping_status("r", RoomStatusUpdate(status="cleaning"), user, None)
    assert result["success"] is True
    assert await db.housekeeping_log.count_documents({}) == 1
    assert (await db.rooms.find_one({"tenant_id": "t", "id": "r"}))["updated_at"] == before["updated_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("new_owner", [None, "new-guest"])
async def test_concurrent_same_status_replay_only_acknowledges_same_occupancy(db, wired, user, monkeypatch, new_owner):
    await db.rooms.insert_one({"id": "r", "tenant_id": "t", "status": "dirty", "current_booking_id": None})
    original = type(db.rooms).update_one

    async def race(self, query, update, *args, **kwargs):
        if self.name == "rooms" and "housekeeping_status" in update.get("$set", {}):
            await original(self, {"id": "r", "tenant_id": "t"}, {"$set": {
                "status": "occupied" if new_owner else "cleaning", "room_status": "occupied" if new_owner else "cleaning",
                "current_booking_id": new_owner, "housekeeping_status": "cleaning", "hk_status": "cleaning"}})
        return await original(self, query, update, *args, **kwargs)

    monkeypatch.setattr(type(db.rooms), "update_one", race)
    if new_owner:
        with pytest.raises(HTTPException) as rejected:
            await hk.update_room_housekeeping_status("r", RoomStatusUpdate(status="cleaning"), user, None)
        assert rejected.value.status_code == 409
    else:
        result = await hk.update_room_housekeeping_status("r", RoomStatusUpdate(status="cleaning"), user, None)
        assert result["success"] is True
    assert await db.housekeeping_log.count_documents({}) == 0  # loser adds no second audit record


@pytest.mark.asyncio
@pytest.mark.parametrize("role,expected", [("housekeeping", "out_of_order"), ("supervisor", "available"), ("admin", "available")])
async def test_room_closed_by_hand_is_reopened_only_by_a_supervisor(db, wired, user, role, expected):
    user.role = role
    await db.rooms.insert_one({"id": "r", "tenant_id": "t", "room_number": "101", "status": "out_of_order", "current_booking_id": None})
    result = await hk.update_room_housekeeping_status("r", RoomStatusUpdate(status="clean"), user, None)
    assert (await db.rooms.find_one({"id": "r"}))["status"] == expected
    assert bool(result["room_status_note"]) is (expected == "out_of_order")


@pytest.mark.asyncio
@pytest.mark.parametrize("status,work_order,role,released", [
    ("maintenance", True, "supervisor", False),
    ("maintenance", False, "housekeeping", True),
    ("out_of_order", False, "housekeeping", False),
    ("out_of_order", False, "supervisor", True),
])
async def test_quick_clean_button_follows_the_same_rule(db, monkeypatch, status, work_order, role, released):
    from routers import housekeeping

    monkeypatch.setattr(housekeeping, "db", db)
    monkeypatch.setattr(housekeeping, "_invalidate_hk_caches", lambda *_: None)
    await db.rooms.insert_one({"id": "r", "tenant_id": "t", "room_number": "101", "status": status, "current_booking_id": None})
    if work_order:
        await db.maintenance_work_orders.insert_one({"id": "w", "tenant_id": "t", "room_id": "r", "status": "open"})
    staff = SimpleNamespace(id="u", tenant_id="t", role=role)
    if released:
        await housekeeping.update_room_status_hk("r", "available", None, staff, None)
    else:
        with pytest.raises(HTTPException) as exc:
            await housekeeping.update_room_status_hk("r", "available", None, staff, None)
        assert exc.value.status_code == 409
    assert (await db.rooms.find_one({"id": "r"}))["status"] == ("available" if released else status)
