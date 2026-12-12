"""Group departures leave unmatched payer accounts in-house, with exact reasons."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from core import atomic_checkin_checkout
from routers import reservation_detail
from tests.test_pos_final_consistency_replica import db  # noqa: F401


@pytest_asyncio.fixture
async def departure_db(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(atomic_checkin_checkout, "db", db)
    monkeypatch.setattr(atomic_checkin_checkout, "client", db.client)
    monkeypatch.setattr(atomic_checkin_checkout, "audit_log", AsyncMock())
    monkeypatch.setattr(reservation_detail, "db", db)
    monkeypatch.setattr("routers.webhook_retry_service.schedule_emit_reservation_updated", lambda *_: None)
    monkeypatch.setattr("core.kbs_auto_enqueue.auto_enqueue_kbs", AsyncMock(return_value=False))
    monkeypatch.setattr("core.afsadakat_outbound.emit_event", AsyncMock())
    await db.tenant_settings.update_one({"tenant_id": "t"}, {"$set": {"business_date": "2026-10-18"}})
    await db.group_bookings.insert_one({"tenant_id": "t", "id": "g", "booking_ids": ["split", "clear", "unposted"]})
    await db.bookings.insert_many([
        {"tenant_id": "t", "id": bid, "status": "checked_in", "check_in": "2026-10-16",
         "check_out": "2026-10-18", "currency": "TRY", "total_amount": total, "folio_id": f"{bid}-guest"}
        for bid, total in [("split", 100), ("clear", 0), ("unposted", 240)]
    ])
    await db.folios.insert_many([
        {"tenant_id": "t", "booking_id": bid, "id": f"{bid}-guest", "folio_number": f"{bid}-guest",
         "status": "open", "currency": "TRY", "payor_type": "guest", "folio_type": "guest"}
        for bid in ["split", "clear", "unposted"]
    ] + [{"tenant_id": "t", "booking_id": "split", "id": "split-company", "folio_number": "F-SIRKET",
          "status": "open", "currency": "TRY", "payor_type": "company"}])
    await db.folio_charges.insert_one({"tenant_id": "t", "booking_id": "split", "folio_id": "split-company",
        "id": "stay", "charge_type": "room_charge", "charge_category": "room", "currency": "TRY", "total": 100, "voided": False})
    await db.payments.insert_one({"tenant_id": "t", "booking_id": "split", "folio_id": "split-guest",
        "id": "cash", "currency": "TRY", "method": "cash", "status": "completed", "amount": 100, "voided": False})
    yield db


@pytest.mark.asyncio
async def test_group_checkout_guards_each_payer_rolls_back_pending_charge_and_resumes(departure_db):
    actor = SimpleNamespace(tenant_id="t", role="admin", id="operator", name="Operator")
    database = departure_db
    first = await reservation_detail.group_check_out_all("g", actor, None)
    assert first["checked_out_count"] == 1
    assert first["already_checked_out_count"] == 0
    failures = {entry["booking_id"]: entry for entry in first["errors"]}
    assert {item["balance"] for item in failures["split"]["folios"]} == {-100, 100}
    assert failures["unposted"]["folios"][0]["balance"] == 240
    assert await database.folio_charges.count_documents({"booking_id": "unposted"}) == 0
    assert await database.bookings.count_documents({"status": "checked_in"}) == 2

    await database.payments.update_one({"id": "cash"}, {"$set": {"folio_id": "split-company"}})
    await database.payments.insert_one({"tenant_id": "t", "booking_id": "unposted", "folio_id": "unposted-guest",
        "id": "later", "currency": "TRY", "method": "cash", "status": "completed", "amount": 240, "voided": False})
    second = await reservation_detail.group_check_out_all("g", actor, None)
    assert (second["checked_out_count"], second["already_checked_out_count"], second["errors"]) == (2, 1, [])
    assert await database.folio_charges.count_documents({"booking_id": "unposted", "total": 240}) == 1
    assert await database.folios.count_documents({"status": "closed", "balance": 0}) == 4
    assert await database.outbox_events.count_documents({"event_type": "guest.checked_out.v1"}) == 3
