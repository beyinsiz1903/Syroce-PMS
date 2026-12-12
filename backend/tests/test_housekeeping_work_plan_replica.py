"""Departure workload and safe handoff through two distinct attendant identities."""
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from modules.pms_core.housekeeping_work_plan import (
    HandoffRequest,
    WorkPlanRequest,
    build_plan,
    offer_handoff,
    save_plan,
    settle_handoff,
    transition_owned_task,
)
from tests.test_pos_final_consistency_replica import db  # noqa: F401, F811

DAY = "2026-10-18"


def actor(key, name, role="housekeeping"):
    return SimpleNamespace(id=key, name=name, username=key, role=role)


async def room_tasks(db, count):  # noqa: F811
    await db.rooms.insert_many([
        {"tenant_id": "t", "id": f"r{i}", "room_number": str(i + 100), "floor": str(i % 2)} for i in range(count)
    ])
    await db.housekeeping_tasks.insert_many([
        {"tenant_id": "t", "id": f"k{i}", "room_id": f"r{i}", "task_type": "checkout_cleaning", "status": "pending"}
        for i in range(count)
    ])
    await db.users.insert_many([
        {"tenant_id": "t", "id": key, "name": "Aynı Ad", "role": "housekeeping", "is_active": True}
        for key in ("a", "b")
    ])


@pytest.mark.asyncio
async def test_busy_departures_forecast_capacity_and_reject_stale_plan(db):  # noqa: F811
    await room_tasks(db, 23)
    await db.shift_schedules.insert_many([
        {"tenant_id": "t", "staff_id": key, "shift_date": DAY, "status": "scheduled", "start_time": "08:00", "end_time": "13:00"}
        for key in ("a", "b")
    ])
    await db.bookings.insert_one({"tenant_id": "t", "id": "still-here", "status": "checked_in",
                                  "room_id": "r0", "check_out": DAY})
    request = WorkPlanRequest(business_date=date.fromisoformat(DAY))
    plan = await build_plan(db, "t", request, DAY)
    assert sum(row["staff_id"] is not None for row in plan["items"]) == 16
    assert plan["uncovered_minutes"] == 280
    assert sum(item["forecast"] for item in plan["items"]) == 1
    request.plan_token = plan["plan_token"]
    applied = await save_plan(db, db.client, "t", "manager", request, DAY)
    assert applied == {"assigned": 16}
    for key in ("a", "b"):
        assert await db.housekeeping_tasks.count_documents({"assigned_to_user_id": key}) == 8
    with pytest.raises(HTTPException) as exc:
        await save_plan(db, db.client, "t", "manager", request, DAY)
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_handoff_preserves_started_task_and_blocks_old_offline_command(db):  # noqa: F811
    await room_tasks(db, 1)
    attendant_a, attendant_b = actor("a", "Aynı Ad"), actor("b", "Aynı Ad")
    await db.housekeeping_tasks.update_one({"id": "k0"}, {"$set": {
        "assigned_to": "Aynı Ad", "assigned_to_user_id": "a",
    }})
    started = await transition_owned_task(db, db.client, "t", "k0", attendant_a, "in_progress")
    assert started["changed"]
    saved_start = (await db.housekeeping_tasks.find_one({"id": "k0"}))["started_at"]
    await offer_handoff(db, "t", "k0", attendant_a, HandoffRequest(target_user_id="b", reason="Vardiya devri"))
    with pytest.raises(HTTPException) as exc:
        await transition_owned_task(db, db.client, "t", "k0", attendant_a, "completed")
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException):
        await settle_handoff(db, "t", "k0", attendant_a, True)
    assert (await settle_handoff(db, "t", "k0", attendant_b, True))["status"] == "accepted"
    with pytest.raises(HTTPException) as exc:
        await transition_owned_task(db, db.client, "t", "k0", attendant_a, "completed")
    assert exc.value.status_code == 404
    await transition_owned_task(db, db.client, "t", "k0", attendant_b, "completed")
    replay = await transition_owned_task(db, db.client, "t", "k0", attendant_b, "completed")
    assert not replay["changed"]
    task = await db.housekeeping_tasks.find_one({"id": "k0"})
    assert (task["assigned_to_user_id"], task["status"], task["started_at"]) == ("b", "completed", saved_start)
    assert task["last_handoff"]["from_user_id"] == "a"
    assert (await db.rooms.find_one({"id": "r0"}))["housekeeping_status"] == "clean"
