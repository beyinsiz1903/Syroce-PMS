"""Departure workload and safe handoff through two distinct attendant identities."""
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from modules.pms_core.housekeeping_work_plan import (
    HandoffRequest,
    WorkloadRulesUpdate,
    WorkPlanRequest,
    build_plan,
    offer_handoff,
    save_plan,
    settle_handoff,
    transition_owned_task,
)
from routers import housekeeping
from tests.test_pos_final_consistency_replica import db  # noqa: F401, F811

DAY = "2026-10-18"


@pytest.mark.asyncio
async def test_mobile_occupancy_only_exposes_current_room_ids_for_the_tenant(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(housekeeping, "db", db)
    await db.bookings.insert_many([
        {"tenant_id": tenant, "room_id": room_id, "status": status, "guest_name": "Kayıt bilgisi"}
        for tenant, room_id, status in [
            ("t", "r2", "checked_in"), ("t", "r1", "in_house"), ("t", "r1", "checked_in"),
            ("t", "r3", "checked_out"), ("t", "r4", "confirmed"), ("other", "r5", "checked_in"),
        ]
    ])
    assert await housekeeping.get_hk_occupancy(SimpleNamespace(tenant_id="t"), None) == {
        "occupied_room_ids": ["r1", "r2"],
    }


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
async def test_workload_rules_scope_minutes_and_invalidate_older_plan(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(housekeeping, "db", db)
    manager = SimpleNamespace(id="manager", tenant_id="t", role="admin")
    await room_tasks(db, 4)
    await db.rooms.update_many({"id": {"$in": ["r1", "r2", "r3"]}}, {"$set": {"room_type": "Suite"}})
    await db.rooms.update_one({"id": "r0"}, {"$set": {"room_type": "Standard"}})
    await db.rooms.update_one({"id": "r3"}, {"$set": {"housekeeping_minutes": 65}})
    await db.housekeeping_tasks.update_one({"id": "k2"}, {"$set": {"estimated_minutes": 20}})
    await db.bookings.insert_one({"tenant_id": "t", "id": "forecast", "status": "checked_in",
                                  "room_id": "r1", "check_out": DAY})
    await db.rooms.insert_one({"tenant_id": "other", "id": "other-room", "room_type": "Private category"})
    await db.tenant_settings.insert_one({"tenant_id": "other", "business_date": DAY})
    request = WorkPlanRequest(business_date=date.fromisoformat(DAY), staff_minutes={"a": 220, "b": 220})
    original = await build_plan(db, "t", request, DAY)
    assert {row["id"]: row["minutes"] for row in original["items"]} == {
        "k0": 35, "k1": 35, "k2": 20, "k3": 65, "forecast": 35,
    }

    rules = WorkloadRulesUpdate(revision=0, defaults={"checkout_cleaning": 40}, room_types=[
        {"room_type": "suite", "minutes": {"checkout_cleaning": 55}},
    ])
    with pytest.raises(HTTPException) as denied:
        await housekeeping.update_hk_workload_rules(rules, actor("a", "Görevli"), None)
    assert denied.value.status_code == 403
    stored = await housekeeping.update_hk_workload_rules(rules, manager, None)
    assert stored["revision"] == 1 and stored["updated_by"] == manager.id
    options = await housekeeping.get_hk_workload_rules(manager, None)
    assert set(options["available_room_types"]) == {"Standard", "suite"}
    other = await housekeeping.get_hk_workload_rules(SimpleNamespace(tenant_id="other", role="admin"), None)
    assert other["revision"] == 0 and other["defaults"]["checkout_cleaning"] == 35
    with pytest.raises(HTTPException) as stale_edit:
        await housekeeping.update_hk_workload_rules(rules, manager, None)
    assert stale_edit.value.status_code == 409

    request.plan_token = original["plan_token"]
    with pytest.raises(HTTPException) as stale_plan:
        await save_plan(db, db.client, "t", manager.id, request, DAY)
    assert stale_plan.value.status_code == 409
    plan = await build_plan(db, "t", request, DAY)
    assert {row["id"]: row["minutes"] for row in plan["items"]} == {
        "k0": 40, "k1": 55, "k2": 20, "k3": 65, "forecast": 55,
    }
    request.plan_token = plan["plan_token"]
    assert await save_plan(db, db.client, "t", manager.id, request, DAY) == {"assigned": 4}
    assert (await db.housekeeping_tasks.find_one({"id": "k1"}))["estimated_minutes"] == 55
    assert await db.housekeeping_tasks.count_documents({"booking_id": "forecast"}) == 0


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


@pytest.mark.asyncio
async def test_turnover_priority_and_capacity_union_across_midnight(db):  # noqa: F811
    await room_tasks(db, 5)
    await db.housekeeping_tasks.update_one({"id": "k0"}, {"$set": {
        "assigned_to_user_id": "a", "assigned_to": "Aynı Ad", "estimated_minutes": 80,
        "handoff": {"to_user_id": "b"},
    }})
    await db.housekeeping_tasks.update_one({"id": "k4"}, {"$set": {
        "booking_id": "already-cleaned", "status": "completed",
    }})
    shifts = [
        ("a", "2026-10-17", "23:00", "00:30", True),
        ("a", DAY, "00:00", "01:00", False),
        ("a", DAY, "23:30", "02:00", True),
        ("b", DAY, "10:00", "11:00", False),
    ]
    await db.shift_schedules.insert_many([
        {"tenant_id": "t", "staff_id": key, "shift_date": day, "status": "scheduled",
         "start_time": start, "end_time": end, "crosses_midnight": overnight}
        for key, day, start, end, overnight in shifts
    ])
    await db.bookings.insert_many([
        {"tenant_id": "t", "id": "already-cleaned", "status": "in_house", "check_out": DAY, "room_id": "r4"},
        {"tenant_id": "t", "id": "next-guest", "status": "confirmed", "check_in": DAY, "room_id": "r3"},
        {"tenant_id": "t", "id": "forecast", "status": "in_house", "check_out": DAY, "room_id": "r0"},
    ])

    plan = await build_plan(db, "t", WorkPlanRequest(business_date=date.fromisoformat(DAY)), DAY)
    first, second = plan["staff"]
    assert (first["available_minutes"], first["work_minutes"], first["remaining_minutes"]) == (90, 80, 10)
    assert (second["available_minutes"], second["handoff_minutes"], second["overbooked_minutes"]) == (60, 80, 20)
    assert [item["id"] for item in plan["items"]] == ["k3", "k1", "k2", "forecast"]
    assert plan["items"][0]["same_day_arrival"]
    assert (plan["uncovered_ready_minutes"], plan["uncovered_forecast_minutes"]) == (105, 35)


@pytest.mark.asyncio
async def test_handoff_decision_binds_to_the_offer_seen_by_the_receiver(db):  # noqa: F811
    await room_tasks(db, 2)
    sender, receiver = actor("a", "Aynı Ad"), actor("b", "Aynı Ad")
    await db.housekeeping_tasks.update_one({"id": "k0"}, {"$set": {
        "assigned_to_user_id": sender.id, "assigned_to": sender.name,
    }})
    await db.housekeeping_tasks.update_one({"id": "k1"}, {"$set": {"assigned_to": sender.name}})
    with pytest.raises(HTTPException) as ambiguous:
        await transition_owned_task(db, db.client, "t", "k1", receiver, "in_progress")
    assert ambiguous.value.status_code == 404

    first = await offer_handoff(db, "t", "k0", sender, HandoffRequest(target_user_id=receiver.id, reason="İlk teklif"))
    assert (await settle_handoff(db, "t", "k0", sender, False, first["id"]))["status"] == "cancelled"
    second = await offer_handoff(db, "t", "k0", sender, HandoffRequest(target_user_id=receiver.id, reason="Yeni teklif"))
    with pytest.raises(HTTPException) as stale:
        await settle_handoff(db, "t", "k0", receiver, True, first["id"])
    assert stale.value.status_code == 409
    assert (await settle_handoff(db, "t", "k0", receiver, True, second["id"]))["status"] == "accepted"


@pytest.mark.asyncio
async def test_handoff_replays_on_connection_loss_without_reopening_a_resolved_offer(db):  # noqa: F811
    await room_tasks(db, 1)
    sender, recipient = actor("a", "Aynı Ad"), actor("b", "Aynı Ad")
    await db.housekeeping_tasks.update_one({"id": "k0"}, {"$set": {"assigned_to_user_id": sender.id, "assigned_to": sender.name}})
    original = HandoffRequest(target_user_id=recipient.id, reason="Vardiya devri", expected_revision=0)
    offer = await offer_handoff(db, "t", "k0", sender, original)
    assert await offer_handoff(db, "t", "k0", sender, original) == offer
    result = await settle_handoff(db, "t", "k0", recipient, True, offer["id"])
    assert await settle_handoff(db, "t", "k0", recipient, True, offer["id"]) == result
    assert (await offer_handoff(db, "t", "k0", sender, original))["status"] == "accepted"
    with pytest.raises(HTTPException):
        await settle_handoff(db, "t", "k0", recipient, False, offer["id"])
    task = await db.housekeeping_tasks.find_one({"tenant_id": "t", "id": "k0"})
    assert task["assignment_revision"] == 2 and task["assigned_to_user_id"] == recipient.id and "handoff" not in task
