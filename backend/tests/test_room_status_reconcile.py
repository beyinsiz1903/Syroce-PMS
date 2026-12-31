"""Background jobs must never take an in-house guest's room away.

The dashboard warmer used to "reconcile" ``rooms.status`` from a booking list it
had loaded without ``room_id``.  No room ever matched, so with three or more
occupied rooms every one of them was flipped to ``available`` every two minutes.

Runs on a disposable, randomly named database of the test MongoDB.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

import cache_warmer
from domains.admin.router import ops
from modules.pms_core.operational_snapshot_service import build_operational_snapshot

TENANT = "hotel-a"
TODAY = datetime.now(UTC).date()


@pytest.fixture
async def database():
    url = os.environ.get("MONGO_URL")
    if not url:
        pytest.skip("MONGO_URL is not set")
    client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=4000)
    try:
        await client.admin.command("ping")
    except Exception:
        client.close()
        pytest.skip("MongoDB is not reachable")
    name = f"syroce_roomstatus_{uuid.uuid4().hex[:10]}"
    try:
        yield client[name]
    finally:
        await client.drop_database(name)
        client.close()


def _day(offset: int, base: date = TODAY) -> str:
    return (base + timedelta(days=offset)).isoformat()


def _room(number: int, status: str = "available", booking: str | None = None, **extra) -> dict:
    return {"id": f"r{number}", "tenant_id": TENANT, "room_number": str(100 + number), "status": status, "current_booking_id": booking, "is_active": True, **extra}


def _booking(number: int, status: str = "checked_in", start: int = -1, end: int = 2) -> dict:
    return {"id": f"b{number}", "tenant_id": TENANT, "room_id": f"r{number}", "status": status, "check_in": _day(start), "check_out": _day(end)}


async def _seed(database, rooms, bookings, business_date: str | None = None):
    await database.rooms.insert_many(rooms)
    if bookings:
        await database.bookings.insert_many(bookings)
    if business_date:
        await database.tenant_settings.insert_one({"tenant_id": TENANT, "business_date": business_date})


async def _rooms(database) -> dict[str, dict]:
    return {room["id"]: room async for room in database.rooms.find({}, {"_id": 0})}


async def _warm(database) -> dict | None:
    warmer = cache_warmer.CacheWarmer(database)
    await warmer.warm_dashboard_cache(TENANT)
    return warmer.get_cached(f"dashboard:{TENANT}")


# ── Dashboard warmer ────────────────────────────────────────────────


async def test_warming_the_dashboard_keeps_occupied_rooms_occupied(database):
    rooms = [_room(n, "occupied", f"b{n}") for n in range(5)] + [_room(5)]
    await _seed(database, rooms, [_booking(n) for n in range(5)], _day(0))
    before = await _rooms(database)

    dashboard = await _warm(database)

    assert await _rooms(database) == before
    assert dashboard["occupied_rooms"] == 5
    assert dashboard["available_rooms"] == 1


async def test_warming_the_dashboard_never_writes_room_status(database):
    """Cases a correct ``room_id`` projection alone would still have broken."""
    rooms = [
        # Expected today but not arrived: must not become occupied, whatever its state.
        _room(0),
        _room(1, "dirty"),
        _room(2, "maintenance"),
        # Guest stayed past the planned departure: must not be released.
        _room(3, "occupied", "b3"),
        _room(4, "occupied", "b4"),
        _room(5, "occupied", "b5"),
        _room(6, "occupied", "b6"),
    ]
    bookings = [_booking(n, "confirmed", 0) for n in range(3)] + [_booking(n, "checked_in", -3, 0) for n in range(3, 7)]
    await _seed(database, rooms, bookings, _day(0))
    before = await _rooms(database)

    await _warm(database)

    assert await _rooms(database) == before


async def test_warmed_dashboard_matches_the_endpoint_snapshot(database):
    """Warm and cold reads of GET /pms/dashboard must show the same figures."""
    rooms = [_room(n, "occupied", f"b{n}") for n in range(3)] + [_room(3), _room(4, is_active=False), _room(5, is_virtual=True)]
    # The open PMS day is yesterday: night audit has not run yet.
    await _seed(database, rooms, [_booking(n, start=-1, end=0) for n in range(3)], _day(-1))

    dashboard = await _warm(database)
    expected = await build_operational_snapshot(TENANT, business_date=_day(-1), database=database)

    assert {**expected, "as_of": None} == {k: (None if k == "as_of" else dashboard[k]) for k in expected}
    assert dashboard["occupied_rooms"] == 3 and dashboard["total_rooms"] == 4
    assert dashboard["currency"] and dashboard["currency_symbol"]


async def test_warmer_does_not_open_the_business_day(database):
    """Without an open PMS day the endpoint computes the answer; the warmer stays read-only."""
    await _seed(database, [_room(0)], [])

    assert await _warm(database) is None
    assert await database.tenant_settings.count_documents({}) == 0


# ── Super-admin repair endpoint ─────────────────────────────────────


@pytest.fixture
def sync(database, monkeypatch):
    async def _no_audit(**_kwargs):
        return None

    monkeypatch.setattr(ops, "db", database)
    monkeypatch.setattr(ops, "log_audit_event", _no_audit)
    user = SimpleNamespace(id="admin", tenant_id=TENANT)
    return lambda dry_run: ops.sync_room_status(dry_run=dry_run, current_user=user)


async def test_sync_restores_rooms_the_old_warmer_released(database, sync):
    rooms = [_room(n, "available", f"b{n}") for n in range(3)] + [_room(3, "available"), _room(4)]
    # b3's guest stayed past the planned departure day.
    await _seed(database, rooms, [_booking(n) for n in range(3)] + [_booking(3, "checked_in", -3, 0)])

    preview = await sync(dry_run=True)
    assert preview["drift_detected"] == {"should_be_occupied": 4, "should_be_freed": 0}
    assert (await _rooms(database))["r0"]["status"] == "available"

    result = await sync(dry_run=False)

    assert result["applied"] == {"marked_occupied": 4, "cleared_occupied": 0}
    after = await _rooms(database)
    assert [after[f"r{n}"]["status"] for n in range(5)] == ["occupied"] * 4 + ["available"]
    assert [after[f"r{n}"]["current_booking_id"] for n in range(5)] == ["b0", "b1", "b2", "b3", None]


async def test_sync_follows_the_guest_not_the_reservation_dates(database, sync):
    rooms = [
        _room(0, "occupied", "b0"),  # stayed past the planned departure day
        _room(1),  # arrives today, not checked in
        _room(2, "maintenance"),  # arrives today, room out of use
        _room(3, "occupied", "gone"),  # leftover: nobody is staying here
    ]
    bookings = [_booking(0, "checked_in", -3, 0), _booking(1, "confirmed", 0), _booking(2, "guaranteed", 0)]
    await _seed(database, rooms, bookings)

    await sync(dry_run=False)

    after = await _rooms(database)
    assert [after[f"r{n}"]["status"] for n in range(4)] == ["occupied", "available", "maintenance", "dirty"]
    assert after["r3"]["current_booking_id"] is None


async def test_sync_leaves_blocked_rooms_and_valid_occupants_alone(database, sync):
    rooms = [_room(0, "out_of_order"), _room(1, "available", "b1-roommate")]
    roommate = {**_booking(1), "id": "b1-roommate"}
    await _seed(database, rooms, [_booking(0), _booking(1), roommate])

    await sync(dry_run=False)

    after = await _rooms(database)
    assert after["r0"]["status"] == "out_of_order"
    assert (after["r1"]["status"], after["r1"]["current_booking_id"]) == ("occupied", "b1-roommate")
