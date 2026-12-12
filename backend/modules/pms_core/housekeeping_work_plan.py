"""Date-scoped workload planning for housekeeping tasks and upcoming departures."""
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from json import dumps
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

HOUSEKEEPING_ROLES = ["housekeeping", "supervisor"]
OPEN_TASKS = ["pending", "new", "assigned", "in_progress"]
MANAGER_ROLES = {"admin", "super_admin", "supervisor"}


class WorkPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    business_date: date | None = None
    staff_minutes: dict[str, Annotated[int, Field(ge=0, le=960)]] = Field(default_factory=dict, max_length=100)
    plan_token: str | None = Field(default=None, min_length=64, max_length=64)


def task_minutes(task, room):
    default = {"checkout_cleaning": 35, "inspection": 10, "turndown": 12}.get(task.get("task_type"), 25)
    try:
        return max(5, min(180, int(task.get("estimated_minutes") or room.get("housekeeping_minutes") or default)))
    except (ValueError, TypeError):
        return default


def shift_minutes(shift):
    try:
        start, end = [sum(int(value) * weight for value, weight in zip(shift[key].split(":"), [60, 1], strict=True))
                      for key in ("start_time", "end_time")]
        return max(0, end + (1440 if shift.get("crosses_midnight") else 0) - start)
    except (KeyError, ValueError, TypeError, AttributeError):
        return 0


def task_owner(user_id, names):
    return {"$or": [{"assigned_to_user_id": user_id},
                    {"assigned_to_user_id": {"$in": [None, ""]}, "assigned_to": {"$in": names}}]}


def task_day(task, fallback):
    for field in ("planned_business_date", "business_date", "scheduled_date", "due_date"):
        if task.get(field):
            return str(task[field])[:10]
    return fallback


def distribute(items, staff):
    """Allocate by priority, preserving existing work and shift boundaries."""
    remaining = {row["id"]: max(0, row["available_minutes"] - row["work_minutes"]) for row in staff}
    floors = {row["id"]: set() for row in staff}
    for item in items:
        candidates = [row for row in staff if remaining[row["id"]] >= item["minutes"]]
        if not candidates:
            item.update(staff_id=None, staff_name=None)
            continue
        worker = min(candidates, key=lambda row: (
            bool(floors[row["id"]]) and item["floor"] not in floors[row["id"]],
            -(remaining[row["id"]] / max(1, row["available_minutes"])), row["id"],
        ))
        worker_id = worker["id"]
        remaining[worker_id] -= item["minutes"]
        floors[worker_id].add(item["floor"])
        item.update(staff_id=worker_id, staff_name=worker["name"])
    for row in staff:
        row["remaining_minutes"] = remaining[row["id"]]
    return items


async def build_plan(database, tenant, request, active_day, session=None):
    scope = {"tenant_id": tenant}
    args = {"session": session} if session is not None else {}
    day = request.business_date.isoformat()
    next_day = (request.business_date + timedelta(days=1)).isoformat()
    date_range = {"$gte": day, "$lt": next_day}
    user_docs = await database.users.find({
        **scope, "is_active": {"$ne": False}, "role": {"$in": HOUSEKEEPING_ROLES},
    }, {"id": 1, "name": 1}, **args).to_list(None)
    employee_ids = {row["id"]: row["id"] for row in user_docs}
    async for row in database.staff_members.find({**scope, "user_id": {"$in": list(employee_ids)},
                                                "active": {"$ne": False}}, {"id": 1, "user_id": 1}, **args):
        employee_ids[row["id"]] = row["user_id"]
    shift_caps = Counter()
    async for shift in database.shift_schedules.find({
        **scope, "shift_date": day, "staff_id": {"$in": list(employee_ids)}, "status": {"$in": ["scheduled", "active"]},
    }, **args):
        shift_caps[employee_ids[shift["staff_id"]]] += shift_minutes(shift)
    staff = [{"id": user["id"], "name": user.get("name") or "Personel", "work_minutes": 0,
              "available_minutes": max(0, min(960, request.staff_minutes.get(user["id"], shift_caps[user["id"]])))} for user in user_docs]
    staff.sort(key=lambda row: row["id"])
    capacity = {row["id"]: row for row in staff}
    name_counts = Counter(row["name"] for row in staff)
    names = {row["name"]: row["id"] for row in staff if name_counts[row["name"]] == 1}
    rooms = {row["id"]: row async for row in database.rooms.find({
        **scope, "is_active": {"$ne": False},
        "status": {"$nin": ["out_of_order", "out_of_service", "maintenance", "blocked"]},
    }, {"id": 1, "room_number": 1, "floor": 1, "housekeeping_minutes": 1}, **args)}
    tasks = await database.housekeeping_tasks.find({**scope, "status": {"$in": OPEN_TASKS}}, {"_id": 0}, **args).to_list(None)
    candidates = []
    assigned_tasks = []
    departure_tasks = {row.get("booking_id") for row in tasks if row.get("task_type") == "checkout_cleaning"}
    for task in tasks:
        scheduled = task_day(task, active_day)
        if (scheduled != day and not (day == active_day and scheduled < day)) or task.get("task_type") == "maintenance":
            continue
        room = rooms.get(task.get("room_id"))
        if not room:
            continue
        owner = task.get("assigned_to_user_id") or names.get(task.get("assigned_to"))
        minutes = task_minutes(task, room)
        if owner in capacity:
            capacity[owner]["work_minutes"] += minutes
        if owner or task.get("assigned_to"):
            assigned_tasks.append({"id": task["id"], "name": task.get("assigned_to"), "staff_id": owner,
                                   "room_number": room.get("room_number"), "handoff": task.get("handoff")})
        if task.get("assigned_to") or owner or task.get("handoff") or task["status"] == "in_progress":
            continue
        candidates.append({"id": task["id"], "room_number": room.get("room_number"), "floor": str(room.get("floor") or ""),
                           "task_type": task.get("task_type") or "cleaning", "minutes": minutes, "forecast": False,
                           "urgent": task.get("priority") in {"high", "urgent"}})
    async for booking in database.bookings.find({
        **scope, "status": {"$in": ["confirmed", "guaranteed", "checked_in", "in_house"]},
        "check_out": date_range,
    }, {"id": 1, "room_id": 1}, **args):
        room = rooms.get(booking.get("room_id"))
        if not room or booking["id"] in departure_tasks:
            continue
        candidates.append({"id": booking["id"], "room_number": room.get("room_number"), "floor": str(room.get("floor") or ""),
                           "task_type": "checkout_cleaning", "minutes": task_minutes({"task_type": "checkout_cleaning"}, room),
                           "forecast": True, "urgent": True})
    candidates.sort(key=lambda item: (item["task_type"] != "checkout_cleaning", item["forecast"],
                                      not item["urgent"], -item["minutes"], item["id"]))
    distribute(candidates, staff)
    facts = dumps([day, staff, candidates], sort_keys=True, default=str)
    return {"business_date": day, "can_apply": day == active_day, "staff": staff, "items": candidates,
            "assigned_tasks": assigned_tasks,
            "uncovered_minutes": sum(item["minutes"] for item in candidates if not item["staff_id"]),
            "plan_token": sha256(facts.encode()).hexdigest()}


async def save_plan(database, client, tenant, actor, request, active_day):
    from fastapi import HTTPException

    if request.business_date.isoformat() != active_day:
        raise HTTPException(409, "Gelecek günün planı önizlenebilir. Atamalar etkin PMS iş günü için kaydedilir.")
    async with await client.start_session() as session:
        async def commit(s):
            now = datetime.now(UTC).isoformat()
            await database.housekeeping_plan_writes.update_one(
                {"_id": f"{tenant}:{active_day}", "tenant_id": tenant}, {"$set": {"updated_at": now}},
                upsert=True, session=s,
            )
            plan = await build_plan(database, tenant, request, active_day, s)
            if not request.plan_token or plan["plan_token"] != request.plan_token:
                raise HTTPException(409, "Görevler veya vardiya kapasitesi değişti. Planı yeniden önizleyin.")
            assigned = 0
            for row in plan["items"]:
                if row["forecast"] or not row["staff_id"]:
                    continue
                updated = await database.housekeeping_tasks.update_one(
                    {"tenant_id": tenant, "id": row["id"], "status": {"$in": ["pending", "new", "assigned"]},
                     "assigned_to_user_id": {"$in": [None, ""]}, "assigned_to": {"$in": [None, ""]}, "handoff": None},
                    {"$set": {"assigned_to_user_id": row["staff_id"], "assigned_to": row["staff_name"],
                              "planned_business_date": active_day, "estimated_minutes": row["minutes"],
                              "assigned_by": actor, "assigned_at": now}, "$inc": {"assignment_revision": 1}},
                    session=s,
                )
                if updated.modified_count != 1:
                    raise HTTPException(409, "Görev daha önce güncellendi. Planı yeniden önizleyin.")
                assigned += 1
            return {"assigned": assigned}
        return await session.with_transaction(commit)


class HandoffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    target_user_id: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=3, max_length=400)


async def offer_handoff(database, tenant, task_id, actor, body):
    from fastapi import HTTPException

    target = await database.users.find_one({"tenant_id": tenant, "id": body.target_user_id,
                                            "role": {"$in": HOUSEKEEPING_ROLES}, "is_active": {"$ne": False}})
    if not target:
        raise HTTPException(404, "Görevi devralacak aktif kat hizmetleri personeli bulunamadı")
    allowed_owner = task_owner(actor.id, [actor.name, actor.username]) if actor.role not in MANAGER_ROLES else {}
    scope = {"tenant_id": tenant, "id": task_id, "status": {"$in": OPEN_TASKS}, "handoff": None, **allowed_owner}
    task = await database.housekeeping_tasks.find_one(scope)
    if not task or not (task.get("assigned_to_user_id") or task.get("assigned_to")):
        raise HTTPException(409, "Görev devredilemiyor. Atamayı ve mevcut devirleri kontrol edin.")
    if task.get("assigned_to_user_id") == target["id"] or (not task.get("assigned_to_user_id") and task.get("assigned_to") == target.get("name")):
        raise HTTPException(409, "Görev zaten seçilen personele atanmış")
    now = datetime.now(UTC).isoformat()
    handoff = {"to_user_id": target["id"], "to_name": target.get("name") or target.get("username"),
               "from_user_id": task.get("assigned_to_user_id"), "from_name": task.get("assigned_to"),
               "offered_by": actor.id, "offered_at": now, "reason": body.reason.strip()}
    result = await database.housekeeping_tasks.update_one(
        {**scope, "status": task["status"], "assigned_to_user_id": task.get("assigned_to_user_id"),
         "assigned_to": task.get("assigned_to"), "assignment_revision": task.get("assignment_revision")},
        {"$set": {"handoff": handoff}, "$inc": {"assignment_revision": 1}},
    )
    if result.modified_count != 1:
        raise HTTPException(409, "Görev başka bir cihazda değişti. Listeyi yenileyin.")
    return handoff


async def settle_handoff(database, tenant, task_id, actor, accept):
    from fastapi import HTTPException

    scope = {"tenant_id": tenant, "id": task_id, "status": {"$in": OPEN_TASKS}}
    if accept:
        scope["handoff.to_user_id"] = actor.id
    elif actor.role not in MANAGER_ROLES:
        scope["$or"] = [{"handoff.to_user_id": actor.id}, {"handoff.offered_by": actor.id}]
    scope["handoff"] = {"$type": "object"}
    task = await database.housekeeping_tasks.find_one(scope)
    if not task:
        raise HTTPException(409, "Bekleyen devir bulunamadı veya işlem bu hesaba ait değil")
    handoff = {**task["handoff"], "resolved_by": actor.id, "resolved_at": datetime.now(UTC).isoformat(),
               "status": "accepted" if accept else "declined"}
    updates = {"last_handoff": handoff}
    if accept:
        updates.update(assigned_to_user_id=actor.id, assigned_to=actor.name or actor.username)
    changed = await database.housekeeping_tasks.update_one(
        {**scope, "assignment_revision": task.get("assignment_revision")},
        {"$set": updates, "$unset": {"handoff": ""}, "$inc": {"assignment_revision": 1}},
    )
    if changed.modified_count != 1:
        raise HTTPException(409, "Devir başka bir cihazda sonuçlandı. Listeyi yenileyin.")
    return {"status": handoff["status"], "task_id": task_id}


async def transition_owned_task(database, client, tenant, task_id, actor, target, notes=None, photos=None):
    from fastapi import HTTPException

    actor_names = [value for value in {actor.name, actor.username} if value]
    scope = {"tenant_id": tenant, "id": task_id, **task_owner(actor.id, actor_names)}
    allowed = ["pending", "new", "assigned"] if target == "in_progress" else ["pending", "new", "assigned", "in_progress"]
    async with await client.start_session() as session:
        async def commit(s):
            task = await database.housekeeping_tasks.find_one(scope, session=s)
            if not task:
                raise HTTPException(404, "Görev bu hesaba atanmış değil")
            if task.get("status") == target and not task.get("handoff"):
                return {"task": task, "changed": False}
            if task.get("handoff") or task.get("status") not in allowed:
                raise HTTPException(409, "Görev durumu değişti veya devir onayı bekliyor. Listeyi yenileyin.")
            now = datetime.now(UTC).isoformat()
            updates = {"status": target, "updated_at": now}
            if target == "in_progress":
                updates["started_at"] = now
                room_status = "cleaning"
            else:
                updates.update(completed_at=now, completion_notes=notes, photos=photos or [])
                room_status = "inspected" if task.get("task_type") == "inspection" else "clean"
            result = await database.housekeeping_tasks.update_one(
                {**scope, "status": task.get("status"), "handoff": None,
                 "assignment_revision": task.get("assignment_revision")},
                {"$set": updates, "$inc": {"assignment_revision": 1}}, session=s,
            )
            if result.modified_count != 1:
                raise HTTPException(409, "Görev başka bir cihazda değişti. Listeyi yenileyin.")
            if task.get("room_id"):
                await database.rooms.update_one(
                    {"tenant_id": tenant, "id": task["room_id"],
                     "status": {"$nin": ["out_of_order", "out_of_service", "maintenance", "blocked"]}},
                    {"$set": {"room_status": room_status, "housekeeping_status": room_status, "hk_status": room_status}},
                    session=s,
                )
            return {"task": task, "changed": True, "room_status": room_status}
        return await session.with_transaction(commit)
