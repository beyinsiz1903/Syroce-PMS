"""Department supply requests on a real replica set."""

import os
import uuid

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from models.enums import UserRole


@pytest.fixture
async def world(monkeypatch):
    uri = os.environ.get("POS_TEST_MONGO_URI")
    if not uri:
        pytest.fail("POS_TEST_MONGO_URI (local replica set) is required")
    client = AsyncIOMotorClient(uri)
    name = f"supply_{uuid.uuid4().hex[:10]}"
    db = client[name]
    import routers.procurement as proc
    import routers.supply_requests as mod

    async def no_audit(**_kwargs):
        return None

    for target in (proc, mod):
        monkeypatch.setattr(target, "get_system_db", lambda: db)
        monkeypatch.setattr(target, "log_audit_event", no_audit)
    monkeypatch.setattr(proc, "_indexes_ready", False)
    yield mod, proc, db
    await client.drop_database(name)
    client.close()


def person(role, uid, tenant="h1"):
    from types import SimpleNamespace

    return SimpleNamespace(id=uid, tenant_id=tenant, role=UserRole(role), username=None, name=uid, granted_permissions=None)


def body(mod, **extra):
    return mod.SupplyRequestIn(department="Kat Hizmetleri", lines=[{"item_name": "Çarşaf", "quantity": 20}], **extra)


async def test_request_is_followed_by_its_owner_and_approved_by_the_supervisor(world):
    mod, proc, db = world
    hk = person("housekeeping", "ayse")
    made = await mod.create_supply_request(body(mod), hk)
    assert made["status"] == "submitted" and made["pr_no"].startswith("PR-")
    assert "est_unit_cost" not in made["lines"][0] and "tenant_id" not in made
    for other in (person("kitchen", "veli"), person("housekeeping", "ayse", "h2")):
        assert (await mod.my_supply_requests(other))["items"] == []
    # The same record waits in the purchase-request list.
    await proc.change_pr_status(made["id"], proc.PRStatusIn(status="approved"), person("supervisor", "mudur"))
    assert [i["status"] for i in (await mod.my_supply_requests(hk))["items"]] == ["approved"]
    with pytest.raises(mod.HTTPException) as late:
        await mod.cancel_supply_request(made["id"], hk)
    assert late.value.status_code == 409


async def test_only_the_owner_withdraws(world):
    mod, _proc, db = world
    hk = person("housekeeping", "ayse")
    made = await mod.create_supply_request(body(mod), hk)
    with pytest.raises(mod.HTTPException) as foreign:
        await mod.cancel_supply_request(made["id"], person("housekeeping", "fatma"))
    assert foreign.value.status_code == 404
    assert (await mod.cancel_supply_request(made["id"], hk))["status"] == "cancelled"


async def test_guests_and_agencies_are_refused():
    from routers.supply_requests import HTTPException, hotel_staff

    for role in ("guest", "agency_admin", "agency_agent"):
        with pytest.raises(HTTPException):
            await hotel_staff(person(role, "x"))
    assert await hotel_staff(person("waiter", "w"))
