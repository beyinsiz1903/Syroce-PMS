"""One reservation leaving a room must not take the room from another guest.

A booking can point at a room somebody else is still staying in: the previous
guest overstays while the next arrival never shows up, or the next guest was
checked in before the previous one was checked out.  The no-show, checkout and
room-move paths used to release the room by its id alone, so the room of an
in-house guest turned ``available`` (or ``dirty``) and lost its reservation.

Runs on a disposable, randomly named database of the test MongoDB replica set.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from common.context import OperationContext
from core import atomic_booking, atomic_checkin_checkout, audit_chain, night_audit_hardened
from domains.pms import frontdesk_service, frontdesk_service_v2, operations_router
from domains.pms.mobile import mobile_ops_service
from domains.pms.mobile_router import frontdesk as mobile_frontdesk
from domains.pms.night_audit import service as night_audit_service
from modules.pms_core import front_desk_service, reservation_state_machine
from modules.reservations.services import room_swap_service
from routers import pms_rooms, room_map, webhook_retry_service
from shared_kernel import audit_helper

TENANT = "hotel-a"
TODAY = datetime.now(UTC).date()
ROOM, NEW_ROOM = "r1", "r2"
LEAVING, STAYING = "b-leaving", "b-staying"

CTX = OperationContext(tenant_id=TENANT, actor_id="desk", actor_role="admin")
USER = SimpleNamespace(id="desk", tenant_id=TENANT, name="Resepsiyon", username="desk", email="desk@example.invalid", role="admin")


def _day(offset: int, base: date = TODAY) -> str:
    return (base + timedelta(days=offset)).isoformat()


@pytest.fixture
async def database(monkeypatch):
    client = AsyncIOMotorClient(os.environ.get("MONGO_URL", "mongodb://localhost:27017"), serverSelectionTimeoutMS=4000)
    name = f"syroce_roomrelease_{uuid.uuid4().hex[:10]}"
    database = client[name]
    for module in (
        atomic_booking,
        atomic_checkin_checkout,
        audit_helper,
        front_desk_service,
        mobile_frontdesk,
        night_audit_hardened,
        operations_router,
        pms_rooms,
        reservation_state_machine,
        room_map,
        room_swap_service,
    ):
        monkeypatch.setattr(module, "db", database)
    for module in (atomic_checkin_checkout, night_audit_hardened):
        monkeypatch.setattr(module, "client", client)
    monkeypatch.setattr(audit_chain, "_system_db", lambda: database)
    monkeypatch.setattr(atomic_booking, "_timeline_event", AsyncMock(return_value=None))
    # Nothing leaves the test: no KBS, webhook, loyalty or partner calls.
    monkeypatch.setattr("core.kbs_auto_enqueue.auto_enqueue_kbs", AsyncMock(return_value=False))
    monkeypatch.setattr("core.afsadakat_outbound.emit_event", AsyncMock(return_value=None))
    monkeypatch.setattr("core.audit.log_audit_event", AsyncMock(return_value=None))
    monkeypatch.setattr("core.pos_folio_consumer.drain_pending_pos_charges", AsyncMock(return_value=None))
    monkeypatch.setattr("routers.finance.konaklama_vergisi_core.load_tax_config", AsyncMock(return_value={"active": False}))
    monkeypatch.setattr(frontdesk_service, "_enqueue_kbs_after_frontdesk_transition", AsyncMock(return_value=None))
    monkeypatch.setattr(webhook_retry_service, "schedule_emit_reservation_updated", lambda *_a, **_k: None)
    await database.tenant_settings.insert_one({"tenant_id": TENANT, "business_date": _day(0)})
    try:
        yield database
    finally:
        await client.drop_database(name)
        client.close()


def _service(cls, database):
    service = cls.__new__(cls)
    service._db = database
    return service


async def _add_room(database, room_id: str = ROOM, status: str = "occupied", booking: str | None = None):
    await database.rooms.insert_one(
        {"id": room_id, "tenant_id": TENANT, "room_number": room_id, "room_type": "Standard", "status": status, "current_booking_id": booking, "is_active": True}
    )


async def _add_booking(database, booking_id: str, status: str, start: int, end: int, room_id: str = ROOM, **extra):
    await database.bookings.insert_one(
        {
            "id": booking_id,
            "tenant_id": TENANT,
            "guest_id": f"guest-{booking_id}",
            "room_id": room_id,
            "room_number": room_id,
            "room_type": "Standard",
            "status": status,
            "check_in": _day(start),
            "check_out": _day(end),
            "total_amount": 0,
            **extra,
        }
    )


async def _room(database, room_id: str = ROOM) -> tuple[str, str | None]:
    room = await database.rooms.find_one({"id": room_id, "tenant_id": TENANT})
    return room["status"], room["current_booking_id"]


async def _status(database, booking_id: str) -> str:
    return (await database.bookings.find_one({"id": booking_id, "tenant_id": TENANT}))["status"]


# ── No-show ─────────────────────────────────────────────────────────


async def _no_show_night_audit(database):
    """Gün sonu ekranı (/night-audit/run)."""
    item = {
        "id": "item",
        "tenant_id": TENANT,
        "status": night_audit_hardened.IS_PENDING,
        "booking_id": LEAVING,
        "room_id": ROOM,
        "folio_id": None,
        "amount": 0,
        "posting_date": _day(0),
    }
    await database.night_audit_run_items.insert_one(dict(item))
    assert await night_audit_hardened._post_no_show_item(TENANT, item, "run")


async def _no_show_night_audit_core(database):
    service = _service(night_audit_service.NightAuditCoreService, database)
    assert await service._process_no_shows(CTX, _day(0), "audit", [], False) == 1


async def _no_show_front_desk_v2(database):
    service = _service(frontdesk_service_v2.FrontdeskServiceV2, database)
    result = await service.process_no_show.__wrapped__(service, CTX, LEAVING, charge_first_night=False)
    assert result.ok, result.error
    return result.data


async def _no_show_mobile(database):
    service = _service(mobile_ops_service.MobileOpsService, database)
    result = await service.process_no_show.__wrapped__(service, CTX, LEAVING)
    assert result.ok, result.error


async def _no_show_virtual_room(database):
    """Rezervasyon penceresindeki "Gelmedi, sanal odaya al"."""
    await pms_rooms.no_show_to_virtual_room(pms_rooms.NoShowVirtualRequest(booking_id=LEAVING), current_user=USER, _=None)


NO_SHOW = [_no_show_night_audit, _no_show_night_audit_core, _no_show_front_desk_v2, _no_show_mobile, _no_show_virtual_room]


@pytest.mark.parametrize("no_show", NO_SHOW)
async def test_no_show_keeps_the_room_of_a_guest_who_is_still_in(database, no_show):
    await _add_room(database, booking=STAYING)
    await _add_booking(database, STAYING, "checked_in", -3, 0)
    await _add_booking(database, LEAVING, "confirmed", 0, 2)

    await no_show(database)

    assert await _status(database, LEAVING) == "no_show"
    assert await _room(database) == ("occupied", STAYING)


@pytest.mark.parametrize("no_show", NO_SHOW)
async def test_no_show_still_releases_the_room_it_was_holding(database, no_show):
    await _add_room(database, status="reserved", booking=LEAVING)
    await _add_booking(database, LEAVING, "guaranteed", 0, 2)

    await no_show(database)

    assert await _status(database, LEAVING) == "no_show"
    assert await _room(database) == ("available", None)


@pytest.mark.parametrize("holder", [None, LEAVING])
@pytest.mark.parametrize("status", ["dirty", "maintenance"])
@pytest.mark.parametrize("no_show", NO_SHOW)
async def test_no_show_does_not_put_an_unready_room_on_sale(database, no_show, status, holder):
    await _add_room(database, status=status, booking=holder)
    await _add_booking(database, LEAVING, "confirmed", 0, 2)

    await no_show(database)

    assert await _status(database, LEAVING) == "no_show"
    assert await _room(database) == (status, None)


async def test_front_desk_no_show_reports_whether_the_room_was_released(database):
    await _add_room(database, booking=STAYING)
    await _add_booking(database, STAYING, "checked_in", -3, 0)
    await _add_booking(database, LEAVING, "confirmed", 0, 2)

    assert (await _no_show_front_desk_v2(database))["room_released"] is False


async def test_mobile_no_show_refuses_a_guest_who_is_in_house(database):
    await _add_room(database, booking=LEAVING)
    await _add_booking(database, LEAVING, "checked_in", 0, 2)
    service = _service(mobile_ops_service.MobileOpsService, database)

    result = await service.process_no_show.__wrapped__(service, CTX, LEAVING)

    assert not result.ok
    assert await _status(database, LEAVING) == "checked_in"
    assert await _room(database) == ("occupied", LEAVING)


# ── Checkout ────────────────────────────────────────────────────────


async def _checkout_atomic(database):
    await atomic_checkin_checkout.check_out_booking_atomic(LEAVING, TENANT, "desk", force=True)


async def _checkout_front_desk(database):
    service = _service(frontdesk_service.FrontdeskService, database)
    result = await service.checkout.__wrapped__(service, CTX, LEAVING)
    assert result.ok, result.error


async def _checkout_front_desk_v2(database):
    service = _service(frontdesk_service_v2.FrontdeskServiceV2, database)
    result = await service.checkout.__wrapped__(service, CTX, LEAVING)
    assert result.ok, result.error


async def _checkout_day_use(database):
    assert (await operations_router.dayuse_auto_checkout(current_user=USER, _perm=None))["checked_out_count"] == 1


CHECKOUT = [_checkout_atomic, _checkout_front_desk, _checkout_front_desk_v2, _checkout_day_use]


# The room shows whoever checked in last; older rows can still show the leaver.
@pytest.mark.parametrize("shown", [STAYING, LEAVING])
@pytest.mark.parametrize("checkout", CHECKOUT)
async def test_checkout_keeps_the_room_of_the_guest_who_stays(database, checkout, shown):
    await _add_room(database, booking=shown)
    await _add_booking(database, LEAVING, "checked_in", -1, 0, booking_type="day_use")
    await _add_booking(database, STAYING, "checked_in", 0, 2)

    await checkout(database)

    assert await _status(database, LEAVING) == "checked_out"
    assert await _room(database) == ("occupied", STAYING)


@pytest.mark.parametrize("checkout", CHECKOUT)
async def test_checkout_of_the_only_guest_leaves_a_dirty_vacant_room(database, checkout):
    await _add_room(database, booking=LEAVING)
    await _add_booking(database, LEAVING, "checked_in", -1, 0, booking_type="day_use")
    await _add_booking(database, STAYING, "confirmed", 0, 2)

    await checkout(database)

    assert await _room(database) == ("dirty", None)
    assert await database.housekeeping_tasks.count_documents({"room_id": ROOM, "task_type": "checkout_cleaning"}) == 1


async def test_forced_check_in_followed_by_the_late_checkout(database):
    """The whole path: the desk checks the next guest in before the old one is checked out."""
    await _add_room(database, booking=LEAVING)
    await _add_booking(database, LEAVING, "checked_in", -2, 0)
    await _add_booking(database, STAYING, "confirmed", 0, 2)

    await atomic_checkin_checkout.check_in_booking_atomic(STAYING, TENANT, "desk", override_reason="Önceki misafir odayı boşalttı")
    await _checkout_atomic(database)

    assert await _status(database, STAYING) == "checked_in"
    assert await _room(database) == ("occupied", STAYING)


# ── Room move ───────────────────────────────────────────────────────


async def _move_front_desk_v2(database):
    service = _service(frontdesk_service_v2.FrontdeskServiceV2, database)
    result = await service.room_move.__wrapped__(service, CTX, LEAVING, NEW_ROOM, reason="Misafir isteği")
    assert result.ok, result.error


async def _move_pms_core(database):
    result = await front_desk_service.FrontDeskService().room_move(TENANT, LEAVING, NEW_ROOM, "Misafir isteği", "desk", "Resepsiyon")
    assert result["success"], result


async def _move_mobile(database):
    request = mobile_frontdesk.ChangeRoomRequest(booking_id=LEAVING, new_room_id=NEW_ROOM, reason="Misafir isteği")
    await mobile_frontdesk.change_room_mobile(request, credentials=None, _perm=None)


async def _move_room_map(database):
    await room_map.assign(room_map.AssignRequest(booking_id=LEAVING, room_id=NEW_ROOM), current_user=USER, _=None, _perm=None)


async def _move_mobile_service(database):
    service = _service(mobile_ops_service.MobileOpsService, database)
    result = await service.change_room.__wrapped__(service, CTX, LEAVING, NEW_ROOM, reason="Misafir isteği")
    assert result.ok, result.error


async def _move_by_swap(database):
    await _add_booking(database, "b-swap", "confirmed", 0, 2, room_id=NEW_ROOM)
    await room_swap_service.room_swap_service.swap(
        tenant_id=TENANT, booking_id=LEAVING, target_booking_id="b-swap", reason="Misafir isteği", moved_by="Resepsiyon"
    )


async def _move_by_reverse_swap(database):
    await _add_booking(database, "b-swap", "confirmed", 0, 2, room_id=NEW_ROOM)
    await room_swap_service.room_swap_service.swap(
        tenant_id=TENANT, booking_id="b-swap", target_booking_id=LEAVING, reason="Misafir isteği", moved_by="Resepsiyon"
    )


MOVE = [_move_front_desk_v2, _move_pms_core, _move_mobile, _move_room_map, _move_mobile_service, _move_by_swap, _move_by_reverse_swap]


@pytest.fixture
def move_ready(monkeypatch):
    monkeypatch.setattr(mobile_frontdesk, "get_current_user", AsyncMock(return_value=USER))


@pytest.mark.parametrize("shown", [STAYING, LEAVING])
@pytest.mark.parametrize("move", MOVE)
async def test_room_move_keeps_the_old_room_of_the_guest_who_stays(database, move_ready, move, shown):
    await _add_room(database, booking=shown)
    await _add_room(database, NEW_ROOM, "available")
    await _add_booking(database, STAYING, "checked_in", -3, 0)
    await _add_booking(database, LEAVING, "checked_in", 0, 2)

    await move(database)

    assert await _room(database) == ("occupied", STAYING)
    assert await _room(database, NEW_ROOM) == ("occupied", LEAVING)


@pytest.mark.parametrize("move", MOVE)
async def test_room_move_of_the_only_guest_leaves_a_dirty_vacant_room(database, move_ready, move):
    await _add_room(database, booking=LEAVING)
    await _add_room(database, NEW_ROOM, "available")
    await _add_booking(database, LEAVING, "checked_in", 0, 2)

    await move(database)

    assert await _room(database) == ("dirty", None)
    assert await _room(database, NEW_ROOM) == ("occupied", LEAVING)


async def test_mobile_service_moving_a_future_arrival_touches_no_room(database):
    await _add_room(database, booking=STAYING)
    await _add_room(database, NEW_ROOM, "available")
    await _add_booking(database, STAYING, "checked_in", -3, 0)
    await _add_booking(database, LEAVING, "confirmed", 0, 2)

    await _move_mobile_service(database)

    assert (await database.bookings.find_one({"id": LEAVING}))["room_id"] == NEW_ROOM
    assert await _room(database) == ("occupied", STAYING)
    assert await _room(database, NEW_ROOM) == ("available", None)
