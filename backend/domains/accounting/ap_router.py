"""
Accounting / Accounts Payable (AP) — Tedarikçi fatura defteri + ödeme planı
===========================================================================
Tedarikçi (proc_suppliers) faturalarının kaydı, satınalma siparişiyle (proc_
purchase_orders) opsiyonel bağ, vade/aging, kısmi ödeme ve ödeme eşleştirme.

Değişmezler:
  * Tenant-scoped; mutasyonlar muhasebe seviyesi RBAC.
  * paid_amount HER ZAMAN ap_payments toplamından yeniden hesaplanır (ledger
    recalc), asla $inc. Böylece çift sayım imkânsız.
  * Ödeme idempotent (idempotency_key partial-unique; replay → mevcut durum).
  * Fazla/aşan ödeme reddedilir; void faturaya ödeme yapılamaz; ödemesi olan
    fatura void edilemez. Fail-closed.
"""

import json
import logging
import uuid
from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from core.database import db
from core.security import get_current_user
from domains.accounting.purchase_invoice_match import SupplierInvoiceLine, invoice_line_snapshot, verify_invoice
from models.schemas import User
from shared_kernel.gl_posting import GLPostingError, post_journal_entry
from shared_kernel.pos_idem import ensure_compound_unique

logger = logging.getLogger("domains.accounting.ap")

router = APIRouter(prefix="/api/ap", tags=["Accounting / AP"])

_AP_ROLES = {"super_admin", "admin", "finance", "accountant"}
_READ_ROLES = {"super_admin", "admin", "finance", "accountant", "supervisor"}
_EPS = 0.005

_AP_GL_DEFAULTS = {
    "enabled": False,
    "expense_account_code": "770",
    "input_vat_account_code": "191",
    "payable_account_code": "320",
    "bank_account_code": "102",
    "cash_account_code": "100",
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _tenant_of(user: User) -> str:
    tid = getattr(user, "tenant_id", None)
    if not tid:
        raise HTTPException(status_code=400, detail="Tenant bulunamadı")
    return tid


def _role_of(user: User) -> str:
    role = getattr(user, "role", None)
    return getattr(role, "value", role) or ""


def _require_role(user: User, allowed: set[str]) -> None:
    if getattr(user, "is_super_admin", False):
        return
    if _role_of(user) not in allowed:
        raise HTTPException(status_code=403, detail="Bu işlem için yetkiniz yok")


def _actor_id(user: User) -> str:
    return getattr(user, "id", None) or getattr(user, "user_id", None) or "system"


async def _ensure_payment_idem(tenant_id: str) -> None:
    await ensure_compound_unique(
        db.ap_payments,
        [("tenant_id", 1), ("idempotency_key", 1)],
        partial_filter={"idempotency_key": {"$type": "string"}},
        name="ux_ap_payment_idem",
    )


def _status_for(total: float, paid: float) -> str:
    if paid <= _EPS:
        return "open"
    if paid + _EPS >= total:
        return "paid"
    return "partial"


async def _recalc_invoice(tenant_id: str, invoice_id: str) -> dict:
    """paid_amount'ı ödemelerden yeniden hesaplar, status'u günceller, faturayı döner."""
    inv = await db.ap_invoices.find_one({"tenant_id": tenant_id, "id": invoice_id}, {"_id": 0})
    if not inv:
        raise HTTPException(status_code=404, detail="Fatura bulunamadı")
    if inv.get("status") == "void":
        return inv
    payments = await db.ap_payments.find({"tenant_id": tenant_id, "invoice_id": invoice_id}, {"_id": 0}).to_list(10000)
    paid = round(sum(float(p.get("amount", 0) or 0) for p in payments), 2)
    total = float(inv.get("total_amount", 0) or 0)
    status = _status_for(total, paid)
    await db.ap_invoices.update_one(
        {"tenant_id": tenant_id, "id": invoice_id},
        {
            "$set": {
                "paid_amount": paid,
                "balance": round(total - paid, 2),
                "overpaid": paid > total + _EPS,
                "status": status,
                "updated_at": _now_iso(),
            }
        },
    )
    return await db.ap_invoices.find_one({"tenant_id": tenant_id, "id": invoice_id}, {"_id": 0})


# ─────────────────────────────────────────────────────────────────────
# Şemalar
# ─────────────────────────────────────────────────────────────────────
class InvoiceIn(BaseModel):
    supplier_id: str = Field(..., min_length=1, max_length=64)
    supplier_name: str | None = Field(None, max_length=200)
    invoice_no: str = Field(..., min_length=1, max_length=80)
    po_id: str | None = Field(None, max_length=64)
    issue_date: str | None = Field(None, max_length=40)
    due_date: str = Field(..., max_length=40)
    currency: str = Field("TRY", min_length=3, max_length=3)
    lines: list[SupplierInvoiceLine] = Field(default_factory=list, max_length=500)
    subtotal: float = Field(..., ge=0, allow_inf_nan=False)
    tax: float = Field(0, ge=0, allow_inf_nan=False)
    memo: str | None = Field(None, max_length=500)


class PaymentIn(BaseModel):
    amount: float = Field(..., gt=0)
    paid_at: str | None = Field(None, max_length=40)
    method: str = Field("bank_transfer", max_length=40)
    reference: str | None = Field(None, max_length=120)
    idempotency_key: str | None = Field(None, max_length=120)


class APGLMappingIn(BaseModel):
    enabled: bool = False
    expense_account_code: str = Field("770", min_length=1, max_length=40)
    inventory_account_code: str | None = Field(None, min_length=1, max_length=40)
    input_vat_account_code: str = Field("191", min_length=1, max_length=40)
    payable_account_code: str = Field("320", min_length=1, max_length=40)
    bank_account_code: str = Field("102", min_length=1, max_length=40)
    cash_account_code: str = Field("100", min_length=1, max_length=40)


async def _get_gl_mapping(tenant_id: str) -> dict:
    doc = await db.ap_gl_mapping.find_one({"tenant_id": tenant_id}, {"_id": 0})
    return {**_AP_GL_DEFAULTS, **(doc or {})}


async def _post_invoice_to_gl(tenant_id: str, invoice: dict, actor: str) -> dict | None:
    if invoice.get("po_id") and not invoice.get("three_way_match"):
        if invoice.get("gl_journal_entry_id"):
            return await db.gl_journal_entries.find_one({"tenant_id": tenant_id, "id": invoice["gl_journal_entry_id"],
                                                         "source_ref": invoice["id"], "status": "posted"}, {"_id": 0})
        raise HTTPException(409, "Önce tedarikçi faturasını sipariş ve mal kabulüyle eşleştirin")
    mapping = await _get_gl_mapping(tenant_id)
    if not mapping.get("enabled"):
        return None
    if str(invoice.get("currency") or "TRY").upper() not in {"TRY", "TRL"}:
        await db.ap_invoices.update_one(
            {"tenant_id": tenant_id, "id": invoice["id"]},
            {"$set": {"gl_status": "blocked", "gl_error": "Yabancı para AP faturası için kur eşlemesi gerekli"}},
        )
        return None
    lines = [
        {
            "account_code": mapping["expense_account_code"],
            "debit": invoice["subtotal"],
            "credit": 0,
            "memo": "Tedarikçi faturası gider/maliyet",
        },
    ]
    stock = (invoice.get("three_way_match") or {}).get("inventory_subtotal", 0)
    if stock:
        expense = round(invoice["subtotal"] - stock, 2)
        lines = [{"account_code": mapping.get("inventory_account_code") or "153", "debit": stock, "credit": 0,
                  "memo": "Mal kabulüyle eşleşen tedarikçi faturası"}]
        if expense:
            lines.append({"account_code": mapping["expense_account_code"], "debit": expense, "credit": 0,
                          "memo": "Tedarikçi faturası gider/maliyet"})
    if float(invoice.get("tax", 0) or 0) > _EPS:
        lines.append(
            {
                "account_code": mapping["input_vat_account_code"],
                "debit": invoice["tax"],
                "credit": 0,
                "memo": "Tedarikçi faturası indirilecek KDV",
            }
        )
    lines.append(
        {
            "account_code": mapping["payable_account_code"],
            "debit": 0,
            "credit": invoice["total_amount"],
            "memo": "Tedarikçi borcu",
        }
    )
    try:
        entry = await post_journal_entry(
            db,
            tenant_id,
            date=str(invoice.get("issue_date") or _today())[:10],
            memo=f"AP faturası {invoice.get('invoice_no') or invoice['id']}",
            lines=lines,
            source="ap_invoice",
            source_ref=invoice["id"],
            actor=actor,
            idempotency_key=f"ap-invoice:{invoice['id']}",
        )
    except GLPostingError as exc:
        await db.ap_invoices.update_one(
            {"tenant_id": tenant_id, "id": invoice["id"]},
            {"$set": {"gl_status": "blocked", "gl_error": str(exc)[:500], "updated_at": _now_iso()}},
        )
        return None
    await db.ap_invoices.update_one(
        {"tenant_id": tenant_id, "id": invoice["id"]},
        {"$set": {"gl_status": "posted", "gl_journal_entry_id": entry["id"], "gl_error": None, "updated_at": _now_iso()}},
    )
    return entry


async def _post_payment_to_gl(tenant_id: str, invoice: dict, payment: dict, actor: str) -> dict | None:
    mapping = await _get_gl_mapping(tenant_id)
    if not mapping.get("enabled"):
        return None
    method = str(payment.get("method") or "").lower()
    credit_account = mapping["cash_account_code"] if method in {"cash", "nakit"} else mapping["bank_account_code"]
    try:
        entry = await post_journal_entry(
            db,
            tenant_id,
            date=str(payment.get("paid_at") or _today())[:10],
            memo=f"AP ödemesi {invoice.get('invoice_no') or invoice['id']}",
            lines=[
                {"account_code": mapping["payable_account_code"], "debit": payment["amount"], "credit": 0, "memo": "Satıcı borcu kapama"},
                {"account_code": credit_account, "debit": 0, "credit": payment["amount"], "memo": "Tedarikçi ödemesi"},
            ],
            source="ap_payment",
            source_ref=payment["id"],
            actor=actor,
            idempotency_key=f"ap-payment:{payment['id']}",
        )
    except GLPostingError as exc:
        await db.ap_payments.update_one(
            {"tenant_id": tenant_id, "id": payment["id"]},
            {"$set": {"gl_status": "blocked", "gl_error": str(exc)[:500]}},
        )
        return None
    await db.ap_payments.update_one(
        {"tenant_id": tenant_id, "id": payment["id"]},
        {"$set": {"gl_status": "posted", "gl_journal_entry_id": entry["id"], "gl_error": None}},
    )
    return entry


async def _reverse_invoice_gl(tenant_id: str, invoice: dict, actor: str) -> dict | None:
    entry_id = invoice.get("gl_journal_entry_id")
    if not entry_id:
        return None
    original = await db.gl_journal_entries.find_one(
        {"tenant_id": tenant_id, "id": entry_id, "status": "posted"},
        {"_id": 0},
    )
    if not original:
        raise HTTPException(status_code=409, detail="AP kaynak GL fişi bulunamadı")
    lines = [
        {
            "account_code": line["account_code"],
            "debit": float(line.get("credit", 0) or 0),
            "credit": float(line.get("debit", 0) or 0),
            "memo": "AP fatura iptal ters kaydı",
        }
        for line in original.get("lines") or []
    ]
    try:
        return await post_journal_entry(
            db,
            tenant_id,
            date=_today(),
            memo=f"AP fatura iptali {invoice.get('invoice_no') or invoice['id']}",
            lines=lines,
            source="ap_invoice_reversal",
            source_ref=invoice["id"],
            actor=actor,
            idempotency_key=f"ap-invoice-reversal:{invoice['id']}",
            reverses_entry_id=entry_id,
            reversal_reason="AP faturası void edildi",
        )
    except GLPostingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/gl-mapping")
async def get_ap_gl_mapping(current_user: User = Depends(get_current_user)):
    _require_role(current_user, _READ_ROLES)
    return {"mapping": await _get_gl_mapping(_tenant_of(current_user))}


@router.put("/gl-mapping")
async def update_ap_gl_mapping(payload: APGLMappingIn, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _AP_ROLES)
    tenant_id = _tenant_of(current_user)
    now = _now_iso()
    await db.ap_gl_mapping.update_one(
        {"tenant_id": tenant_id},
        {"$set": {**payload.model_dump(), "updated_at": now, "updated_by": _actor_id(current_user)}, "$setOnInsert": {"tenant_id": tenant_id, "created_at": now}},
        upsert=True,
    )
    return {"mapping": await _get_gl_mapping(tenant_id)}


# ─────────────────────────────────────────────────────────────────────
# Fatura defteri
# ─────────────────────────────────────────────────────────────────────
@router.get("/invoices")
async def list_invoices(
    supplier_id: str | None = Query(None),
    status: str | None = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    current_user: User = Depends(get_current_user),
):
    tenant_id = _tenant_of(current_user)
    q: dict = {"tenant_id": tenant_id}
    if supplier_id:
        q["supplier_id"] = supplier_id
    if status:
        q["status"] = status
    rows = await db.ap_invoices.find(q, {"_id": 0}).sort("due_date", 1).to_list(limit)
    return {"invoices": rows}


@router.post("/invoices")
async def create_invoice(payload: InvoiceIn, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _AP_ROLES)
    tenant_id = _tenant_of(current_user)

    supplier = await db.proc_suppliers.find_one({"tenant_id": tenant_id, "id": payload.supplier_id}, {"_id": 0})
    if not supplier:
        raise HTTPException(status_code=404, detail="Tedarikçi bulunamadı")
    if not payload.invoice_no.strip():
        raise HTTPException(422, "Fatura numarası gerekli")
    existing = await db.ap_invoices.find_one(
        {"tenant_id": tenant_id, "supplier_id": payload.supplier_id, "invoice_no": payload.invoice_no.strip()}, {"_id": 0})
    match = None
    if payload.po_id:
        po = await db.proc_purchase_orders.find_one({"tenant_id": tenant_id, "id": payload.po_id}, {"_id": 0})
        if not po:
            raise HTTPException(404, "Satınalma siparişi bulunamadı")
        if existing:
            if (existing.get("po_id") not in (None, payload.po_id) or existing.get("currency") != payload.currency.upper()
                or existing.get("subtotal") != payload.subtotal or existing.get("tax") != payload.tax
                or existing.get("due_date") != payload.due_date or existing.get("issue_date") != (payload.issue_date or _today())
                or existing.get("status") == "void"):
                raise HTTPException(409, "Mevcut fatura ile girilen belge bilgileri farklı")
            if existing.get("three_way_match"):
                expected = existing["three_way_match"]
                if expected["po_id"] == payload.po_id and expected["lines"] == invoice_line_snapshot(payload.lines):
                    return {"invoice": existing}
                raise HTTPException(409, "Fatura daha önce farklı kalemlerle eşleştirildi")
            if existing.get("gl_journal_entry_id") or existing.get("paid_amount") or existing.get("status") != "open":
                raise HTTPException(409, "Ödenmiş veya muhasebeleşmiş faturanın eşlemesi değiştirilemez")
            if await db.gl_journal_entries.find_one({"tenant_id": tenant_id, "source": "ap_invoice", "source_ref": existing["id"]}):
                raise HTTPException(409, "Mevcut faturanın yevmiyesi var")
        match = await verify_invoice(db, tenant_id, po, payload, existing["id"] if existing else None)
        await ensure_compound_unique(db.ap_invoices, [("tenant_id", 1), ("active_matched_po", 1)],
            partial_filter={"active_matched_po": {"$type": "string"}}, name="ux_ap_active_matched_po")
    elif existing:
        raise HTTPException(400, "Bu tedarikçi için aynı fatura no zaten kayıtlı")

    total = round(float(payload.subtotal) + float(payload.tax), 2)
    now = _now_iso()
    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "supplier_id": payload.supplier_id,
        "supplier_name": payload.supplier_name or supplier.get("name"),
        "invoice_no": payload.invoice_no.strip(),
        "po_id": payload.po_id,
        "issue_date": payload.issue_date or _today(),
        "due_date": payload.due_date,
        "currency": payload.currency.upper(),
        "subtotal": round(float(payload.subtotal), 2),
        "tax": round(float(payload.tax), 2),
        "total_amount": total,
        "paid_amount": 0.0,
        "balance": total,
        "overpaid": False,
        "status": "open",
        "memo": (payload.memo or "").strip() or None,
        "created_at": now,
        "updated_at": now,
        "created_by": _actor_id(current_user),
    }
    if match:
        doc.update(three_way_match=match, active_matched_po=payload.po_id)
    try:
        if existing:
            update = {"po_id": payload.po_id, "active_matched_po": payload.po_id, "three_way_match": match,
                      "matched_by": _actor_id(current_user), "updated_at": now}
            result = await db.ap_invoices.update_one(
                {"tenant_id": tenant_id, "id": existing["id"], "status": "open", "gl_journal_entry_id": None,
                 "paid_amount": existing.get("paid_amount"), "updated_at": existing.get("updated_at"), "three_way_match": None},
                {"$set": update})
            if result.modified_count != 1:
                raise HTTPException(409, "Fatura değişti; güncel kaydı açın")
            doc = {**existing, **update}
        else:
            identity = json.dumps([tenant_id, payload.supplier_id, doc["invoice_no"]])
            key = str(uuid.uuid5(uuid.NAMESPACE_URL, identity))
            await db.ap_invoices.insert_one({"_id": key, **doc})
    except DuplicateKeyError:
        raise HTTPException(409, "Fatura numarası veya sipariş başka bir faturada kayıtlı") from None
    await _post_invoice_to_gl(tenant_id, doc, _actor_id(current_user))
    stored = await db.ap_invoices.find_one({"tenant_id": tenant_id, "id": doc["id"]}, {"_id": 0})
    return {"invoice": stored or doc}


@router.get("/invoices/{invoice_id}")
async def get_invoice(invoice_id: str, current_user: User = Depends(get_current_user)):
    tenant_id = _tenant_of(current_user)
    inv = await db.ap_invoices.find_one({"tenant_id": tenant_id, "id": invoice_id}, {"_id": 0})
    if not inv:
        raise HTTPException(status_code=404, detail="Fatura bulunamadı")
    payments = await db.ap_payments.find({"tenant_id": tenant_id, "invoice_id": invoice_id}, {"_id": 0}).to_list(10000)
    return {"invoice": inv, "payments": payments}


@router.post("/invoices/{invoice_id}/post-to-gl")
async def retry_invoice_gl(invoice_id: str, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _AP_ROLES)
    tenant_id = _tenant_of(current_user)
    inv = await db.ap_invoices.find_one({"tenant_id": tenant_id, "id": invoice_id}, {"_id": 0})
    if not inv:
        raise HTTPException(status_code=404, detail="Fatura bulunamadı")
    if inv.get("status") == "void":
        raise HTTPException(status_code=409, detail="Void fatura muhasebeleştirilemez")
    entry = await _post_invoice_to_gl(tenant_id, inv, _actor_id(current_user))
    stored = await db.ap_invoices.find_one({"tenant_id": tenant_id, "id": invoice_id}, {"_id": 0})
    return {"invoice": stored or inv, "entry": entry}


@router.post("/payments/{payment_id}/post-to-gl")
async def retry_payment_gl(payment_id: str, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _AP_ROLES)
    tenant_id = _tenant_of(current_user)
    payment = await db.ap_payments.find_one({"tenant_id": tenant_id, "id": payment_id}, {"_id": 0})
    if not payment:
        raise HTTPException(status_code=404, detail="Ödeme bulunamadı")
    inv = await db.ap_invoices.find_one(
        {"tenant_id": tenant_id, "id": payment["invoice_id"]},
        {"_id": 0},
    )
    if not inv:
        raise HTTPException(status_code=404, detail="Fatura bulunamadı")
    entry = await _post_payment_to_gl(tenant_id, inv, payment, _actor_id(current_user))
    stored = await db.ap_payments.find_one({"tenant_id": tenant_id, "id": payment_id}, {"_id": 0})
    return {"payment": stored or payment, "entry": entry}


@router.post("/invoices/{invoice_id}/void")
async def void_invoice(invoice_id: str, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _AP_ROLES)
    tenant_id = _tenant_of(current_user)
    inv = await db.ap_invoices.find_one({"tenant_id": tenant_id, "id": invoice_id}, {"_id": 0})
    if not inv:
        raise HTTPException(status_code=404, detail="Fatura bulunamadı")
    if inv.get("status") == "void":
        return {"invoice": inv}
    payments = await db.ap_payments.find({"tenant_id": tenant_id, "invoice_id": invoice_id}, {"_id": 0}).to_list(1)
    if payments:
        raise HTTPException(status_code=409, detail="Ödemesi olan fatura void edilemez")
    reversal = await _reverse_invoice_gl(tenant_id, inv, _actor_id(current_user))
    await db.ap_invoices.update_one(
        {"tenant_id": tenant_id, "id": invoice_id},
        {
            "$set": {
                "status": "void",
                "active_matched_po": None,
                "updated_at": _now_iso(),
                "voided_by": _actor_id(current_user),
                "gl_reversal_entry_id": reversal.get("id") if reversal else None,
                "gl_status": "reversed" if reversal else inv.get("gl_status"),
            }
        },
    )
    inv = await db.ap_invoices.find_one({"tenant_id": tenant_id, "id": invoice_id}, {"_id": 0})
    return {"invoice": inv}


@router.post("/invoices/{invoice_id}/payments")
async def apply_payment(invoice_id: str, payload: PaymentIn, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _AP_ROLES)
    tenant_id = _tenant_of(current_user)

    inv = await db.ap_invoices.find_one({"tenant_id": tenant_id, "id": invoice_id}, {"_id": 0})
    if not inv:
        raise HTTPException(status_code=404, detail="Fatura bulunamadı")
    if inv.get("status") == "void":
        raise HTTPException(status_code=409, detail="Void faturaya ödeme yapılamaz")

    idem = (payload.idempotency_key or "").strip() or None
    if idem:
        await _ensure_payment_idem(tenant_id)
        existing = await db.ap_payments.find_one(
            {"tenant_id": tenant_id, "idempotency_key": idem},
            {"_id": 0},
        )
        if existing:
            inv = await _recalc_invoice(tenant_id, invoice_id)
            return {"invoice": inv, "payment": existing, "idempotent_replay": True}

    total = float(inv.get("total_amount", 0) or 0)
    already = float(inv.get("paid_amount", 0) or 0)
    remaining = round(total - already, 2)
    amount = round(float(payload.amount), 2)
    if amount > remaining + _EPS:
        raise HTTPException(
            status_code=400,
            detail=f"Ödeme kalan bakiyeyi aşıyor (kalan={remaining})",
        )

    now = _now_iso()
    payment = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "invoice_id": invoice_id,
        "supplier_id": inv.get("supplier_id"),
        "amount": amount,
        "paid_at": payload.paid_at or now,
        "method": payload.method,
        "reference": (payload.reference or "").strip() or None,
        "idempotency_key": idem,
        "created_at": now,
        "created_by": _actor_id(current_user),
    }
    try:
        await db.ap_payments.insert_one(dict(payment))
    except DuplicateKeyError:
        existing = await db.ap_payments.find_one({"tenant_id": tenant_id, "idempotency_key": idem}, {"_id": 0})
        inv = await _recalc_invoice(tenant_id, invoice_id)
        return {"invoice": inv, "payment": existing, "idempotent_replay": True}

    await _post_payment_to_gl(tenant_id, inv, payment, _actor_id(current_user))
    inv = await _recalc_invoice(tenant_id, invoice_id)
    stored_payment = await db.ap_payments.find_one(
        {"tenant_id": tenant_id, "id": payment["id"]},
        {"_id": 0},
    )
    return {"invoice": inv, "payment": stored_payment or payment}


# ─────────────────────────────────────────────────────────────────────
# Aging
# ─────────────────────────────────────────────────────────────────────
def _days_between(d1: str, d2: str) -> int:
    try:
        a = date.fromisoformat(d1[:10])
        b = date.fromisoformat(d2[:10])
        return (a - b).days
    except (ValueError, TypeError):
        return 0


@router.get("/aging")
async def aging(
    as_of: str | None = Query(None),
    current_user: User = Depends(get_current_user),
):
    _require_role(current_user, _READ_ROLES)
    tenant_id = _tenant_of(current_user)
    ref = (as_of or _today())[:10]

    invoices = await db.ap_invoices.find({"tenant_id": tenant_id, "status": {"$in": ["open", "partial"]}}, {"_id": 0}).to_list(50000)

    buckets = {"current": 0.0, "d1_30": 0.0, "d31_60": 0.0, "d61_90": 0.0, "d90_plus": 0.0}
    by_supplier: dict[str, dict] = {}
    total_outstanding = 0.0
    for inv in invoices:
        bal = round(
            float(inv.get("total_amount", 0) or 0) - float(inv.get("paid_amount", 0) or 0),
            2,
        )
        if bal <= _EPS:
            continue
        overdue = _days_between(ref, inv.get("due_date", ref))
        if overdue <= 0:
            bk = "current"
        elif overdue <= 30:
            bk = "d1_30"
        elif overdue <= 60:
            bk = "d31_60"
        elif overdue <= 90:
            bk = "d61_90"
        else:
            bk = "d90_plus"
        buckets[bk] += bal
        total_outstanding += bal
        sid = inv.get("supplier_id")
        srow = by_supplier.setdefault(sid, {"supplier_id": sid, "supplier_name": inv.get("supplier_name"), "outstanding": 0.0, "invoice_count": 0})
        srow["outstanding"] += bal
        srow["invoice_count"] += 1

    for srow in by_supplier.values():
        srow["outstanding"] = round(srow["outstanding"], 2)
    return {
        "as_of": ref,
        "buckets": {k: round(v, 2) for k, v in buckets.items()},
        "total_outstanding": round(total_outstanding, 2),
        "by_supplier": sorted(by_supplier.values(), key=lambda r: r["outstanding"], reverse=True),
    }
