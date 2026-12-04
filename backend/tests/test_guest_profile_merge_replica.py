"""Run against an explicitly configured local replica, never a shared database."""
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from modules.messaging.whatsapp_lifecycle import recipient_consent_status
from routers import cross_property as routes


@pytest.mark.asyncio
async def test_profile_merge_retains_stays_preferences_and_recipient_consent(monkeypatch):
    uri = os.getenv("POS_TEST_MONGO_URI")
    if not uri or urlparse(uri).hostname not in {"localhost", "127.0.0.1"}:
        pytest.skip("Requires an explicitly configured local replica")
    client = AsyncIOMotorClient(uri)
    db = client["qa_guest_merge_" + uuid4().hex]
    scope = {"tenant_id": "demo"}
    actor = SimpleNamespace(id="operator", tenant_id="demo", role="admin")
    monkeypatch.setattr(routes, "db", db)
    monkeypatch.setattr(routes, "require_roles", lambda *_: None)
    monkeypatch.setattr(routes, "_chain_tenant_ids", AsyncMock(return_value=["demo"]))
    monkeypatch.setattr(routes, "log_audit_event", AsyncMock())
    try:
        assert (await client.admin.command("hello")).get("setName")
        for guest, prefs in [("a", {"pillow_type": "soft"}), ("b", {"extra_towels": True})]:
            await db.guests.insert_one({**scope, "id": guest, "preferences": prefs})
            await db.bookings.insert_one({**scope, "id": "stay-" + guest, "guest_id": guest})
        await db.messaging_consents.insert_many([
            {**scope, "guest_id": "a", "opted_out_channels": ["sms"]},
            {**scope, "guest_id": "b", "opted_out_channels": ["email"]},
            {**scope, "channel": "whatsapp", "recipient": "12025550176", "status": "opt_out"},
            {**scope, "channel": "whatsapp", "recipient": "12025550177", "status": "opt_in", "source": "reservation_form"},
        ])
        result = await routes.merge_guest_profiles("a", routes.MergeRequest(target_guest_id="b"), actor, None)
        assert result["bookings_repointed"] == 1
        assert (await db.guests.find_one({"id": "a"}))["preferences"] == {"pillow_type": "soft", "extra_towels": True}
        assert sorted(await db.bookings.distinct("id", {"guest_id": "a"})) == ["stay-a", "stay-b"]
        assert set(await db.messaging_consents.distinct("opted_out_channels", {"guest_id": "a"})) == {"sms", "email"}
        assert await recipient_consent_status(db, "demo", "+12025550176") == "opt_out"
        assert await recipient_consent_status(db, "demo", "+12025550177") == "opt_in"
        with pytest.raises(routes.HTTPException):
            await routes.merge_guest_profiles("a", routes.MergeRequest(target_guest_id="b"), actor, None)
        await routes.undo_guest_profile_merge(result["merge_id"], actor, None)
        assert (await db.guests.find_one({"id": "a"}))["preferences"] == {"pillow_type": "soft"}
        assert await db.bookings.distinct("id", {"guest_id": "b"}) == ["stay-b"]
        assert await db.messaging_consents.distinct("opted_out_channels", {"guest_id": "b"}) == ["email"]
        await db.guests.update_one({"id": "b"}, {"$set": {"preferences.pillow_type": "firm"}})
        with pytest.raises(routes.HTTPException) as exc:
            await routes.merge_guest_profiles("a", routes.MergeRequest(target_guest_id="b"), actor, None)
        assert exc.value.status_code == 409
        assert not (await db.guests.find_one({"id": "b"}))["archived"]
        assert await db.bookings.distinct("id", {"guest_id": "b"}) == ["stay-b"]
    finally:
        await client.drop_database(db.name)
        client.close()
