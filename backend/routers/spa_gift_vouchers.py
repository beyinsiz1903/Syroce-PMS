"""SPA gift vouchers: sold as a prepaid balance, used as payment on a SPA sale.

The sale is not revenue. The money goes into the cashier shift as a
prepayment; revenue and VAT come later from the SPA charge the voucher pays.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.booking_atomicity import with_resource_locks
from core.department_folio import money
from core.scheduled_guest_services import timezone_for
from core.security import get_current_user
from core.spa_mice_authz import require_catalog, require_finance, require_spa_ops
from core.tenant_db import get_system_db
from models.schemas import User

router = APIRouter(prefix="/api/spa/gift-vouchers", tags=["spa"])

_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
VOUCHER_CURRENCY = "TRY"


def new_code() -> str:
    return "SPA-" + "".join(secrets.choice(_ALPHABET) for _ in range(10))


def normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum() or ch == "-").strip("-")


class VoucherIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    amount: Decimal = Field(gt=0, le=1000000, decimal_places=2)
    currency: str = Field(default=VOUCHER_CURRENCY, pattern=r"^[A-Z]{3}$")
    purchaser_name: str = Field(min_length=2, max_length=120)
    recipient_name: str | None = Field(default=None, max_length=120)
    valid_until: date | None = None
    payment_method: Literal["cash", "card", "bank_transfer"]
    note: str | None = Field(default=None, max_length=300)
    request_id: uuid.UUID


class RedeemIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str = Field(min_length=4, max_length=40)
    appointment_id: str = Field(min_length=1, max_length=128)
    amount: Decimal = Field(gt=0, le=1000000, decimal_places=2)
    request_id: uuid.UUID


def voucher_state(row: dict, today: str) -> str:
    if row.get("status") == "cancelled":
        return "cancelled"
    if row.get("valid_until") and today > row["valid_until"]:
        return "expired"
    if money(row.get("balance", 0)) == 0:
        return "used"
    return "active"


def _view(row: dict, today: str) -> dict:
    out = {k: v for k, v in row.items() if k != "_id"}
    out["state"] = voucher_state(row, today)
    return out


async def _today(db, tenant_id) -> str:
    zone = await timezone_for(db, tenant_id)
    return datetime.now(zone).date().isoformat()


@router.get("")
async def list_vouchers(code: str | None = None, current_user: User = Depends(get_current_user)) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    query = {"tenant_id": current_user.tenant_id}
    if code:
        query["code"] = normalize_code(code)
    rows = await db.spa_gift_vouchers.find(query, {"_id": 0}).sort("created_at", -1).to_list(200)
    today = await _today(db, current_user.tenant_id)
    return {"vouchers": [_view(row, today) for row in rows]}


@router.post("", status_code=201)
async def sell_voucher(body: VoucherIn, current_user: User = Depends(get_current_user)) -> dict:
    require_finance(current_user)
    if body.currency != VOUCHER_CURRENCY:
        raise HTTPException(422, "Hediye çeki şimdilik TL olarak satılır")
    db = get_system_db()
    tid = current_user.tenant_id
    today = await _today(db, tid)
    valid_until = body.valid_until or (date.fromisoformat(today) + timedelta(days=365))
    if valid_until.isoformat() < today:
        raise HTTPException(422, "Geçerlilik tarihi bugünden önce olamaz")
    request_key = str(body.request_id)
    await db.spa_gift_vouchers.create_index([("tenant_id", 1), ("code", 1)], unique=True, name="uniq_spa_voucher_code")

    async def commit(session):
        existing = await db.spa_gift_vouchers.find_one({"tenant_id": tid, "request_id": request_key}, {"_id": 0}, session=session)
        if existing:
            if money(existing["amount"]) != money(body.amount) or existing["purchaser_name"] != body.purchaser_name:
                raise HTTPException(409, "Aynı işlem numarasıyla farklı hediye çeki gönderildi")
            return existing
        from domains.pms.cashier_service import record_cash_transaction

        voucher_id = str(uuid.uuid4())
        code = new_code()
        await record_cash_transaction(
            tenant_id=tid, amount=float(body.amount), method=body.payment_method, direction="in",
            description=f"SPA hediye çeki satışı {code}", txn_type="manual_in", ref_type="gift_voucher",
            ref_id=voucher_id, created_by=current_user.id, created_by_name=current_user.name,
            idempotency_key=f"spa-voucher:{request_key}", require_open_shift=True, currency=body.currency,
            session=session)
        amount = str(body.amount.quantize(Decimal(".01")))
        row = {"id": voucher_id, "tenant_id": tid, "code": code, "amount": amount, "balance": amount,
               "currency": body.currency, "purchaser_name": body.purchaser_name, "recipient_name": body.recipient_name,
               "valid_until": valid_until.isoformat(), "payment_method": body.payment_method, "note": body.note,
               "status": "active", "redemptions": [], "request_id": request_key, "sold_on": today,
               "created_at": datetime.now(UTC).isoformat(), "created_by": current_user.username}
        await db.spa_gift_vouchers.insert_one(dict(row), session=session)
        return row

    row = await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection="spa_locks",
                                    resources=[("gift_voucher_request", request_key)], callback=commit)
    return _view(row, today)


@router.post("/redeem")
async def redeem_voucher(body: RedeemIn, current_user: User = Depends(get_current_user)) -> dict:
    """Reserve part of the balance as payment for one SPA appointment."""
    require_spa_ops(current_user)
    db = get_system_db()
    tid = current_user.tenant_id
    code = normalize_code(body.code)
    today = await _today(db, tid)
    voucher = await db.spa_gift_vouchers.find_one({"tenant_id": tid, "code": code}, {"_id": 0, "id": 1})
    if not voucher:
        raise HTTPException(404, "Hediye çeki bulunamadı")
    request_key = str(body.request_id)

    async def commit(session):
        current = await db.spa_gift_vouchers.find_one({"tenant_id": tid, "id": voucher["id"]}, session=session)
        done = next((r for r in current.get("redemptions", []) if r["request_id"] == request_key), None)
        if done:
            if done["appointment_id"] != body.appointment_id or money(done["amount"]) != money(body.amount):
                raise HTTPException(409, "Aynı işlem numarasıyla farklı kullanım gönderildi")
            return {**done, "replayed": True}
        state = voucher_state(current, today)
        if state != "active":
            raise HTTPException(409, {"expired": "Hediye çekinin süresi dolmuş", "used": "Hediye çekinin bakiyesi kalmadı",
                                      "cancelled": "Hediye çeki iptal edilmiş"}[state])
        appt = await db.spa_appointments.find_one({"tenant_id": tid, "id": body.appointment_id}, session=session)
        if not appt:
            raise HTTPException(404, "Randevu bulunamadı")
        if appt.get("status") not in ("scheduled", "in_progress"):
            raise HTTPException(409, "Hediye çeki yalnız açık randevuda kullanılır")
        if appt.get("charge_to_room") or appt.get("reservation_id"):
            raise HTTPException(409, "Oda hesabına yazılan randevuda hediye çeki kullanılmaz; ödeme çıkışta folyodan alınır")
        if appt.get("gift_voucher"):
            raise HTTPException(409, "Bu randevuda zaten hediye çeki kullanıldı")
        if str(appt.get("currency") or "").upper() != current["currency"]:
            raise HTTPException(409, "Randevu ve hediye çeki aynı para biriminde olmalı")
        amount = money(body.amount).quantize(Decimal(".01"))
        if amount > money(current["balance"]):
            raise HTTPException(409, f"Bakiye yetersiz: {current['balance']} {current['currency']}")
        if amount > money(appt.get("price", 0)):
            raise HTTPException(409, "Kullanım tutarı randevu bedelini aşamaz")
        redemption = {"id": str(uuid.uuid4()), "request_id": request_key, "appointment_id": body.appointment_id,
                      "amount": str(amount), "status": "reserved", "at": datetime.now(UTC).isoformat(),
                      "by": current_user.username}
        new_balance = money(current["balance"]) - amount
        changed = await db.spa_gift_vouchers.update_one(
            {"tenant_id": tid, "id": current["id"], "balance": current["balance"]},
            {"$set": {"balance": str(new_balance)}, "$push": {"redemptions": redemption}}, session=session)
        if changed.modified_count != 1:
            raise HTTPException(409, "Hediye çeki eşzamanlı kullanıldı; tekrar deneyin")
        marked = await db.spa_appointments.update_one(
            {"tenant_id": tid, "id": body.appointment_id, "status": appt["status"], "gift_voucher": None},
            {"$set": {"gift_voucher": {"voucher_id": current["id"], "code": current["code"], "amount": str(amount),
                                       "redemption_id": redemption["id"]}}}, session=session)
        if marked.modified_count != 1:
            raise HTTPException(409, "Randevu eşzamanlı değişti")
        return {**redemption, "balance": str(new_balance), "replayed": False}

    return await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection="spa_locks",
                                     resources=[("gift_voucher", voucher["id"]), ("appointment", body.appointment_id)],
                                     callback=commit)


class CancelIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=3, max_length=300)
    refund_method: Literal["cash", "card", "bank_transfer"]


@router.post("/{voucher_id}/cancel")
async def cancel_voucher(voucher_id: str, body: CancelIn, current_user: User = Depends(get_current_user)) -> dict:
    """Cancel an unused voucher and pay the full amount back through the cashier."""
    require_catalog(current_user)
    require_finance(current_user)
    db = get_system_db()
    tid = current_user.tenant_id

    async def commit(session):
        voucher = await db.spa_gift_vouchers.find_one({"tenant_id": tid, "id": voucher_id}, session=session)
        if not voucher:
            raise HTTPException(404, "Hediye çeki bulunamadı")
        if voucher.get("status") == "cancelled":
            return {"ok": True, "replayed": True}
        if any(r.get("status") in ("reserved", "settled") for r in voucher.get("redemptions", [])):
            raise HTTPException(409, "Kullanılmış hediye çeki iptal edilemez")
        from domains.pms.cashier_service import record_cash_transaction

        await record_cash_transaction(
            tenant_id=tid, amount=float(money(voucher["balance"])), method=body.refund_method, direction="out",
            description=f"SPA hediye çeki iadesi {voucher['code']}", txn_type="refund", ref_type="gift_voucher",
            ref_id=voucher_id, created_by=current_user.id, created_by_name=current_user.name,
            idempotency_key=f"spa-voucher-cancel:{voucher_id}", require_open_shift=True,
            currency=voucher["currency"], session=session)
        await db.spa_gift_vouchers.update_one({"tenant_id": tid, "id": voucher_id, "status": voucher["status"]},
            {"$set": {"status": "cancelled", "balance": "0.00", "cancel_reason": body.reason,
                      "cancelled_at": datetime.now(UTC).isoformat(), "cancelled_by": current_user.username}}, session=session)
        return {"ok": True, "replayed": False}

    return await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection="spa_locks",
                                     resources=[("gift_voucher", voucher_id)], callback=commit)
