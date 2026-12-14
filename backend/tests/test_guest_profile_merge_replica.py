"""Run against an explicitly configured local replica, never a shared database."""
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlparse
from uuid import uuid4

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

from modules.messaging.whatsapp_lifecycle import recipient_consent_status
from routers import cross_property as routes


@pytest_asyncio.fixture
async def guest_store():
    uri = os.getenv("POS_TEST_MONGO_URI")
    assert uri and urlparse(uri).hostname in {"localhost", "127.0.0.1"}, "Explicit local replica required"
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    db = client["qa_guest_merge_" + uuid4().hex]
    try:
        assert (await client.admin.command("hello")).get("setName")
        yield db
    finally:
        await client.drop_database(db.name)
        client.close()


@pytest.mark.asyncio
async def test_profile_merge_retains_stays_preferences_and_recipient_consent(guest_store, monkeypatch):
    db = guest_store
    scope = {"tenant_id": "demo"}
    actor = SimpleNamespace(id="operator", tenant_id="demo", role="admin")
    monkeypatch.setattr(routes, "db", db)
    monkeypatch.setattr(routes, "require_roles", lambda *_: None)
    monkeypatch.setattr(routes, "_chain_tenant_ids", AsyncMock(return_value=["demo"]))
    monkeypatch.setattr(routes, "log_audit_event", AsyncMock())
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


@pytest.mark.asyncio
async def test_guest_merge_requires_current_preference_review_and_can_be_undone(guest_store, monkeypatch):
    from fastapi import HTTPException

    from models.schemas import User

    store = guest_store
    monkeypatch.setattr(routes, "db", store)
    monkeypatch.setattr(routes, "log_audit_event", AsyncMock())
    operator = User(id="manager", tenant_id="hotel", property_id="east", name="Manager", email="manager@example.com", role="admin")
    restricted = operator.model_copy(update={"guest_data_visibility": {"notes": "hidden"}})
    primary_preferences = {"pillow_type": "soft", "room_view": "sea"}
    await store.tenants.insert_one({"id": "hotel", "name": "Test Hotel"})
    await store.guests.insert_many([
        {"tenant_id": "hotel", "id": "primary", "room_preparation_preferences": primary_preferences},
        {"tenant_id": "hotel", "id": "duplicate", "room_preparation_preferences": {"pillow_type": "firm", "bed_type": "twin"}},
    ])
    await store.bookings.insert_one({"id": "historical", "tenant_id": "hotel", "guest_id": "duplicate", "status": "checked_out"})
    await store.create_collection("guest_profile_merges")

    async def preview(user=operator):
        return await routes.preview_guest_merge("primary", "duplicate", user, None)

    async def merge(**options):
        return await routes.merge_guest_profiles("primary", routes.MergeRequest(target_guest_id="duplicate", **options), operator, None)

    with pytest.raises(HTTPException) as exc:
        await preview(restricted)
    assert exc.value.status_code == 403
    review = await preview()
    assert review["room_preference_conflicts"] == [{"field": "pillow_type", "primary": "soft", "duplicate": "firm"}]
    with pytest.raises(HTTPException) as exc:
        await merge()
    assert exc.value.status_code == 409

    await store.guests.update_one({"id": "duplicate"}, {"$set": {"room_preparation_preferences.pillow_type": "feather"}})
    with pytest.raises(HTTPException) as exc:
        await merge(preference_review_token=review["preference_review_token"], room_preference_choices={"pillow_type": "duplicate"})
    assert exc.value.status_code == 409
    assert (await store.bookings.find_one({"id": "historical"}))["guest_id"] == "duplicate"

    review = await preview()
    result = await merge(preference_review_token=review["preference_review_token"], room_preference_choices={"pillow_type": "duplicate"})
    primary = await store.guests.find_one({"id": "primary"})
    assert primary["room_preparation_preferences"] == {"pillow_type": "feather", "room_view": "sea", "bed_type": "twin"}
    assert (await store.guests.find_one({"id": "duplicate"}))["archived"]
    assert (await store.bookings.find_one({"id": "historical"}))["guest_id"] == "primary"

    undone = await routes.undo_guest_profile_merge(result["merge_id"], operator, None)
    assert undone["bookings_restored"] == 1
    assert (await store.guests.find_one({"id": "primary"}))["room_preparation_preferences"] == primary_preferences
    assert not (await store.guests.find_one({"id": "duplicate"}))["archived"]
    assert (await store.bookings.find_one({"id": "historical"}))["guest_id"] == "duplicate"
