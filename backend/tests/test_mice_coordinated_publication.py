"""The same hall, menu and price revision reaches operations and group billing."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from routers import mice, mice_documents
from routers.finance import accounting
from tests.test_mice_function_operations import request
from tests.test_mice_mongo_acceptance import USER, booking, wired  # noqa: F401
from tests.test_report_ledger_mongo_acceptance import ledger_db  # noqa: F401

DAY = "2026-10-21"


@pytest.mark.asyncio
async def test_room_scoped_equipment_checks_actual_concurrency(wired):  # noqa: F811
    await wired.mice_resources.insert_one({"tenant_id": "A", "id": "projector", "name": "Projector", "total_stock": 1})
    first = {**booking("10:00", "11:00"), "teardown_minutes": 15}
    second = {**booking("11:30", "12:30"), "space_id": "annex", "setup_minutes": 15}
    allocations = [{"inventory_id": "projector", "space_id": key, "quantity": 1} for key in ("hall", "annex")]
    assert await mice._check_resource_inventory_conflict("A", allocations, [first, second]) is None
    intruding = {**second, "setup_minutes": 16}
    assert "aynı anda gereken miktar 2" in await mice._check_resource_inventory_conflict("A", allocations, [first, intruding])
    await wired.mice_events.insert_one({
        "tenant_id": "A", "id": "previous", "status": "confirmed", "space_bookings": [first, second],
        "resources": [allocations[0]],
    })
    assert await mice._check_resource_inventory_conflict("A", [allocations[1]], [second]) is None
    assert await mice._check_resource_inventory_conflict("A", [allocations[1]], [intruding])


@pytest.mark.asyncio
async def test_two_halls_publish_same_revision_to_kitchen_service_and_invoice(wired, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mice_documents, "get_system_db", lambda: wired)
    monkeypatch.setattr(accounting, "db", wired)

    async def unlimited(*_args):
        return None

    monkeypatch.setattr(mice, "get_tenant_limit", unlimited)
    await wired.tenant_settings.insert_one({"tenant_id": "A", "business_date": DAY, "timezone": "Europe/Istanbul"})
    await wired.group_blocks.insert_one({"tenant_id": "A", "id": "group", "master_folio_id": "folio",
                                        "currency": "TRY", "organization": "Synthetic Congress", "status": "confirmed"})
    await wired.folios.insert_one({"tenant_id": "A", "id": "folio", "group_block_id": "group",
                                  "folio_type": "group_master", "status": "open", "currency": "TRY"})
    await wired.users.insert_many([{"tenant_id": "A", "id": key, "role": "staff", "name": key}
                                  for key in ("chef", "server")])
    await wired.mice_spaces.insert_many([{"tenant_id": "A", "id": key, "name": name, "active": True, "currency": "TRY",
                                         "hourly_rate": rate, "capacity_theatre": 40}
                                        for key, name, rate in (("hall", "Main Hall", 100), ("annex", "Annex", 80))])
    await wired.mice_resources.insert_one({"tenant_id": "A", "id": "projector", "name": "Projector",
                                          "type": "av", "total_stock": 2, "unit_price": 10})
    await wired.mice_menus.insert_one({"tenant_id": "A", "id": "menu", "name": "Lunch",
                                      "type": "fb", "price_per_person": 30, "allergens": ["milk"]})

    draft = mice.EventIn(
        name="Synthetic two-hall congress", client_name="Synthetic Congress", group_block_id="group",
        status="confirmed", currency="TRY", expected_pax=12, start_date=DAY, end_date=DAY,
        pricing={"tax_percent": 20},
        space_bookings=[{**booking("10:00", "11:00"), "expected_pax": 8, "setup_minutes": 15},
                        {**booking("10:20", "11:20"), "space_id": "annex", "expected_pax": 4, "teardown_minutes": 15}],
        resources=[line for hall, count in (("hall", 8), ("annex", 4)) for line in [
            {"space_id": hall, "menu_id": "menu", "name": "Lunch", "quantity": count, "quantity_mode": "explicit"},
            {"space_id": hall, "inventory_id": "projector", "name": "Projector", "quantity": 1, "quantity_mode": "explicit"},
        ]],
    )
    event = await mice.create_event(draft, USER)
    event_id = event["id"]

    async def publish(key):
        current = await mice.get_event(event_id, USER)
        body = mice.DocumentIssueIn(reason="Synthetic operations release", client_request_id=key,
                                   expected_revision=mice._revision(current), publish_operations=True)
        return await mice.issue_beo_document(event_id, body, USER)

    with pytest.raises(HTTPException) as missing:
        await publish("initial-release")
    assert missing.value.status_code == 422
    assert not (await mice.list_beo_documents(event_id, USER))["documents"]
    assert await wired.notifications.count_documents({"type": "mice_document"}) == 0

    for department, owner in (("kitchen", "chef"), ("banquet", "server")):
        await mice.create_operation_task(event_id, mice.OperationTaskIn(
            title=f"Synthetic {department} handoff", department=department, owner_name=owner,
            owner_user_id=owner, client_request_id=f"assign-{owner}",
        ), USER)
    first = await publish("initial-release")
    assert (await publish("initial-release"))["id"] == first["id"]
    assert (await mice.list_beo_documents(event_id, USER))["operations_publication"]["totals"]["grand_total"] == 672
    production = await mice.send_fnb_order(event_id, mice.FnbOrderSendRequest(), request(), USER)
    assert production["document_id"] == first["id"]

    draft.space_bookings[1].starts_at = mice.instant(f"{DAY}T10:30")
    draft.space_bookings[1].ends_at = mice.instant(f"{DAY}T12:00")
    draft.space_bookings[1].expected_pax = 6
    draft.expected_pax = 14
    draft.resources[2].quantity = 6
    current = await mice.get_event(event_id, USER)
    await mice.update_event(event_id, draft.model_copy(update={"expected_revision": mice._revision(current)}), USER)
    assert (await mice.list_open_fnb_orders(USER))["publications"][0]["stale"]
    with pytest.raises(HTTPException, match="güncel banket"):
        await mice.change_status(event_id, mice.StatusUpdate(status="completed"), USER)
    assert await wired.folio_charges.count_documents({}) == 0

    revised = await publish("last-minute-release")
    assert revised["number"] == 2
    assert (await publish("last-minute-release"))["id"] == revised["id"]
    assert await wired.notifications.count_documents({"type": "mice_document", "event_id": event_id}) == 4
    kitchen = (await mice.list_open_fnb_orders(USER))["publications"][0]
    assert (kitchen["document_id"], kitchen["stale"]) == (revised["id"], False)
    assert [r["quantity"] for r in kitchen["order"]["resources"] if r["type"] == "fb"] == [8, 6]
    service = (await mice.ops_sheet(DAY, USER))["rows"]
    assert [r["document_id"] for r in service] == [revised["id"]] * 2
    assert service[1]["ends_at"][11:16] == "12:00"
    assert [r["quantity"] for r in service[1]["resources"]] == [6, 1]
    notice = await wired.notifications.find_one({"document_id": revised["id"], "target_user_ids": "server"})
    recipient = SimpleNamespace(tenant_id="A", id="server")
    received = await mice_documents.recipient_document(notice["id"], recipient)
    assert (received["number"], received["current"], received["changes"] != []) == (2, True, True)
    with pytest.raises(HTTPException):
        await mice_documents.acknowledge_document(event_id, first["id"], recipient)
    assert await mice_documents.acknowledge_document(event_id, revised["id"], recipient) == {"ok": True}

    with pytest.raises(HTTPException, match="önceki üretim emri"):
        await mice.send_fnb_order(event_id, mice.FnbOrderSendRequest(), request(), USER)
    await mice.request_fnb_cancellation(event_id, production["id"], mice.FnbCancelIn(reason="Synthetic timing changed"), USER)
    await mice.transition_fnb_order(event_id, production["id"], mice.FnbOrderTransitionRequest(status="cancelled"), USER)
    order = await mice.send_fnb_order(event_id, mice.FnbOrderSendRequest(replaces_order_id=production["id"]), request(), USER)
    assert order["document_id"] == revised["id"]

    plan = (await mice.list_beo_documents(event_id, USER))["operations_publication"]
    assert (plan["totals"]["tax_total"], plan["totals"]["grand_total"]) == (132, 792)
    await mice.change_status(event_id, mice.StatusUpdate(status="completed"), USER)
    charge = await wired.folio_charges.find_one({"folio_id": "folio"})
    assert (charge["mice_document_id"], charge["total"]) == (revised["id"], 792)
    invoice_request = accounting.GenerateInvoiceFromFolioRequest(folio_id="folio", expected_total=792, include_efatura=False)
    invoice = (await accounting.generate_invoice_from_folio(invoice_request, USER))["invoice"]
    assert (invoice["subtotal"], invoice["total_vat"], invoice["total"]) == (660, 132, 792)
    assert invoice["items"][0]["description"].endswith("BEO v2")
    assert invoice["banquet_sources"] == [{"event_id": event_id, "document_id": revised["id"], "document_number": 2}]
    assert (await accounting.generate_invoice_from_folio(invoice_request, USER))["replayed"]


@pytest.mark.asyncio
async def test_assigned_kitchen_staff_can_accept_cancellation_without_sales_permissions(wired):  # noqa: F811
    import httpx
    from fastapi import FastAPI

    from core.security import get_current_user

    app = FastAPI()
    app.include_router(mice.router)
    actor = SimpleNamespace(tenant_id="A", id="kitchen-assignee", role="staff", username="cook",
                            granted_permissions=[], is_super_admin=False)
    app.dependency_overrides[get_current_user] = lambda: actor
    await wired.mice_events.insert_one({"id": "dinner", "tenant_id": "A", "status": "confirmed", "operations_tasks": [
        {"id": "kitchen-task", "department": "kitchen", "kind": "task", "status": "pending", "owner_user_id": actor.id},
        {"id": "service-task", "department": "banquet", "kind": "task", "status": "pending", "owner_user_id": "service"},
    ]})
    await wired.mice_fnb_orders.insert_one({"id": "order", "event_id": "dinner", "tenant_id": "A",
                                          "status": "cancel_requested", "target": "kitchen"})
    await wired.mice_events.insert_one({"id": "other-event", "tenant_id": "A", "status": "confirmed", "operations_tasks": [
        {"department": "kitchen", "status": "pending", "owner_user_id": "another-cook"},
    ]})
    await wired.mice_fnb_orders.insert_one({"id": "other-order", "event_id": "other-event", "tenant_id": "A",
                                          "status": "sent", "target": "kitchen"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local-banquet") as client:
        endpoint = "/api/mice/events/dinner/fnb-orders/order"
        board = "/api/mice/fnb-orders/open"
        assigned_orders = (await client.get(board)).json()["orders"]
        assert [order["id"] for order in assigned_orders if order["can_transition"]] == ["order"]
        actor.id = "service"
        assert (await client.get(board)).json()["orders"] == []
        blocked = await client.post(endpoint + "/transition", json={"status": "cancelled"})
        assert blocked.status_code == 403, blocked.text
        actor.id = "kitchen-assignee"
        # An assigned cook may accept the withdrawal, while sending a sales-side
        # cancellation request still requires the existing sales permission.
        blocked = await client.post(endpoint + "/cancel", json={"reason": "Unauthorised cancellation request"})
        assert blocked.status_code == 403, blocked.text
        done = await client.post(endpoint + "/transition", json={"status": "cancelled"})
        assert done.status_code == 200, done.text
        assert done.json()["cancelled_by"] == "cook"
        actor.tenant_id = "B"
        assert (await client.post(endpoint + "/transition", json={"status": "cancelled"})).status_code == 404
