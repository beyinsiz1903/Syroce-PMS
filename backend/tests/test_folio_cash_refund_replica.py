"""Local cash refunds preserve the original receipt, drawer and booking state."""
import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from core import audit_chain
from domains.pms import cashier_service
from routers.finance import folio
from tests.test_pos_final_consistency_replica import db  # noqa: F401, F811

OPERATOR = SimpleNamespace(id="operator", tenant_id="t", role="admin", name="QA Operator", email="qa@example.invalid")


async def seed(db, monkeypatch):  # noqa: F811
    for module in (folio, cashier_service):
        monkeypatch.setattr(module, "db", db)
    monkeypatch.setattr(folio, "client", db.client)
    monkeypatch.setattr(audit_chain, "_system_db", lambda: db)
    await db.bookings.insert_one({"id": "b", "tenant_id": "t", "currency": "TRY", "paid_amount": 100, "total_amount": 150})
    await db.folios.insert_one({"id": "f", "tenant_id": "t", "booking_id": "b", "status": "open", "currency": "TRY",
                               "folio_type": "guest", "balance": 50})
    await db.folio_charges.insert_one({"id": "room", "tenant_id": "t", "folio_id": "f", "amount": 150, "total": 150,
                                       "currency": "TRY"})
    await db.payments.insert_one({"id": "p", "tenant_id": "t", "booking_id": "b", "folio_id": "f",
                                  "amount": 100, "method": "cash", "currency": "TRY", "processed_at": "2026-10-18T10:00:00Z",
                                  "business_date": "2026-10-18"})
    await db.cashier_shifts.insert_one({"_id": "shift", "tenant_id": "t", "status": "open", "opening_amount": 100,
                                       "business_date": "2026-10-18", "opened_at": datetime.now(UTC).isoformat(),
                                       "cash_in": 0, "cash_out": 0, "transactions": []})


@pytest.mark.asyncio
async def test_cash_refund_retry_caps_amount_and_balances_the_open_shift(db, monkeypatch):  # noqa: F811
    await seed(db, monkeypatch)
    payload = folio.CashFolioRefund(amount_minor=3025, reason="Kısmi nakit iade", request_id=uuid4())
    results = await asyncio.gather(*(folio.refund_cash_payment("f", "p", payload, OPERATOR, None) for _ in range(2)))
    assert results[0] == results[1] and results[0]["new_balance"] == 80.25
    receipt = await db.payments.find_one({"id": "p"})
    assert receipt["amount"] == 100 and not receipt.get("voided") and receipt["local_refunded_minor"] == 3025
    refund = await db.payments.find_one({"id": results[0]["refund_id"]})
    assert refund["original_payment_id"] == "p" and refund["amount"] == -30.25 and refund["business_date"] == "2026-10-18"
    assert (await db.bookings.find_one({"id": "b"}))["paid_amount"] == 69.75
    assert await cashier_service.reconcile_open_shift_payments("t") == 0
    shift = await db.cashier_shifts.find_one({"_id": "shift"})
    assert len(shift["transactions"]) == 1 and shift["cash_out"] == 30.25 and shift["cash_in"] == 0
    audit = await db.audit_logs.find_one({"entity_id": refund["id"]})
    assert audit["actor_id"] == OPERATOR.id and audit["after_value"]["cashier_transaction_id"] == shift["transactions"][0]["id"]

    with pytest.raises(HTTPException) as exhausted:
        await folio.refund_cash_payment("f", "p", payload.model_copy(
            update={"amount_minor": 6976, "request_id": uuid4()}), OPERATOR, None)
    assert exhausted.value.status_code == 409
    with pytest.raises(HTTPException) as legacy_void:
        await folio.void_payment("f", "p", {"reason": "Tam iade"}, OPERATOR)
    assert legacy_void.value.status_code == 409

    final = await folio.refund_cash_payment(
        "f", "p", payload.model_copy(update={"amount_minor": 6975, "request_id": uuid4()}), OPERATOR, None,
    )
    assert final["new_balance"] == 150
    assert (await db.cashier_shifts.find_one({"_id": "shift"}))["cash_out"] == 100


@pytest.mark.asyncio
async def test_cash_refund_rolls_back_and_requires_the_correct_tenant_and_shift(db, monkeypatch):  # noqa: F811
    await seed(db, monkeypatch)
    request = folio.CashFolioRefund(amount_minor=1500, reason="Nakit iade", request_id=uuid4())
    other = SimpleNamespace(**{**vars(OPERATOR), "tenant_id": "other"})
    with pytest.raises(HTTPException) as foreign:
        await folio.refund_cash_payment("f", "p", request, other, None)
    assert foreign.value.status_code == 404
    await db.cashier_shifts.update_one({"_id": "shift"}, {"$set": {"status": "closed"}})
    with pytest.raises(HTTPException) as closed:
        await folio.refund_cash_payment("f", "p", request, OPERATOR, None)
    assert closed.value.status_code == 409

    await db.cashier_shifts.update_one({"_id": "shift"}, {"$set": {"status": "open"}})
    async def unavailable(*args, **kwargs):
        raise RuntimeError("audit temporarily unavailable")
    monkeypatch.setattr(audit_chain, "append_audit_log", unavailable)
    with pytest.raises(RuntimeError, match="audit temporarily unavailable"):
        await folio.refund_cash_payment("f", "p", request, OPERATOR, None)
    assert await db.payments.count_documents({}) == 1
    assert (await db.folios.find_one({"id": "f"}))["balance"] == 50
    assert (await db.bookings.find_one({"id": "b"}))["paid_amount"] == 100
    assert (await db.cashier_shifts.find_one({"_id": "shift"}))["cash_out"] == 0
