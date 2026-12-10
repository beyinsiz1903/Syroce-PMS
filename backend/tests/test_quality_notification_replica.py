"""Exercise quality alert identity on the offline Mongo replica."""
import asyncio
from types import SimpleNamespace

import pytest

from domains.quality import router as quality
from tests.test_pos_final_consistency_replica import db  # noqa: F401


@pytest.mark.asyncio
async def test_quality_alert_dedup_acknowledgement_and_resolution(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(quality, "db", db)
    monkeypatch.setattr(quality, "_now", lambda: "2026-12-10T12:00:00+00:00")
    user = SimpleNamespace(tenant_id="tenant", id="operator")
    record = {
        "tenant_id": user.tenant_id, "id": "finding", "_kind": "quality_finding", "title": "Takip",
        "status": "open", "due_at": "2026-12-04T17:00:00+00:00",
    }
    await db.tasks.insert_one(record)
    legacy = {"tenant_id": user.tenant_id, "record_id": record["id"], "reason": "overdue"}
    await db.quality_notifications.insert_many([{**legacy, "id": "old-a"}, {**legacy, "id": "old-b"}])

    alerts = await asyncio.gather(*(quality.quality_notifications(user) for _ in range(4)))
    alert_id = alerts[0]["notifications"][0]["id"]
    assert [[item["id"] for item in batch["notifications"]] for batch in alerts] == [[alert_id]] * 4
    assert await db.quality_notifications.count_documents({"id": alert_id}) == 1

    await quality.acknowledge_quality_notification(alert_id, user)
    assert (await quality.quality_notifications(user))["notifications"] == []
    assert (await db.tasks.find_one({"id": "finding"}))["status"] == "open"

    await db.tasks.update_one({"id": "finding"}, {"$set": {"due_at": "2026-12-08T17:00:00+00:00"}})
    [changed] = (await quality.quality_notifications(user))["notifications"]
    assert changed["id"] != alert_id
    await db.tasks.update_one({"id": "finding"}, {"$set": {"status": "closed"}})
    assert (await quality.quality_notifications(user))["notifications"] == []
