"""Real replica regressions for the reservation-card room-change button."""
import asyncio
from uuid import uuid4

import pytest

from tests.test_frontdesk_acceptance_replica import frontdesk_acceptance as frontdesk_acceptance

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
async def wire_chain(acceptance, monkeypatch):
    from core import audit_chain, utils
    monkeypatch.setattr(audit_chain, "_system_db", lambda: acceptance.db)
    monkeypatch.setattr(utils, "db", acceptance.db)


async def target(a, **fields):
    await a.db.rooms.insert_one({"tenant_id": "qa", "id": "target", "room_number": "QA105",
                                "status": "available", "capacity": 2, **fields})
    await a.db.room_night_locks.create_index([("tenant_id", 1), ("room_id", 1), ("night_date", 1)], unique=True)


async def move(a, **fields):
    return await a.api.post("/api/pms/reservations/synthetic-stay/room-change", json={
        "new_room_id": "target", "reason": "Yerel QA oda değişimi", "extra_charge": 10, **fields})


@pytest.mark.parametrize("status", ["occupied", "dirty", "cleaning", "out_of_order", "out_of_service", "maintenance"])
async def test_unready_target_rejected_without_any_partial_mutation(acceptance, status):
    a = acceptance
    await target(a, status=status, current_booking_id="other" if status == "occupied" else None)
    before = await a.db.bookings.find_one({"id": "synthetic-stay"})
    response = await move(a)
    assert response.status_code == 409, response.text
    assert await a.db.bookings.find_one({"id": "synthetic-stay"}) == before
    assert await a.db.room_move_history.count_documents({}) == 0
    assert await a.db.folio_charges.count_documents({}) == 1


async def test_same_room_does_not_charge_or_dirty_current_room(acceptance):
    response = await move(acceptance, new_room_id="synthetic-room")
    assert response.status_code == 409, response.text
    assert await acceptance.db.folio_charges.count_documents({}) == 1


async def test_available_but_future_booked_target_rejected(acceptance):
    a = acceptance
    await target(a)
    await a.db.bookings.insert_one({"tenant_id": "qa", "id": "future", "room_id": "target",
        "status": "confirmed", "check_in": "2026-10-25T14:00:00Z", "check_out": "2026-10-28T12:00:00Z"})
    response = await move(a)
    assert response.status_code == 409, response.text
    assert (await a.db.bookings.find_one({"id": "synthetic-stay"}))["room_id"] == "synthetic-room"


async def test_pending_assignment_never_occupies_or_dirties_physical_rooms(acceptance):
    a = acceptance
    await target(a)
    await a.db.bookings.update_one({"id": "synthetic-stay"}, {"$set": {"status": "confirmed", "check_in": "2026-10-27", "check_out": "2026-10-29"}})
    await a.db.rooms.update_one({"id": "synthetic-room"}, {"$set": {"status": "available", "current_booking_id": None}})
    response = await move(a, extra_charge=0)
    assert response.status_code == 200, response.text
    assert (await a.db.rooms.find_one({"id": "target"}))["status"] == "available"
    assert (await a.db.rooms.find_one({"id": "synthetic-room"}))["status"] == "available"


async def test_late_failure_rolls_back_room_booking_locks_and_fee(acceptance, monkeypatch):
    a = acceptance
    await target(a)
    before = await a.db.bookings.find_one({"id": "synthetic-stay"})
    original = a.db.room_move_history.insert_one
    # Fail a durable history write after the physical assignment has started.
    async def fail_history(self, *args, **kwargs):
        if self.name == "room_move_history":
            raise RuntimeError("QA history write unavailable")
        return await original.__func__(self, *args, **kwargs)
    monkeypatch.setattr(type(a.db.room_move_history), "insert_one", fail_history)
    with pytest.raises(RuntimeError, match="history write unavailable"):
        await move(a)
    assert await a.db.bookings.find_one({"id": "synthetic-stay"}) == before
    assert (await a.db.rooms.find_one({"id": "target"}))["status"] == "available"
    assert await a.db.folio_charges.count_documents({}) == 1
    assert await a.db.room_night_locks.count_documents({}) == 0


async def test_success_moves_all_nights_and_preserves_fee_currency_and_sealed_audit(acceptance):
    a = acceptance
    await target(a)
    response = await move(a)
    assert response.status_code == 200, response.text
    assert (await a.db.rooms.find_one({"id": "synthetic-room"}))["status"] == "dirty"
    assert (await a.db.rooms.find_one({"id": "target"}))["current_booking_id"] == "synthetic-stay"
    assert await a.db.room_night_locks.count_documents({"room_id": "target", "booking_id": "synthetic-stay"}) == 5
    fee = await a.db.folio_charges.find_one({"charge_type": "room_upgrade"})
    assert (fee["total"], fee["currency"], fee["business_date"]) == (10, "USD", "2026-10-26")
    audit = await a.db.audit_logs.find_one({"action": "room_changed"})
    assert audit["record_hash"] and audit["metadata"]["reason"] == "Yerel QA oda değişimi"


async def test_paid_upgrade_remains_additive_through_payment_and_checkout(acceptance):
    a = acceptance
    await target(a, room_type="Suite")
    await a.db.bookings.update_one({"id": "synthetic-stay"}, {"$set": {
        "total_amount": 6600, "currency": "TRY", "check_in": "2026-10-23", "check_out": "2026-10-26"}})
    await a.db.folios.update_one({"id": "synthetic-folio"}, {"$set": {"currency": "TRY", "balance": 0}})
    await a.db.folio_charges.delete_many({"booking_id": "synthetic-stay"})
    response = await move(a, extra_charge=2400)
    assert response.status_code == 200, response.text
    detail = await a.api.get("/api/pms/reservations/synthetic-stay/full-detail")
    assert detail.status_code == 200, detail.text
    summary = detail.json()["summary"]
    assert summary["gross_total"] == summary["reservation_total_due"] == 9000
    assert summary["unposted_room_amount"] == 6600
    assert summary["additional_charge_total"] == 2400
    assert summary["pricing_reconciliation_required"] is False
    rejected = await a.api.post("/api/frontdesk/checkout/synthetic-stay")
    assert rejected.status_code == 402, rejected.text
    assert await a.db.folio_charges.count_documents({"charge_type": "room_charge"}) == 0
    payment = await a.api.post("/api/frontdesk/folio/synthetic-stay/payment", json={
        "amount": 9000, "currency": "TRY", "method": "card", "payment_type": "final",
        "reference": "LOCAL-UPGRADE-NO-PSP"}, headers={"Idempotency-Key": "upgrade-final"})
    assert payment.status_code == 200, payment.text
    checkout = await a.api.post("/api/frontdesk/checkout/synthetic-stay")
    assert checkout.status_code == 200, checkout.text
    assert checkout.json()["total_balance"] == 0
    charges = await a.db.folio_charges.find({"booking_id": "synthetic-stay", "voided": False}).to_list(None)
    assert sum(row["total"] for row in charges) == 9000
    assert sum(row["total"] for row in charges if row["charge_type"] == "room_charge") == 6600
    assert sum(row["total"] for row in charges if row["charge_type"] == "room_upgrade") == 2400
    assert (await a.db.bookings.find_one({"id": "synthetic-stay"}))["total_amount"] == 6600


async def test_two_guests_cannot_concurrently_claim_same_target(acceptance):
    a = acceptance
    await target(a)
    second = await a.db.bookings.find_one({"id": "synthetic-stay"}, {"_id": 0})
    second.update(id="second", room_id="second-room", room_number="QA106")
    await a.db.bookings.insert_one(second)
    await a.db.rooms.insert_one({"id": "second-room", "tenant_id": "qa", "status": "occupied", "current_booking_id": "second"})
    responses = await asyncio.gather(move(a), a.api.post("/api/pms/reservations/second/room-change", json={
        "new_room_id": "target", "reason": "Yerel ikinci misafir testi", "extra_charge": 0}))
    assert sorted(r.status_code for r in responses) == [200, 409], [r.text for r in responses]
    assert await a.db.bookings.count_documents({"room_id": "target"}) == 1
    assert await a.db.room_move_history.count_documents({}) == 1


async def test_split_partial_cash_deposit_refund_and_room_move_on_same_stay(acceptance, monkeypatch):
    from domains.pms import folio_window_router as windows
    from shared_kernel import audit_helper
    from tests.test_frontdesk_acceptance_replica import add_fee

    a = acceptance
    tenant = {"tenant_id": "qa"}
    booking_url = "/api/pms/reservations/synthetic-stay"
    a.user.role = "front_desk"
    a.user.granted_permissions = ["transfer_folio", "view_financial_reports"]
    for collection in (a.db.bookings, a.db.folios, a.db.folio_charges):
        await collection.update_many(tenant, {"$set": {"currency": "TRY"}})
    await a.db.cashier_shifts.insert_one({
        **tenant, "id": "qa-open", "status": "open", "business_date": "2026-10-26",
        "transactions": [], "cash_in": 0, "cash_out": 0,
    })
    await a.db.companies.insert_one({**tenant, "id": "qa-company", "name": "QA Şirketi"})
    monkeypatch.setattr("core.database.client", a.db.client)
    monkeypatch.setattr(audit_helper, "db", a.db)
    monkeypatch.setattr(windows, "db", a.db)
    monkeypatch.setattr(windows, "_INDEX_DONE", False)
    a.app.include_router(windows.router)
    await target(a)

    extra = await add_fee(a, category="laundry", description="QA çamaşırhane", input_currency="TRY", amount=50, quantity=2)
    assert extra.status_code == 200, extra.text
    company = await a.api.post("/api/folio-windows", json={
        "booking_id": "synthetic-stay", "payor_type": "company", "payor_id": "qa-company",
    })
    assert company.status_code in (200, 201), company.text
    company_folio = company.json()["folio_id"]
    charge_id = extra.json()["charge"]["id"]
    split = await a.api.post(booking_url + "/split-charge", headers={"Idempotency-Key": "demo-allocation"}, json={
        "charge_id": charge_id, "split_amount": 80, "target_folio_id": company_folio, "reason": "Şirket payı",
    })
    assert split.status_code == 200, split.text
    left = await a.db.extra_charges.find_one({"id": charge_id})
    right = await a.db.folio_charges.find_one({"id": split.json()["new_charge"]["id"]})
    for line, gross, net, vat in ((left, 20, 16.67, 3.33), (right, 80, 66.66, 13.34)):
        assert (line["total"], line["net_amount"], line["vat_amount"], line["tax_amount"]) == (gross, net, vat, 0)
        assert line["tax_snapshot"] == {**extra.json()["charge"]["tax_snapshot"], "gross": gross, "net": net, "vat": vat}
        assert line["entered_total"] == line["entered_amount"] == gross
    assert (left["amount"], right["amount"]) == (20, 66.66)

    async def balances():
        response = await a.api.get("/api/folio-windows/booking/synthetic-stay")
        assert response.status_code == 200, response.text
        return {w["folio_id"]: w["balance"] for w in response.json()}

    assert await balances() == {"synthetic-folio": 580, company_folio: 80}
    assert (await a.db.folios.find_one({"id": "synthetic-folio"}))["balance"] == 580
    pay = await a.api.post(booking_url + "/record-payment", json={
        "amount": 30, "currency": "TRY", "received_currency": "TRY", "method": "cash", "payment_type": "interim",
        "folio_id": company_folio, "reference": "QA-INTERIM",
    })
    assert pay.status_code == 200, pay.text
    assert pay.json()["payment"]["folio_id"] == company_folio
    assert await balances() == {"synthetic-folio": 580, company_folio: 50}
    moved = await move(a, extra_charge=0, transfer_folio=True)
    assert moved.status_code == 200, moved.text
    assert (await a.db.bookings.find_one({"id": "synthetic-stay"}))["room_id"] == "target"
    assert await balances() == {"synthetic-folio": 580, company_folio: 50}
    assert await a.db.room_move_history.count_documents({**tenant, "booking_id": "synthetic-stay"}) == 1
    shift = await a.db.cashier_shifts.find_one({"id": "qa-open"})
    assert shift["cash_in"] == 30 and len(shift["transactions"]) == 1

    deposit = await a.api.post(booking_url + "/record-deposit", json={
        "request_id": str(uuid4()), "amount": 20, "method": "cash", "folio_id": company_folio,
        "reference": "QA ön ödeme",
    })
    assert deposit.status_code == 200, deposit.text
    assert await balances() == {"synthetic-folio": 580, company_folio: 30}
    refund_request = {
        "request_id": str(uuid4()), "deposit_id": deposit.json()["deposit"]["id"],
        "refund_amount": 10, "refund_method": "cash", "reason": "QA kısmi iade",
    }
    refund = await a.api.post(booking_url + "/refund-deposit", json=refund_request)
    assert refund.status_code == 200, refund.text
    assert refund.json()["payment"]["folio_id"] == company_folio
    replay = await a.api.post(booking_url + "/refund-deposit", json=refund_request)
    assert replay.status_code == 200 and replay.json()["payment"]["id"] == refund.json()["payment"]["id"]
    assert await balances() == {"synthetic-folio": 580, company_folio: 40}
    booking = await a.db.bookings.find_one({**tenant, "id": "synthetic-stay"})
    assert (booking["room_id"], booking["paid_amount"], booking["balance"]) == ("target", 40, 620)
    shift = await a.db.cashier_shifts.find_one({"id": "qa-open"})
    assert (shift["cash_in"], shift["cash_out"], len(shift["transactions"])) == (50, 10, 3)
