"""Exercise terminal snapshots and production transactions against a Mongo replica."""

import asyncio
from uuid import uuid4

import pytest
from fastapi import HTTPException

from domains.pms.pos_extensions.terminal_reconciliation import ReconciliationIn, save_reconciliation, snapshot_for
from domains.pms.production_costing import StockCommit, StockIntent, build_stock_plan, commit_stock_plan
from tests.test_pos_final_consistency_replica import db  # noqa: F401

DAY = "2026-10-18"


@pytest.mark.asyncio
async def test_terminal_cash_card_and_refund_preserve_outlet_and_currency(db):  # noqa: F811
    await db.pos_terminals.insert_one({"tenant_id": "t", "id": "west", "label": "Kasa A", "outlet_id": "bar"})
    terminal = await db.pos_terminals.find_one({"id": "west"}, {"_id": 0})
    shared = {"tenant_id": "t", "terminal_id": "west", "outlet_id": "bar", "transaction_date": DAY,
              "status": "completed", "currency": "TRY"}
    await db.pos_transactions.insert_many([
        {**shared, "id": "sale", "payment_method": "mixed",
         "payment_breakdown": [{"method": "cash", "amount": 60}, {"method": "card", "amount": 40}]},
        {**shared, "id": "refund", "status": "refunded", "payment_method": "card", "total_amount": -10},
        {**shared, "id": "fx", "payment_method": "card", "total_amount": 350,
         "checkout_quote": {"currency_code": "EUR", "amount_foreign": 10}},
        {**shared, "id": "room", "payment_method": "room_charge", "total_amount": 400},
        {**shared, "id": "legacy", "terminal_id": None, "payment_method": "cash", "total_amount": 5},
        {**shared, "id": "other-outlet", "outlet_id": "bistro", "payment_method": "card", "total_amount": 200},
        {**shared, "id": "other-tenant", "tenant_id": "other", "payment_method": "card", "total_amount": 200},
    ])
    preview = await snapshot_for(db, "t", terminal, DAY)
    assert preview["expected"] == [
        {"method": "card", "currency": "EUR", "amount": 10.0},
        {"method": "card", "currency": "TRY", "amount": 30.0},
        {"method": "cash", "currency": "TRY", "amount": 60.0},
    ]
    assert preview["unassigned_count"] == 1
    body = ReconciliationIn(business_date=DAY, snapshot=preview["snapshot"],
                            statement_reference="Z-0024", reason="Eski hareket terminali bilinmiyor",
                            counted=[*preview["expected"][:2], {"method": "cash", "currency": "TRY", "amount": 105, "opening_cash": 50}])
    saved = await save_reconciliation(db, "t", "manager", "west", body)
    assert (saved["lines"][-1]["expected"], saved["lines"][-1]["difference"]) == (110, -5)
    assert await save_reconciliation(db, "t", "manager", "west", body) == saved
    await db.pos_transactions.insert_one({**shared, "id": "later", "payment_method": "cash", "total_amount": 30})
    with pytest.raises(HTTPException, match="hareketleri değişti"):
        await save_reconciliation(db, "t", "manager", "west", body.model_copy(update={"statement_reference": "Z-0025"}))


@pytest.mark.asyncio
async def test_batch_actual_yield_and_waste_are_atomic_and_valued(db):  # noqa: F811
    await db.hotel_settings.update_one({"tenant_id": "t"}, {"$set": {"currency": "TRY"}}, upsert=True)
    await db.pos_outlets.insert_one({"tenant_id": "t", "id": "bar", "property_id": "hotel"})
    await db.inventory_items.insert_many([
        {"tenant_id": "t", "id": "flour", "name": "Un", "unit": "kg", "quantity": 10, "unit_cost": 20},
        {"tenant_id": "t", "id": "oil", "name": "Yağ", "unit": "liter", "quantity": 3, "unit_cost": 30},
        {"tenant_id": "t", "id": "prep", "name": "Hamur", "unit": "piece", "quantity": 5, "unit_cost": 10},
    ])
    await db.fnb_recipes.insert_one({"tenant_id": "t", "id": "recipe", "yield_portions": 10, "ingredients": [
        {"inventory_item_id": "flour", "quantity": 1000, "unit": "g"},
        {"inventory_item_id": "oil", "quantity": 500, "unit": "ml"},
    ]})
    intent = StockIntent(kind="production", outlet_id="bar", item_id="prep", reason="Sabah üretimi",
                         recipe_id="recipe", batches=2, quantity=16, actual_inputs={"flour": 2.5, "oil": 1})
    plan = await build_stock_plan(db, "t", intent, DAY)
    assert (plan["expected_cost"], plan["cost"], plan["output"]["yield_difference"]) == (70, 80, -4)
    request = StockCommit(**intent.model_dump(), snapshot=plan["snapshot"], request_id=uuid4())
    first, second = await asyncio.gather(*(commit_stock_plan(db, "t", "manager", request) for _ in range(2)))
    assert first == second
    assert first["output"]["unit_cost"] == 5
    prep = await db.inventory_items.find_one({"id": "prep"})
    assert (prep["quantity"], prep["unit_cost"]) == (21, 6.190476)
    assert await db.stock_movements.count_documents({"source_fnb_stock_id": first["id"]}) == 3
    with pytest.raises(HTTPException, match="maliyet değişti"):
        await commit_stock_plan(db, "t", "manager", request.model_copy(update={"request_id": uuid4()}))

    waste = StockIntent(kind="waste", outlet_id="bar", item_id="flour", reason="Depoda hasarlı ürün", quantity=1.5)
    plan = await build_stock_plan(db, "t", waste, DAY)
    result = await commit_stock_plan(db, "t", "manager", StockCommit(
        **waste.model_dump(), snapshot=plan["snapshot"], request_id=uuid4(),
    ))
    assert result["cost"] == 30
    assert (await db.inventory_items.find_one({"id": "flour"}))["quantity"] == 6
    with pytest.raises(HTTPException, match="stok yetersiz"):
        await build_stock_plan(db, "t", waste.model_copy(update={"quantity": 20}), DAY)
