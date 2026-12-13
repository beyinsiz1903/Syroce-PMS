"""Work-order cost and inventory commit together on a local replica set."""
import asyncio
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException

from domains.pms import maintenance_costs
from shared_kernel import audit_helper
from tests.test_pos_final_consistency_replica import db  # noqa: F401


@pytest_asyncio.fixture
async def work_order(db, monkeypatch):  # noqa: F811
    for name in ("maintenance_work_orders", "maintenance_parts", "audit_logs", "audit_chain_state"):
        await db.create_collection(name)
    await db.maintenance_work_orders.insert_one({"tenant_id": "t", "id": "wo", "asset_id": "a", "status": "completed"})
    await db.maintenance_parts.insert_many([
        {"tenant_id": "t", "id": "part", "name": "Filtre", "stock": 7, "unit_price": 10.20, "unit": "adet"},
        {"tenant_id": "other", "id": "secret", "name": "Farklı tesis", "stock": 7, "unit_price": 10.20},
    ])
    monkeypatch.setattr(audit_helper, "db", db)
    monkeypatch.setattr("core.audit_chain._system_db", lambda: db)
    return db


def payload(request_id=None, quantity=2, parts=None):
    return maintenance_costs.WorkOrderCostIn(request_id=request_id or uuid4(), currency="EUR", reason="Bakımda filtre değişti",
        labor_minutes=30, hourly_rate="80", parts=parts if parts is not None else [
            {"part_id": "part", "quantity": quantity, "expected_unit_price": "10.20"},
        ])


async def test_labor_part_consumption_and_audit_commit_once_to_same_order(work_order):
    cost = payload()
    results = await asyncio.gather(*(maintenance_costs.record_work_order_cost(work_order, "t", "wo", "staff", cost) for _ in range(2)))
    assert {response["replayed"] for response in results} == {False, True}
    entry = results[0]["entry"]
    assert entry["work_order_id"] == "wo" and entry["asset_id"] == "a"
    assert entry["parts_minor"] == 2040 and entry["labor_minor"] == 4000 and entry["total_minor"] == 6040
    assert entry["parts"][0]["stock_before"] == 7 and entry["parts"][0]["stock_after"] == 5
    assert entry["business_date"] == "2026-10-18"
    details = await maintenance_costs.work_order_cost_details(work_order, "t", "wo")
    assert details["total_minor_by_currency"] == {"EUR": 6040}
    assert len(details["entries"]) == 1 and details["parts"][0]["stock"] == 5
    audit = await work_order.audit_logs.find_one({"action": "maintenance_cost_recorded"})
    assert audit["record_hash"] and audit["metadata"]["parts_minor"] == 2040
    with pytest.raises(HTTPException) as conflicting:
        await maintenance_costs.record_work_order_cost(work_order, "t", "wo", "staff", payload(cost.request_id, quantity=3))
    assert conflicting.value.detail["code"] == "request_conflict"


async def test_rollback_if_any_part_is_outside_property(work_order):
    cost = payload(parts=[
        {"part_id": "part", "quantity": 2, "expected_unit_price": "10.20"},
        {"part_id": "secret", "quantity": 1, "expected_unit_price": "10.20"},
    ])
    with pytest.raises(HTTPException):
        await maintenance_costs.record_work_order_cost(work_order, "t", "wo", "staff", cost)
    assert (await work_order.maintenance_parts.find_one({"id": "part", "tenant_id": "t"}))["stock"] == 7
    assert await work_order.maintenance_work_order_costs.count_documents({}) == 0
    assert await work_order.audit_logs.count_documents({}) == 0


async def test_rollback_if_sealed_audit_unavailable(work_order, monkeypatch):
    async def fail(**kwargs):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(maintenance_costs, "audit_log", fail)
    with pytest.raises(RuntimeError):
        await maintenance_costs.record_work_order_cost(work_order, "t", "wo", "staff", payload())
    assert (await work_order.maintenance_parts.find_one({"id": "part", "tenant_id": "t"}))["stock"] == 7
    assert await work_order.maintenance_work_order_costs.count_documents({}) == 0
    assert (await work_order.maintenance_work_orders.find_one({"id": "wo", "tenant_id": "t"})).get("cost_total_minor_by_currency") is None
