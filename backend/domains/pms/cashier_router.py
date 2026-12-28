import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request

from core.business_date_service import ensure_business_date_initialized, stamp_open_business_date
from core.database import db
from core.folio_ledger_service import FolioLedgerService
from core.laundry_charge_void import LaundryChargeVoid
from core.laundry_money import laundry_currency, laundry_money_snapshot
from core.laundry_service_date import laundry_service_date, validate_laundry_stay_day
from core.laundry_tax import laundry_tax_snapshot, laundry_vat_rate
from core.security import get_current_user
from core.tenant_db import get_current_tenant_id, get_system_db
from models.schemas import User
from modules.pms_core.role_permission_service import (
    require_any_op,
    require_module_role,  # v99 DW
    require_op,  # v94 DW
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["PMS / Cashier"])

_ledger = FolioLedgerService()

# Tek-açık-vardiya garantisi için partial unique index
_SHIFT_INDEX_LOCK = asyncio.Lock()
_SHIFT_INDEX_CREATED = False
_SHIFT_INDEX_LAST_ATTEMPT = 0.0

_FX_RECEIPT_RE = re.compile(
    r"\[Döviz Çevirici\]\s*[\d.,]+\s+[A-Z]{3}\s*=\s*([\d.,]+)\s+([A-Z]{3})",
    re.IGNORECASE,
)
_SHIFT_INDEX_RETRY_BACKOFF_SEC = 60.0

_CASH_DENOMINATIONS_MINOR = {
    "cash_200": 20000, "cash_100": 10000, "cash_50": 5000, "cash_20": 2000, "cash_10": 1000, "cash_5": 500,
    "cash_1": 100, "coin_1": 100, "coin_050": 50, "coin_025": 25, "coin_010": 10, "coin_005": 5, "coin_001": 1,
}


def _cashier_number(value, label, *, positive=False, money=True):
    """Reject malformed/non-finite money instead of silently substituting 0/1."""
    try:
        if isinstance(value, bool) or value is None:
            raise ValueError
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > Decimal("1e9") or (positive and amount == 0):
            raise ValueError
        if money and amount != amount.quantize(Decimal("0.01")):
            raise ValueError
        return float(amount)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise HTTPException(400, f"{label} geçerli, sonlu ve {'sıfırdan büyük' if positive else 'negatif olmayan'} olmalıdır") from exc


async def _ensure_shift_indexes() -> None:
    """Tek-açık-vardiya partial unique index'i oluşturur (idempotent)."""
    global _SHIFT_INDEX_CREATED, _SHIFT_INDEX_LAST_ATTEMPT
    if _SHIFT_INDEX_CREATED:
        return
    now = time.monotonic()
    if (now - _SHIFT_INDEX_LAST_ATTEMPT) < _SHIFT_INDEX_RETRY_BACKOFF_SEC:
        return
    async with _SHIFT_INDEX_LOCK:
        if _SHIFT_INDEX_CREATED:
            return
        _SHIFT_INDEX_LAST_ATTEMPT = time.monotonic()
        try:
            await db.cashier_shifts.create_index(
                [("tenant_id", 1), ("status", 1)],
                unique=True,
                partialFilterExpression={"status": "open"},
                name="uniq_tenant_open_shift",
                background=True,
            )
            _SHIFT_INDEX_CREATED = True
            logger.info("cashier_shifts: ensured unique (tenant_id, status=open) index")
        except Exception as exc:
            logger.warning(
                "cashier_shifts: index creation failed (will retry in %ss): %s",
                int(_SHIFT_INDEX_RETRY_BACKOFF_SEC),
                exc,
            )


async def _find_active_booking_by_room(tenant_id: str, room_number: str) -> dict | None:
    """Join the canonical same-tenant room_id; never choose an arbitrary stay."""
    if not room_number:
        return None
    number = str(room_number).strip()
    rooms = await db.rooms.find({"tenant_id": tenant_id, "room_number": number}, {"_id": 0}).to_list(2)
    if not rooms:
        return None
    if len(rooms) != 1:
        raise HTTPException(409, "Oda numarası tekil değil; oda kayıtlarını kontrol edin")
    rows = await db.bookings.find({"tenant_id": tenant_id, "status": {"$in": ["checked_in", "in_house"]}, "$or": [
        {"room_id": rooms[0]["id"]},
        {"room_id": {"$in": [None, ""]}, "room_number": number},
    ]}, {"_id": 0}).to_list(2)
    if len(rows) > 1:
        raise HTTPException(409, "Odada birden fazla aktif konaklama var; hedefi rezervasyon detayından seçin")
    return rows[0] if rows else None


async def _find_open_folio_for_booking(tenant_id: str, booking_id: str) -> dict | None:
    """Financial callers may use only one unambiguous open folio."""
    if not booking_id:
        return None
    from modules.pms_core.folio_selection import select_booking_folio
    return await select_booking_folio(db, tenant_id, booking_id)


def _safe_float(val, default=0.0):
    try:
        return float(val or default)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail=f"Invalid numeric value: {val}")


def _safe_int(val, default=0):
    try:
        return int(val or default)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail=f"Invalid integer value: {val}")


@router.get("/cashier/current-shift")
async def get_current_shift(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_op("post_payment", "view_finance_reports")),
):
    await _ensure_shift_indexes()
    from domains.pms.cashier_service import reconcile_open_shift_payments, summarize_shift_transactions

    await reconcile_open_shift_payments(current_user.tenant_id)
    shift = await db.cashier_shifts.find_one({"tenant_id": current_user.tenant_id, "status": "open"}, sort=[("opened_at", -1)])
    if shift:
        shift["id"] = str(shift.pop("_id"))
        # Embedded transactions array (Atlas 500-koleksiyon limiti pattern'i)
        txns = list(shift.pop("transactions", []) or [])
        summary = summarize_shift_transactions(txns)
        # En yeni önce
        foreign = {cur: {"expected": b["expected_minor"] / 100, "try_value": b["try_minor"] / 100}
                   for cur, b in expected_cash_by_currency({"transactions": txns}).items()}
        txns.sort(key=lambda t: t.get("created_at") or "", reverse=True)
        return {"shift": shift, "transactions": txns[:200], "summary": summary, "expected_by_currency": foreign}
    return {"shift": None, "transactions": [], "summary": None}


@router.post("/cashier/open-shift")
async def open_shift(
    body: dict = Body({}),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v94 DW
):
    await _ensure_shift_indexes()
    existing = await db.cashier_shifts.find_one({"tenant_id": current_user.tenant_id, "status": "open"})
    if existing:
        raise HTTPException(status_code=400, detail="Zaten açık bir vardiya var")
    now = datetime.utcnow()
    opening_amount = _cashier_number(body.get("opening_amount", 0), "Açılış tutarı")
    doc = {
        "_id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "cashier_name": current_user.name if hasattr(current_user, "name") else current_user.email,
        "cashier_email": current_user.email,
        "opening_amount": opening_amount,
        "cash_in": 0,
        "cash_out": 0,
        "status": "open",
        "opened_at": now.isoformat(),
        "opened_by": current_user.email,
        "opened_by_name": current_user.name if hasattr(current_user, "name") else current_user.email,
        "denominations": body.get("denomination_counts", body.get("denominations", {})),
    }
    await stamp_open_business_date(db, current_user.tenant_id, doc)
    try:
        await db.cashier_shifts.insert_one(doc)
    except Exception as e:
        # partial unique index yarış kazanıldı → 400
        if "duplicate key" in str(e).lower() or "E11000" in str(e):
            raise HTTPException(status_code=400, detail="Zaten açık bir vardiya var")
        raise
    doc["id"] = doc.pop("_id")
    return {"shift": doc}


@router.post("/cashier/close-shift")
async def close_shift(
    body: dict = Body({}),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v94 DW
):
    from domains.pms.cashier_service import reconcile_open_shift_payments

    tenant_scope = {"tenant_id": current_user.tenant_id}
    shift_id = body.get("shift_id")
    if shift_id is not None and (not isinstance(shift_id, str) or not shift_id or len(shift_id) > 120):
        raise HTTPException(400, "Kasa vardiyası kimliği geçersiz.")
    counted_amount = _cashier_number(body.get("counted_amount"), "Sayılan tutar")
    notes = body.get("notes", "")
    if not isinstance(notes, str) or len(notes) > 2000:
        raise HTTPException(400, "Kapanış açıklaması geçersiz (en fazla 2000 karakter).")
    notes = notes.strip()
    denominations = body.get("denomination_counts", body.get("denominations"))
    if denominations is not None:
        if not isinstance(denominations, dict) or not denominations.keys() <= _CASH_DENOMINATIONS_MINOR.keys():
            raise HTTPException(400, "Kasa kupürleri geçersiz.")
        if any(type(count) is not int or not 0 <= count <= 10**9 for count in denominations.values()):
            raise HTTPException(400, "Kasa kupür adetleri negatif olmayan tam sayılar olmalıdır.")
        counted_minor = sum(_CASH_DENOMINATIONS_MINOR[key] * count for key, count in denominations.items())
        if counted_minor != round(counted_amount * 100):
            raise HTTPException(409, "Kupür toplamı sayılan tutarla uyuşmuyor. Sayımı kontrol edin.")

    await reconcile_open_shift_payments(current_user.tenant_id)
    query = {**tenant_scope, "_id": shift_id} if shift_id else {**tenant_scope, "status": "open"}
    shift = await db.cashier_shifts.find_one(query)
    if not shift:
        raise HTTPException(404, "Kasa vardiyası bulunamadı.")
    if shift.get("status") == "closed" and shift_id and shift.get("closed_by_id") == current_user.id and (
        shift.get("closing_try_amount", shift.get("closing_amount")), shift.get("closing_notes"),
        shift.get("closing_denominations") or {},
    ) == (counted_amount, notes, denominations or {}):
        return _close_shift_response(shift)
    if shift.get("status") != "open":
        raise HTTPException(409, "Bu kasa vardiyası kapanmış. Vardiya raporunu kontrol edin.")
    if shift.get("mice_pending_ids") or shift.get("spa_pending_ids"):
        raise HTTPException(409, "Bekleyen banket veya SPA finans işlemi var; önce tamamlayıp yenileyin")
    now = datetime.utcnow()
    expected = round(
        _safe_float(shift.get("opening_amount", 0))
        + _safe_float(shift.get("cash_in", 0))
        - _safe_float(shift.get("cash_out", 0)), 2,
    )
    if "expected_amount" in body and (type(body["expected_amount"]) not in {int, float} or body["expected_amount"] != expected):
        raise HTTPException(409, "Sayım sırasında kasa hareketleri değişti. Güncel beklenen tutarı kontrol edin.")
    currency_counts, foreign_booked_minor, foreign_counted_minor = _foreign_count(body, shift)
    # With a per-currency count, counted_amount is the TL drawer only; foreign
    # notes are valued at the shift's own booked rate into the TL total.
    closing_total = round(counted_amount + foreign_counted_minor / 100, 2)
    difference = round(closing_total - expected, 2)
    try_difference = round(counted_amount - (expected - foreign_booked_minor / 100), 2)
    if (abs(try_difference) >= 50 or any(row["difference"] for row in currency_counts.values())) and not notes:
        raise HTTPException(400, "50 TL ve üzeri kasa farkında veya döviz farkında açıklama zorunludur.")
    if currency_counts and abs(difference) >= 50 and not notes:
        raise HTTPException(400, "50 TL ve üzeri kasa farkında açıklama zorunludur.")
    close_business_date = (await ensure_business_date_initialized(db, current_user.tenant_id))["business_date"]
    values = {
        "status": "closed", "closed_at": now.isoformat(), "closing_amount": closing_total,
        "expected_amount": expected, "difference": difference, "closing_denominations": denominations or {},
        **({"currency_counts": currency_counts, "closing_try_amount": counted_amount,
            "try_difference": try_difference} if currency_counts else {}),
        "closed_by": current_user.email, "closed_by_name": getattr(current_user, "name", None) or current_user.email,
        "closed_by_id": current_user.id, "closing_notes": notes, "closed_business_date": close_business_date,
    }
    closed = await db.cashier_shifts.update_one(
        {"_id": shift["_id"], **tenant_scope, "status": "open",
         "opening_amount": shift.get("opening_amount"), "cash_in": shift.get("cash_in"), "cash_out": shift.get("cash_out"),
         "$and": [
             {"$or": [{"mice_pending_ids": {"$exists": False}}, {"mice_pending_ids": {"$size": 0}}]},
             {"$or": [{"spa_pending_ids": {"$exists": False}}, {"spa_pending_ids": {"$size": 0}}]},
         ]},
        {"$set": values},
    )
    if closed.matched_count == 0:
        raise HTTPException(409, "Vardiya değişti veya bekleyen işlem var. Sayımı yenileyip kontrol edin.")
    return _close_shift_response(values)


def expected_cash_by_currency(shift: dict) -> dict[str, dict]:
    """Cash that should be in the drawer per currency, in that currency's own units.

    ``cash_in``/``cash_out`` hold TRY equivalents, so a drawer with dollars and
    euros can't be checked against a TRY count alone. Each foreign currency
    keeps its net amount and the TRY value booked for it, which gives the rate
    used to value the counted notes back into the shift total.
    """
    buckets: dict[str, dict] = {}
    for txn in shift.get("transactions") or []:
        if (txn.get("method") or "").lower() != "cash":
            continue
        currency = (txn.get("currency") or "TRY").upper()
        if currency == "TRY":
            continue
        sign = 1 if txn.get("direction") == "in" else -1
        bucket = buckets.setdefault(currency, {"expected_minor": 0, "try_minor": 0})
        bucket["expected_minor"] += sign * round(_safe_float(txn.get("original_amount") or txn.get("amount")) * 100)
        bucket["try_minor"] += sign * round(_safe_float(txn.get("amount")) * 100)
    return {cur: b for cur, b in buckets.items() if b["expected_minor"] or b["try_minor"]}


def _foreign_count(body: dict, shift: dict) -> tuple[dict, int, int]:
    """Validate a per-currency count. Returns detail, foreign TRY booked, foreign TRY counted."""
    raw = body.get("foreign_counts")
    expected = expected_cash_by_currency(shift)
    if raw is None:
        return {}, 0, 0
    if not isinstance(raw, dict) or len(raw) > 20:
        raise HTTPException(400, "Döviz sayımı geçersiz.")
    missing = sorted(set(expected) - set(raw))
    if missing:
        raise HTTPException(422, "Kasada beklenen dövizler sayılmadı: " + ", ".join(missing))
    detail, booked, counted_try = {}, 0, 0
    for currency, amount in raw.items():
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency) or currency == "TRY":
            raise HTTPException(400, "Döviz kodu üç büyük harf olmalı; TL kupür sayımına girer.")
        counted = round(_cashier_number(amount, f"{currency} sayımı") * 100)
        bucket = expected.get(currency, {"expected_minor": 0, "try_minor": 0})
        exp_minor, try_minor = bucket["expected_minor"], bucket["try_minor"]
        rate = (try_minor / exp_minor) if exp_minor else None
        if counted and rate is None:
            raise HTTPException(422, f"Vardiyada {currency} hareketi yok; sayılan {currency} için kur bilinmiyor.")
        value = round(counted * rate) if rate else 0
        booked += try_minor
        counted_try += value
        detail[currency] = {"expected": exp_minor / 100, "counted": counted / 100, "difference": (counted - exp_minor) / 100,
                            "rate": round(rate, 6) if rate else None, "counted_try": value / 100}
    return detail, booked, counted_try


def _close_shift_response(shift: dict) -> dict:
    return {
        "status": "closed", "counted_amount": shift["closing_amount"], "expected_amount": shift["expected_amount"],
        "difference": shift["difference"], "closed_at": shift["closed_at"], "closed_by": shift["closed_by"],
        "closed_by_name": shift.get("closed_by_name"), "closing_notes": shift["closing_notes"],
        **({"currency_counts": shift["currency_counts"], "try_difference": shift.get("try_difference")}
           if shift.get("currency_counts") else {}),
    }


@router.post("/cashier/handover-shift")
async def handover_shift(
    request: Request,
    body: dict = Body(...),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v94 DW
):
    from core._pwd import BcryptContext

    pwd_ctx = BcryptContext()

    # Task-51 — brute-force throttle on the financial PIN-equivalent gate.
    # Two layered sliding windows (per-operator-user-id + per-IP), each
    # capped at 6 attempts / 900s, always_on (cannot be disabled via
    # DISABLE_AUTH_THROTTLE). Both layers are checked BEFORE the bcrypt
    # verify so over-budget attackers don't incur the bcrypt cost or
    # produce DB load per attempt. The throttle is applied even before
    # the open-shift / target lookup so a 404/401 attacker can't dodge
    # the rate limit by spraying against a closed-shift state.
    from security.auth_throttle import (
        CASHIER_HANDOVER_IP,
        CASHIER_HANDOVER_USER,
        client_ip,
    )
    from security.auth_throttle import enforce as _throttle

    _ip = client_ip(request)
    await _throttle(
        CASHIER_HANDOVER_USER,
        f"handover:{current_user.id}",
        "vardiya devir denemesi",
    )
    await _throttle(
        CASHIER_HANDOVER_IP,
        f"handover_ip:{_ip}",
        "vardiya devir denemesi",
    )

    shift = await db.cashier_shifts.find_one({"tenant_id": current_user.tenant_id, "status": "open"})
    if not shift:
        raise HTTPException(status_code=404, detail="Acik vardiya bulunamadi")

    target_email = body.get("target_email", "").strip()
    target_password = body.get("target_password", "").strip()
    if not target_email or not target_password:
        raise HTTPException(status_code=400, detail="Devir alacak kullanicinin e-posta ve sifresi gerekli")

    if target_email == current_user.email:
        raise HTTPException(status_code=400, detail="Vardiyayi kendinize devredemezsiniz")

    target_user = await db.users.find_one({"email": target_email, "tenant_id": current_user.tenant_id})
    if not target_user:
        raise HTTPException(status_code=401, detail="Kullanici bulunamadi veya ayni otele ait degil")

    stored_hash = target_user.get("hashed_password") or target_user.get("password_hash") or ""
    if not pwd_ctx.verify(target_password, stored_hash):
        raise HTTPException(status_code=401, detail="Sifre hatali. Devir alacak kisi kendi sifresini girmeli")

    # Credential gate passed — drain the per-user/per-IP throttle counters
    # so a legitimate operator who mistyped a few times before succeeding
    # isn't penalised for the rest of the 15-minute window.
    try:
        await CASHIER_HANDOVER_USER.reset(f"handover:{current_user.id}")
        await CASHIER_HANDOVER_IP.reset(f"handover_ip:{_ip}")
    except Exception:
        # Best-effort cache cleanup; failure here only means the legitimate
        # operator stays in their existing budget — never a hard error.
        pass

    # Only mutate/recover financial state after the receiving operator has
    # successfully authenticated.  Then reload the shift so the handover uses
    # the authoritative repaired counters.
    from domains.pms.cashier_service import reconcile_open_shift_payments

    await reconcile_open_shift_payments(current_user.tenant_id)
    shift = await db.cashier_shifts.find_one({"tenant_id": current_user.tenant_id, "status": "open"})
    if not shift:
        raise HTTPException(status_code=409, detail="Vardiya doğrulama sırasında kapandı/devredildi")
    if shift.get("mice_pending_ids") or shift.get("spa_pending_ids"):
        raise HTTPException(409, "Bekleyen banket veya SPA finans işlemi var; devir yapılmadı")

    target_name = target_user.get("name") or target_user.get("full_name") or target_email
    now = datetime.utcnow()
    expected = (
        _safe_float(shift.get("opening_amount", 0))
        + _safe_float(shift.get("cash_in", 0))
        - _safe_float(shift.get("cash_out", 0))
    )
    handover_business_date = (await ensure_business_date_initialized(db, current_user.tenant_id))["business_date"]

    handed_over = await db.cashier_shifts.update_one(
        {"_id": shift["_id"], "tenant_id": current_user.tenant_id, "status": "open", "cash_in": shift.get("cash_in"), "cash_out": shift.get("cash_out"), "$and": [
            {"$or": [{"mice_pending_ids": {"$exists": False}}, {"mice_pending_ids": {"$size": 0}}]},
            {"$or": [{"spa_pending_ids": {"$exists": False}}, {"spa_pending_ids": {"$size": 0}}]},
        ]},
        {
            "$set": {
                "status": "handed_over",
                "closed_at": now.isoformat(),
                "closing_amount": expected,
                "expected_amount": expected,
                "difference": 0,
                "closed_by": current_user.email,
                "closed_by_name": current_user.name if hasattr(current_user, "name") else current_user.email,
                "handover_to_email": target_email,
                "handover_to_name": target_name,
                "handover_at": now.isoformat(),
                "handover_note": body.get("note", ""),
                "closed_business_date": handover_business_date,
            }
        },
    )
    if handed_over.matched_count == 0:
        raise HTTPException(409, "Vardiya değişti veya bekleyen banket finans işlemi var; devir yapılmadı")
    new_doc = {
        "_id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "cashier_name": target_name,
        "cashier_email": target_email,
        "opening_amount": expected,
        "cash_in": 0,
        "cash_out": 0,
        "status": "open",
        "opened_at": now.isoformat(),
        "opened_by": target_email,
        "opened_by_name": target_name,
        "previous_shift_id": str(shift["_id"]),
        "handover_from_email": current_user.email,
        "handover_from_name": current_user.name if hasattr(current_user, "name") else current_user.email,
    }
    await stamp_open_business_date(db, current_user.tenant_id, new_doc)
    await db.cashier_shifts.insert_one(new_doc)
    new_doc["id"] = new_doc.pop("_id")
    return {
        "status": "handed_over",
        "previous_shift_closed": True,
        "new_shift": new_doc,
        "target_name": target_name,
    }


@router.post("/cashier/peer-verify")
async def peer_verify(
    request: Request,
    body: dict = Body(...),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v94 DW
):
    """Task-120 — mobile cashier PIN re-auth gate.

    The mobile cashier UI shows a PIN screen every shift before sensitive
    actions (open/close/refund, etc.). Without a throttle this gate can be
    brute-forced one tap at a time on an unattended terminal. Mirrors the
    Task-51 `/cashier/handover-shift` throttle pattern using the
    Mongo-backed cross-instance sliding window so a second tab / another
    replica cannot reset the budget.

    Body: { pin?: str, password?: str } — caller's own credential.
    Two layered always-on sliding windows (cap=10 / 900s):
      * per-operator-user-id (JWT-trusted; IP-rotation immune)
      * per-IP (defense-in-depth against distributed spray)
    The 11th wrong attempt in the window returns 429 with Retry-After.
    """
    from core._pwd import BcryptContext
    from security.auth_throttle import (
        CASHIER_PEER_VERIFY_IP,
        CASHIER_PEER_VERIFY_USER,
        client_ip,
    )
    from security.auth_throttle import enforce as _throttle

    _ip = client_ip(request)
    # Both throttle layers are checked BEFORE bcrypt verify so over-budget
    # attackers don't incur the bcrypt cost per attempt, and BEFORE any
    # user/shift lookup so a 401-attacker can't dodge the rate limit by
    # spraying against state that would otherwise short-circuit.
    await _throttle(
        CASHIER_PEER_VERIFY_USER,
        f"peer_verify:{current_user.id}",
        "PIN denemesi",
    )
    await _throttle(
        CASHIER_PEER_VERIFY_IP,
        f"peer_verify_ip:{_ip}",
        "PIN denemesi",
    )

    pin = (body.get("pin") or body.get("password") or "").strip()
    if not pin:
        raise HTTPException(status_code=400, detail="PIN gerekli")

    pwd_ctx = BcryptContext()
    me = await _find_peer_verify_user(current_user)
    if not me:
        raise HTTPException(status_code=401, detail="Kullanici dogrulanamadi")

    stored_hash = me.get("hashed_password") or me.get("password_hash") or ""
    if not pwd_ctx.verify(pin, stored_hash):
        raise HTTPException(status_code=401, detail="PIN hatali")

    # Credential gate passed — drain the per-user/per-IP throttle counters
    # so a legitimate operator who mistyped a few times before succeeding
    # isn't penalised for the rest of the 15-minute window.
    try:
        await CASHIER_PEER_VERIFY_USER.reset(f"peer_verify:{current_user.id}")
        await CASHIER_PEER_VERIFY_IP.reset(f"peer_verify_ip:{_ip}")
    except Exception:
        # Best-effort cache cleanup; failure here only means the legitimate
        # operator stays in their existing budget — never a hard error.
        pass

    return {"ok": True, "verified_at": datetime.utcnow().isoformat()}


async def _find_peer_verify_user(current_user: User) -> dict | None:
    """Load the signed-in user's credential row within the active hotel context."""
    active_tenant_id = get_current_tenant_id()
    if not active_tenant_id or not current_user.id:
        return None

    system_db = get_system_db()
    credential_row = await system_db.users.find_one(
        {
            "$or": [
                {"id": current_user.id},
                {"user_id": current_user.id},
            ],
        }
    )
    if not credential_row:
        return None

    credential_tenant_id = credential_row.get("tenant_id")
    if credential_tenant_id:
        if credential_tenant_id != active_tenant_id:
            return None
        if current_user.tenant_id and current_user.tenant_id != active_tenant_id:
            return None
        return credential_row

    current_role = getattr(current_user.role, "value", current_user.role)
    credential_role = getattr(credential_row.get("role"), "value", credential_row.get("role"))
    if current_role == "super_admin" and credential_role == "super_admin":
        return credential_row

    return None


@router.post("/cashier/manual-transaction")
async def manual_transaction(
    body: dict = Body(...),
    current_user: User = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
    _perm=Depends(require_op("post_payment")),  # v94 DW
):
    """
    Manuel kasa hareketi (Paid-Out / Cash-In / düzeltme).
    Body: { amount, direction: 'in'|'out', method: 'cash'|'card'..., description, type? }
    """
    from domains.pms.cashier_service import record_cash_transaction

    amount = _cashier_number(body.get("amount"), "Tutar", positive=True)
    direction = (body.get("direction") or "").lower()
    if direction not in {"in", "out"}:
        raise HTTPException(status_code=400, detail="Yön 'in' veya 'out' olmalı")
    method = (body.get("method") or "cash").lower()
    description = (body.get("description") or "").strip()
    if not description:
        raise HTTPException(status_code=400, detail="Açıklama zorunludur")
    txn_type = body.get("type") or ("paid_out" if direction == "out" else "manual_in")

    # Döviz: TRY default, fx_rate orijinal birim → TL çevrim katsayısı
    currency = str(body.get("currency") or "TRY").strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise HTTPException(400, "Geçerli üç harfli para birimi gereklidir")
    fx_rate = 1.0 if currency == "TRY" else _cashier_number(body.get("fx_rate"), "Yabancı para kuru", positive=True, money=False)
    original_amount = _cashier_number(body.get("original_amount", amount), "Orijinal tutar", positive=True)
    # amount: TL karşılığı; eğer client original_amount gönderdiyse onu kullan
    if currency != "TRY":
        amount = round(original_amount * fx_rate, 2)
        _cashier_number(amount, "TL karşılığı", positive=True)

    # Aktif vardiya zorunlu (tüm manuel işlemler için)
    shift = await db.cashier_shifts.find_one({"tenant_id": current_user.tenant_id, "status": "open"})
    if not shift:
        raise HTTPException(status_code=409, detail="Aktif kasa vardiyası yok. Önce 'Vardiya Aç' işlemini yapın.")

    txn = await record_cash_transaction(
        tenant_id=current_user.tenant_id,
        amount=amount,
        method=method,
        direction=direction,
        description=description,
        txn_type=txn_type,
        ref_type="manual",
        ref_id=None,
        created_by=current_user.email,
        created_by_name=getattr(current_user, "name", None) or current_user.email,
        currency=currency,
        fx_rate=fx_rate,
        original_amount=original_amount,
        idempotency_key=idempotency_key or None,
        require_open_shift=True,
    )
    if not txn:
        raise HTTPException(status_code=409, detail="İşlem kaydedilemedi: vardiya kapalı veya çakışma. Vardiyayı kontrol edip tekrar deneyin.")
    return {"ok": True, "transaction": txn}


@router.post("/cashier/currency-exchange")
async def currency_exchange(
    body: dict = Body(...),
    current_user: User = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
    _perm=Depends(require_op("post_payment")),
):
    """Convert physically received foreign cash to TRY without rewriting the payment."""
    tenant_id = current_user.tenant_id
    booking_id = str(body.get("booking_id") or "").strip()
    source_currency = str(body.get("source_currency") or "").strip().upper()
    source_amount = round(_safe_float(body.get("source_amount")), 2)
    rate = round(_safe_float(body.get("rate")), 6)
    note = str(body.get("note") or "").strip()[:500] or None
    if not booking_id:
        raise HTTPException(status_code=400, detail="Rezervasyon zorunludur")
    if source_currency not in {"USD", "EUR", "GBP", "CHF"}:
        raise HTTPException(status_code=400, detail="Desteklenmeyen kaynak döviz")
    if source_amount <= 0 or rate <= 0:
        raise HTTPException(status_code=400, detail="Tutar ve kur 0'dan büyük olmalı")

    booking = await db.bookings.find_one(
        {"tenant_id": tenant_id, "id": booking_id},
        {"_id": 0, "id": 1, "reservation_number": 1, "room_number": 1, "guest_name": 1},
    )
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")

    if idempotency_key:
        existing = await db.currency_exchanges.find_one(
            {"tenant_id": tenant_id, "idempotency_key": idempotency_key},
            {"_id": 0},
        )
        if existing:
            return {"ok": True, "exchange": existing, "idempotent": True}

    payments = await db.payments.find(
        {"tenant_id": tenant_id, "booking_id": booking_id, "voided": {"$ne": True}},
        {"_id": 0, "notes": 1, "received_amount": 1, "received_currency": 1},
    ).to_list(None)
    received_total = 0.0
    for payment in payments:
        if payment.get("received_currency") and str(payment["received_currency"]).upper() == source_currency:
            received_total += _safe_float(payment.get("received_amount"))
            continue
        match = _FX_RECEIPT_RE.search(str(payment.get("notes") or ""))
        if match and match.group(2).upper() == source_currency:
            received_total += _safe_float(match.group(1).replace(",", "."))
    exchanged_rows = await db.currency_exchanges.find(
        {
            "tenant_id": tenant_id,
            "booking_id": booking_id,
            "source_currency": source_currency,
            "status": "posted",
        },
        {"_id": 0, "source_amount": 1},
    ).to_list(None)
    exchanged_total = sum(_safe_float(row.get("source_amount")) for row in exchanged_rows)
    available = round(received_total - exchanged_total, 2)
    if source_amount > available + 0.001:
        raise HTTPException(
            status_code=409,
            detail=f"Bozdurulabilir {source_currency} bakiyesi {available:.2f}",
        )

    shift = await db.cashier_shifts.find_one({"tenant_id": tenant_id, "status": "open"})
    if not shift:
        raise HTTPException(status_code=409, detail="Aktif kasa vardiyası yok. Önce 'Vardiya Aç' işlemini yapın.")

    target_amount = round(source_amount * rate, 2)
    exchange_id = str(uuid.uuid4())
    now = datetime.utcnow().isoformat()
    actor_email = getattr(current_user, "email", None) or getattr(current_user, "username", None) or "system"
    common = {
        "exchange_id": exchange_id,
        "booking_id": booking_id,
        "room_number": booking.get("room_number"),
        "source_currency": source_currency,
        "source_amount": source_amount,
        "target_currency": "TRY",
        "target_amount": target_amount,
        "fx_rate": rate,
    }
    out_txn = {
        "id": str(uuid.uuid4()),
        "amount": target_amount,
        "method": "cash",
        "direction": "out",
        "type": "currency_exchange_out",
        "description": f"Döviz bozdurma: {source_amount:.2f} {source_currency} çıkış",
        "ref_type": "currency_exchange",
        "ref_id": exchange_id,
        "created_at": now,
        "timestamp": now,
        "created_by": actor_email,
        "created_by_name": getattr(current_user, "name", None) or actor_email,
        "idempotency_key": f"{idempotency_key}:out" if idempotency_key else None,
        "currency": source_currency,
        "original_amount": source_amount,
        **common,
    }
    in_txn = {
        "id": str(uuid.uuid4()),
        "amount": target_amount,
        "method": "cash",
        "direction": "in",
        "type": "currency_exchange_in",
        "description": f"Döviz bozdurma: {target_amount:.2f} TRY giriş",
        "ref_type": "currency_exchange",
        "ref_id": exchange_id,
        "created_at": now,
        "timestamp": now,
        "created_by": actor_email,
        "created_by_name": getattr(current_user, "name", None) or actor_email,
        "idempotency_key": f"{idempotency_key}:in" if idempotency_key else None,
        "currency": "TRY",
        "original_amount": target_amount,
        **common,
    }
    await stamp_open_business_date(db, tenant_id, out_txn)
    in_txn["business_date"] = out_txn.get("business_date")
    exchange = {
        "id": exchange_id,
        "tenant_id": tenant_id,
        "booking_id": booking_id,
        "reservation_number": booking.get("reservation_number"),
        "room_number": booking.get("room_number"),
        "guest_name": booking.get("guest_name"),
        "source_currency": source_currency,
        "source_amount": source_amount,
        "target_currency": "TRY",
        "target_amount": target_amount,
        "rate": rate,
        "note": note,
        "status": "posted",
        "business_date": out_txn.get("business_date"),
        "created_at": now,
        "created_by": actor_email,
        "idempotency_key": idempotency_key,
    }

    shift_filter = {"_id": shift["_id"], "tenant_id": tenant_id, "status": "open"}
    if idempotency_key:
        shift_filter["transactions.idempotency_key"] = {"$nin": [f"{idempotency_key}:out", f"{idempotency_key}:in"]}
    result = await db.cashier_shifts.update_one(
        shift_filter,
        {
            "$push": {"transactions": {"$each": [out_txn, in_txn]}},
            "$inc": {"cash_out": target_amount, "cash_in": target_amount},
        },
    )
    if result.matched_count != 1:
        if idempotency_key:
            existing = await db.currency_exchanges.find_one(
                {"tenant_id": tenant_id, "idempotency_key": idempotency_key},
                {"_id": 0},
            )
            if existing:
                return {"ok": True, "exchange": existing, "idempotent": True}
        raise HTTPException(status_code=409, detail="Kasa vardiyası değişti veya işlem daha önce kaydedildi")
    try:
        await db.currency_exchanges.insert_one({**exchange})
    except Exception:
        logger.exception("currency exchange audit insert failed exchange=%s", exchange_id)
        raise HTTPException(status_code=500, detail="Kasa hareketi oluştu ancak döviz işlem kaydı yazılamadı; yöneticiyi bilgilendirin")
    return {"ok": True, "exchange": exchange}


@router.get("/cashier/currency-exchanges")
async def list_currency_exchanges(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),
):
    rows = await db.currency_exchanges.find(
        {"tenant_id": current_user.tenant_id, "booking_id": str(booking_id), "status": "posted"},
        {"_id": 0},
    ).sort("created_at", -1).to_list(1000)
    return {"exchanges": rows}


@router.post("/cashier/bank-deposit")
async def bank_deposit(
    body: dict = Body(...),
    current_user: User = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
    _perm=Depends(require_op("post_payment")),
):
    """
    Kasadan bankaya nakit yatırma. Aktif nakit vardiyası zorunlu.
    Body: { amount, bank_name, account_no?, reference?, note? }
    Header: X-Idempotency-Key (opsiyonel, retry güvenliği için önerilir)
    """
    from domains.pms.cashier_service import record_cash_transaction

    amount = _safe_float(body.get("amount", 0))
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Tutar 0'dan büyük olmalı")
    bank_name = (body.get("bank_name") or "").strip()
    if not bank_name:
        raise HTTPException(status_code=400, detail="Banka adı zorunlu")
    account_no = (body.get("account_no") or "").strip() or None
    reference = (body.get("reference") or "").strip() or None
    note = (body.get("note") or "").strip()

    description_parts = [f"Bankaya yatırma: {bank_name}"]
    if account_no:
        description_parts.append(f"Hesap: {account_no}")
    if reference:
        description_parts.append(f"Ref: {reference}")
    if note:
        description_parts.append(note)
    description = " | ".join(description_parts)

    extra = {"bank_name": bank_name, "account_no": account_no, "bank_reference": reference, "bank_note": note or None}

    txn = await record_cash_transaction(
        tenant_id=current_user.tenant_id,
        amount=amount,
        method="cash",
        direction="out",
        description=description,
        txn_type="bank_deposit",
        ref_type="bank",
        ref_id=reference,
        created_by=current_user.email,
        created_by_name=getattr(current_user, "name", None) or current_user.email,
        require_open_shift=True,
        extra=extra,
        idempotency_key=idempotency_key or None,
    )
    if not txn:
        raise HTTPException(status_code=409, detail="Banka yatırma kaydedilemedi: vardiya kapalı veya çakışma.")
    return {"ok": True, "transaction": txn}


@router.get("/cashier/period-report")
async def period_report(
    start_date: str | None = None,
    end_date: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    """
    Tarih aralığı dönem raporu (yyyy-mm-dd, dahil).
    İş günü aralığındaki açılış, kapanış ve hareketlerin toplu özeti.
    Damgasız eski kayıtlarda işlem saati korunur.
    """
    open_business_date = (await ensure_business_date_initialized(db, current_user.tenant_id))["business_date"]
    if not end_date:
        end_date = open_business_date
    try:
        e_dt = datetime.fromisoformat(end_date)
        if not start_date:
            start_date = (e_dt.date() - timedelta(days=7)).isoformat()
        s_dt = datetime.fromisoformat(start_date)
        if len(start_date) != 10 or len(end_date) != 10 or s_dt.date().isoformat() != start_date or e_dt.date().isoformat() != end_date:
            raise ValueError("Non-canonical day")
        next_day = e_dt + timedelta(days=1)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(status_code=400, detail="Geçerli tarih aralığı YYYY-MM-DD olmalı") from None
    if e_dt < s_dt:
        raise HTTPException(status_code=400, detail="Bitiş tarihi başlangıçtan önce olamaz")
    # Bitiş tarihinin sonuna kadar dahil
    s_iso = s_dt.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    e_iso = e_dt.replace(hour=23, minute=59, second=59, microsecond=999999).isoformat()

    # Accounting-day stamps outrank wall-clock creation timestamps. A shift
    # opened on Oct31 while the business day is Oct26 must still be selected
    # for Oct26; a wall-clock prefilter silently hides all of its movements.
    accounting_range = {"$gte": start_date, "$lte": end_date}
    bson_range = {"$gte": s_dt, "$lt": next_day}
    accounting_candidates = [
        {field: bounds} for field in ("business_date", "closed_business_date") for bounds in (accounting_range, bson_range)
    ] + [{"transactions": {"$elemMatch": {"business_date": bounds}}} for bounds in (accounting_range, bson_range)]
    cursor = db.cashier_shifts.find(
        {
            "tenant_id": current_user.tenant_id,
            "$or": [
                *accounting_candidates,
                {"$and": [{"opened_at": {"$lte": e_iso}}, {"$or": [
                    {"closed_at": {"$exists": False}}, {"closed_at": None}, {"closed_at": {"$gte": s_iso}},
                ]}]},
            ],
        },
        sort=[("opened_at", 1)],
    )

    by_method: dict = {}
    by_type: dict = {}
    by_cashier: dict = {}
    by_currency: dict = {}
    totals = {
        "opening_total": 0.0,
        "cash_in_total": 0.0,
        "cash_out_total": 0.0,
        "expected_total": 0.0,
        "closing_total": 0.0,
        "difference_total": 0.0,
        "transaction_count": 0,
        "shift_count": 0,
        "open_shift_count": 0,
        "closed_shift_count": 0,
    }
    shifts_summary: list = []

    def _in_range(ts: str | None) -> bool:
        if not ts:
            return False
        return s_iso <= ts <= e_iso

    def _txn_in_range(txn: dict) -> bool:
        accounting_day = str(txn.get("business_date") or "")[:10]
        if accounting_day:
            return start_date <= accounting_day <= end_date
        return _in_range(txn.get("created_at") or txn.get("timestamp"))

    def _shift_open_in_range(shift: dict) -> bool:
        accounting_day = str(shift.get("business_date") or "")[:10]
        return start_date <= accounting_day <= end_date if accounting_day else _in_range(shift.get("opened_at"))

    def _shift_close_in_range(shift: dict) -> bool:
        accounting_day = str(shift.get("closed_business_date") or "")[:10]
        return start_date <= accounting_day <= end_date if accounting_day else _in_range(shift.get("closed_at"))

    async for s in cursor:
        # Vardiya tx'lerinden aralıkta olanları filtrele
        all_txns = s.get("transactions") or []
        txns_in_range = [t for t in all_txns if _txn_in_range(t)]
        if not txns_in_range and not _shift_open_in_range(s) and not _shift_close_in_range(s):
            # Aralıkta açılış, kapanış veya hareket yoksa atla.
            continue

        totals["shift_count"] += 1
        if s.get("status") == "open":
            totals["open_shift_count"] += 1
        else:
            totals["closed_shift_count"] += 1

        # Açılışı yalnızca açılış iş günü aralıktaysa dahil et — yoksa devreden vardiyanın açılışı
        # bu döneme yanlışlıkla eklenir.
        opening_in = float(s.get("opening_amount") or 0) if _shift_open_in_range(s) else 0.0
        # cash_in/cash_out yalnız aralıktaki nakit tx'lerden hesapla
        c_in = sum(float(t.get("amount") or 0) for t in txns_in_range if (t.get("method") == "cash") and (t.get("direction") == "in"))
        c_out = sum(float(t.get("amount") or 0) for t in txns_in_range if (t.get("method") == "cash") and (t.get("direction") == "out"))
        totals["opening_total"] += opening_in
        totals["cash_in_total"] += c_in
        totals["cash_out_total"] += c_out
        totals["expected_total"] += opening_in + c_in - c_out
        # Kapanış/fark yalnız kapanış iş günü aralıktaysa dahil.
        if s.get("closing_amount") is not None and _shift_close_in_range(s):
            totals["closing_total"] += float(s.get("closing_amount") or 0)
        if s.get("difference") is not None and _shift_close_in_range(s):
            totals["difference_total"] += float(s.get("difference") or 0)

        cashier_key = s.get("cashier_email") or s.get("cashier_name") or "?"
        by_cashier.setdefault(
            cashier_key,
            {
                "name": s.get("cashier_name") or cashier_key,
                "shift_count": 0,
                "cash_in": 0.0,
                "cash_out": 0.0,
                "transaction_count": 0,
            },
        )
        by_cashier[cashier_key]["shift_count"] += 1
        by_cashier[cashier_key]["cash_in"] += c_in
        by_cashier[cashier_key]["cash_out"] += c_out

        totals["transaction_count"] += len(txns_in_range)
        by_cashier[cashier_key]["transaction_count"] += len(txns_in_range)
        for t in txns_in_range:
            m = t.get("method") or "other"
            ty = t.get("type") or "other"
            cur = (t.get("currency") or "TRY").upper()
            amt = float(t.get("amount") or 0)
            sign = 1 if t.get("direction") == "in" else -1
            by_method.setdefault(m, {"in": 0.0, "out": 0.0, "count": 0, "net": 0.0})
            by_method[m]["count"] += 1
            if sign > 0:
                by_method[m]["in"] += amt
            else:
                by_method[m]["out"] += amt
            by_method[m]["net"] += sign * amt
            by_type.setdefault(ty, {"in": 0.0, "out": 0.0, "count": 0})
            by_type[ty]["count"] += 1
            if sign > 0:
                by_type[ty]["in"] += amt
            else:
                by_type[ty]["out"] += amt
            by_currency.setdefault(cur, {"in_try": 0.0, "out_try": 0.0, "in_original": 0.0, "out_original": 0.0, "count": 0})
            by_currency[cur]["count"] += 1
            orig = float(t.get("original_amount") or amt)
            if sign > 0:
                by_currency[cur]["in_try"] += amt
                by_currency[cur]["in_original"] += orig
            else:
                by_currency[cur]["out_try"] += amt
                by_currency[cur]["out_original"] += orig

        shifts_summary.append(
            {
                "shift_id": str(s.get("_id") or s.get("id") or ""),
                "cashier_name": s.get("cashier_name"),
                "status": s.get("status"),
                "opened_at": s.get("opened_at"),
                "closed_at": s.get("closed_at"),
                "opening_in_period": _shift_open_in_range(s),
                "opening_amount": float(s.get("opening_amount") or 0),
                "cash_in_period": c_in,
                "cash_out_period": c_out,
                "transaction_count_period": len(txns_in_range),
                "closing_amount": s.get("closing_amount"),
                "difference": s.get("difference"),
                "closing_notes": s.get("closing_notes") or "",
            }
        )

    return {
        "start_date": start_date,
        "end_date": end_date,
        "generated_at": datetime.utcnow().isoformat(),
        "generated_by": getattr(current_user, "name", None) or current_user.email,
        "totals": totals,
        "by_method": by_method,
        "by_type": by_type,
        "by_cashier": by_cashier,
        "by_currency": by_currency,
        "shifts": shifts_summary,
    }


def _build_shift_report(shift: dict) -> dict:
    """X/Z raporu için breakdown üretir."""
    txns = list(shift.get("transactions") or [])
    opening = float(shift.get("opening_amount") or 0)
    cash_in = sum(float(t.get("amount") or 0) for t in txns if t.get("method") == "cash" and t.get("direction") == "in")
    cash_out = sum(float(t.get("amount") or 0) for t in txns if t.get("method") == "cash" and t.get("direction") == "out")
    expected = opening + cash_in - cash_out

    by_method: dict = {}
    by_type: dict = {}
    for t in txns:
        m = t.get("method") or "other"
        ty = t.get("type") or "other"
        amt = float(t.get("amount") or 0)
        sign = 1 if t.get("direction") == "in" else -1
        by_method.setdefault(m, {"in": 0.0, "out": 0.0, "count": 0, "net": 0.0})
        by_method[m]["count"] += 1
        if sign > 0:
            by_method[m]["in"] += amt
        else:
            by_method[m]["out"] += amt
        by_method[m]["net"] += sign * amt
        by_type.setdefault(ty, {"in": 0.0, "out": 0.0, "count": 0})
        by_type[ty]["count"] += 1
        if sign > 0:
            by_type[ty]["in"] += amt
        else:
            by_type[ty]["out"] += amt

    return {
        "shift_id": str(shift.get("_id") or shift.get("id") or ""),
        "status": shift.get("status"),
        "cashier_name": shift.get("cashier_name") or shift.get("cashier_email"),
        "cashier_email": shift.get("cashier_email"),
        "opened_at": shift.get("opened_at"),
        "opened_by_name": shift.get("opened_by_name"),
        "closed_at": shift.get("closed_at"),
        "closed_by_name": shift.get("closed_by_name"),
        "closed_by_id": shift.get("closed_by_id"),
        "closing_notes": shift.get("closing_notes") or "",
        "opening_amount": opening,
        "cash_in": cash_in,
        "cash_out": cash_out,
        "expected_amount": expected,
        "closing_amount": shift.get("closing_amount"),
        "difference": shift.get("difference"),
        "transaction_count": len(txns),
        "by_method": by_method,
        "by_type": by_type,
        "closing_denominations": shift.get("closing_denominations") or {},
    }


@router.get("/cashier/x-report")
async def x_report(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_op("post_payment", "view_finance_reports")),
):
    """Aktif vardiya için ara rapor (X-Raporu)."""
    shift = await db.cashier_shifts.find_one(
        {"tenant_id": current_user.tenant_id, "status": "open"},
        sort=[("opened_at", -1)],
    )
    if not shift:
        raise HTTPException(status_code=404, detail="Açık vardiya yok")
    report = _build_shift_report(shift)
    report["report_type"] = "X"
    report["generated_at"] = datetime.utcnow().isoformat()
    report["generated_by"] = getattr(current_user, "name", None) or current_user.email
    return report


@router.get("/cashier/z-report/{shift_id}")
async def z_report(
    shift_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    """Kapalı/devredilmiş vardiya için kesin rapor (Z-Raporu)."""
    shift = await db.cashier_shifts.find_one({"_id": shift_id, "tenant_id": current_user.tenant_id})
    if not shift:
        raise HTTPException(status_code=404, detail="Vardiya bulunamadı")
    report = _build_shift_report(shift)
    report["report_type"] = "Z" if shift.get("status") in ("closed", "handed_over") else "X"
    report["generated_at"] = datetime.utcnow().isoformat()
    report["generated_by"] = getattr(current_user, "name", None) or current_user.email
    return report


@router.get("/cashier/shift/{shift_id}/transactions")
async def shift_transactions(
    shift_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    """Vardiya işlem listesini döner (geçmiş vardiya detay görünümü için)."""
    shift = await db.cashier_shifts.find_one({"_id": shift_id, "tenant_id": current_user.tenant_id}, {"_id": 0, "transactions": 1, "cashier_name": 1, "opened_at": 1, "closed_at": 1, "status": 1})
    if not shift:
        raise HTTPException(status_code=404, detail="Vardiya bulunamadı")
    txns = list(shift.get("transactions") or [])
    txns.sort(key=lambda t: t.get("created_at") or "", reverse=True)
    return {
        "shift_id": shift_id,
        "cashier_name": shift.get("cashier_name"),
        "opened_at": shift.get("opened_at"),
        "closed_at": shift.get("closed_at"),
        "status": shift.get("status"),
        "transactions": txns,
    }


@router.get("/cashier/shift-history")
async def shift_history(
    skip: int = 0,
    limit: int = 20,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    # transactions array büyük olabilir → liste görünümünde dahil etme
    cursor = db.cashier_shifts.find({"tenant_id": current_user.tenant_id}, {"transactions": 0}).sort("opened_at", -1).skip(skip).limit(limit)
    shifts = await cursor.to_list(limit)
    for s in shifts:
        s["id"] = str(s.pop("_id"))
    total = await db.cashier_shifts.count_documents({"tenant_id": current_user.tenant_id})
    return {"shifts": shifts, "total": total}


# Atlas 500 koleksiyon limitini aşmamak için laundry_orders'ı da
# tenant_settings dokümanı içinde array olarak tutuyoruz.


async def _get_laundry_orders_array(tenant_id: str) -> list[dict]:
    settings = await db.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "laundry_orders": 1})
    return (settings or {}).get("laundry_orders") or []


_LAUNDRY_MULTIPLIERS = {"wash_iron": Decimal("1"), "dry_clean": Decimal("1.5"), "iron_only": Decimal("0.5"), "express": Decimal("2")}
_LAUNDRY_TRANSITIONS = {"pending": {"in_progress", "ready", "cancelled"}, "in_progress": {"ready", "cancelled"}, "ready": {"cancelled"}, "delivered": set(), "cancelled": set()}


async def _laundry_binding(tenant_id, room_number, body):
    booking = await _find_active_booking_by_room(tenant_id, room_number)
    if not booking:
        raise HTTPException(409, "Sipariş için odada aktif konaklama gereklidir")
    booking_id = booking.get("id") or booking.get("booking_id")
    if body.get("booking_id") and body["booking_id"] != booking_id:
        raise HTTPException(409, "Oda ve rezervasyon eşleşmiyor; oda bilgisini yenileyin")
    if body.get("folio_id"):
        folio = await db.folios.find_one({"tenant_id": tenant_id, "booking_id": booking_id, "id": body["folio_id"], "status": "open"}, {"_id": 0})
    else:
        folio = await _find_open_folio_for_booking(tenant_id, booking_id)
    if not folio:
        raise HTTPException(409, "Bu konaklamaya ait açık folyo seçilmelidir")
    guest = await db.guests.find_one({"tenant_id": tenant_id, "id": booking.get("guest_id")}, {"_id": 0, "name": 1}) if booking.get("guest_id") else None
    return booking_id, folio, (guest or {}).get("name") or booking.get("guest_name") or booking.get("primary_guest_name") or ""


def _laundry_input(body):
    room = str(body.get("room_number") or "").strip()
    service = body.get("service_type", "wash_iron")
    priority = body.get("priority", "normal")
    raw = body.get("items")
    if not room or len(room) > 40 or not isinstance(service, str) or service not in _LAUNDRY_MULTIPLIERS or not isinstance(priority, str) or priority not in {"normal", "high", "urgent"}:
        raise HTTPException(400, "Oda, hizmet tipi veya öncelik geçersiz")
    if any(body.get(field) is not None and not isinstance(body[field], str) for field in ("booking_id", "folio_id", "notes")) or len(body.get("notes") or "") > 500:
        raise HTTPException(400, "Rezervasyon, folyo veya not bilgisi geçersiz")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 100:
        raise HTTPException(400, "1–100 ürün satırı gereklidir")
    lines = []
    for line in raw:
        if not isinstance(line, dict) or not isinstance(line.get("code"), str):
            raise HTTPException(400, "Ürün kodu ve miktar gereklidir")
        quantity = _cashier_number(line.get("quantity"), "Miktar", positive=True, money=False)
        if quantity != int(quantity) or quantity > 1000:
            raise HTTPException(400, "Miktar 1–1000 arasında tam sayı olmalıdır")
        lines.append({"code": line["code"].strip().lower(), "quantity": int(quantity)})
    data = {"room_number": room, "service_type": service, "priority": priority, "items": lines,
            "notes": str(body.get("notes") or "").strip(), "booking_id": body.get("booking_id") or "", "folio_id": body.get("folio_id") or ""}
    if "service_date" in body:
        data["service_date"] = laundry_service_date(body["service_date"])
    # Keep the exact old fingerprint when legacy clients omit the new fields.
    if "input_currency" in body:
        if body["input_currency"] is None:
            raise HTTPException(400, "Hizmet para birimi gereklidir")
        data["input_currency"] = laundry_currency(body["input_currency"])
    if "folio_currency" in body:
        if body["folio_currency"] is None:
            raise HTTPException(400, "Hedef folyo para birimi gereklidir")
        data["folio_currency"] = laundry_currency(body["folio_currency"])
    if "exchange_rate" in body:
        rate = body["exchange_rate"]
        data["exchange_rate"] = None if rate is None else _cashier_number(rate, "Kur", positive=True, money=False)
    return data


@router.get("/laundry/orders")
async def get_laundry_orders(skip: int = 0, limit: int = 100, status: str = None, current_user: User = Depends(get_current_user)):
    orders = await _get_laundry_orders_array(current_user.tenant_id)
    if status:
        orders = [o for o in orders if o.get("status") == status]
    # En yeni önce
    orders.sort(key=lambda o: o.get("created_at") or "", reverse=True)
    return {"orders": orders[skip : skip + limit]}


@router.post("/laundry/orders")
async def create_laundry_order(
    body: dict = Body(...),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),  # v99 DW
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    data = _laundry_input(body)
    key = idempotency_key or str(uuid.uuid4())
    if not key.strip() or len(key) > 128:
        raise HTTPException(400, "İstek anahtarı geçersiz")
    fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    async def replay():
        previous = next((row for row in await _get_laundry_orders_array(current_user.tenant_id) if row.get("request_key") == key), None)
        if previous and previous.get("request_hash") != fingerprint:
            raise HTTPException(409, "Bu istek anahtarı farklı bir sipariş için kullanıldı; önce kayıtla uzlaştırın")
        return previous
    previous = await replay()
    if previous:
        return previous
    booking_id, folio, guest_name = await _laundry_binding(current_user.tenant_id, data["room_number"], data)
    catalog = {item["code"]: item for item in await _get_laundry_items_array(current_user.tenant_id) if item.get("active") is not False}
    hotel = await db.hotel_settings.find_one({"tenant_id": current_user.tenant_id}, {"_id": 0, "currency": 1}) or {}
    hotel_currency = laundry_currency(hotel.get("currency") or None)
    currency = laundry_currency(data.get("input_currency"), hotel_currency)
    if not folio.get("currency"):
        raise HTTPException(409, "Hedef folyo para birimi doğrulanamadı")
    folio_currency = laundry_currency(folio.get("currency"))
    if data.get("folio_currency") and data["folio_currency"] != folio_currency:
        raise HTTPException(409, "Hedef folyo para birimi değişmiş; kur ve tutarı yeniden kontrol edin")
    booking = await db.bookings.find_one({"tenant_id": current_user.tenant_id, "id": booking_id}, {"_id": 0, "currency": 1, "check_in": 1, "check_out": 1}) or {}
    if "service_date" in data:
        validate_laundry_stay_day(data["service_date"], booking)
    if folio_currency != laundry_currency(booking.get("currency") or None, folio_currency):
        raise HTTPException(409, "Hedef folyo konaklamanın para biriminde olmalıdır")
    folio_id = folio["id"]
    lines = []
    for line in data["items"]:
        item = catalog.get(line["code"])
        if not item or laundry_currency(item.get("currency") or None, hotel_currency) != currency:
            raise HTTPException(400, "Ürün aktif katalogda veya aynı para biriminde değil")
        if item.get("vat_rate") is None:
            raise HTTPException(409, "Sipariş oluşturmadan önce çamaşırhane ürününün KDV oranını tanımlayın; boş oran sıfır sayılmaz")
        price = Decimal(str(_cashier_number(item.get("price"), "Katalog fiyatı")))
        total = (price * line["quantity"] * _LAUNDRY_MULTIPLIERS[data["service_type"]]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        lines.append({**line, "name": item["name"], "price": float(price), "total": float(total), "currency": currency, "vat_rate": laundry_vat_rate(item.get("vat_rate"))})
    total = _cashier_number(sum(Decimal(str(line["total"])) for line in lines), "Toplam", positive=True)
    snapshot = laundry_money_snapshot(total, currency, folio_currency, data.get("exchange_rate"))
    now = datetime.utcnow()

    doc = {
        "id": str(uuid.uuid4()),
        "room_number": data["room_number"],
        "guest_name": guest_name,
        "service_type": data["service_type"],
        "items": lines,
        "total": total,
        "currency": currency,
        **snapshot,
        "tax_snapshot": laundry_tax_snapshot(lines, currency),
        **({"service_date": data["service_date"]} if "service_date" in data else {}),
        "request_key": key,
        "request_hash": fingerprint,
        "notes": data["notes"],
        "priority": data["priority"],
        "status": "pending",
        "booking_id": booking_id,
        "folio_id": folio_id,
        "folio_charged": False,
        "folio_entry_id": None,
        "created_at": now.isoformat(),
        "created_by": current_user.email,
    }
    result = await db.tenant_settings.update_one(
        {"tenant_id": current_user.tenant_id, "laundry_orders": {"$not": {"$elemMatch": {"request_key": key}}}},
        {"$push": {"laundry_orders": doc}},
    )
    if not result.modified_count:
        previous = await replay()
        if previous:
            return previous
        raise HTTPException(409, "Sipariş kaydı doğrulanamadı; kaynağı yenileyin")
    return doc


@router.post("/laundry/orders/{order_id}/void-charge")
async def void_delivered_laundry_charge(order_id: str, body: LaundryChargeVoid,
        current_user: User = Depends(get_current_user), _perm=Depends(require_op("void_charge")),
        _module=Depends(require_module_role("pos"))):
    from core.booking_atomicity import is_replica_set_unavailable
    from core.laundry_charge_void import void_laundry_charge
    from routers.reservation_detail import invalidate_financial_report_caches

    try:
        result = await void_laundry_charge(db, current_user.tenant_id, order_id, current_user, body)
    except Exception as exc:
        if is_replica_set_unavailable(exc):
            raise HTTPException(503, "Ücret iptali için transaction desteği gerekli") from exc
        raise
    invalidate_financial_report_caches(current_user.tenant_id)
    return result


@router.patch("/laundry/orders/{order_id}")
async def update_laundry_order(
    order_id: str,
    body: dict = Body(...),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),  # v99 DW
):
    if set(body) != {"status"}:
        raise HTTPException(422, "Bu uç yalnız sipariş durumunu günceller; mali kaynak değiştirilemez")
    if body.get("status") == "delivered":
        from core.laundry_delivery import deliver_laundry
        from routers.reservation_detail import _refresh_cached_folio_balance, _run_post_commit_hook, invalidate_financial_report_caches

        if set(body) - {"status"}:
            raise HTTPException(422, "Teslimden önce sipariş düzenlemelerini ayrıca kaydedin")
        delivered = await deliver_laundry(db, current_user.tenant_id, order_id, current_user)
        orders = await _get_laundry_orders_array(current_user.tenant_id)
        order = next(row for row in orders if row.get("id") == order_id)
        await _run_post_commit_hook(lambda: _refresh_cached_folio_balance(current_user.tenant_id, order["folio_id"]), operation="laundry_delivery_balance")
        invalidate_financial_report_caches(current_user.tenant_id)
        return delivered
    order = next((row for row in await _get_laundry_orders_array(current_user.tenant_id) if row.get("id") == order_id), None)
    if not order:
        raise HTTPException(404, "Sipariş bulunamadı")
    target, previous = body["status"], order.get("status")
    if not isinstance(target, str) or target not in _LAUNDRY_TRANSITIONS:
        raise HTTPException(400, "Geçersiz sipariş durumu")
    if target == previous:
        return {"id": order_id, "status": target, "folio_charge": None}
    if target not in _LAUNDRY_TRANSITIONS.get(previous, set()):
        raise HTTPException(409, "Bu sipariş durum geçişine izin verilmiyor")
    update_fields = {"status": target}
    update_fields["updated_at"] = datetime.utcnow().isoformat()
    set_doc = {f"laundry_orders.$.{k}": v for k, v in update_fields.items()}
    result = await db.tenant_settings.update_one(
        {"tenant_id": current_user.tenant_id, "laundry_orders": {"$elemMatch": {"id": order_id, "status": previous, "folio_charged": {"$ne": True}}}},
        {"$set": set_doc},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=409, detail="Sipariş başka işlemde değişti; yenileyin")

    return {"id": order_id, "status": update_fields.get("status", "updated"), "folio_charge": None}


@router.delete("/laundry/orders/{order_id}")
async def delete_laundry_order(
    order_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),  # v99 DW
):
    order = next((row for row in await _get_laundry_orders_array(current_user.tenant_id) if row.get("id") == order_id), None)
    if not order:
        raise HTTPException(404, "Sipariş bulunamadı")
    if order.get("folio_charged") or order.get("status") == "delivered":
        raise HTTPException(409, "Folyoya işlenmiş siparişin kaynak kaydı silinemez")
    result = await db.tenant_settings.update_one(
        {"tenant_id": current_user.tenant_id, "laundry_orders": {"$elemMatch": {"id": order_id, "status": order.get("status"), "folio_charged": {"$ne": True}}}},
        {"$pull": {"laundry_orders": {"id": order_id}}},
    )
    if result.modified_count == 0:
        raise HTTPException(status_code=404, detail="Siparis bulunamadi")
    return {"id": order_id, "status": "deleted"}


# ═══════════════════════════════════════════════════════════════
# Çamaşırhane Fiyat Yönetimi (tenant_settings.laundry_items)
# Atlas 500-koleksiyon limiti nedeniyle ayrı koleksiyon yerine
# mevcut tenant_settings dokümanı içinde tutulur.
# ═══════════════════════════════════════════════════════════════

DEFAULT_LAUNDRY_ITEMS = [
    {"code": "shirt", "name": "Gomlek", "price": 30.0},
    {"code": "pants", "name": "Pantolon", "price": 40.0},
    {"code": "suit", "name": "Takim Elbise", "price": 80.0},
    {"code": "dress", "name": "Elbise", "price": 60.0},
    {"code": "tshirt", "name": "Tisort", "price": 20.0},
    {"code": "underwear", "name": "Ic Camasiri", "price": 15.0},
    {"code": "socks", "name": "Corap (Cift)", "price": 10.0},
    {"code": "coat", "name": "Mont/Kaban", "price": 100.0},
    {"code": "skirt", "name": "Etek", "price": 35.0},
    {"code": "scarf", "name": "Atki/Sal", "price": 25.0},
]


def _seed_default_items() -> list[dict]:
    now = datetime.utcnow().isoformat()
    return [
        {
            "id": str(uuid.uuid4()),
            "code": it["code"],
            "name": it["name"],
            "price": it["price"],
            "active": True,
            "created_at": now,
        }
        for it in DEFAULT_LAUNDRY_ITEMS
    ]


async def _get_laundry_items_array(tenant_id: str) -> list[dict]:
    """tenant_settings'ten laundry_items dizisini döner; yoksa default'ları seed eder."""
    settings = await db.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "laundry_items": 1})
    items = (settings or {}).get("laundry_items")
    if items is None:
        seeded = _seed_default_items()
        try:
            # Race-safe seed: yalnızca alan mevcut değilse ekle (concurrent
            # $push ile veri kaybı olmasın diye filter'a $exists:false koyduk)
            await db.tenant_settings.update_one(
                {"tenant_id": tenant_id, "laundry_items": {"$exists": False}},
                {"$setOnInsert": {"tenant_id": tenant_id}, "$set": {"laundry_items": seeded}},
                upsert=True,
            )
            # Yeniden oku (başka bir istek seed etmiş olabilir)
            settings2 = await db.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "laundry_items": 1})
            return ((settings2 or {}).get("laundry_items")) or seeded
        except Exception as e:
            logger.warning(f"laundry_items seed failed: {e}; returning defaults in-memory")
            return seeded
    return items


@router.get("/laundry/items")
async def get_laundry_items(current_user: User = Depends(get_current_user)):
    """Tenant'a ait çamaşırhane fiyat listesi (tenant_settings.laundry_items)."""
    items = await _get_laundry_items_array(current_user.tenant_id)
    hotel = await db.hotel_settings.find_one({"tenant_id": current_user.tenant_id}, {"_id": 0, "currency": 1}) or {}
    default_currency = laundry_currency(hotel.get("currency") or None)
    items_sorted = sorted(items, key=lambda x: (x.get("name") or "").lower())
    return {"items": [{**item, "currency": laundry_currency(item.get("currency") or None, default_currency)} for item in items_sorted]}


@router.post("/laundry/items")
async def create_laundry_item(
    body: dict = Body(...),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),  # v99 DW
):
    if not isinstance(body.get("code"), str) or not isinstance(body.get("name"), str):
        raise HTTPException(400, "Kod ve ad metin olmalıdır")
    code = body["code"].strip().lower()
    name = body["name"].strip()
    price = _cashier_number(body.get("price"), "Fiyat")
    hotel = await db.hotel_settings.find_one({"tenant_id": current_user.tenant_id}, {"_id": 0, "currency": 1}) or {}
    item_currency = laundry_currency(body.get("currency"), laundry_currency(hotel.get("currency") or None))
    if not code or len(code) > 40 or not name or len(name) > 120:
        raise HTTPException(status_code=400, detail="Kod ve ad zorunludur")
    if "active" in body and not isinstance(body["active"], bool):
        raise HTTPException(400, "Aktif bilgisi boolean olmalıdır")
    if price < 0:
        raise HTTPException(status_code=400, detail="Fiyat negatif olamaz")

    items = await _get_laundry_items_array(current_user.tenant_id)
    if any((it.get("code") or "").lower() == code for it in items):
        raise HTTPException(status_code=409, detail=f"'{code}' kodu zaten mevcut")

    new_item = {
        "id": str(uuid.uuid4()),
        "code": code,
        "name": name,
        "price": price,
        "currency": item_currency,
        "vat_rate": laundry_vat_rate(body.get("vat_rate")),
        "active": bool(body.get("active", True)),
        "created_at": datetime.utcnow().isoformat(),
        "created_by": current_user.email,
    }
    result = await db.tenant_settings.update_one(
        {"tenant_id": current_user.tenant_id, "laundry_items": {"$not": {"$elemMatch": {"code": code}}}},
        {"$push": {"laundry_items": new_item}},
    )
    if not result.modified_count:
        raise HTTPException(409, "Ürün kodu eşzamanlı değişti; kataloğu yenileyin")
    return new_item


@router.put("/laundry/items/{item_id}")
async def update_laundry_item(
    item_id: str,
    body: dict = Body(...),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),  # v99 DW
):
    set_fields = {}
    if "name" in body:
        name = body["name"].strip() if isinstance(body["name"], str) else ""
        if not name or len(name) > 120:
            raise HTTPException(status_code=400, detail="Ad bos olamaz")
        set_fields["name"] = name
    if "price" in body:
        price = _cashier_number(body.get("price"), "Fiyat")
        if price < 0:
            raise HTTPException(status_code=400, detail="Fiyat negatif olamaz")
        set_fields["price"] = price
    if "active" in body:
        if not isinstance(body["active"], bool):
            raise HTTPException(400, "Aktif bilgisi boolean olmalıdır")
        set_fields["active"] = body["active"]
    if "currency" in body:
        set_fields["currency"] = laundry_currency(body["currency"])
    if "vat_rate" in body:
        set_fields["vat_rate"] = laundry_vat_rate(body["vat_rate"])
    if not set_fields:
        raise HTTPException(status_code=400, detail="Guncellenecek alan yok")
    set_fields["updated_at"] = datetime.utcnow().isoformat()

    update_doc = {f"laundry_items.$.{k}": v for k, v in set_fields.items()}
    result = await db.tenant_settings.update_one(
        {"tenant_id": current_user.tenant_id, "laundry_items.id": item_id},
        {"$set": update_doc},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Urun bulunamadi")
    return {"id": item_id, **set_fields}


@router.delete("/laundry/items/{item_id}")
async def delete_laundry_item(
    item_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),  # v99 DW
):
    result = await db.tenant_settings.update_one(
        {"tenant_id": current_user.tenant_id},
        {"$pull": {"laundry_items": {"id": item_id}}},
    )
    if result.modified_count == 0:
        raise HTTPException(status_code=404, detail="Urun bulunamadi")
    return {"id": item_id, "deleted": True}


# ═══════════════════════════════════════════════════════════════
# Aktif misafir lookup (oda no → guest_name + booking_id)
# ═══════════════════════════════════════════════════════════════


@router.get("/bookings/active-by-room/{room_number}")
async def get_active_booking_by_room(room_number: str, current_user: User = Depends(get_current_user)):
    """Verilen oda no için checked_in/in_house misafiri döner."""
    booking = await _find_active_booking_by_room(current_user.tenant_id, room_number)
    if not booking:
        return {"found": False}
    # A lookup may expose the stay even when several windows are open; the
    # caller must explicitly choose from the authoritative windows endpoint.
    windows = await db.folios.find({"tenant_id": current_user.tenant_id, "booking_id": booking.get("id") or booking.get("booking_id") or "", "status": "open"}, {"_id": 0}).to_list(2)
    folio = windows[0] if len(windows) == 1 else None
    return {
        "found": True,
        "booking_id": booking.get("id") or booking.get("booking_id") or "",
        "guest_name": booking.get("guest_name") or booking.get("primary_guest_name") or "",
        "room_number": booking.get("room_number") or room_number,
        "check_in": booking.get("check_in"),
        "check_out": booking.get("check_out"),
        "status": booking.get("status"),
        "folio_id": (folio or {}).get("id") or "",
        "folio_currency": laundry_currency(folio["currency"]) if folio and folio.get("currency") else None,
        "booking_currency": laundry_currency(booking["currency"]) if booking.get("currency") else None,
        "folio_selection_required": len(windows) > 1,
        "is_full_comp": bool(booking.get("is_complimentary") and booking.get("complimentary_scope") == "full"),
    }
