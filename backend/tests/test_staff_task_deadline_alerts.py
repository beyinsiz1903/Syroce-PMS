from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from routers import pms_services as service
from tests.test_pos_final_consistency_replica import db as db  # noqa: F401


@pytest.mark.parametrize("invalid", ["2026-12-04", "2026-12-04T18:00", {}, False, "incorrect"])
def test_invalid_deadline(invalid):
    with pytest.raises(HTTPException) as err:
        service._task_due_at(invalid)
    assert err.value.status_code == 422


async def test_shift_deadline_lifecycle(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(service, "db", db)
    clock = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock

    monkeypatch.setattr(service, "datetime", Clock)
    user = SimpleNamespace(id="staff", tenant_id="demo")
    other = SimpleNamespace(id="staff", tenant_id="other")
    await db.rooms.insert_many([{"id": number, "tenant_id": "demo", "room_number": number} for number in ("118", "119")])
    task = await service.create_staff_task({"title": "Minibar kontrolü", "room_id": "118"}, user)
    assert task["due_at"] is None
    deadline = "2026-12-04T18:01:00+03:00"
    await service.update_staff_task(task["id"], {"due_at": deadline}, user)
    early = await service.create_staff_task({"title": "Erken kapanış", "room_id": "119", "due_at": deadline}, user)
    await service.update_staff_task(early["id"], {"status": "completed"}, user)
    assert (await service.get_task_deadline_alerts(user))["active"] == []
    clock += timedelta(minutes=2)
    alerts = await service.get_task_deadline_alerts(user)
    assert [(row["id"], row["due_at"]) for row in alerts["active"]] == [(task["id"], "2026-12-04T15:01:00.000000+00:00")]
    assert not alerts["closed"]
    assert not (await service.get_task_deadline_alerts(other))["active"]
    await service.update_staff_task(task["id"], {"status": "in_progress"}, user)
    assert len((await service.get_task_deadline_alerts(user))["active"]) == 1
    await service.update_staff_task(task["id"], {"status": "completed"}, user)
    closed_at = clock.isoformat(timespec="microseconds")
    clock += timedelta(hours=1)
    await service.update_staff_task(task["id"], {"status": "completed"}, user)
    alerts = await service.get_task_deadline_alerts(user)
    assert not alerts["active"]
    assert [(row["id"], row["deadline_closed_at"]) for row in alerts["closed"]] == [(task["id"], closed_at)]
    with pytest.raises(HTTPException):
        await service.update_staff_task(task["id"], {"due_at": None}, user)
    clock += timedelta(days=1)
    assert not (await service.get_task_deadline_alerts(user))["closed"]
