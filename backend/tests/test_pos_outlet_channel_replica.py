"""Independent outlet distribution and channel order replay on Mongo."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from domains.pms.pos_extensions import outlet_channels
from tests.test_pos_final_consistency_replica import db, service  # noqa: F401


@pytest.mark.asyncio
async def test_distribution_preserves_local_changes_and_is_retry_safe(db):  # noqa: F811
    await db.pos_outlets.insert_many([
        {"tenant_id": "t", "id": key, "name": key} for key in ("bar", "lobby", "patio")
    ])
    await db.pos_menu_items.insert_many([
        {"tenant_id": "t", "id": "tea", "outlet_id": "bar", "item_name": "Çay", "price": 50, "tax_rate": .1},
        {"tenant_id": "t", "id": "tea-local", "outlet_id": "patio", "name": "Çay", "price": 85, "tax_rate": .1},
    ])
    body = outlet_channels.MenuPublish(source_item_id="tea", destinations=[{"outlet_id": "lobby", "price": 65}, {"outlet_id": "patio"}])
    plan, _ = await outlet_channels.menu_plan(db, "t", body)
    assert [row["action"] for row in plan["rows"]] == ["create", "conflict"]
    confirmed = body.model_copy(update={"snapshot": plan["snapshot"]})
    applied = await outlet_channels.publish_menu(db, "t", "manager", confirmed)
    assert applied["published"] == 1
    assert await outlet_channels.publish_menu(db, "t", "manager", confirmed) == applied
    assert (await db.pos_menu_items.find_one({"outlet_id": "lobby"}))["unit_price"] == 65
    await db.pos_menu_items.update_one({"outlet_id": "lobby"}, {"$set": {"unit_price": 85}})
    changed, _ = await outlet_channels.menu_plan(db, "t", body)
    assert changed["rows"][0]["action"] == "local_override"
    assert (await db.pos_menu_items.find_one({"id": "tea-local"}))["price"] == 85


@pytest.mark.asyncio
async def test_channel_creates_one_open_check_and_verifies_catalog_total(db, service, monkeypatch):  # noqa: F811
    monkeypatch.setattr(outlet_channels, "pos_fnb_service_v2", service)
    monkeypatch.setattr(outlet_channels, "db", db)
    await db.pos_outlets.insert_one({"tenant_id": "t", "id": "bar"})
    await db.pos_menu_items.insert_one(
        {"tenant_id": "t", "id": "tea", "outlet_id": "bar", "name": "Çay", "price": 50, "tax_rate": .1},
    )
    actor = SimpleNamespace(tenant_id="t", id="cashier", role="admin")
    payload = outlet_channels.ChannelOrder(outlet_id="bar", channel="yemeksepeti", reference="K-411",
                                          order_type="delivery", total=55, items=[{"item_id": "tea", "quantity": 1}])
    with pytest.raises(HTTPException, match="Menü fiyatı değişti"):
        await outlet_channels.accept_channel_order(payload.model_copy(update={"total": 51}), actor)
    assert not await db.pos_orders.count_documents({})
    order = await outlet_channels.accept_channel_order(payload, actor)
    replay = await outlet_channels.accept_channel_order(payload, actor)
    assert replay == {**order, "idempotent": True}
    saved = await db.pos_orders.find_one({"id": order["order_id"]})
    assert saved["status"] == "pending" and saved["payment_status"] == "unpaid"
    assert saved["channel_reference"] == {"channel": "yemeksepeti", "reference": "K-411"}
    assert await db.kitchen_orders.count_documents({"order_id": order["order_id"]}) == 1
    assert await db.pos_transactions.count_documents({}) == 0
