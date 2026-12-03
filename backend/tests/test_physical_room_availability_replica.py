"""Availability must offer the same active physical rooms as reservations."""
import pytest

from modules.inventory import repository as inventory
from modules.inventory.services.availability_read_service import AvailabilityReadService
from routers import pms_availability, wbe_public
from tests.test_frontdesk_acceptance_replica import frontdesk_acceptance as frontdesk_acceptance  # noqa: F401


@pytest.mark.asyncio
async def test_deleted_inactive_virtual_and_foreign_rooms_never_appear_as_bookable(acceptance, monkeypatch):
    a = acceptance
    monkeypatch.setattr(inventory, 'db', a.db)
    monkeypatch.setattr(pms_availability, 'db', a.db)
    await a.db.rooms.update_one({'id': 'synthetic-room'}, {'$set': {'room_type': 'Standard'}})
    for rid, extra in [('inactive', {'is_active': False}), ('deleted', {'deleted_at': '2026-08-14'}),
        ('virtual', {'is_virtual': True}), ('foreign', {'tenant_id': 'other'}), ('active', {'is_active': True})]:
        await a.db.rooms.insert_one({'id': rid, 'tenant_id': 'qa', 'room_type': 'Standard', 'status': 'available', **extra})
    service = AvailabilityReadService()
    semantic = await service.get_availability('qa', '2026-11-20', '2026-11-21', 'Standard')
    legacy = await pms_availability._legacy_check_room_availability('qa', '2026-11-20', '2026-11-21', 'Standard')
    assert {r['id'] for r in semantic} == {r['id'] for r in legacy} == {'synthetic-room', 'active'}
    assert all(r['available'] for r in semantic)
    assert await service.get_availability('qa', '2026-11-20', '2026-11-21', 'Missing') == []


@pytest.mark.asyncio
async def test_web_pending_reservation_claims_only_its_stay_nights(acceptance, monkeypatch):
    monkeypatch.setattr(wbe_public, "db", acceptance.db)
    await acceptance.db.bookings.insert_one({
        "tenant_id": "qa", "room_id": "web-room", "status": "pending",
        "check_in": "2027-01-10T14:00:00", "check_out": "2027-01-12T11:00:00",
    })
    for start, end, occupied in [
        ("2027-01-09", "2027-01-10", False), ("2027-01-10", "2027-01-11", True),
        ("2027-01-11", "2027-01-12", True), ("2027-01-12", "2027-01-13", False),
    ]:
        assert await wbe_public._has_conflict("qa", "web-room", start, end) is occupied
