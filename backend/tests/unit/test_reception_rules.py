"""Front-office rules: capacity, occupied rooms, guest identity, folio access."""

import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from models.enums import UserRole
from modules.pms_core.guest_identity import ensure_document_owner_matches, names_may_be_same_person
from modules.pms_core.role_permission_service import require_any_op
from modules.pms_core.room_occupancy import enforce_room_capacity, set_cleaning_status


@pytest.mark.parametrize(
    ("room", "adults", "children", "rule"),
    [
        ({"capacity": 2}, 9, 0, None),
        ({"capacity": 2}, 3, 0, None),
        ({"capacity": 2, "max_occupancy": 3}, 2, 2, None),
        ({"capacity": 2}, 2, 2, {"max_occupancy": 3}),
        ({"capacity": 4, "max_adults": 2}, 3, 0, None),
    ],
)
def test_party_larger_than_room_is_rejected(room, adults, children, rule):
    with pytest.raises(HTTPException) as error:
        enforce_room_capacity(room, adults, children, rule)
    assert error.value.status_code == 422


@pytest.mark.parametrize(
    ("room", "adults", "children", "rule"),
    [
        ({"capacity": 2}, 2, 1, None),
        ({"capacity": 2}, 3, 0, {"max_occupancy": 3}),
        ({}, 5, 0, None),
        ({"capacity": 1, "is_virtual": True}, 4, 0, None),
    ],
)
def test_party_that_fits_is_accepted(room, adults, children, rule):
    enforce_room_capacity(room, adults, children, rule)


def _database(booking):
    return SimpleNamespace(
        bookings=SimpleNamespace(find_one=AsyncMock(return_value=booking)),
        rooms=SimpleNamespace(update_one=AsyncMock()),
    )


@pytest.mark.asyncio
async def test_cleaning_an_occupied_room_keeps_it_occupied():
    database = _database({"id": "b1"})
    assert await set_cleaning_status(database, "t1", "r1", "inspected") is False
    updates = database.rooms.update_one.await_args.args[1]["$set"]
    assert "status" not in updates
    assert updates["housekeeping_status"] == "clean"


@pytest.mark.asyncio
async def test_cleaning_a_vacant_room_updates_its_status():
    database = _database(None)
    assert await set_cleaning_status(database, "t1", "r1", "inspected") is True
    assert database.rooms.update_one.await_args.args[1]["$set"]["status"] == "inspected"


@pytest.mark.asyncio
@pytest.mark.parametrize("booking", [{"id": "b1"}, None])
async def test_board_status_change_respects_the_guest(monkeypatch, booking):
    from routers import housekeeping

    database = _database(booking)
    database.rooms.find_one = AsyncMock(return_value={"id": "r1", "room_number": "101", "status": "occupied"})
    monkeypatch.setattr(housekeeping, "db", database)
    monkeypatch.setattr(housekeeping, "_invalidate_hk_caches", lambda _tenant: None)
    result = await housekeeping.update_room_status_hk(
        "r1", "available", None, SimpleNamespace(id="u1", tenant_id="t1"), None
    )
    updates = database.rooms.update_one.await_args.args[1]["$set"]
    assert ("status" in updates) is (booking is None)
    assert result["room_status"] == ("occupied" if booking else "available")


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("AYŞE YILMAZ", "Ayşe Yılmaz"),
        ("Ayşe Yılmaz", "Ayşe Demir"),
        ("Mehmet Ali Işık", "MEHMET IŞIK"),
        ("Ahmet Kaya", "Ahmed Kaya"),
        ("Yılmaz Ayşe", "Ayşe Yılmaz"),
    ],
)
def test_same_person_name_variants(first, second):
    assert names_may_be_same_person(first, second)


def test_document_of_another_guest_is_reported_without_the_full_name():
    existing = {"name": "Ayşe Yılmaz", "id_number": "10000000146"}
    with pytest.raises(HTTPException) as error:
        ensure_document_owner_matches(existing, {"name": "Mehmet Yılmaz", "id_number": "10000000146"})
    assert error.value.status_code == 409
    assert "Yılmaz" not in error.value.detail
    ensure_document_owner_matches(existing, {"name": "Ayşe Demir", "id_number": "10000000146"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (UserRole.FRONT_DESK, True),
        (UserRole.FINANCE, True),
        (UserRole.REVENUE_MANAGER, True),
        (UserRole.HOUSEKEEPING, False),
        (UserRole.SALES, False),
    ],
)
async def test_folio_reading_roles(role, allowed):
    check = require_any_op("view_folio", "view_finance_reports")
    user = SimpleNamespace(role=role, granted_permissions=[], email="u@example.com")
    if allowed:
        await check(user)
    else:
        with pytest.raises(HTTPException) as error:
            await check(user)
        assert error.value.status_code == 403


def test_contact_center_screens_have_matching_routes():
    from domains.contact_center.voice_router import router

    paths = {route.path for route in router.routes}
    for path in (
        "/supervisor/dashboard", "/supervisor/agents", "/supervisor/actions", "/agents/disposition",
        "/callbacks", "/callbacks/{callback_id}/assign", "/callbacks/{callback_id}/complete",
    ):
        assert f"/api/contact-center{path}" in paths


def test_booking_list_is_read_live():
    from routers import pms_bookings

    assert "cache_warmer" not in inspect.getsource(pms_bookings.get_bookings)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("check_in", "check_out", "adults", "status_code"),
    [("2099-12-30", "2099-12-28", 2, 400), ("2099-12-30", "2099-12-30", 2, 400), ("2099-12-28", "2099-12-30", 9, 422)],
)
async def test_reservation_service_rejects_bad_dates_and_party(monkeypatch, check_in, check_out, adults, status_code):
    import core.database
    from models.schemas import BookingCreate
    from modules.reservations.services import create_reservation_service as module

    monkeypatch.setattr(core.database, "db", SimpleNamespace(tenant_settings=SimpleNamespace(find_one=AsyncMock(return_value={}))))
    monkeypatch.setattr(module, "find_occupancy_rule", AsyncMock(return_value=None))
    service = module.CreateReservationService()
    repository = AsyncMock()
    repository.get_room_for_tenant.return_value = {"id": "r1", "room_number": "101", "capacity": 2}
    repository.get_guest_for_tenant.return_value = {"id": "g1", "name": "Ayşe Yılmaz"}
    repository.acquire_idempotency_lock.return_value = {"status": "acquired", "lock_id": "l1", "document": {}}
    service.repository = repository
    booking = BookingCreate(guest_id="g1", room_id="r1", check_in=check_in, check_out=check_out,
        adults=adults, children=0, guests_count=adults, total_amount=100)
    request = SimpleNamespace(headers={"Idempotency-Key": "k1", "idempotency-key": "k1"})
    user = SimpleNamespace(id="u1", tenant_id="t1", property_id=None, role=UserRole.FRONT_DESK, name="U", email="u@example.com")
    with pytest.raises(HTTPException) as error:
        await service.create(booking, user, request)
    assert error.value.status_code == status_code
    repository.create_booking.assert_not_called()
