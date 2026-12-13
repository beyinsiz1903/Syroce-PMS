"""Targeted tests for Turndown automatic scheduling (T008).

Pinned contract (Kademe 3):
  * Only checked_in bookings generate turndown tasks. VIP status comes
    from the same tenant's guest profile, with a legacy booking fallback.
  * Idempotent per (tenant, room, day): the partial-unique compound index
    rejects a second insert -> skipped, never a duplicate task.
  * VIP rooms get priority=high; checklist attached; task_type='turndown'.
  * Tenant-scoped + housekeeping-tier RBAC.

In-memory fake-DB; the housekeeping_tasks coll enforces the
(tenant_id, room_id, task_type, turndown_date) unique key so the dedup path runs.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from domains.pms import turndown_router as td


def _match(doc: dict, flt: dict) -> bool:
    for k, v in flt.items():
        if isinstance(v, dict) and "$in" in v:
            if doc.get(k) not in v["$in"]:
                return False
        elif isinstance(v, dict) and "$nin" in v:
            if doc.get(k) in v["$nin"]:
                return False
        elif doc.get(k) != v:
            return False
    return True


class _Cursor:
    def __init__(self, docs):
        self._docs = docs

    def sort(self, *a, **k):
        return self

    async def to_list(self, n=None):
        out = [{kk: vv for kk, vv in d.items() if kk != "_id"} for d in self._docs]
        return out[:n] if n else out


class _Coll:
    def __init__(self, name, unique_key=None):
        self.name = name
        self.docs: list[dict] = []
        self._unique_key = unique_key

    def find(self, flt=None, proj=None):
        return _Cursor([d for d in self.docs if _match(d, flt or {})])

    async def insert_one(self, doc):
        if self._unique_key:
            if all(doc.get(k) is not None for k in self._unique_key):
                for d in self.docs:
                    if all(d.get(k) == doc.get(k) for k in self._unique_key):
                        raise DuplicateKeyError("dup")
        self.docs.append(dict(doc))
        return SimpleNamespace(inserted_id=doc.get("id", "x"))

    async def update_one(self, filters, change):
        for row in self.docs:
            if not _match(row, filters):
                continue
            changed = {**row, **change.get("$set", {})}
            if self._unique_key and any(other is not row and all(other.get(key) == changed.get(key) for key in self._unique_key)
                                        for other in self.docs):
                raise DuplicateKeyError("dup")
            row.update(change.get("$set", {}))
            for key, value in change.get("$inc", {}).items():
                row[key] = row.get(key, 0) + value
            for key, value in change.get("$push", {}).items():
                row.setdefault(key, []).append(value)
            return SimpleNamespace(modified_count=1)
        return SimpleNamespace(modified_count=0)


class _FakeDB:
    def __init__(self):
        self.bookings = _Coll("bookings")
        self.guests = _Coll("guests")
        self.rooms = _Coll("rooms")
        self.housekeeping_tasks = _Coll(
            "housekeeping_tasks",
            unique_key=("tenant_id", "room_id", "task_type", "turndown_date"),
        )


TENANT = "tenant-A"


def _user(role="housekeeping", *, super_admin=False, tenant=TENANT):
    return SimpleNamespace(
        id="u1", user_id="u1", tenant_id=tenant, role=role,
        is_super_admin=super_admin,
    )


@pytest.fixture(autouse=True)
def _patch(monkeypatch):
    fake = _FakeDB()
    monkeypatch.setattr(td, "db", fake)

    async def _noop():
        return None

    monkeypatch.setattr(td, "_ensure_turndown_index", _noop)
    return fake


def _seed_res(fake, *, res_id, room_id, status="checked_in", vip=None, tenant=TENANT, guest_id=None):
    fake.bookings.docs.append({
        "id": res_id, "tenant_id": tenant, "room_id": room_id,
        "room_number": room_id, "status": status, "guest_id": guest_id, "vip_status": vip,
    })


# ---------------------------------------------------------------------------
async def test_rbac_denies_front_desk(_patch):
    with pytest.raises(HTTPException) as exc:
        await td.schedule_turndown(td.ScheduleIn(service_date="2026-06-28"),
                                   current_user=_user("front_desk"))
    assert exc.value.status_code == 403


async def test_only_checked_in_rooms(_patch):
    _seed_res(_patch, res_id="r1", room_id="101", status="checked_in")
    _seed_res(_patch, res_id="r2", room_id="102", status="confirmed")
    out = await td.schedule_turndown(
        td.ScheduleIn(service_date="2026-06-28"), current_user=_user())
    assert out["created"] == 1
    assert out["rooms_considered"] == 1


async def test_room_number_is_resolved_for_new_and_existing_tasks(_patch):
    _seed_res(_patch, res_id="stay", room_id="room-uuid", vip=True)
    del _patch.bookings.docs[0]["room_number"]
    _patch.rooms.docs.extend([
        {"tenant_id": "another-hotel", "id": "room-uuid", "room_number": "999"},
        {"tenant_id": TENANT, "id": "room-uuid", "room_number": "102"},
    ])
    request = td.ScheduleIn(service_date="2026-06-28", vip_only=True)
    await td.schedule_turndown(request, current_user=_user())
    task = _patch.housekeeping_tasks.docs[0]
    assert task["room_number"] == "102"
    task["room_number"] = None
    listed = await td.list_turndown_tasks(request.service_date, current_user=_user())
    assert [(row["id"], row["room_number"]) for row in listed["items"]] == [(task["id"], "102")]
    assert (await td.schedule_turndown(request, current_user=_user()))["skipped_existing"] == 1


async def test_vip_only_filter(_patch):
    _seed_res(_patch, res_id="r1", room_id="101", vip="gold")
    _seed_res(_patch, res_id="r2", room_id="102", vip=None)
    out = await td.schedule_turndown(
        td.ScheduleIn(service_date="2026-06-28", vip_only=True), current_user=_user())
    assert out["created"] == 1
    task = _patch.housekeeping_tasks.docs[0]
    assert task["room_id"] == "101"
    assert task["priority"] == "high"
    assert task["vip"] is True


@pytest.mark.parametrize("vip_only", [True, False])
async def test_linked_guest_vip_controls_filter_and_priority(_patch, vip_only):
    _seed_res(_patch, res_id="vip", room_id="101", guest_id="guest-vip")
    _seed_res(_patch, res_id="revoked", room_id="102", guest_id="guest-revoked", vip="gold")
    _seed_res(_patch, res_id="other-hotel", room_id="103", guest_id="guest-other")
    _patch.guests.docs.extend([
        {"id": "guest-vip", "tenant_id": TENANT, "vip_status": True},
        {"id": "guest-revoked", "tenant_id": TENANT, "vip_status": False},
        {"id": "guest-other", "tenant_id": "other", "vip_status": True},
    ])

    request = td.ScheduleIn(service_date="2026-06-28", vip_only=vip_only)
    result = await td.schedule_turndown(request, current_user=_user())

    assert result["created"] == (1 if vip_only else 3)
    actual = {task["room_id"]: (task["vip"], task["priority"]) for task in _patch.housekeeping_tasks.docs}
    expected = {"101": (True, "high")}
    if not vip_only:
        expected.update({"102": (False, "normal"), "103": (False, "normal")})
    assert actual == expected


async def test_duplicate_room_prefers_the_active_vip_booking(_patch):
    _seed_res(_patch, res_id="standard", room_id="101")
    _seed_res(_patch, res_id="vip", room_id="101", guest_id="guest-vip")
    _patch.guests.docs.append({"id": "guest-vip", "tenant_id": TENANT, "vip_status": True})

    request = td.ScheduleIn(service_date="2026-06-28")
    result = await td.schedule_turndown(request, current_user=_user())

    assert result["created"] == result["rooms_considered"] == 1
    [task] = _patch.housekeeping_tasks.docs
    assert task["reservation_id"] == "vip"
    assert task["priority"] == "high"


async def test_non_vip_normal_priority(_patch):
    _seed_res(_patch, res_id="r1", room_id="101", vip=None)
    await td.schedule_turndown(td.ScheduleIn(service_date="2026-06-28"),
                               current_user=_user())
    task = _patch.housekeeping_tasks.docs[0]
    assert task["priority"] == "normal"
    assert task["task_type"] == "turndown"
    assert task["checklist"]


async def test_idempotent_same_day(_patch):
    _seed_res(_patch, res_id="r1", room_id="101")
    first = await td.schedule_turndown(td.ScheduleIn(service_date="2026-06-28"),
                                       current_user=_user())
    second = await td.schedule_turndown(td.ScheduleIn(service_date="2026-06-28"),
                                        current_user=_user())
    assert first["created"] == 1
    assert second["created"] == 0
    assert second["skipped_existing"] == 1
    assert len(_patch.housekeeping_tasks.docs) == 1


async def test_dedup_multiple_reservations_same_room(_patch):
    _seed_res(_patch, res_id="r1", room_id="101")
    _seed_res(_patch, res_id="r2", room_id="101")
    out = await td.schedule_turndown(td.ScheduleIn(service_date="2026-06-28"),
                                     current_user=_user())
    assert out["created"] == 1
    assert len(_patch.housekeeping_tasks.docs) == 1


async def test_tenant_isolation(_patch):
    _seed_res(_patch, res_id="r1", room_id="101", tenant="other")
    out = await td.schedule_turndown(td.ScheduleIn(service_date="2026-06-28"),
                                     current_user=_user())
    assert out["created"] == 0


async def test_invalid_date_rejected(_patch):
    with pytest.raises(HTTPException) as exc:
        await td.schedule_turndown(td.ScheduleIn(service_date="28-06-2026"),
                                   current_user=_user())
    assert exc.value.status_code == 400


async def test_list_turndown_tasks(_patch):
    _seed_res(_patch, res_id="r1", room_id="101")
    await td.schedule_turndown(td.ScheduleIn(service_date="2026-06-28"),
                               current_user=_user())
    out = await td.list_turndown_tasks(service_date="2026-06-28", current_user=_user())
    assert out["count"] == 1
    assert out["items"][0]["task_type"] == "turndown"


async def test_super_admin_bypass(_patch):
    _seed_res(_patch, res_id="r1", room_id="101")
    out = await td.schedule_turndown(
        td.ScheduleIn(service_date="2026-06-28"),
        current_user=_user("nobody", super_admin=True))
    assert out["created"] == 1


async def test_front_desk_can_schedule_only_the_selected_in_house_reservation(_patch):
    _seed_res(_patch, res_id="r1", room_id="101")
    _seed_res(_patch, res_id="r2", room_id="102")
    _patch.bookings.docs[0].update(check_in="2026-06-28", check_out="2026-06-29")
    front_desk = _user("front_desk")
    request = td.ScheduleIn(booking_id="r1", service_date="2026-06-28")
    assert (await td.schedule_turndown(request, front_desk))["created"] == 1
    assert (await td.schedule_turndown(request, front_desk))["skipped_existing"] == 1
    assert [item["reservation_id"] for item in _patch.housekeeping_tasks.docs] == ["r1"]

    with pytest.raises(HTTPException) as bulk:
        await td.schedule_turndown(td.ScheduleIn(service_date="2026-06-28"), front_desk)
    assert bulk.value.status_code == 403
    with pytest.raises(HTTPException) as departure:
        await td.schedule_turndown(td.ScheduleIn(booking_id="r1", service_date="2026-06-29"), front_desk)
    assert departure.value.status_code == 409


async def test_room_change_keeps_task_id_and_refusal_stays_with_the_stay(_patch):
    _seed_res(_patch, res_id="stay", room_id="101")
    request = td.ScheduleIn(service_date="2026-06-28", booking_id="stay")
    await td.schedule_turndown(request, current_user=_user("front_desk"))
    task = _patch.housekeeping_tasks.docs[0]
    task_id = task["id"]
    _patch.bookings.docs[0].update(room_id="102", room_number="102")

    listed = await td.list_turndown_tasks(request.service_date, current_user=_user())
    assert listed["items"][0]["room_changed"] and listed["items"][0]["current_room_number"] == "102"
    scheduled = await td.schedule_turndown(request, current_user=_user("front_desk"))
    assert not scheduled["created"] and scheduled["relocated"] == 1
    assert task["id"] == task_id and task["room_id"] == "102"
    assert task["turndown_room_history"][0]["previous_room_id"] == "101"
    declined = td.TurndownDeclineIn(reason="Misafir bu akşam servis istemedi")
    assert not (await td.decline_turndown(task_id, declined, current_user=_user()))["replayed"]
    assert (await td.decline_turndown(task_id, declined, current_user=_user()))["replayed"]
    _patch.bookings.docs[0].update(room_id="103", room_number="103")
    restored = await td.schedule_turndown(request, current_user=_user("front_desk"))
    assert restored["declined"] == 1 and restored["created"] == restored["relocated"] == 0
    assert task["status"] == "cancelled" and len(_patch.housekeeping_tasks.docs) == 1


async def test_started_task_requires_explicit_replan_after_a_room_change(_patch):
    _seed_res(_patch, res_id="stay", room_id="101")
    request = td.ScheduleIn(service_date="2026-06-28", booking_id="stay")
    await td.schedule_turndown(request, current_user=_user())
    task = _patch.housekeeping_tasks.docs[0]
    task.update(status="in_progress", started_at="2026-06-28T19:30:00Z", assigned_to_user_id="staff")
    _patch.bookings.docs[0].update(room_id="102", room_number="102")
    plan = await td.schedule_turndown(request, current_user=_user())
    assert not plan["created"] and not plan["relocated"] and plan["unresolved"] == 1
    assert (await td.move_turndown_task(task["id"], current_user=_user()))["updated"]
    assert task["status"] == "assigned" and task["room_id"] == "102" and not task["started_at"]
    assert task["turndown_room_history"][0]["previous_started_at"] == "2026-06-28T19:30:00Z"
