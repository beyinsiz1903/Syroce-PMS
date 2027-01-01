"""Procurement numbers survive the new year and suppliers need no typed code."""

import os
import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

from routers import procurement


@pytest_asyncio.fixture
async def db(monkeypatch):
    uri = os.getenv("POS_TEST_MONGO_URI")
    if not uri:
        pytest.fail("POS_TEST_MONGO_URI (local replica set) is required")
    client = AsyncIOMotorClient(uri)
    name = f"procurement_test_{uuid.uuid4().hex[:10]}"
    database = client[name]
    monkeypatch.setattr(procurement, "get_system_db", lambda: database)
    monkeypatch.setattr(procurement, "_indexes_ready", False)
    await procurement._ensure_indexes()
    yield database
    await client.drop_database(name)
    client.close()


@pytest.mark.asyncio
async def test_numbering_restarts_when_last_years_counter_exists(db):
    year = datetime.now(UTC).year
    await db.proc_counters.insert_one({"tenant_id": "t", "kind": "po", "year": year - 1, "seq": 41})
    assert [await procurement._next_no("t", "po", "PO") for _ in range(2)] == [f"PO-{year}-0001", f"PO-{year}-0002"]
    assert (await db.proc_counters.find_one({"year": year - 1}))["seq"] == 41


@pytest.mark.asyncio
async def test_a_counter_started_this_year_continues(db):
    year = datetime.now(UTC).year
    await db.proc_counters.insert_one({"tenant_id": "t", "kind": "pr", "year": year, "seq": 7})
    assert await procurement._next_no("t", "pr", "PR") == f"PR-{year}-0008"


@pytest.mark.asyncio
async def test_two_suppliers_without_a_code_can_both_be_saved(db, monkeypatch):
    from unittest.mock import AsyncMock

    from models.schemas import User

    monkeypatch.setattr(procurement, "log_audit_event", AsyncMock())
    monkeypatch.setattr(procurement, "_invalidate_suppliers_cache", lambda _tenant: None)
    user = User(id="u", tenant_id="t", email="a@example.com", username="alici", name="Alıcı", role="procurement")
    saved = [await procurement.create_supplier(procurement.SupplierIn(name=name), current_user=user, _perm=None) for name in ("Bir", "İki")]
    assert saved[0]["code"] != saved[1]["code"]
    kept = await procurement.update_supplier(saved[0]["id"], procurement.SupplierIn(name="Bir A.Ş."), current_user=user, _perm=None)
    assert kept["code"] == saved[0]["code"]


@pytest.mark.asyncio
async def test_goods_receipt_raises_the_stock_card_the_line_came_from(db):
    await db.inventory_items.insert_one({"id": "havlu", "tenant_id": "t", "quantity": 5})
    await db.inventory_items.insert_one({"id": "havlu", "tenant_id": "other", "quantity": 5})
    await db.housekeeping_inventory.insert_one({"id": "sabun", "tenant_id": "t", "current_stock": 1})
    await db.proc_purchase_orders.insert_one({"id": "po", "tenant_id": "t", "lines": [{"inventory_item_id": "havlu", "unit_cost": 100}]})
    added = await procurement._receive_stock(
        db, "t", {"grn_no": "GRN-1", "po_no": "PO-1"}, "po", {"havlu": 20.0, "sabun": 3.0, "silinmis": 2.0}, "alici")
    assert added == {"havlu": 20.0, "sabun": 3.0}
    assert (await db.inventory_items.find_one({"tenant_id": "t"}))["quantity"] == 25
    assert (await db.inventory_items.find_one({"tenant_id": "other"}))["quantity"] == 5
    assert (await db.housekeeping_inventory.find_one({}))["current_stock"] == 4
    movement = await db.stock_movements.find_one({}, {"_id": 0})
    assert (movement["movement_type"], movement["quantity"], movement["unit_cost"], movement["reference"]) == ("in", 20, 100, "GRN-1")
