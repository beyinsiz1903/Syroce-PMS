"""Mixed-tender folio, cashier and retry state must commit together."""
import asyncio

import pytest
import pytest_asyncio
from fastapi import HTTPException

from core.security import get_current_user
from domains.pms import cashier_router
from modules.pms_core import split_folio_collection
from routers.finance import cashiering, folio
from tests.test_frontdesk_acceptance_replica import frontdesk_acceptance  # noqa: F401

PAYMENTS = [
    {"method": "cash", "amount": 20.11, "received_to_try_rate": 40},
    {"method": "card", "amount": 30.10, "reference": "QA-CARD-1", "received_to_try_rate": 40},
    {"method": "bank_transfer", "amount": 10.04, "reference": "QA-BANK-1", "received_to_try_rate": 40},
]
URL = "/api/folio/synthetic-folio/split-payment"


@pytest_asyncio.fixture
async def cash_desk(acceptance, monkeypatch):
    desk = acceptance
    monkeypatch.setattr(folio, "db", desk.db)
    monkeypatch.setattr(cashier_router, "db", desk.db)
    monkeypatch.setattr(cashiering, "db", desk.db)
    desk.app.dependency_overrides[get_current_user] = lambda: desk.user

    async def authenticated(_credentials):
        return desk.user

    monkeypatch.setattr(cashiering, "get_current_user", authenticated)
    desk.app.include_router(folio.router, prefix="/api")
    desk.app.include_router(cashiering.router, prefix="/api")
    desk.app.include_router(cashier_router.router)
    await desk.db.cashier_shifts.insert_one({"tenant_id": "qa", "id": "open-shift", "status": "open",
        "business_date": "2026-10-26", "opening_amount": 0, "cash_in": 0, "cash_out": 0, "transactions": []})
    return desk


async def submit(desk, key="qa-tender", payments=None):
    return await desk.api.post(URL, headers={"Idempotency-Key": key},
        json={"currency": "USD", "payments": PAYMENTS if payments is None else payments})


@pytest.mark.asyncio
async def test_split_updates_only_selected_folio_and_exact_drawer_amount_once(cash_desk):
    desk = cash_desk
    await desk.db.bookings.update_one({"id": "synthetic-stay"}, {"$set": {"paid_amount": None}})
    await desk.db.folios.insert_one({"tenant_id": "qa", "id": "company", "folio_type": "company",
        "currency": "USD", "booking_id": "synthetic-stay", "status": "open", "balance": 170})
    created = await submit(desk)
    assert created.status_code == 200, created.text
    receipt = created.json()
    assert (receipt["total_amount"], receipt["balance"], receipt["payments_processed"]) == (60.25, 499.75, 3)
    replay = await submit(desk)
    assert replay.json() == {**receipt, "replayed": True}
    mismatched = await submit(desk, payments=[*PAYMENTS[:2], {**PAYMENTS[2], "amount": 10}])
    assert mismatched.status_code == 409, mismatched.text
    assert await desk.db.payments.count_documents({}) == 3
    shift = await desk.db.cashier_shifts.find_one({"id": "open-shift"})
    assert shift["cash_in"] == 804.4
    assert {row["method"]: row["amount"] for row in shift["transactions"]} == {
        "cash": 804.4, "card": 1204, "bank_transfer": 401.6,
    }
    assert {row["ref_id"] for row in shift["transactions"]} == set(receipt["payment_ids"])
    assert (await desk.db.folios.find_one({"id": "company"}))["balance"] == 170
    booking = await desk.db.bookings.find_one({"id": "synthetic-stay"})
    assert booking["collected_amount"] == booking["paid_amount"] == 60.25
    assert (await desk.db.reservation_activity_log.find_one({"action": "payment_recorded"}))["actor"] == desk.user.name
    closed = await desk.api.post("/api/cashier/close-shift", json={"counted_amount": 804.4, "expected_amount": 804.4})
    assert closed.status_code == 200, closed.text
    assert (closed.json()["difference"], closed.json()["expected_amount"]) == (0, 804.4)
    assert (await submit(desk)).json()["replayed"]


@pytest.mark.asyncio
async def test_batch_failure_rolls_back_receipts_and_cashier_and_allows_same_key_retry(cash_desk, monkeypatch):
    desk = cash_desk
    original = split_folio_collection.record_split_cash_transactions

    async def fail_after_write(*args, **kwargs):
        await original(*args, **kwargs)
        raise HTTPException(409, "Synthetic cashier journal failure")

    with monkeypatch.context() as changes:
        changes.setattr(split_folio_collection, "record_split_cash_transactions", fail_after_write)
        assert (await submit(desk)).status_code == 409
    assert await desk.db.payments.count_documents({}) == 0
    assert await desk.db.folio_split_collections.count_documents({}) == 0
    assert (await desk.db.cashier_shifts.find_one({}))["transactions"] == []
    assert (await desk.db.folios.find_one({}))["balance"] == 560
    assert (await submit(desk)).status_code == 200


@pytest.mark.asyncio
async def test_split_keeps_each_cash_tender_and_counts_only_cash_in_the_drawer(cash_desk):
    desk = cash_desk
    payments = [PAYMENTS[0], PAYMENTS[1], {**PAYMENTS[0], "amount": 1.23}, PAYMENTS[2]]
    result = await submit(desk, payments=payments)
    assert result.status_code == 200, result.text
    receipt = result.json()
    assert receipt["payments_processed"] == 4
    shift = await desk.db.cashier_shifts.find_one({"id": "open-shift"})
    assert shift["cash_in"] == 853.60
    assert [row["ref_id"] for row in shift["transactions"]] == receipt["payment_ids"]
    assert [row["method"] for row in shift["transactions"]] == ["cash", "card", "cash", "bank_transfer"]
    assert all(row["business_date"] == "2026-10-26" for row in shift["transactions"])


@pytest.mark.asyncio
async def test_two_intents_cannot_both_settle_the_same_balance(cash_desk):
    desk = cash_desk
    # Existing group/deposit operations provision this shared reservation lock index in production.
    await desk.db.reservation_financial_locks.create_index(
        [("tenant_id", 1), ("kind", 1), ("resource_id", 1)], unique=True)
    payments = [{**PAYMENTS[0], "amount": 200}, {**PAYMENTS[1], "amount": 360}]
    first, second = await asyncio.gather(submit(desk, "intent-one", payments), submit(desk, "intent-two", payments))
    assert sorted((first.status_code, second.status_code)) == [200, 409]
    assert await desk.db.payments.count_documents({}) == 2
    assert (await desk.db.bookings.find_one({}))["payment_status"] == "paid"
    assert (await desk.db.folios.find_one({}))["balance"] == 0


@pytest.mark.asyncio
async def test_stale_shift_and_folio_from_other_property_leave_no_receipts(cash_desk):
    desk = cash_desk
    await desk.db.cashier_shifts.update_one({}, {"$set": {"business_date": "2026-10-25"}})
    assert (await submit(desk)).status_code == 409
    desk.user.tenant_id = "different-hotel"
    assert (await submit(desk)).status_code == 404
    assert await desk.db.payments.count_documents({}) == 0


@pytest.mark.asyncio
async def test_legacy_payload_clears_the_open_folio_and_uses_the_same_transaction(cash_desk):
    desk = cash_desk
    payments = [
        {"payment_method": "cash", "amount": 220, "received_to_try_rate": 40},
        {"payment_method": "credit_card", "amount": 340, "received_to_try_rate": 40},
    ]
    legacy_url = "/api/cashiering/split-payment?booking_id=synthetic-stay"
    headers = {"Authorization": "Bearer local-test", "Idempotency-Key": "legacy-collection"}
    result = await desk.api.post(legacy_url, json=payments, headers=headers)
    assert result.status_code == 200, result.text
    assert result.json()["payments_processed"] == 2
    assert (await desk.api.post(legacy_url, json=payments, headers=headers)).json()["replayed"]
    assert await desk.db.payments.count_documents({"folio_id": "synthetic-folio"}) == 2
