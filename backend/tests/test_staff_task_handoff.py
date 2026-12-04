import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from routers import pms_services as service
from tests.test_pos_final_consistency_replica import db as db  # noqa: F401


async def test_transfer_overdue_task_then_close_once(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(service, "db", db)
    user = SimpleNamespace(id="operator", name="Vardiya sorumlusu", tenant_id="demo")
    other = SimpleNamespace(id="other", tenant_id="other")
    await db.rooms.insert_one({"id": "r118", "room_number": "118", "tenant_id": "demo"})
    deadline = (datetime.now(UTC) - timedelta(minutes=1)).isoformat(timespec="microseconds")
    task = await service.create_staff_task({
        "title": "Devir", "room_id": "118", "assigned_to": "Teknisyen", "due_at": deadline,
    }, user)
    transfer = service.StaffTaskHandoff(
        department="housekeeping", assigned_to="Kat görevlisi", previous_department="engineering",
        previous_assignee="Teknisyen", previous_revision=0,
    )
    with pytest.raises(HTTPException):
        await service.handoff_staff_task(task["id"], transfer, other)

    results = await asyncio.gather(
        *(service.handoff_staff_task(task["id"], transfer, user) for _ in range(2)), return_exceptions=True,
    )
    assert sorted(r.status_code if isinstance(r, HTTPException) else 200 for r in results) == [200, 409]
    saved = next(r for r in results if isinstance(r, dict))
    assert saved["department"] == "housekeeping" and saved["assigned_to"] == "Kat görevlisi"
    assert saved["due_at"] == deadline and saved["room_id"] == task["room_id"]
    handoff, = saved["activity"]
    assert (handoff["from_department"], handoff["from_assignee"], handoff["by"], handoff["due_at"]) == (
        "engineering", "Teknisyen", "operator", deadline,
    )
    assert [row["id"] for row in (await service.get_task_deadline_alerts(user))["active"]] == [task["id"]]
    await service.update_staff_task(task["id"], {"status": "completed"}, user)
    done = await service.update_staff_task(task["id"], {"status": "completed"}, user)
    assert [x["kind"] for x in done["activity"]] == ["handoff", "completed"]
    assert done["activity"][1]["assigned_to"] == "Kat görevlisi"
    alerts = await service.get_task_deadline_alerts(user)
    assert not alerts["active"] and [row["id"] for row in alerts["closed"]] == [task["id"]]
    back = service.StaffTaskHandoff(
        department="engineering", assigned_to="Teknisyen", previous_department="housekeeping",
        previous_assignee="Kat görevlisi", previous_revision=1,
    )
    with pytest.raises(HTTPException):
        await service.handoff_staff_task(task["id"], back, user)


async def test_legacy_unassigned_and_guest_projection(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(service, "db", db)
    user = SimpleNamespace(id="demo-staff", tenant_id="demo")
    base = {"department": "frontdesk", "status": "in_progress", "tenant_id": "demo"}
    await db.staff_tasks.insert_many([dict(base, id="old"), dict(base, id="qr", source="guest_qr")])
    transfer = service.StaffTaskHandoff(
        previous_department="frontdesk", previous_assignee=None, previous_revision=0,
        department="engineering", assigned_to="Teknisyen",
    )
    with pytest.raises(HTTPException):
        await service.handoff_staff_task("qr", transfer, user)
    saved = await service.handoff_staff_task("old", transfer, user)
    assert saved["activity"][0]["from_assignee"] is None and saved["activity"][0]["due_at"] is None
