"""Tenant-scoped bank transaction reconciliation backed by the durable GL."""

from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field, field_validator, model_validator

from core.audit import log_audit_event
from core.database import client, db
from core.security import get_current_user
from models.schemas import User
from modules.pms_core.role_permission_service import require_op
from shared_kernel.atomic_workflow import run_atomic
from shared_kernel.bank_statement import (
    MAX_STATEMENT_BYTES,
    BankStatementError,
    parse_bank_statement,
    statement_row_id,
    statement_token,
)
from shared_kernel.gl_posting import GLPostingError, _money_to_minor, ensure_gl_idem_index, post_journal_entry

router = APIRouter(prefix="/banking", tags=["Açık Bankacılık"])


class ReconcileRequest(BaseModel):
    transaction_id: str = Field(min_length=1, max_length=120)
    invoice_id: str = Field(min_length=1, max_length=120)
    expected_outstanding_minor: int | None = Field(default=None, ge=0)


class ReceiptAllocation(BaseModel):
    invoice_id: str = Field(min_length=1, max_length=120)
    amount_minor: int = Field(gt=0)
    expected_outstanding_minor: int = Field(gt=0)


class ReceiptDistribution(BaseModel):
    transaction_id: str = Field(min_length=1, max_length=120)
    allocations: list[ReceiptAllocation] = Field(min_length=2, max_length=25)

    @model_validator(mode="after")
    def distinct_invoices(self):
        if len({allocation.invoice_id for allocation in self.allocations}) != len(self.allocations):
            raise ValueError("Aynı fatura bir dağıtımda yalnız bir kez seçilebilir.")
        return self


class ReceiptReallocation(ReceiptDistribution):
    allocations: list[ReceiptAllocation] = Field(min_length=1, max_length=25)
    expected_revision: int = Field(ge=0, strict=True)
    reason: str = Field(min_length=1, max_length=500)
    request_id: UUID

    @field_validator("reason", mode="before")
    @classmethod
    def strip_reason(cls, value):
        return value.strip() if isinstance(value, str) else value


INACTIVE_INVOICE_STATUSES = ["paid", "cancelled", "canceled", "void", "voided"]


def _mask_account(value: str | None) -> str | None:
    compact = "".join((value or "").split())
    if not compact:
        return None
    if len(compact) <= 6:
        return "*" * len(compact)
    return f"{compact[:2]}{'*' * (len(compact) - 6)}{compact[-4:]}"


def _safe_transaction(transaction: dict) -> dict:
    return {
        "id": transaction.get("id"),
        "date": transaction.get("date"),
        "amount": transaction.get("amount", 0),
        "currency": str(transaction.get("currency") or "TRY").upper(),
        "description": transaction.get("description", ""),
        "sender_name": transaction.get("sender_name", ""),
        "sender_account_masked": _mask_account(transaction.get("sender_iban")),
        "status": transaction.get("status") or "unmatched",
        "matched_with": transaction.get("matched_with"),
        "allocations": transaction.get("receipt_allocations") or [],
        "bank_account_id": transaction.get("bank_account_id"),
        "can_reallocate": transaction.get("status") == "matched" and bool(transaction.get("journal_entry_id")),
        "reference": transaction.get("reference"),
    }


@router.get("/transactions")
async def get_transactions(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    """List the caller tenant's imported bank transactions without raw account data."""
    transactions = (
        await db.bank_transactions.find(
            {"tenant_id": current_user.tenant_id},
            {"_id": 0},
        )
        .sort("date", -1)
        .limit(1000)
        .to_list(1000)
    )
    return [_safe_transaction(transaction) for transaction in transactions]


@router.get("/open-invoices")
async def get_open_invoices(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    """List durable tenant invoices that still have an outstanding balance."""
    invoices = (
        await db.invoices.find(
            {
                "tenant_id": current_user.tenant_id,
                "status": {"$nin": INACTIVE_INVOICE_STATUSES},
                "payment_status": {"$nin": ["paid"]},
            },
            {
                "_id": 0,
                "id": 1,
                "invoice_number": 1,
                "customer_name": 1,
                "billing_name": 1,
                "total": 1,
                "amount_paid": 1,
                "currency": 1,
                "status": 1,
                "payment_status": 1,
            },
        )
        .sort("issue_date", -1)
        .limit(1000)
        .to_list(1000)
    )
    pending = []
    for invoice in invoices:
        outstanding = _money_to_minor(invoice.get("total")) - _money_to_minor(invoice.get("amount_paid"))
        if outstanding <= 0:
            continue
        pending.append({
            "id": invoice.get("id"),
            "number": invoice.get("invoice_number") or "-",
            "client_name": invoice.get("customer_name") or invoice.get("billing_name") or "-",
            "amount": outstanding / 100,
            "currency": str(invoice.get("currency") or "TRY").upper(),
            "status": invoice.get("payment_status") or invoice.get("status") or "pending",
        })
    return pending


@router.get("/statement-accounts")
async def list_statement_accounts(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    accounts = await db.bank_accounts.find(
        {"tenant_id": current_user.tenant_id, "is_active": {"$ne": False}},
        {"_id": 0, "id": 1, "name": 1, "bank_name": 1, "iban": 1, "account_number": 1, "currency": 1},
    ).sort("bank_name", 1).to_list(1000)
    return [{
        "id": account["id"], "name": account.get("name") or account.get("bank_name") or "Banka hesabı",
        "account_masked": _mask_account(account.get("iban") or account.get("account_number")),
        "currency": str(account.get("currency") or "").upper() or None,
    } for account in accounts]


async def _statement_account(database, tenant_id, account_id):
    account = await database.bank_accounts.find_one({
        "tenant_id": tenant_id, "id": account_id, "is_active": {"$ne": False},
    }, {"_id": 0, "id": 1, "currency": 1})
    if not account:
        raise HTTPException(404, "Etkin banka hesabı bulunamadı.")
    currency = str(account.get("currency") or "").upper()
    if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        raise HTTPException(409, "Banka hesabının para birimi tanımlı olmalıdır.")
    return currency


async def _statement_preview(database, tenant_id, account_id, rows):
    ids = [statement_row_id(tenant_id, account_id, row["reference"]) for row in rows]
    existing = {entry["id"]: entry async for entry in database.bank_transactions.find(
        {"tenant_id": tenant_id, "id": {"$in": ids}},
        {"_id": 0, "id": 1, "reference": 1, "date": 1, "currency": 1, "amount_minor": 1, "description": 1},
    )}
    new_rows = []
    duplicates = 0
    for key, row in zip(ids, rows, strict=True):
        saved = existing.get(key)
        if saved is None:
            new_rows.append({**row, "id": key})
        elif any(saved.get(field) != value for field, value in row.items()):
            raise HTTPException(409, "Bir ekstre referansı daha önce farklı hareket bilgileriyle kaydedilmiş.")
        else:
            duplicates += 1
    return new_rows, duplicates


async def _read_statement(file, currency):
    content = await file.read(MAX_STATEMENT_BYTES + 1)
    if len(content) > MAX_STATEMENT_BYTES:
        raise HTTPException(413, "Ekstre dosyası en fazla 1 MB olabilir.")
    try:
        return parse_bank_statement(content, currency)
    except BankStatementError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/statements/preview")
async def preview_statement(
    account_id: str = Form(min_length=1, max_length=120),
    file: UploadFile = File(),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),
):
    tenant_id = current_user.tenant_id
    currency = await _statement_account(db, tenant_id, account_id)
    rows = await _read_statement(file, currency)
    new_rows, duplicates = await _statement_preview(db, tenant_id, account_id, rows)
    return {
        "preview_token": statement_token(tenant_id, account_id, rows), "currency": currency,
        "new_count": len(new_rows), "duplicate_count": duplicates,
        "credit_minor": sum(row["amount_minor"] for row in new_rows if row["amount_minor"] > 0),
        "debit_minor": -sum(row["amount_minor"] for row in new_rows if row["amount_minor"] < 0),
        "rows": [_safe_transaction({**row, "amount": row["amount_minor"] / 100}) for row in new_rows[:20]],
    }


@router.post("/statements/import")
async def import_statement(
    account_id: str = Form(min_length=1, max_length=120),
    preview_token: str = Form(min_length=64, max_length=64),
    file: UploadFile = File(),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),
):
    tenant_id = current_user.tenant_id
    currency = await _statement_account(db, tenant_id, account_id)
    rows = await _read_statement(file, currency)
    if statement_token(tenant_id, account_id, rows) != preview_token:
        raise HTTPException(409, "Dosya veya banka hesabı değişti. Ekstreyi yeniden önizleyin.")

    async def commit(database):
        if await _statement_account(database, tenant_id, account_id) != currency:
            raise HTTPException(409, "Banka hesabının para birimi değişti. Ekstreyi yeniden önizleyin.")
        new_rows, duplicates = await _statement_preview(database, tenant_id, account_id, rows)
        now = datetime.now(UTC).isoformat()
        if new_rows:
            await database.bank_transactions.insert_many([
                {**row, "_id": row["id"], "tenant_id": tenant_id, "bank_account_id": account_id,
                 "amount": row["amount_minor"] / 100, "status": "unmatched", "source": "statement_csv",
                 "imported_at": now, "imported_by": current_user.id}
                for row in new_rows
            ])
        return {"imported_count": len(new_rows), "duplicate_count": duplicates}

    return await run_atomic(db, client, tenant_id, f"bank-statement:{account_id}", commit)


@router.post("/sync")
async def sync_bank_transactions(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),
):
    """Fail closed until a real bank connector is configured for the tenant."""
    raise HTTPException(
        status_code=409,
        detail="Bu otel için gerçek banka bağlantısı yapılandırılmamış.",
    )


def _apply_invoice_receipt(invoice, amount, outstanding, now):
    payment_status = "paid" if amount == outstanding else "partial"
    updates = {
        "payment_status": payment_status, "payment_date": now, "updated_at": now,
        "amount_paid": (_money_to_minor(invoice.get("amount_paid")) + amount) / 100,
    }
    if payment_status == "paid":
        updates.update(status="paid", status_before_bank_payment=invoice.get("status") or "sent")
    return updates


@router.post("/reconcile-distribution")
async def reconcile_distribution(
    request: ReceiptDistribution,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),
):
    """Apply the full amount of one receipt to multiple invoices and one journal."""
    tenant_id = current_user.tenant_id
    scope = {"tenant_id": tenant_id}
    transaction_filter = {**scope, "id": request.transaction_id}
    claim_id = f"bank-reconcile:{request.transaction_id}"
    requested = {item.invoice_id: item.amount_minor for item in request.allocations}

    async def commit(database):
        transaction = await database.bank_transactions.find_one(transaction_filter, {"_id": 0})
        if not transaction:
            raise HTTPException(404, "Banka işlemi bulunamadı.")
        if transaction.get("status") == "matched":
            recorded = {item["invoice_id"]: item["amount_minor"] for item in transaction.get("receipt_allocations") or []}
            if recorded == requested and transaction.get("journal_entry_id") and not transaction.get("allocation_revision"):
                return {"status": "success", "already_reconciled": True}
            raise HTTPException(409, "Bu işlem daha önce eşleştirilmiş.")
        if transaction.get("status") not in {None, "unmatched"} or await database.gl_journal_entries.find_one(
            {**scope, "idempotency_key": claim_id}, {"_id": 1},
        ):
            raise HTTPException(409, "Önce banka hareketinin mevcut mutabakatını tamamlayın.")
        code = str(transaction.get("currency") or "TRY").upper()
        if code != "TRY":
            raise HTTPException(409, f"{code} banka mutabakatı için muhasebe kuru eksik.")
        if not transaction.get("date"):
            raise HTTPException(409, "Banka hareketinin işlem tarihi eksik.")
        amount = _money_to_minor(transaction.get("amount"))
        if amount <= 0 or sum(requested.values()) != amount:
            raise HTTPException(409, "Dağıtım toplamı gelen banka tutarına eşit olmalıdır.")
        if await database.invoices.find_one({
            **scope, "$or": [{"reconciled_bank_transaction_ids": request.transaction_id},
                             {"bank_reconciliation_claim_id": claim_id}],
        }, {"_id": 1}):
            raise HTTPException(409, "Önce banka hareketinin mevcut mutabakatını tamamlayın.")

        invoices = {invoice["id"]: invoice async for invoice in database.invoices.find(
            {**scope, "id": {"$in": list(requested)}}, {"_id": 0},
        )}
        allocations = []
        outstanding_by_id = {}
        for item in request.allocations:
            invoice = invoices.get(item.invoice_id)
            if not invoice:
                raise HTTPException(404, "Fatura bulunamadı.")
            if invoice.get("status") in INACTIVE_INVOICE_STATUSES or invoice.get("payment_status") == "paid":
                raise HTTPException(409, "Seçilen faturalardan biri ödenmiş veya iptal edilmiş.")
            if invoice.get("bank_reconciliation_claim_id"):
                raise HTTPException(409, "Seçilen faturalardan birinin açık mutabakatı var.")
            if str(invoice.get("currency") or "TRY").upper() != code:
                raise HTTPException(409, "Tüm faturalar banka hareketiyle aynı para biriminde olmalıdır.")
            outstanding = _money_to_minor(invoice.get("total")) - _money_to_minor(invoice.get("amount_paid"))
            if item.expected_outstanding_minor != outstanding or item.amount_minor > outstanding:
                raise HTTPException(409, "Faturalardan birinin açık bakiyesi değişti. Listeyi yenileyin.")
            outstanding_by_id[item.invoice_id] = outstanding
            allocations.append({
                "invoice_id": item.invoice_id, "invoice_number": invoice.get("invoice_number") or "-",
                "amount_minor": item.amount_minor,
            })

        journal = await post_journal_entry(
            database, tenant_id, date=transaction["date"], memo="Banka mutabakatı - birden fazla fatura",
            lines=[{"account_code": "102", "debit": amount / 100, "credit": 0},
                   {"account_code": "120", "debit": 0, "credit": amount / 100}],
            source="bank_reconciliation", source_ref=request.transaction_id,
            actor=current_user.id, idempotency_key=claim_id,
        )
        now = datetime.now(UTC).isoformat()
        for item in request.allocations:
            await database.invoices.update_one({**scope, "id": item.invoice_id}, {
                "$set": _apply_invoice_receipt(
                    invoices[item.invoice_id], item.amount_minor, outstanding_by_id[item.invoice_id], now,
                ),
                "$addToSet": {"reconciled_bank_transaction_ids": request.transaction_id},
            })
        await database.bank_transactions.update_one(transaction_filter, {"$set": {
            "status": "matched", "journal_entry_id": journal["id"], "receipt_allocations": allocations,
            "matched_at": now, "matched_by": current_user.id, "updated_at": now,
        }})
        return {"status": "success", "already_reconciled": False}

    try:
        await ensure_gl_idem_index(db)
        return await run_atomic(db, client, tenant_id, claim_id, commit)
    except GLPostingError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/reconcile")
async def reconcile_transaction(
    request: ReconcileRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),
):
    """Apply a customer receipt and its journal in one transaction."""
    tenant_id = current_user.tenant_id
    scope = {"tenant_id": tenant_id}
    transaction_filter = {**scope, "id": request.transaction_id}
    invoice_filter = {**scope, "id": request.invoice_id}
    claim_id = f"bank-reconcile:{request.transaction_id}"

    async def commit(database):
        transaction = await database.bank_transactions.find_one(transaction_filter, {"_id": 0})
        if not transaction:
            raise HTTPException(404, "Banka işlemi bulunamadı.")
        if transaction.get("status") == "matched":
            if transaction.get("matched_invoice_id") == request.invoice_id and transaction.get("journal_entry_id") and not transaction.get("allocation_revision"):
                return {"status": "success", "already_reconciled": True}
            raise HTTPException(409, "Bu işlem daha önce eşleştirilmiş.")
        if transaction.get("status") not in {None, "unmatched", "reconciling"}:
            raise HTTPException(409, "Bu işlem eşleştirmeye uygun değil.")
        if transaction.get("status") == "reconciling" and transaction.get("reconciliation_claim_id") != claim_id:
            raise HTTPException(409, "Bu işlem başka bir mutabakat tarafından işleniyor.")

        invoice = await database.invoices.find_one(invoice_filter, {"_id": 0})
        if not invoice:
            raise HTTPException(404, "Fatura bulunamadı.")
        if invoice.get("bank_reconciliation_claim_id") not in {None, claim_id}:
            raise HTTPException(409, "Bu faturanın daha önce başlatılan mutabakatını tamamlayın.")

        transaction_currency = str(transaction.get("currency") or "TRY").upper()
        invoice_currency = str(invoice.get("currency") or "TRY").upper()
        if transaction_currency != invoice_currency:
            raise HTTPException(409, f"Banka işlemi {transaction_currency}, fatura {invoice_currency}. Para birimleri eşleşmiyor.")
        if transaction_currency != "TRY":
            raise HTTPException(409, f"{transaction_currency} banka mutabakatı için muhasebe kuru eksik.")
        if not transaction.get("date"):
            raise HTTPException(409, "Banka hareketinin işlem tarihi eksik.")
        amount = _money_to_minor(transaction.get("amount"))
        if amount <= 0:
            raise HTTPException(400, "Açık faturaya yalnızca hesaba gelen banka hareketi eşleştirilebilir.")

        invoice_number = invoice.get("invoice_number") or "-"
        memo = f"Banka mutabakatı - {invoice_number}"
        prior_invoice = await database.invoices.find_one({
            **scope, "$or": [{"reconciled_bank_transaction_ids": request.transaction_id},
                             {"bank_reconciliation_claim_id": claim_id}],
        }, {"_id": 0, "id": 1})
        if prior_invoice and prior_invoice["id"] != request.invoice_id:
            raise HTTPException(409, "Banka işleminin önceki kaydı başka bir faturaya ait.")
        # A legacy retry can encounter a journal written before the invoice
        # was updated. Resume only if the prior destination is unambiguous.
        prior_journal = await database.gl_journal_entries.find_one(
            {**scope, "idempotency_key": claim_id}, {"_id": 0, "id": 1, "memo": 1},
        )
        if prior_journal and not prior_invoice:
            unique_number = invoice.get("invoice_number") and await database.invoices.count_documents(
                {**scope, "invoice_number": invoice_number},
            ) == 1
            if prior_journal.get("memo") != memo or not unique_number:
                raise HTTPException(409, "Önceki yevmiye kaydının bağlı faturası doğrulanamadı.")

        already_applied = request.transaction_id in (invoice.get("reconciled_bank_transaction_ids") or [])
        paid_minor = _money_to_minor(invoice.get("amount_paid"))
        outstanding = _money_to_minor(invoice.get("total")) - paid_minor
        if not already_applied:
            if invoice.get("status") in INACTIVE_INVOICE_STATUSES or invoice.get("payment_status") == "paid":
                raise HTTPException(409, "Fatura ödenmiş veya iptal edilmiş.")
            if amount > outstanding:
                raise HTTPException(409, "Banka tutarı faturanın açık bakiyesini aşıyor.")
            if request.expected_outstanding_minor is not None and request.expected_outstanding_minor != outstanding:
                raise HTTPException(409, "Faturanın açık bakiyesi değişti. Listeyi yenileyip tekrar onaylayın.")

        now = datetime.now(UTC).isoformat()
        journal = await post_journal_entry(
            database,
            tenant_id,
            date=transaction.get("date"),
            memo=memo,
            lines=[
                {"account_code": "102", "debit": amount / 100, "credit": 0},
                {"account_code": "120", "debit": 0, "credit": amount / 100},
            ],
            source="bank_reconciliation",
            source_ref=request.transaction_id,
            actor=current_user.id,
            idempotency_key=claim_id,
        )
        if not already_applied:
            await database.invoices.update_one(invoice_filter, {
                "$set": _apply_invoice_receipt(invoice, amount, outstanding, now),
                "$addToSet": {"reconciled_bank_transaction_ids": request.transaction_id},
                "$unset": {"bank_reconciliation_claim_id": ""},
            })
        await database.bank_transactions.update_one(transaction_filter, {
            "$set": {"status": "matched", "matched_invoice_id": request.invoice_id, "matched_with": invoice_number,
                     "journal_entry_id": journal["id"], "matched_at": now, "matched_by": current_user.id,
                     "updated_at": now},
            "$unset": {"reconciliation_claim_id": ""},
        })
        return {"status": "success", "already_reconciled": False}

    try:
        await ensure_gl_idem_index(db)
        return await run_atomic(db, client, tenant_id, claim_id, commit)
    except (BankStatementError, GLPostingError) as exc:
        raise HTTPException(400, str(exc)) from exc


async def _reallocation_context(database, scope, transaction_id):
    transaction = await database.bank_transactions.find_one({**scope, "id": transaction_id}, {"_id": 0})
    if not transaction:
        raise HTTPException(404, "Banka işlemi bulunamadı.")
    if transaction.get("status") != "matched" or not transaction.get("journal_entry_id"):
        raise HTTPException(409, "Yalnızca kayıtlı banka eşleşmesi düzeltilebilir.")
    currency = str(transaction.get("currency") or "TRY").upper()
    amount = _money_to_minor(transaction.get("amount"))
    if currency != "TRY" or amount <= 0:
        raise HTTPException(409, "Bu akış yalnız TL banka tahsilatlarını destekler.")
    journal = await database.gl_journal_entries.find_one({
        **scope, "id": transaction["journal_entry_id"], "source": "bank_reconciliation",
        "source_ref": transaction_id, "status": "posted", "reversal_status": {"$ne": "reversed"},
    }, {"_id": 0, "id": 1})
    if not journal:
        raise HTTPException(409, "Tahsilatın geçerli kaynak fişi doğrulanamadı.")
    allocations = transaction.get("receipt_allocations") or [{
        "invoice_id": transaction.get("matched_invoice_id"), "amount_minor": amount,
    }]
    previous = {row.get("invoice_id"): row.get("amount_minor") for row in allocations}
    if not previous or len(previous) != len(allocations) or any(
        not key or type(value) is not int or value <= 0 for key, value in previous.items()
    ) or sum(previous.values()) != amount:
        raise HTTPException(409, "Önceki banka dağıtımı doğrulanamadı.")
    return transaction, previous


async def _allocation_invoices(database, scope, transaction_id, previous, targets=()):
    found = {row["id"]: row async for row in database.invoices.find(
        {**scope, "id": {"$in": sorted(previous.keys() | set(targets))}}, {"_id": 0},
    )}
    result = {}
    for key in previous.keys() | set(targets):
        row = found.get(key)
        if not row:
            raise HTTPException(404, "Fatura bulunamadı.")
        prior_amount = previous.get(key, 0)
        paid = _money_to_minor(row.get("amount_paid"))
        total = _money_to_minor(row.get("total"))
        if row.get("status") in {"cancelled", "canceled", "void", "voided"} or row.get("bank_reconciliation_claim_id"):
            raise HTTPException(409, "Faturalardan biri iptal edilmiş veya başka bir mutabakat tarafından işleniyor.")
        if str(row.get("currency") or "TRY").upper() != "TRY" or not 0 <= prior_amount <= paid <= total:
            raise HTTPException(409, "Faturanın para birimi veya tahsilat bakiyesi doğrulanamadı.")
        is_linked = transaction_id in (row.get("reconciled_bank_transaction_ids") or [])
        if is_linked != bool(prior_amount):
            raise HTTPException(409, "Faturanın önceki banka bağlantısı doğrulanamadı.")
        result[key] = (row, paid - prior_amount, total)
    return result


@router.get("/transactions/{transaction_id}/reallocation")
async def preview_receipt_reallocation(
    transaction_id: str, current_user: User = Depends(get_current_user),
    _post=Depends(require_op("post_payment")), _reverse=Depends(require_op("void_payment")),
):
    scope = {"tenant_id": current_user.tenant_id}
    transaction, previous = await _reallocation_context(db, scope, transaction_id)
    sources = await _allocation_invoices(db, scope, transaction_id, previous)
    return {"revision": transaction.get("allocation_revision", 0), "invoices": [
        {"id": key, "number": row.get("invoice_number") or "-", "client_name": row.get("customer_name") or row.get("billing_name"),
         "amount": (total - base_paid) / 100, "currency": "TRY"}
        for key, (row, base_paid, total) in sources.items()
    ]}


@router.post("/reallocate")
async def reallocate_receipt(
    request: ReceiptReallocation, current_user: User = Depends(get_current_user),
    _post=Depends(require_op("post_payment")), _reverse=Depends(require_op("void_payment")),
):
    """Correct only invoice attribution. The already-posted bank receipt stays intact."""
    tenant_id = current_user.tenant_id
    scope = {"tenant_id": tenant_id}
    transaction_id = request.transaction_id
    correction_id = str(uuid5(NAMESPACE_URL, f"bank-reallocate:{tenant_id}:{transaction_id}:{request.request_id}"))
    requested = {item.invoice_id: item.amount_minor for item in request.allocations}
    intent = {"reason": request.reason, "expected_revision": request.expected_revision, "amounts": requested}

    async def commit(storage):
        audit = await storage.audit_logs.find_one({
            **scope, "action": "bank_receipt_reallocated", "entity_id": correction_id,
        }, {"_id": 0, "after_value": 1})
        if audit:
            recorded = audit["after_value"]
            if recorded["intent"] != intent:
                raise HTTPException(409, "Bu düzeltme isteği farklı bilgilerle daha önce kullanılmış.")
            return {"revision": recorded["revision"], "journal_entry_id": recorded["journal_entry_id"]}

        transaction, previous = await _reallocation_context(storage, scope, transaction_id)
        if request.expected_revision != transaction.get("allocation_revision", 0):
            raise HTTPException(409, "Banka eşleşmesi değişti. Listeyi yenileyip tekrar inceleyin.")
        if requested == previous:
            raise HTTPException(400, "Düzeltmek için fatura dağıtımını değiştirin.")
        if sum(requested.values()) != sum(previous.values()):
            raise HTTPException(409, "Yeni fatura dağıtımı banka tahsilatının tamamını karşılamalıdır.")
        scoped_invoices = await _allocation_invoices(storage, scope, transaction_id, previous, requested)
        expected = {item.invoice_id: item.expected_outstanding_minor for item in request.allocations}
        allocations = []
        now = datetime.now(UTC).isoformat()
        for key, (row, base_paid, total) in scoped_invoices.items():
            new_amount = requested.get(key, 0)
            outstanding = total - base_paid
            if new_amount and (new_amount > outstanding or expected[key] != outstanding):
                raise HTTPException(409, "Faturalardan birinin açık bakiyesi değişti. Listeyi yenileyin.")
            if new_amount == previous.get(key, 0):
                continue
            paid = base_paid + new_amount
            values = {"amount_paid": paid / 100, "updated_at": now,
                      "payment_status": "paid" if paid == total else "partial" if paid else "pending"}
            if paid == total:
                values["status"] = "paid"
                if row.get("status") != "paid":
                    values["status_before_bank_payment"] = row.get("status") or "sent"
            elif row.get("status") == "paid":
                values["status"] = row.get("status_before_bank_payment") or "sent"
            if new_amount and not previous.get(key):
                values["payment_date"] = transaction.get("matched_at") or transaction.get("date")
            update = {"$set": values, "$addToSet" if new_amount else "$pull": {"reconciled_bank_transaction_ids": transaction_id}}
            if not paid:
                update["$unset"] = {"payment_date": ""}
            await storage.invoices.update_one({**scope, "id": key}, update)
        for item in request.allocations:
            row = scoped_invoices[item.invoice_id][0]
            allocations.append({"invoice_id": item.invoice_id, "invoice_number": row.get("invoice_number") or "-",
                                "amount_minor": item.amount_minor})
        revision = request.expected_revision + 1
        updated = {
            "receipt_allocations": allocations, "allocation_revision": revision,
            "reallocated_at": now, "reallocated_by": current_user.id, "updated_at": now,
            "matched_invoice_id": allocations[0]["invoice_id"] if len(allocations) == 1 else None,
            "matched_with": allocations[0]["invoice_number"] if len(allocations) == 1 else None,
        }
        await storage.bank_transactions.update_one({**scope, "id": transaction_id}, {"$set": updated})
        await log_audit_event(
            tenant_id=tenant_id, user_id=current_user.id, action="bank_receipt_reallocated",
            entity_type="bank_receipt_allocation", entity_id=correction_id, details=request.reason,
            before_value={"allocation_minor": previous},
            after_value={"intent": intent, "revision": revision, "transaction_id": transaction_id,
                         "journal_entry_id": transaction["journal_entry_id"], "allocations": allocations},
            db=db, severity="warning", session=storage.session,
        )
        return {"revision": revision, "journal_entry_id": transaction["journal_entry_id"]}

    return await run_atomic(db, client, tenant_id, f"bank-reconcile:{transaction_id}", commit)
