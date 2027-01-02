"""The bulk no-show button answered "success" while changing nothing."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from tests.test_department_live_folio_acceptance import actor, db, wired  # noqa: F401


@pytest.mark.asyncio
async def test_bulk_no_show_marks_every_missing_arrival_and_frees_the_room(wired, monkeypatch):  # noqa: F811
    from core import atomic_booking
    from modules.pms_core import reservation_state_machine as machine
    from routers.reports_pkg import night_audit

    for module in (night_audit, machine, atomic_booking):
        monkeypatch.setattr(module, "db", wired)
    monkeypatch.setattr(night_audit, "get_current_user", AsyncMock(return_value=actor()))
    monkeypatch.setattr("core.agency_notify.on_pms_status_change", AsyncMock())
    synced_in = []

    async def sync(**_kwargs):
        synced_in.append(asyncio.current_task())

    monkeypatch.setattr("domains.channel_manager.availability_auto_sync.sync_availability_after_booking", sync)
    await wired.tenant_settings.update_one({"tenant_id": "t"}, {"$set": {"business_date": "2026-11-14"}}, upsert=True)
    stay = {"tenant_id": "t", "room_id": "R", "check_out": "2026-11-16T00:00:00"}
    await wired.bookings.insert_many([
        {**stay, "id": "missing", "status": "confirmed", "check_in": "2026-11-14T00:00:00"},
        {**stay, "id": "sure", "status": "guaranteed", "check_in": "2026-11-14"},
        {**stay, "id": "here", "status": "checked_in", "check_in": "2026-11-14T00:00:00"},
        {**stay, "id": "later", "status": "confirmed", "check_in": "2026-11-15T00:00:00"},
    ])
    await wired.room_night_locks.insert_one({"tenant_id": "t", "room_id": "R", "night_date": "2026-11-14", "booking_id": "missing"})

    result = await night_audit.handle_no_shows(audit_date="2026-11-14", charge_no_show_fee=True, credentials=None, _perm=None)
    assert (result["success"], result["no_shows_processed"], result["total_no_show_charges"]) == (True, 2, 0)
    # The real sync clears the tenant context; it must not run in the request's own task.
    assert len(synced_in) == 2 and asyncio.current_task() not in synced_in
    status = {row["id"]: row["status"] async for row in wired.bookings.find({"id": {"$in": ["missing", "sure", "here", "later"]}})}
    assert status == {"missing": "no_show", "sure": "no_show", "here": "checked_in", "later": "confirmed"}
    assert not await wired.room_night_locks.count_documents({"booking_id": "missing"})

    with pytest.raises(HTTPException) as future:
        await night_audit.handle_no_shows(audit_date="2026-11-15", charge_no_show_fee=False, credentials=None, _perm=None)
    assert future.value.status_code == 409
