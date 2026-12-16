import asyncio
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, UploadFile

from routers.finance import open_banking
from shared_kernel.bank_statement import BankStatementError, parse_bank_statement
from tests.test_pos_final_consistency_replica import db  # noqa: F401, F811

HEADER = "referans;tarih;tutar;para_birimi;aciklama\n"
STATEMENT = HEADER + "BANK-001;2026-10-18;40,25;TRY;Kısmi tahsilat\nBANK-002;19.10.2026;-9.50;TRY;Masraf\n"


def upload(contents=STATEMENT):
    return UploadFile(filename="ekstre.csv", file=BytesIO(contents.encode("utf-8-sig")))


def test_statement_accepts_signed_amounts_and_rejects_ambiguous_rows():
    first, second = parse_bank_statement(STATEMENT.encode(), "TRY")
    assert (first["amount_minor"], second["amount_minor"], second["date"]) == (4025, -950, "2026-10-19")
    for body in (STATEMENT.replace("-9.50", "9.005"), STATEMENT.replace("BANK-002", "BANK-001"),
                 STATEMENT.replace("19.10.2026", "31.02.2026"), STATEMENT.replace(";", ",", 4),
                 STATEMENT.replace("-9.50;TRY", "-9.50;EUR")):
        with pytest.raises(BankStatementError):
            parse_bank_statement(body.encode(), "TRY")


@pytest.mark.asyncio
async def test_statement_preview_import_and_overlapping_retry(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(open_banking, "db", db)
    monkeypatch.setattr(open_banking, "client", db.client)
    user = SimpleNamespace(id="operator", tenant_id="t")
    await db.bank_accounts.insert_one({"tenant_id": "t", "id": "a", "currency": "TRY"})
    await db.bank_accounts.insert_one({"tenant_id": "other", "id": "other", "currency": "TRY"})
    preview = await open_banking.preview_statement("a", upload(), user, None)
    assert (preview["new_count"], preview["credit_minor"], preview["debit_minor"]) == (2, 4025, 950)
    assert await db.bank_transactions.count_documents({}) == 0
    with pytest.raises(HTTPException) as wrong_file:
        await open_banking.import_statement("a", preview["preview_token"], upload(STATEMENT.replace("40,25", "41,25")), user, None)
    assert wrong_file.value.status_code == 409

    async def apply():
        return await open_banking.import_statement("a", preview["preview_token"], upload(), user, None)

    results = await asyncio.gather(apply(), apply())
    assert sorted((r["imported_count"], r["duplicate_count"]) for r in results) == [(0, 2), (2, 0)]
    assert await db.bank_transactions.count_documents({"tenant_id": "t"}) == 2
    assert await db.gl_journal_entries.count_documents({}) == 0
    with pytest.raises(HTTPException) as changed_reference:
        await open_banking.preview_statement("a", upload(STATEMENT.replace("40,25", "41,25")), user, None)
    assert changed_reference.value.status_code == 409
    with pytest.raises(HTTPException) as other_property:
        await open_banking.preview_statement("other", upload(), user, None)
    assert other_property.value.status_code == 404


@pytest.mark.asyncio
async def test_customer_receipt_rollback_and_concurrent_partial_application(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(open_banking, "db", db)
    monkeypatch.setattr(open_banking, "client", db.client)
    user = SimpleNamespace(id="operator", tenant_id="t")
    await db.gl_accounts.insert_many([
        {"tenant_id": "t", "code": code, "name": code, "type": "asset"} for code in ("102", "120")
    ])
    await db.invoices.insert_one({"tenant_id": "t", "id": "invoice", "invoice_number": "INV-001",
                                  "status": "sent", "currency": "TRY", "total": 100, "amount_paid": 0})
    await db.bank_transactions.insert_many([
        {"tenant_id": "t", "id": key, "currency": "TRY", "date": "2026-10-18",
         "status": "unmatched", "amount": amount}
        for key, amount in (("credit-1", 40.25), ("credit-2", 59.75))
    ])
    request = open_banking.ReconcileRequest(transaction_id="credit-1", invoice_id="invoice", expected_outstanding_minor=10000)
    real_post = open_banking.post_journal_entry

    async def fail_after_post(*args, **kwargs):
        await real_post(*args, **kwargs)
        raise RuntimeError("interrupted after posting")

    monkeypatch.setattr(open_banking, "post_journal_entry", fail_after_post)
    with pytest.raises(RuntimeError, match="interrupted"):
        await open_banking.reconcile_transaction(request, user, None)
    assert await db.gl_journal_entries.count_documents({}) == 0
    assert (await db.invoices.find_one({"id": "invoice"}))["amount_paid"] == 0
    assert (await db.bank_transactions.find_one({"id": "credit-1"}))["status"] == "unmatched"

    monkeypatch.setattr(open_banking, "post_journal_entry", real_post)
    first, second = await asyncio.gather(
        open_banking.reconcile_transaction(request, user, None),
        open_banking.reconcile_transaction(request, user, None),
    )
    assert sorted([first["already_reconciled"], second["already_reconciled"]]) == [False, True]
    assert (await db.invoices.find_one({"id": "invoice"}))["amount_paid"] == 40.25
    balance = open_banking.ReconcileRequest(transaction_id="credit-2", invoice_id="invoice", expected_outstanding_minor=10000)
    with pytest.raises(HTTPException) as stale:
        await open_banking.reconcile_transaction(balance, user, None)
    assert stale.value.status_code == 409
    balance.expected_outstanding_minor = 5975
    await open_banking.reconcile_transaction(balance, user, None)
    invoice = await db.invoices.find_one({"id": "invoice"})
    assert (invoice["amount_paid"], invoice["status"], invoice["payment_status"]) == (100, "paid", "paid")
    assert await db.gl_journal_entries.count_documents({"source": "bank_reconciliation"}) == 2
    assert await db.bank_transactions.count_documents({"status": "matched"}) == 2


@pytest.mark.asyncio
async def test_one_receipt_distributes_to_two_invoices_once(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(open_banking, "db", db)
    monkeypatch.setattr(open_banking, "client", db.client)
    user = SimpleNamespace(id="operator", tenant_id="t")
    await db.gl_accounts.insert_many([
        {"tenant_id": "t", "code": code, "name": code, "type": "asset"} for code in ("102", "120")
    ])
    await db.bank_transactions.insert_one({
        "tenant_id": "t", "id": "receipt", "currency": "TRY", "date": "2026-10-18",
        "status": "unmatched", "amount": 125.25,
    })
    await db.invoices.insert_many([
        {"tenant_id": tenant, "id": key, "invoice_number": key.upper(), "status": "sent",
         "currency": "TRY", "total": total, "amount_paid": 0}
        for tenant, key, total in (("t", "first", 100), ("t", "second", 80), ("other", "third", 100))
    ])
    request = open_banking.ReceiptDistribution(transaction_id="receipt", allocations=[
        {"invoice_id": "first", "amount_minor": 10000, "expected_outstanding_minor": 10000},
        {"invoice_id": "second", "amount_minor": 2525, "expected_outstanding_minor": 8000},
    ])
    invalid = request.model_copy(deep=True)
    invalid.allocations[1].invoice_id = "third"
    with pytest.raises(HTTPException) as other_property:
        await open_banking.reconcile_distribution(invalid, user, None)
    assert other_property.value.status_code == 404
    invalid.allocations[1].invoice_id = "second"
    invalid.allocations[1].expected_outstanding_minor = 7900
    with pytest.raises(HTTPException) as stale:
        await open_banking.reconcile_distribution(invalid, user, None)
    assert stale.value.status_code == 409
    assert await db.gl_journal_entries.count_documents({}) == 0
    assert (await db.invoices.find_one({"id": "first"}))["amount_paid"] == 0

    results = await asyncio.gather(
        open_banking.reconcile_distribution(request, user, None),
        open_banking.reconcile_distribution(request, user, None),
    )
    assert sorted(result["already_reconciled"] for result in results) == [False, True]
    assert await db.gl_journal_entries.count_documents({"source_ref": "receipt"}) == 1
    first, second = await db.invoices.find({"tenant_id": "t"}).sort("id", 1).to_list(2)
    assert (first["amount_paid"], first["payment_status"]) == (100, "paid")
    assert (second["amount_paid"], second["payment_status"]) == (25.25, "partial")
    transaction = await db.bank_transactions.find_one({"id": "receipt"})
    assert [item["amount_minor"] for item in transaction["receipt_allocations"]] == [10000, 2525]
