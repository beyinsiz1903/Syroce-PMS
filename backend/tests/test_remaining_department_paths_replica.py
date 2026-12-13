"""Remaining native guest-service paths; disposable LOCAL replica only."""

import asyncio
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import HTTPException

from domains.guest.experience_router import guest_app
from domains.pms import activity_scheduler_router as activity
from domains.pms import function_space_router as space
from tests.test_department_live_folio_acceptance import actor, db, wired  # noqa: F401


@pytest_asyncio.fixture
async def services(wired, monkeypatch):  # noqa: F811
    for name in ("room_service_menu", "room_service_orders", "guest_service_items", "activities", "activity_resources", "activity_bookings", "function_rooms", "function_bookings", "guests"):
        await wired.create_collection(name)
    monkeypatch.setattr(guest_app, "db", wired)
    monkeypatch.setattr(guest_app, "emit_order_event", AsyncMock())
    monkeypatch.setattr(activity, "get_system_db", lambda: wired)
    monkeypatch.setattr(space, "get_system_db", lambda: wired)
    monkeypatch.setattr("core.utils.db", wired)
    await wired.hotel_settings.update_one({"tenant_id": "t"}, {"$set": {"timezone": "Europe/Istanbul", "currency": "TRY"}})
    await wired.bookings.update_one({"id": "b"}, {"$set": {"guest_id": "g", "room_id": "r"}})
    await wired.rooms.insert_one({"id": "r", "tenant_id": "t", "room_number": "101", "is_active": True})
    await wired.guests.insert_one({"id": "g", "tenant_id": "t", "name": "QA Synthetic"})
    await wired.room_service_menu.insert_one({"id": "food", "tenant_id": "t", "name": "QA soup", "available": True, "price": 120, "currency": "TRY", "tax_rate": 0.2})
    await wired.activities.insert_one({"id": "a", "tenant_id": "t", "name": "QA Yoga", "type": "yoga", "active": True, "price": 150, "currency": "TRY", "duration_min": 60, "capacity": 1})
    await wired.activity_resources.insert_one({"id": "instructor", "tenant_id": "t", "name": "QA Instructor", "kind": "instructor", "active": True, "capacity": 1, "activity_types": ["yoga"]})
    await wired.function_rooms.insert_one({"id": "hall", "tenant_id": "t", "name": "QA Hall", "active": True, "capacity": 10, "hourly_rate": 200, "daily_rate": 1200, "currency": "TRY"})
    return wired


def order_body(**changes):
    return guest_app._RoomServiceOrderBody.model_validate(
        {"booking_id": "b", "request_id": "qa-order", "confirm_room_charge": True, "items": [{"id": "food", "name": "QA soup", "price": 120, "currency": "TRY", "quantity": 1}], **changes}
    )


async def test_order_does_not_accept_client_price_override(services):
    with pytest.raises(HTTPException):
        await guest_app.create_room_service_order(order_body(items=[{"id": "food", "price": 1, "currency": "TRY", "quantity": 1}]), actor())
    assert not await services.room_service_orders.count_documents({})
    assert not await services.folio_charges.count_documents({})


async def test_order_uses_server_gross_and_declared_vat_without_fixed_18_percent(services):
    await guest_app.create_room_service_order(order_body(), actor())
    charge = await services.folio_charges.find_one({})
    assert charge["total"] == 120 and charge["currency"] == "TRY"
    assert charge["vat_amount"] == 20 and charge["amount"] == 100
    assert charge["business_date"] == "2026-10-26"


async def test_order_duplicate_request_is_one_source_and_receivable(services):
    await asyncio.gather(guest_app.create_room_service_order(order_body(), actor()), guest_app.create_room_service_order(order_body(), actor()))
    assert await services.room_service_orders.count_documents({}) == 1
    assert await services.folio_charges.count_documents({}) == 1


async def test_activity_does_not_overbook_one_resource_concurrently(services, monkeypatch):
    # Deterministically expose the old read-then-insert window. The patched
    # transaction path reads overlaps under a session/resource lock instead.
    collection_type = type(services.activity_bookings)
    original = collection_type.count_documents
    gate = asyncio.Barrier(2)

    async def count(collection, *args, **kwargs):
        value = await original(collection, *args, **kwargs)
        if collection.name == "activity_bookings" and kwargs.get("session") is None:
            await gate.wait()
        return value

    monkeypatch.setattr(collection_type, "count_documents", count)
    body = activity.ActivityBookingCreate(activity_id="a", resource_id="instructor", guest_id="g", starts_at="2026-11-01T10:00:00+03:00")
    results = await asyncio.gather(activity.create_booking(body, actor(), None), activity.create_booking(body, actor(), None), return_exceptions=True)
    assert sum(isinstance(result, HTTPException) and result.status_code == 409 for result in results) == 1
    assert await original(services.activity_bookings, {}) == 1


async def test_function_space_compares_instants_not_timezone_strings(services):
    await services.function_bookings.insert_one(
        {"id": "prior", "tenant_id": "t", "room_id": "hall", "status": "booked", "starts_at": "2026-11-01T10:00:00+00:00", "ends_at": "2026-11-01T11:00:00+00:00"}
    )
    body = space.FunctionBookingCreate(room_id="hall", event_name="QA clash", starts_at="2026-11-01T13:00:00+03:00", ends_at="2026-11-01T14:00:00+03:00")
    with pytest.raises(HTTPException) as error:
        await space.create_booking(body, actor())
    assert error.value.status_code == 409


async def scheduled_record(kind):
    if kind == "activity":
        return await activity.create_booking(
            activity.ActivityBookingCreate(activity_id="a", resource_id="instructor", guest_id="g", starts_at="2026-10-30T15:00:00+03:00", request_id="qa-scheduled"), actor(), None
        )
    return await space.create_booking(
        space.FunctionBookingCreate(room_id="hall", event_name="QA workshop", starts_at="2026-10-30T15:00:00+03:00", ends_at="2026-10-30T16:30:00+03:00", request_id="qa-scheduled"), actor()
    )


async def quote_payload(kind, row):
    from core.scheduled_guest_services import ScheduledFolioInput

    route = activity if kind == "activity" else space
    basis = "per_booking" if kind == "activity" else "hourly"
    quote = await route.folio_quote(row["id"], basis, actor())
    return ScheduledFolioInput(reservation_id="b", folio_id="actual-folio", quote_hash=quote["quote_hash"], billing_basis=basis, reason="QA retained service completion")


@pytest.mark.parametrize("kind,expected", [("activity", 150), ("function_space", 300)])
async def test_native_service_quote_complete_retry_and_report_source(services, kind, expected):
    row = await scheduled_record(kind)
    payload = await quote_payload(kind, row)
    route = activity if kind == "activity" else space
    first, second = await asyncio.gather(route.post_to_folio(row["id"], payload, actor()), route.post_to_folio(row["id"], payload, actor()))
    assert sorted([first["replayed"], second["replayed"]]) == [False, True]
    assert await services.folio_charges.count_documents({}) == 1
    charge = await services.folio_charges.find_one({})
    assert charge["total"] == expected and charge["charge_category"] == kind and charge["currency"] == "TRY"
    assert charge["service_date"] == "2026-10-30" and charge["service_time"] == "15:00" and charge["business_date"] == "2026-10-26"
    assert charge["vat_amount"] is None and charge["source_fingerprint"]
    assert (await services.bookings.find_one({"id": "b"}))["balance"] == expected
    assert await services.audit_logs.count_documents({"action": f"{kind}_charge_posted"}) == 1
    with pytest.raises(HTTPException):
        if kind == "activity":
            await route.cancel_booking(row["id"], actor(), None)
        else:
            await route.cancel_booking(row["id"], actor())


@pytest.mark.parametrize("kind", ["activity", "function_space"])
async def test_changed_tariff_invalidates_quote_without_posting(services, kind):
    row = await scheduled_record(kind)
    payload = await quote_payload(kind, row)
    collection = services.activities if kind == "activity" else services.function_rooms
    await collection.update_one({}, {"$set": {"price" if kind == "activity" else "hourly_rate": 250}})
    with pytest.raises(HTTPException) as error:
        await (activity if kind == "activity" else space).post_to_folio(row["id"], payload, actor())
    assert error.value.status_code == 409
    assert not await services.folio_charges.count_documents({})


@pytest.mark.parametrize("kind", ["activity", "function_space"])
async def test_native_audit_failure_rolls_back_completion_and_financial_projection(services, monkeypatch, kind):
    row = await scheduled_record(kind)
    payload = await quote_payload(kind, row)
    monkeypatch.setattr("core.department_folio.append_audit_log", AsyncMock(side_effect=RuntimeError("audit unavailable")))
    with pytest.raises(RuntimeError):
        await (activity if kind == "activity" else space).post_to_folio(row["id"], payload, actor())
    collection = services.activity_bookings if kind == "activity" else services.function_bookings
    assert (await collection.find_one({"id": row["id"]}))["status"] == "booked"
    assert not await services.folio_charges.count_documents({})


@pytest.mark.parametrize("kind", ["activity", "function_space"])
async def test_native_rejects_foreign_folio_closed_day_and_nonfinance_role(services, kind):
    row = await scheduled_record(kind)
    payload = await quote_payload(kind, row)
    route = activity if kind == "activity" else space
    staff = actor()
    staff.role = "housekeeping"
    with pytest.raises(HTTPException) as error:
        await route.post_to_folio(row["id"], payload, staff)
    assert error.value.status_code == 403
    with pytest.raises(HTTPException):
        await route.post_to_folio(row["id"], payload.model_copy(update={"folio_id": "foreign"}), actor())
    await services.night_audit_runs.insert_one({"tenant_id": "t", "business_date": "2026-10-26", "status": "completed"})
    with pytest.raises(HTTPException):
        await route.post_to_folio(row["id"], payload, actor())
    assert not await services.folio_charges.count_documents({})


async def test_native_activity_requires_same_guest_and_unknown_currency_blocks(services):
    row = await scheduled_record("activity")
    payload = await quote_payload("activity", row)
    await services.bookings.update_one({"id": "b"}, {"$set": {"guest_id": "other"}})
    with pytest.raises(HTTPException):
        await activity.post_to_folio(row["id"], payload, actor())
    await services.activities.update_one({"id": "a"}, {"$unset": {"currency": ""}})
    with pytest.raises(HTTPException):
        await activity.folio_quote(row["id"], "per_booking", actor())


async def test_schedule_midnight_adjacency_capacity_and_safe_create_retry(services):
    row = await scheduled_record("activity")
    again = await scheduled_record("activity")
    assert again["id"] == row["id"] and await services.activity_bookings.count_documents({}) == 1
    await activity.cancel_booking(row["id"], actor(), None)
    overnight = activity.ActivityBookingCreate(activity_id="a", resource_id="instructor", guest_id="g", starts_at="2026-10-29T23:30:00+03:00", duration_min=120)
    await activity.create_booking(overnight, actor(), None)
    day = await activity.list_bookings("2026-10-30", None, actor())
    assert any(record["starts_at"].startswith("2026-10-29T23:30") for record in day)
    next_one = overnight.model_copy(update={"starts_at": "2026-10-30T01:30:00+03:00"})
    await activity.create_booking(next_one, actor(), None)


@pytest.mark.parametrize(
    "change",
    [
        {"confirm_room_charge": False},
        {"items": [{"id": "food", "price": 120, "currency": "TRY", "quantity": -1}]},
        {"items": [{"id": "missing", "price": 120, "currency": "TRY", "quantity": 1}]},
        {"items": [{"id": "food", "price": 120, "currency": "EUR", "quantity": 1}]},
    ],
)
async def test_order_invalid_source_never_creates_partial_order(services, change):
    with pytest.raises(HTTPException):
        await guest_app.create_room_service_order(order_body(**change), actor())
    assert not await services.room_service_orders.count_documents({})
    assert not await services.folio_charges.count_documents({})


async def test_order_second_line_and_audit_failures_roll_back_all_sources(services, monkeypatch):
    await services.room_service_menu.insert_one({"id": "bad", "tenant_id": "t", "available": True, "price": 100, "currency": "EUR"})
    items = [*order_body().items, {"id": "bad", "price": 100, "currency": "EUR", "quantity": 1}]
    with pytest.raises(HTTPException):
        await guest_app.create_room_service_order(order_body(items=items), actor())
    assert not await services.folio_charges.count_documents({})
    monkeypatch.setattr("core.department_folio.append_audit_log", AsyncMock(side_effect=RuntimeError("audit unavailable")))
    with pytest.raises(RuntimeError):
        await guest_app.create_room_service_order(order_body(), actor())
    assert not await services.room_service_orders.count_documents({})
    assert not await services.folio_charges.count_documents({})


async def test_order_qr_menu_is_shared_but_property_and_guest_ownership_remain_enforced(services):
    await services.bookings.update_one({"id": "b"}, {"$set": {"property_id": "p"}})
    await services.guest_service_items.insert_one(
        {
            "tenant_id": "t",
            "property_id": "p",
            "service_code": "fnb.qa",
            "department_code": "fnb",
            "labels": {"tr": "QA sandwich"},
            "unit_price_minor": 22000,
            "currency": "TRY",
            "tax_rate": 0.1,
            "enabled": True,
            "room_charge_enabled": True,
        }
    )
    menu = await guest_app.get_room_service_menu(actor(), "b")
    assert any(item["id"] == "qr:p:fnb.qa" for group in menu["categories"] for item in group["items"])
    body = order_body(items=[{"id": "qr:p:fnb.qa", "price": 220, "currency": "TRY", "quantity": 1}])
    await guest_app.create_room_service_order(body, actor())
    assert (await services.folio_charges.find_one({}))["vat_amount"] == 20
    await services.bookings.update_one({"id": "b"}, {"$set": {"property_id": "foreign"}})
    with pytest.raises(HTTPException):
        await guest_app.create_room_service_order(body.model_copy(update={"request_id": "different-attempt"}), actor())
    for role in ("guest", "guest_app", "agency_agent", "housekeeping"):
        user = actor()
        user.role = role
        with pytest.raises(HTTPException):
            await guest_app.create_room_service_order(body, user)


async def test_legacy_tenant_menu_editor_and_authenticated_order_share_scope(services, monkeypatch):
    from routers import room_qr_requests as qr

    monkeypatch.setattr(qr, "raw_db", services)
    await services.tenants.insert_one({"id": "t", "property_name": "QA legacy hotel"})
    # Like Demo Hotel: room and stay have no property_id, no properties row.
    menu = await qr.get_room_service_menu("t", actor())
    assert menu == {"property_id": "t", "items": []}
    product = {"service_code": "fnb.legacy_qa", "labels": {"tr": "QA çorba"}, "unit_price_minor": 12000, "currency": "TRY", "tax_rate": 0.2}
    await qr.replace_room_service_menu(qr.RoomServiceMenuInput(property_id="t", items=[product]), actor())
    assert await services.properties.count_documents({}) == 0
    shared = await guest_app.get_room_service_menu(actor(), "b")
    assert any(row["id"] == "qr:t:fnb.legacy_qa" for group in shared["categories"] for row in group["items"])
    body = order_body(items=[{"id": "qr:t:fnb.legacy_qa", "price": 120, "currency": "TRY", "quantity": 1}])
    first = await guest_app.create_room_service_order(body, actor())
    again = await guest_app.create_room_service_order(body, actor())
    assert first["order_id"] == again["order_id"] and again["replayed"]
    charge = await services.folio_charges.find_one({})
    assert charge["total"] == 120 and charge["vat_amount"] == 20 and charge["business_date"] == "2026-10-26"
    assert await services.folio_charges.count_documents({}) == 1


@pytest.mark.parametrize("room_change,booking_change", [({"property_id": "other"}, {"property_id": "p"}), ({"tenant_id": "foreign"}, {"property_id": "p"}), ({"is_active": False}, {"property_id": "p"})])
async def test_shared_menu_does_not_escape_room_boundary(services, room_change, booking_change):
    await services.rooms.update_one({"id": "r"}, {"$set": room_change})
    await services.bookings.update_one({"id": "b"}, {"$set": booking_change})
    await services.guest_service_items.insert_one({"tenant_id": "t", "property_id": "p", "service_code": "fnb.qa", "department_code": "fnb", "labels": {"tr": "QA"}, "unit_price_minor": 12000, "currency": "TRY", "enabled": True, "room_charge_enabled": True})
    body = order_body(items=[{"id": "qr:p:fnb.qa", "price": 120, "currency": "TRY", "quantity": 1}])
    with pytest.raises(HTTPException):
        await guest_app.create_room_service_order(body, actor())
    assert not await services.folio_charges.count_documents({})
    assert not await services.room_service_orders.count_documents({})


async def test_menu_editor_rejects_missing_foreign_or_configured_other_property(services, monkeypatch):
    from routers import room_qr_requests as qr

    monkeypatch.setattr(qr, "raw_db", services)
    for property_id in ("t", "missing", "foreign"):
        with pytest.raises(HTTPException) as error:
            await qr.get_room_service_menu(property_id, actor())
        assert error.value.status_code == 404
    await services.tenants.insert_one({"id": "t", "property_id": "configured"})
    with pytest.raises(HTTPException):
        await qr.replace_room_service_menu(qr.RoomServiceMenuInput(property_id="t", items=[]), actor())
    await services.properties.insert_one({"id": "foreign", "tenant_id": "other"})
    with pytest.raises(HTTPException):
        await qr.replace_room_service_menu(qr.RoomServiceMenuInput(property_id="foreign", items=[]), actor())
    assert not await services.guest_service_items.count_documents({})


async def test_order_unknown_vat_and_same_key_changed_payload_not_reposted(services):
    await services.room_service_menu.update_one({"id": "food"}, {"$unset": {"tax_rate": ""}})
    await guest_app.create_room_service_order(order_body(), actor())
    assert (await services.folio_charges.find_one({}))["vat_amount"] is None
    with pytest.raises(HTTPException):
        await guest_app.create_room_service_order(order_body(special_instructions="changed"), actor())
    assert await services.folio_charges.count_documents({}) == 1


async def test_order_service_time_uses_hotel_day_not_utc_and_delivery_is_separate(services):
    from core.room_service_order import change_order_status

    result = await guest_app.create_room_service_order(order_body(service_at="2026-10-29T22:30:00+00:00"), actor())
    charge = await services.folio_charges.find_one({})
    assert charge["service_date"] == "2026-10-30" and charge["service_time"] == "01:30"
    assert charge["business_date"] == "2026-10-26"
    order = await services.room_service_orders.find_one({})
    assert not order.get("delivered_at")
    first, replay = await change_order_status(services, "t", order["id"], "delivered", "operator"), await change_order_status(services, "t", order["id"], "delivered", "operator")
    assert first[0]["delivered_at"] == replay[0]["delivered_at"] and replay[1]
    assert await services.audit_logs.count_documents({"action": "room_service_order_status_changed"}) == 1
    assert result["currency"] == "TRY"
    for status in ("preparing", "cancelled"):
        with pytest.raises(HTTPException):
            await change_order_status(services, "t", order["id"], status, "operator")
    assert await services.folio_charges.count_documents({}) == 1


async def test_order_status_audit_failure_rolls_back_and_cancel_does_not_hide_debt(services, monkeypatch):
    from core.room_service_order import change_order_status

    await guest_app.create_room_service_order(order_body(), actor())
    order = await services.room_service_orders.find_one({})
    with pytest.raises(HTTPException):
        await change_order_status(services, "t", order["id"], "cancelled", "operator")
    monkeypatch.setattr("core.audit_chain.append_audit_log", AsyncMock(side_effect=RuntimeError("audit unavailable")))
    with pytest.raises(RuntimeError):
        await change_order_status(services, "t", order["id"], "delivered", "operator")
    persisted = await services.room_service_orders.find_one({})
    assert persisted["status"] == "pending" and not persisted.get("delivered_at")
    assert (await services.folios.find_one({"id": "actual-folio"}))["balance"] == 120
    assert await services.folio_charges.count_documents({"voided": {"$ne": True}}) == 1


async def test_pos_history_and_summary_select_the_same_authoritative_business_day(services, monkeypatch):
    from domains.pms.pos_fnb_router import pos_mobile
    from domains.revenue.analytics_router import pos_inventory

    for module in (pos_mobile, pos_inventory):
        monkeypatch.setattr(module, "db", services)
        monkeypatch.setattr(module, "get_current_user", AsyncMock(return_value=actor()))
        monkeypatch.setattr(module, "get_tenant_currency", AsyncMock(return_value=("TRY", "₺")))
    await services.pos_orders.insert_many([
        {"id": "wanted", "tenant_id": "t", "business_date": "2026-10-26", "created_at": "2026-10-30T12:00:00Z", "currency": "TRY", "total_amount": 125, "status": "completed"},
        {"id": "wrong-day", "tenant_id": "t", "business_date": "2026-10-30", "created_at": "2026-10-26T12:00:00Z", "currency": "TRY", "total_amount": 999, "status": "completed"},
    ])
    history = await pos_mobile.get_order_history("2026-10-26", "2026-10-26", None, None, None, 20, object())
    summary = await pos_inventory.get_outlet_sales_breakdown("2026-10-26", "2026-10-26", object())
    assert [x["id"] for x in history["orders"]] == ["wanted"]
    assert history["orders"][0]["business_date"] == "2026-10-26"
    assert summary["total_sales_by_currency"] == {"TRY": 125}
    with pytest.raises(HTTPException):
        await pos_mobile.get_order_history("wrong-date", None, None, None, None, 20, object())


async def test_guest_order_rechecks_the_stay_guest_inside_transaction(services):
    from core.room_service_order import place_order

    with pytest.raises(HTTPException):
        await place_order(services, "t", order_body(), "guest-actor", expected_guest_id="previous-guest")
    assert not await services.room_service_orders.count_documents({})


async def test_merged_check_history_and_mirrored_settlement_reconcile_across_reports(services, monkeypatch):
    from domains.pms.pos_fnb_router import pos_mobile
    from domains.pms.pos_router import pos_core
    from domains.revenue.analytics_router import pos_inventory

    for module in (pos_mobile, pos_core, pos_inventory):
        monkeypatch.setattr(module, "db", services)
        monkeypatch.setattr(module, "get_current_user", AsyncMock(return_value=actor()))
    monkeypatch.setattr(pos_inventory, "get_tenant_currency", AsyncMock(return_value=("TRY", "₺")))
    await services.pos_outlets.insert_one({"id": "bar", "tenant_id": "t", "outlet_name": "Restoran"})
    await services.pos_orders.insert_many([
        {"id": "target", "tenant_id": "t", "business_date": "2026-10-26", "outlet_id": "bar",
         "status": "completed", "currency": "TRY", "total_amount": 120, "grand_total": 132},
        {"id": "source", "tenant_id": "t", "business_date": "2026-10-26", "outlet_id": "bar",
         "status": "merged", "merged_into_order_id": "target", "currency": "TRY", "total_amount": 80, "grand_total": 88},
    ])
    settlement = {"id": "sale", "order_id": "target", "tenant_id": "t", "outlet_id": "bar",
                  "transaction_date": "2026-10-26", "status": "completed", "currency": "TRY",
                  "total_amount": 132, "tax_amount": 12, "payment_method": "room_charge"}
    await services.pos_transactions.insert_one(dict(settlement))
    await services.pos_menu_transactions.insert_one({**settlement, "id": "mirror"})
    await services.pos_transactions.insert_one({**settlement, "tenant_id": "other", "id": "foreign", "total_amount": 999})

    history = await pos_mobile.get_order_history("2026-10-26", "2026-10-26", None, None, None, 20, object())
    z = await pos_core.get_z_report("2026-10-26", None, actor())
    daily = await pos_core.get_pos_daily_summary("2026-10-26", None, actor())
    outlets = await pos_inventory.get_outlet_sales_breakdown("2026-10-26", "2026-10-26", object())
    assert {row["id"] for row in history["orders"]} == {"source", "target"}
    assert z["net_sales"] == daily["total_sales"] == outlets["total_sales"] == 132
    assert z["tax_total"] == 12 and z["payment_methods"] == {"room_charge": 132}
    assert z["transaction_count"] == daily["transaction_count"] == outlets["outlets"]["Restoran"]["orders"] == 1
    assert (await services.pos_orders.find_one({"id": "source"}))["grand_total"] == 88


async def test_active_room_lookup_joins_room_id_and_does_not_guess_folio_or_stay(services, monkeypatch):
    from domains.pms import cashier_router

    monkeypatch.setattr(cashier_router, "db", services)
    found = await cashier_router.get_active_booking_by_room("101", actor())
    assert found["found"] and found["booking_id"] == "b" and found["folio_id"] == "actual-folio"
    await services.folios.insert_one({"tenant_id": "t", "booking_id": "b", "id": "second", "status": "open"})
    found = await cashier_router.get_active_booking_by_room("101", actor())
    assert found["found"] and not found["folio_id"] and found["folio_selection_required"]
    with pytest.raises(HTTPException):
        await cashier_router._find_open_folio_for_booking("t", "b")
    await services.bookings.insert_one({"tenant_id": "t", "id": "duplicate", "room_id": "r", "status": "checked_in"})
    with pytest.raises(HTTPException):
        await cashier_router.get_active_booking_by_room("101", actor())


@pytest.mark.parametrize("properties,expected", [([None, None], "t"), (["p", "p"], "p"), (["p", "q"], None)])
async def test_bulk_qr_exposes_exact_scope_not_first_room(services, monkeypatch, properties, expected):
    from starlette.requests import Request

    from routers import room_qr_requests as qr

    monkeypatch.setattr(qr, "raw_db", services)
    monkeypatch.setattr(qr, "_get_qr_salt", AsyncMock(return_value=None))
    monkeypatch.setattr(qr, "_hotel_slug", AsyncMock(return_value=None))
    monkeypatch.setattr(qr, "_guest_url_with_salt", lambda *_args: "https://example.invalid/qa-room")
    await services.rooms.update_one({"id": "r"}, {"$set": {"property_id": properties[0]}})
    await services.rooms.insert_one({"tenant_id": "t", "id": "r2", "room_number": "102", "property_id": properties[1]})
    response = await qr.all_room_qr_codes(Request({"type": "http", "headers": []}), actor())
    assert response["property_id"] == expected
    assert [row["property_id"] for row in response["items"]] == [p or "t" for p in properties]


async def test_seed_room_group_shares_the_existing_hotel_guide(services, monkeypatch):
    from datetime import UTC, datetime

    from starlette.requests import Request
    from starlette.responses import Response

    from domains.guest.room_qr_guide import GuestGuide, add_qr_response_deadlines
    from routers import room_qr_requests as qr

    monkeypatch.setattr(qr, "raw_db", services)
    monkeypatch.setattr(qr, "_get_qr_salt", AsyncMock(return_value=None))
    monkeypatch.setattr(qr, "_hotel_slug", AsyncMock(return_value=None))
    monkeypatch.setattr(qr, "_guest_url_with_salt", lambda *_args: "https://example.invalid/qa-room")
    await services.tenants.insert_one({"id": "t", "property_name": "QA Hotel", "contact_phone": "+902125550110"})
    await services.rooms.update_one({"id": "r"}, {"$set": {"property_id": "prop-001"}})
    await services.rooms.insert_many([
        {"tenant_id": "t", "id": f"r{number}", "room_number": str(number), "property_id": "prop-001"}
        for number in range(102, 131)
    ] + [
        {"tenant_id": "t", "id": f"r{number}", "room_number": number}
        for number in ("131", "V-B3C", "V-DLX", "V-FAM", "V-JST", "V-STD", "V-STE", "V-SUP")
    ])

    bulk = await qr.all_room_qr_codes(Request({"type": "http", "headers": []}), actor())
    assert bulk["count"] == 38
    assert bulk["guide_property_id"] == "t"
    assert {item["property_id"] for item in bulk["items"]} == {"prop-001", "t"}
    defaults = await qr.staff_get_room_guide("prop-001", actor())
    assert defaults["default_phone"] == "+902125550110"
    assert defaults["default_checkout_time"] == "12:00"
    await qr.staff_save_room_guide("prop-001", GuestGuide(wifi={"tr": "QA Guest Wi-Fi"}, checkout_time="12:30", response_minutes=20), actor())
    for key in ("prop-001", "t"):
        assert (await qr.staff_get_room_guide(key, actor()))["checkout_time"] == "12:30"
    assert await services.room_qr_guest_settings.count_documents({"tenant_id": "t", "property_id": "t"}) == 1
    assert await services.room_qr_guest_settings.count_documents({"property_id": "prop-001"}) == 0

    for item in bulk["items"]:
        room_info = await qr.public_room_info("t", item["room_id"], Response(), qr._token_for("t", item["room_id"]))
        assert room_info["hotel_name"] == "QA Hotel"
        assert room_info["guide"]["wifi"] == {"tr": "QA Guest Wi-Fi"}
        assert room_info["guide"]["checkout_time"] == "12:30"
        assert room_info["requires_guest_identity"] is True
        assert "response_minutes" not in room_info["guide"]

    tasks = [
        {"source": "guest_qr", "status": "pending", "room_id": room, "created_at": datetime(2026, 1, 1, tzinfo=UTC)}
        for room in ("r130", "r131")
    ]
    tasks[0]["property_id"] = "prop-001"
    await add_qr_response_deadlines(services, "t", tasks)
    assert {task["qr_response_due_at"] for task in tasks} == {"2026-01-01T00:20:00+00:00"}


async def test_seed_property_guide_alias_preserves_real_property_boundaries(services, monkeypatch):
    from domains.guest.room_qr_guide import GuestGuide
    from routers import room_qr_requests as qr

    monkeypatch.setattr(qr, "raw_db", services)
    await services.tenants.insert_one({"id": "t"})
    await services.rooms.update_one({"id": "r"}, {"$set": {"property_id": "prop-001"}})
    await services.properties.insert_one({"id": "separate", "tenant_id": "t"})
    with pytest.raises(HTTPException) as missing:
        await qr.staff_save_room_guide("prop-001", GuestGuide(checkout_time="13:30"), actor())
    assert missing.value.status_code == 404
    assert await services.room_qr_guest_settings.count_documents({}) == 0

    await services.properties.insert_one({"id": "prop-001", "tenant_id": "t"})
    await qr.staff_save_room_guide("prop-001", GuestGuide(checkout_time="13:30"), actor())
    assert (await qr.staff_get_room_guide("prop-001", actor()))["checkout_time"] == "13:30"
    assert (await qr.staff_get_room_guide("t", actor()))["checkout_time"] is None
    with pytest.raises(HTTPException) as foreign:
        await qr.staff_get_room_guide("prop-001", type("Foreign", (), {"tenant_id": "other", "role": "admin"})())
    assert foreign.value.status_code == 404


@pytest.mark.asyncio
async def test_reception_package_posts_once_through_treatment_completion(wired, monkeypatch):  # noqa: F811
    from domains.spa import router as spa
    from routers import spa_dining_packages as packages

    monkeypatch.setattr(packages, "get_system_db", lambda: wired)
    monkeypatch.setattr(spa, "get_system_db", lambda: wired)
    monkeypatch.setattr(packages, "get_tenant_currency", AsyncMock(return_value=("TRY", "₺")))
    monkeypatch.setattr(packages, "_publish_package_posting", AsyncMock())
    payload = packages.PackageBookingRequest(
        package_id="pkg_zen_dine", spa_therapist_id="therapist", spa_room_id="spa-room",
        dining_outlet_id="dining", dining_table_number="1", starts_at="2026-10-26T10:00:00+03:00",
        guest_name="Synthetic package guest", reservation_id="b", charge_to_room=True,
    )
    receptionist = actor()
    receptionist.role = "front_desk"
    await wired.spa_therapists.insert_one({"tenant_id": "t", "id": "therapist", "active": True})
    await wired.spa_rooms.insert_one({"tenant_id": "t", "id": "spa-room", "active": True})
    await wired.pos_outlets.insert_one({"tenant_id": "t", "id": "dining", "outlet_name": "Teras"})
    await wired.table_layouts.insert_one({"tenant_id": "t", "id": "table-1", "table_number": "1", "outlet_id": "dining"})
    with pytest.raises(HTTPException, match="KDV tarifesini"):
        await packages.create_package_booking(payload, receptionist)
    assert await wired.spa_appointments.count_documents({}) == 0
    assert await wired.pos_table_reservations.count_documents({}) == 0
    tariff = await packages.add_package_tariff("pkg_zen_dine", packages.PackageTariffIn(
        valid_from="2026-01-01", currency="TRY", spa_gross=1920, spa_vat_rate=20, dining_vat_rate=10,
        reference="Synthetic branch acceptance tariff"), actor())
    await wired.folios.insert_one({"tenant_id": "t", "booking_id": "b", "id": "other-window", "status": "open", "currency": "TRY"})
    payload.folio_id = "actual-folio"
    payload.expected_tariff_id = "expired"
    with pytest.raises(HTTPException, match="tarifesi değişti"):
        await packages.create_package_booking(payload, receptionist)
    payload.expected_tariff_id = tariff["id"]
    sale = await packages.create_package_booking(payload, receptionist)
    await spa.change_status(sale["spa_appointment_id"], spa.StatusUpdate(status="completed"), actor())
    charge = await wired.folio_charges.find_one({"source_spa_package_id": sale["booking_id"]})
    assert charge["folio_id"] == "actual-folio" and charge["total"] == 3200
    assert charge["amount"] == 2763.64 and charge["vat_amount"] == 436.36
    from core.integrations.operational_gl_valuation import source_tax_components
    from routers.finance.accounting import folio_charge_to_invoice_items
    assert source_tax_components(charge) == (43636, 0)
    items = folio_charge_to_invoice_items(charge)
    assert [(row["unit_price"], row["vat_amount"], row["total"]) for row in items] == [(1600, 320, 1920), (1163.64, 116.36, 1280)]
    assert await wired.folio_charges.count_documents({"booking_id": "b"}) == 1
    assert (await wired.folios.find_one({"id": "actual-folio"}))["balance"] == 3200


@pytest.mark.asyncio
async def test_four_golfers_cart_and_proshop_to_separate_folios(wired, monkeypatch):  # noqa: F811
    from common import audit_hook
    from core import pos_folio_consumer
    from domains.golf import router as golf
    from domains.pms.pos_fnb.pos_fnb_service_v2 import PosFnbServiceV2
    from tests.test_pos_final_consistency_replica import ctx

    monkeypatch.setattr(golf, "get_system_db", lambda: wired)
    monkeypatch.setattr(pos_folio_consumer, "get_system_db", lambda: wired)
    monkeypatch.setattr(audit_hook, "_write_audit", AsyncMock())
    await wired.hotel_settings.update_one({"tenant_id": "t"}, {"$set": {"currency": "TRY"}})
    course = {"tenant_id": "t", "id": "course", "name": "Test course", "slot_capacity": 4,
              "tee_interval_minutes": 10, "green_fee": 100, "cart_fee": 30, "currency": "TRY"}
    await wired.golf_courses.insert_one(course)
    from uuid import uuid4

    # Another window on the same stay must not receive this player's retail purchase.
    await wired.folios.insert_one({"tenant_id": "t", "id": "other-window", "booking_id": "stay-1", "status": "open",
                                   "folio_type": "guest", "currency": "TRY", "balance": 0})
    accounts = []
    for i in range(4):
        bid, fid, pid, guest = f"stay-{i}", f"folio-{i}", f"player-{i}", f"guest-{i}"
        await wired.golf_players.insert_one({"tenant_id": "t", "id": pid, "name": f"Player {i}", "guest_id": guest})
        await wired.bookings.insert_one({"tenant_id": "t", "id": bid, "guest_id": guest, "status": "checked_in", "currency": "TRY"})
        await wired.folios.insert_one({"tenant_id": "t", "id": fid, "folio_type": "guest", "booking_id": bid,
                                       "status": "open", "currency": "TRY", "balance": 0})
        accounts.append(golf.PlayerAccount(player_id=pid, reservation_id=bid, folio_id=fid, cart_count=int(i == 0)))

    payload = golf.TeeBookingIn(course_id="course", tee_time="2026-10-26T07:10:00+03:00", lead_player="Player 0",
        party_size=4, cart_count=1, charge_to_room=True, request_id=uuid4(), payer_accounts=accounts)
    with pytest.raises(HTTPException) as price_error:
        await golf.create_booking(payload.model_copy(update={"expected_price": 400}), actor())
    assert price_error.value.status_code == 409
    payload.expected_price = 430
    booking = await golf.create_booking(payload, actor())
    assert booking["price"] == 430 and booking["tee_time"] == "2026-10-26T04:10:00+00:00"
    assert (await golf.create_booking(payload, actor()))["id"] == booking["id"]
    sheet = await golf.tee_sheet("course", "2026-10-26", actor())
    slot = next(slot for slot in sheet["slots"] if slot["tee_time"] == booking["tee_time"])
    assert slot["booked"] == 4 and len(slot["bookings"]) == 1

    await golf.change_booking_status(booking["id"], golf.GolfStatusUpdate(status="checked_in"), actor())
    await wired.folios.update_one({"id": "folio-3"}, {"$set": {"status": "closed"}})
    with pytest.raises(HTTPException) as exc:
        await golf.change_booking_status(booking["id"], golf.GolfStatusUpdate(status="completed"), actor())
    assert exc.value.status_code == 409
    assert await wired.folio_postings.count_documents({"reference": booking["id"]}) == 0
    assert await wired.folio_charges.count_documents({"charge_type": "golf"}) == 0
    assert (await wired.golf_tee_bookings.find_one({"id": booking["id"]}))["status"] == "checked_in"
    await wired.folios.update_one({"id": "folio-3"}, {"$set": {"status": "open"}})
    with pytest.raises(HTTPException, match="golf KDV tarifesi"):
        await golf.change_booking_status(booking["id"], golf.GolfStatusUpdate(status="completed"), actor())
    await wired.golf_tax_tariffs.insert_one({"tenant_id": "t", "course_id": "course", "id": "rates",
        "valid_from": "2026-01-01", "reference": "Separate test rates", "currency": "TRY", "green_vat_rate": "20", "cart_vat_rate": "10"})
    await golf.change_booking_status(booking["id"], golf.GolfStatusUpdate(status="completed"), actor())
    charge = await wired.folio_charges.find_one({"folio_id": "folio-0", "charge_category": "golf"})
    assert charge["vat_amount"] == 19.40 and charge["amount"] == 110.60 and charge["total"] == 130
    assert [line["vat"] for line in charge["golf_tax"]["lines"]] == [16.67, 2.73]
    assert await wired.folio_postings.count_documents({"reference": booking["id"]}) == 4
    pos = PosFnbServiceV2()
    pos._db = wired
    pos._enqueue_kot = AsyncMock()
    pos._broadcast_kitchen_queue = AsyncMock()
    await wired.pos_outlets.insert_one({"id":"proshop", "tenant_id":"t", "is_active":True})
    await wired.pos_menu_items.insert_one({"id":"balls", "tenant_id":"t", "outlet_id":"proshop", "item_name":"Golf balls",
                                         "unit_price":50, "tax_rate":0.1, "available":True, "category":"retail"})
    order = await pos.create_order(ctx(), "proshop", items=[{"item_id":"balls", "quantity":1}])
    assert order.ok, order
    oid = order.data["order_id"]
    from domains.pms.pos_fnb.checkout_benefits import quote_checkout

    order_doc = await wired.pos_orders.find_one({"id": oid})
    quote = await quote_checkout(wired, "t", order_doc, {"post_to_folio": True, "booking_id": "stay-1", "folio_id": "folio-1"})
    sale = await pos.close_order(ctx(), oid, payment_method="room_charge", post_to_folio=True, booking_id="stay-1",
                                 checkout_options={"quote_id": quote["quote_id"], "folio_id": "folio-1"})
    assert sale.ok, sale.code
    event = await wired.outbox_events.find_one({"entity_id": oid, "event_type": pos_folio_consumer.POS_CHARGE_POSTED})
    assert (await pos_folio_consumer.handle_ic_pos_event(event))[0]
    assert (await wired.folios.find_one({"id": "other-window"}))["balance"] == 0
    for i, total in enumerate((130, 155, 100, 100)):
        folio = await wired.folios.find_one({"id": f"folio-{i}"})
        assert folio["balance"] == total


async def test_stay_extension_preserves_closed_rate_and_claims_only_committed_nights(wired, monkeypatch):  # noqa: F811
    from uuid import uuid4

    from starlette.requests import Request

    from core import atomic_booking
    from modules.reservations import repository
    from modules.reservations.services import update_reservation_service as service

    for module in (atomic_booking, repository, service):
        monkeypatch.setattr(module, "db", wired)
    monkeypatch.setattr(service, "audit_log", AsyncMock())
    monkeypatch.setattr("domains.channel_manager.availability_auto_sync.sync_availability_after_booking", AsyncMock())
    monkeypatch.setattr("core.afsadakat_outbound.emit_event", AsyncMock())
    await wired.tenant_settings.update_one({"tenant_id": "t"}, {"$set": {"business_date": "2026-11-14"}})
    await wired.room_night_locks.create_index([("tenant_id", 1), ("room_id", 1), ("night_date", 1)], unique=True)
    await wired.bookings.insert_one({"tenant_id":"t", "id":"legacy-stay", "room_id":"R", "check_in":"2026-11-12",
        "check_out":"2026-11-14", "status":"checked_in", "total_amount":2000})
    await wired.folio_charges.insert_one({"tenant_id":"t", "booking_id":"legacy-stay", "charge_type":"room_charge",
        "charge_category":"room", "date":"2026-11-12", "total":1000})
    rates = [{"date": f"2026-11-{day}", "rate": 1000 if day < 14 else 300} for day in range(12, 19)]
    payload = {"check_out":"2026-11-19", "total_amount":3500, "stay_rates": rates}

    def request():
        return Request({"type": "http", "headers": [(b"idempotency-key", str(uuid4()).encode())]})

    ops = service.UpdateReservationService()
    user = actor()
    user.hotel_id = "t"
    with pytest.raises(HTTPException) as wrong:
        bad_rates = [{**r, "rate": 900 if i == 0 else r["rate"]} for i, r in enumerate(rates)]
        await ops.update("legacy-stay", {**payload, "total_amount":3400, "stay_rates":bad_rates}, user, request())
    assert wrong.value.status_code == 409, wrong.value.detail
    await wired.room_night_locks.insert_one({"tenant_id":"t", "room_id":"R", "night_date":"2026-11-18", "booking_id":"other"})
    with pytest.raises(HTTPException) as conflict:
        await ops.update("legacy-stay", payload, user, request())
    assert conflict.value.status_code == 409
    old = await wired.bookings.find_one({"id":"legacy-stay"})
    assert (old["check_out"], old["total_amount"]) == ("2026-11-14", 2000)
    assert not await wired.room_night_locks.count_documents({"booking_id":"legacy-stay"})
    assert not await wired.daily_rates.count_documents({"booking_id":"legacy-stay"})

    await wired.room_night_locks.delete_one({"booking_id":"other"})
    same_request = request()
    saved = await ops.update("legacy-stay", payload, user, same_request)
    replay = await ops.update("legacy-stay", payload, user, same_request)
    assert replay["check_out"] == saved["check_out"]
    assert (saved["check_out"][:10], saved["total_amount"]) == ("2026-11-19", 3500)
    stored = await wired.daily_rates.find({"booking_id":"legacy-stay"}, {"date":1,"rate":1,"_id":0}).sort("date",1).to_list(None)
    assert stored == rates
    assert await wired.room_night_locks.count_documents({"booking_id":"legacy-stay"}) == 7
    assert await wired.folio_charges.count_documents({"booking_id":"legacy-stay"}) == 1


@pytest.mark.asyncio
async def test_spa_dining_and_pos_share_a_calendar_and_identifiable_choices(services, monkeypatch):
    from domains.pms.pos_fnb.reservation_store import create, list_reservations
    from domains.pms.pos_fnb_router import reservations
    from routers import spa_dining_packages as packages

    monkeypatch.setattr(packages, "get_system_db", lambda: services)
    monkeypatch.setattr("domains.spa.router.get_system_db", lambda: services)
    monkeypatch.setattr(packages, "get_tenant_currency", AsyncMock(return_value=("TRY", "₺")))
    monkeypatch.setattr(reservations, "db", services)
    await services.pos_outlets.insert_many([
        {"tenant_id": "t", "id": "outlet", "outlet_name": "QA Teras"},
        {"tenant_id": "t", "id": "retired", "outlet_name": "Kapalı restoran", "status": "deleted"},
        {"tenant_id": "other", "id": "outlet", "outlet_name": "Foreign outlet"},
    ])
    await services.table_layouts.insert_many([
        {"tenant_id": "t", "id": "table", "outlet_id": "outlet", "table_number": "1", "status": "occupied"},
        {"tenant_id": "t", "id": "old", "outlet_id": "retired", "table_number": "1"},
    ])
    await services.spa_therapists.insert_one({"tenant_id": "t", "id": "therapist", "active": True})
    await services.spa_rooms.insert_one({"tenant_id": "t", "id": "spa-room", "active": True})
    resources = await packages.package_resources(actor())
    assert [(t["outlet_name"], t["table_number"]) for t in resources["tables"]] == [("QA Teras", "1")]
    guest = next(row for row in resources["stays"] if row["id"] == "b")
    assert guest["guest_name"] == "QA Synthetic" and guest["room_number"] == "101"

    operator = actor()
    day = "2026-12-03"
    pos = {"outlet_id": "outlet", "table_id": "table", "guest_name": "QA restaurant", "pax": 2, "res_date": day, "res_time": "14:45"}
    spa = packages.PackageBookingRequest(package_id="pkg_zen_dine", guest_name="QA spa", spa_therapist_id="therapist",
        spa_room_id="spa-room", dining_outlet_id="outlet", dining_table_number="1", starts_at=day + "T13:00:00+03:00")
    meal = await create(services, "t", "restaurant", **pos)
    with pytest.raises(HTTPException) as conflict:
        await packages.create_package_booking(spa, operator)
    assert conflict.value.status_code == 409
    assert not await services.spa_dining_package_bookings.count_documents({})
    await reservations.update_reservation_status(meal["id"], "cancelled", current_user=operator)
    sale = await packages.create_package_booking(spa, operator)
    calendar = await list_reservations(services, "t", "outlet", day)
    booked = next(row for row in calendar if row["id"] == sale["dining_reservation_id"])
    assert (booked["table_id"], booked["res_time"], booked["pax"]) == ("table", "14:30", 2)
    assert (await services.table_layouts.find_one({"id": "table"}))["status"] == "occupied"
    with pytest.raises(HTTPException) as conflict:
        await create(services, "t", "restaurant", **pos)
    assert conflict.value.status_code == 409
    assert (await create(services, "t", "restaurant", **{**pos, "res_time": "16:30"}))["status"] == "confirmed"

    await services.table_reservations.insert_one({"id": "legacy", "tenant_id": "t", "outlet_id": "outlet", "table_number": "1",
        "reservation_time": "2026-12-03T21:30:00Z", "guest_name": "QA legacy", "party_size": 2, "status": "confirmed"})
    tomorrow = await list_reservations(services, "t", "outlet", "2026-12-04")
    assert [(r["id"], r["res_time"]) for r in tomorrow] == [("legacy", "00:30")]
    await reservations.update_reservation_status("legacy", "cancelled", current_user=operator)
    overlap = {**pos, "res_date": "2026-12-04", "res_time": "14:55"}
    next_spa = spa.model_copy(update={"starts_at": "2026-12-04T13:00:00+03:00"})
    concurrent = await asyncio.gather(create(services, "t", "restaurant", **overlap),
        packages.create_package_booking(next_spa, operator), return_exceptions=True)
    assert sum(isinstance(result, dict) for result in concurrent) == 1
    assert sum(isinstance(result, HTTPException) and result.status_code == 409 for result in concurrent) == 1


@pytest.mark.parametrize("case", ["matched", "voided", "partial", "other-folio", "other-service", "duplicate", "in-stay", "shorten"])
async def test_forward_stay_extension_respects_settled_prearrival_room_comp(wired, monkeypatch, case):  # noqa: F811
    from core import atomic_booking
    from modules.reservations.services.stay_rate_update import update_priced_stay

    monkeypatch.setattr(atomic_booking, "db", wired)
    scope = {"tenant_id": "t", "booking_id": "comp-stay", "folio_id": "comp-folio"}
    stay = {"tenant_id": "t", "id": "comp-stay", "room_id": "104", "currency": "TRY", "check_in": "2026-11-13",
            "check_out": "2026-11-16", "status": "checked_in", "total_amount": 0, "is_complimentary": True}
    await wired.bookings.insert_one(dict(stay))
    await wired.tenant_settings.update_one({"tenant_id": "t"}, {"$set": {"business_date": "2026-11-16"}})
    item = {**scope, "id": "historical", "date": "2026-11-14" if case == "in-stay" else "2026-11-10",
            "total": 100, "currency": "TRY", "charge_category": "room", "charge_type": "room_charge"}
    comp = {**scope, "id": "c", "charge_ids": ["historical"], "payment_id": "payment", "currency": "TRY",
            "status": "applied", "kind": "room_comp", "amount_minor": 10000, "allocated_charge_minor": {"historical": 10000}}
    payment = {**scope, "id": "payment", "charge_ids": ["historical"], "concession_id": "c", "currency": "TRY",
               "amount": 100, "method": "discount", "payment_type": "comp_adjustment", "status": "paid"}
    if case == "voided":
        payment["voided"] = True
    if case == "partial":
        payment["amount"] = 99
    if case == "other-folio":
        comp["folio_id"] = "different"
    if case == "other-service":
        comp["charge_ids"] = ["dining"]
    if case == "duplicate":
        await wired.payments.insert_one({**payment, "id": "second"})
    await wired.folio_charges.insert_one(dict(item))
    await wired.payments.insert_one(dict(payment))
    await wired.billing_concessions.insert_one(dict(comp))
    end = 15 if case == "shorten" else 17
    rates = [{"date": f"2026-11-{i}", "rate": 0} for i in range(13, end)]
    update = {"check_out": f"2026-11-{end}", "total_amount": 0}
    if case == "matched":
        await update_priced_stay(wired, stay, update, rates, "tester")
    else:
        with pytest.raises(HTTPException) as exc:
            await update_priced_stay(wired, stay, update, rates, "tester")
        assert exc.value.status_code == 409
    saved = await wired.bookings.find_one({"tenant_id": "t", "id": "comp-stay"})
    assert saved["check_out"] == ("2026-11-17" if case == "matched" else "2026-11-16")
    for collection, row in ((wired.folio_charges, item), (wired.payments, payment), (wired.billing_concessions, comp)):
        assert await collection.find_one({"tenant_id": "t", "id": row["id"]}, {"_id": 0}) == row


@pytest.mark.parametrize("busy", ["court", "coach"])
async def test_tennis_series_all_dates_both_resources_atomic_and_replayable(services, busy):
    from core.scheduled_guest_services import day_bookings

    await services.activities.update_one({"id": "a"}, {"$set": {"type": "tennis", "capacity": 4}})
    for rid, kind in [("court", "venue"), ("coach", "instructor")]:
        await services.activity_resources.insert_one({
            "tenant_id": "t", "id": rid, "name": rid, "active": True, "kind": kind,
            "activity_types": ["tennis"], "capacity": 4,
        })
    body = activity.TennisSeriesCreate(activity_id="a", resource_id="court", instructor_id="coach",
        guest_id="g", starts_at="2026-12-07T11:00:00+03:00", weeks=3, request_id="tennis-series-123")

    def single(start):
        return activity.ActivityBookingCreate(activity_id="a", resource_id=busy, guest_id="g", starts_at=start)

    prior = await activity.create_booking(single("2026-12-14T11:30:00+03:00"), actor())
    with pytest.raises(HTTPException) as conflict:
        await activity.reserve_tennis_series(body, actor())
    assert conflict.value.status_code == 409
    assert await services.activity_bookings.count_documents({"series_id": {"$exists": True}}) == 0
    await activity.cancel_booking(prior["id"], actor())
    series, replay = await asyncio.gather(*(activity.reserve_tennis_series(body, actor()) for _ in range(2)))
    assert series == replay and len(set(series["booking_ids"])) == 3
    for index, day in enumerate(["07", "14", "21"]):
        for rid in ["coach", "court"]:
            rows = await day_bookings(services, "activity", "t", f"2026-12-{day}", rid)
            lessons = [row for row in rows if row["status"] == "booked"]
            assert [(row["id"], row["starts_at"]) for row in lessons] == [
                (series["booking_ids"][index], f"2026-12-{day}T11:00:00+03:00")]
    with pytest.raises(HTTPException) as conflict:
        await activity.create_booking(single("2026-12-21T11:30:00+03:00"), actor())
    assert conflict.value.status_code == 409
    await activity.create_booking(single("2026-12-21T12:00:00+03:00"), actor())

    move = activity.TennisSeriesPostponement(booking_id=series["booking_ids"][0],
        expected_start=body.starts_at, days=1, reason="Yağmur", request_id="rain-series-001")
    blocker = await activity.create_booking(single("2026-12-15T11:30:00+03:00"), actor())
    with pytest.raises(HTTPException) as conflict:
        await activity.postpone_series(series["series_id"], move, actor())
    assert conflict.value.status_code == 409
    assert not await services.activity_bookings.count_documents({"series_id": series["series_id"], "starts_at": {"$regex": "2026-12-08"}})
    await activity.cancel_booking(blocker["id"], actor())
    changed, replay = await asyncio.gather(*(activity.postpone_series(series["series_id"], move, actor()) for _ in range(2)))
    assert changed == replay
    for old, new, lesson_id in zip(["07", "14", "21"], ["08", "15", "22"], series["booking_ids"], strict=True):
        for rid in ("court", "coach"):
            old_rows = await day_bookings(services, "activity", "t", f"2026-12-{old}", rid)
            assert lesson_id not in {r["id"] for r in old_rows}
            new_rows = await day_bookings(services, "activity", "t", f"2026-12-{new}", rid)
            lesson = next(r for r in new_rows if r["id"] == lesson_id)
            assert lesson["starts_at"] == f"2026-12-{new}T11:00:00+03:00"
            assert lesson["ends_at"] == f"2026-12-{new}T12:00:00+03:00"
    with pytest.raises(HTTPException) as stale:
        await activity.postpone_series(series["series_id"], move.model_copy(update={"request_id": "rain-series-002"}), actor())
    assert stale.value.status_code == 409
