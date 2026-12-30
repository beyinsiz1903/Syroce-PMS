"""
PMS / Front Desk Domain Router
Extracted from legacy_routes.py — Phase B Domain Separation
"""

import base64
import io
import json
import logging
import math
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from common.context import OperationContext
from core.booking_atomicity import (
    is_replica_set_unavailable,
    standalone_fallback_allowed,
)
from core.business_date_service import ensure_business_date_initialized, stamp_open_business_date
from core.business_date_transition_guard import enforce_business_date_transition
from core.database import db
from core.security import (
    get_current_user,
)
from core.utils import generate_folio_number
from domains.pms.folio_routing_split import split_kurus
from domains.pms.frontdesk_service import frontdesk_service
from models.enums import BookingStatus, ChannelType, ChargeCategory, PaymentMethod, PaymentType
from models.schemas import Booking, Guest, User
from modules.pms_core.report_money import currency_code
from modules.pms_core.reporting_financials import stamp_reporting_values
from modules.pms_core.role_permission_service import (
    require_module_role,  # v97 DW
    require_op,  # v94 DW
)
from shared_kernel.idempotency import (
    build_request_hash,
    claim_idempotency,
    complete_idempotency,
    get_idempotency_key,
    release_idempotency,
)

logger = logging.getLogger(__name__)

try:
    from cache_manager import cached
except ImportError:

    def cached(ttl=300, key_prefix=""):
        def decorator(func):
            return func

        return decorator


router = APIRouter(prefix="/api", tags=["PMS / Front Desk"])


from domains.pms.schemas import (  # noqa: E402
    GuestAlert,
    KeycardIssueRequest,
    PassportScanData,
    PassportScanRequest,
    WalkInBookingRequest,
)


def _normalize_walk_in_terms(req: WalkInBookingRequest, room: dict) -> tuple[int, float, float]:
    """Return validated numeric terms for the walk-in booking boundary."""
    try:
        nights = int(req.nights)
        raw_rate = req.rate_per_night if req.rate_per_night is not None else room.get("base_price", 100.0)
        rate = float(raw_rate)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Walk-in nights and rate must be numeric") from exc

    if not 1 <= nights <= 365:
        raise HTTPException(status_code=400, detail="Walk-in nights must be between 1 and 365")
    if not math.isfinite(rate) or rate <= 0:
        raise HTTPException(status_code=400, detail="Walk-in rate must be a positive finite number")

    return nights, rate, rate * nights


@router.get("/arrivals/today")
async def get_todays_arrivals(current_user: User = Depends(get_current_user)):
    """Bugünün varışları - VIP, grup ve özel isteklerle"""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.get_todays_arrivals(ctx)
    return result.data


@router.post("/frontdesk/express-checkin")
async def express_checkin_qr(
    qr_data: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """QR code ile express check-in"""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.express_checkin(ctx, qr_data["qr_code"])
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)
    return result.data


@router.post("/frontdesk/kiosk-checkin")
async def kiosk_checkin(
    checkin_data: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    booking_id = checkin_data.get("booking_id")
    if not booking_id:
        raise HTTPException(status_code=400, detail="booking_id is required")
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": current_user.tenant_id})
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")
    if booking.get("status") not in ("confirmed", "guaranteed"):
        raise HTTPException(status_code=400, detail=f"Booking status '{booking.get('status')}' is not eligible for check-in")
    try:
        await enforce_business_date_transition(
            db,
            tenant_id=current_user.tenant_id,
            booking=booking,
            operation="check_in",
            error_cls=ValueError,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    result = await frontdesk_service.checkin(OperationContext.from_user(current_user), booking_id)
    if not result.ok:
        raise HTTPException(422 if result.code == 'KBS_DATA_REQUIRED' else 409, {'message': result.error, **result.meta})
    room_key = f"DK-{booking.get('room_number', 'X')}-{str(uuid.uuid4())[:6].upper()}"
    return {
        "success": True,
        "message": f"Kiosk check-in basarili: Oda {booking.get('room_number')}",
        "room_key": room_key,
        "room_number": booking.get("room_number"),
        "note": "Kiosk entegrasyonu aktif. Dijital anahtar olusturuldu.",
        'kbs_queued': result.data.get('kbs_queued', False),
    }


# ============= ADVANCED LOYALTY =============


@router.get("/frontdesk/audit-checklist")
@cached(ttl=180, key_prefix="frontdesk_audit_checklist")  # Tur 3: was 7s, cache 3 min (tenant-aware)
async def get_frontdesk_audit_checklist(
    current_user: User = Depends(get_current_user),  # Tur 3: tenant-scoped cache key
):
    """Front desk için night audit öncesi checklist"""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.get_audit_checklist(ctx)
    return result.data


@router.post("/frontdesk/checkin/{booking_id}")
async def check_in_guest(
    booking_id: str,
    create_folio: bool = True,
    force_clean: bool = False,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Check-in guest with validations and auto-folio creation. force_clean=true cleans a dirty room before check-in."""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.checkin(ctx, booking_id, create_folio, force_clean)
    if not result.ok:
        if result.code == 'KBS_DATA_REQUIRED':
            raise HTTPException(422, {'error': result.code, 'message': result.error, **result.meta})
        code_map = {
            "NOT_FOUND": 404,
            "ALREADY_CHECKED_IN": 400,
            "INVALID_BOOKING_STATUS": 400,
            "ROOM_ASSIGNMENT_REQUIRED": 400,
            "ROOM_NOT_READY": 400,
            "CHECKIN_STATE_CONFLICT": 409,
            "BUSINESS_DATE_MISMATCH": 409,
        }
        raise HTTPException(status_code=code_map.get(result.code, 400), detail=result.error)
    return result.data


@router.post("/pms/reservations/{booking_id}/checkout")
@router.post("/frontdesk/checkout/{booking_id}")
async def check_out_guest(
    booking_id: str,
    force: bool = False,
    auto_close_folios: bool = True,
    early_checkout: bool = False,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Check-out guest with balance validation and folio closure"""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.checkout(ctx, booking_id, force, auto_close_folios, early_checkout=early_checkout)
    if not result.ok:
        code_map = {"NOT_FOUND": 404, "ALREADY_CHECKED_OUT": 400, "OUTSTANDING_BALANCE": 402, "BUSINESS_DATE_MISMATCH": 409, "CREDIT_BALANCE": 409}
        raise HTTPException(status_code=code_map.get(result.code, 400), detail=result.error)
    # Loyalty: konaklama puanı (idempotent — aynı booking için tekrar verilmez).
    # Üye değilse veya tutar yoksa sessizce atlar; checkout akışını bloklamaz.
    try:
        from shared_kernel.loyalty_award import award_points_for_stay

        booking = await db.bookings.find_one(
            {"id": booking_id, "tenant_id": current_user.tenant_id},
            {"_id": 0, "guest_id": 1, "total_amount": 1, "paid_amount": 1},
        )
        if booking:
            # paid_amount öncelikli: ödenmemiş booking'e puan verme.
            amount = float(booking.get("paid_amount") or booking.get("total_amount") or 0)
            award = await award_points_for_stay(current_user.tenant_id, booking.get("guest_id"), booking_id, amount)
            if award and isinstance(result.data, dict):
                result.data["loyalty_award"] = award
    except Exception as exc:
        # Loyalty hata verse bile checkout başarılı sayılır — ama görünür logla.
        logger.warning("Loyalty award failed for booking %s: %s", booking_id, exc, exc_info=True)
    return result.data


class FolioChargeRequest(BaseModel):
    charge_category: ChargeCategory | None = None
    charge_type: str | None = None  # legacy alias
    description: str
    amount: float
    quantity: float = 1.0


class FolioPaymentRequest(BaseModel):
    amount: float
    folio_id: str | None = Field(None, min_length=1, max_length=100)
    method: PaymentMethod = PaymentMethod.CASH
    payment_type: PaymentType = PaymentType.INTERIM
    reference: str | None = None
    notes: str | None = None
    currency: str | None = Field(None, min_length=3, max_length=3)
    received_currency: str | None = Field(None, min_length=3, max_length=3)
    received_amount: float | None = Field(None, gt=0, le=1e9)
    exchange_rate: float | None = Field(None, gt=0, le=1e9)
    received_to_try_rate: float | None = Field(None, gt=0, le=1e9)


_LEGACY_CHARGE_MAP = {
    "f_and_b": ChargeCategory.FOOD,
    "fnb": ChargeCategory.FOOD,
    "food_beverage": ChargeCategory.FOOD,
    "drink": ChargeCategory.BEVERAGE,
}


async def _ensure_booking(tenant_id: str, booking_id: str) -> dict:
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tenant_id}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")
    return booking


async def _ensure_open_folio(tenant_id: str, booking_id: str, guest_id: str | None = None) -> dict:
    folio = await db.folios.find_one(
        {"tenant_id": tenant_id, "booking_id": booking_id, "status": "open", "folio_type": "guest"},
        {"_id": 0},
    )
    if folio:
        return folio
    booking = await db.bookings.find_one({"tenant_id": tenant_id, "id": booking_id}, {"_id": 0, "currency": 1})
    if booking is None:
        raise HTTPException(404, "Rezervasyon bulunamadı")
    folio = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "booking_id": booking_id,
        "folio_number": await generate_folio_number(tenant_id),
        "folio_type": "guest",
        "currency": currency_code(booking.get("currency")),
        "status": "open",
        "guest_id": guest_id,
        "company_id": None,
        "balance": 0.0,
        "notes": None,
        "created_at": datetime.now(UTC).isoformat(),
        "closed_at": None,
    }
    await db.folios.insert_one(dict(folio))
    folio.pop("_id", None)
    return folio


# ──────────────────────────────────────────────────────────────────────
# Folio Routing helpers — booking.routing_rules içindeki kategori-bazlı
# kuralları uygulayıp charge'ı doğru folio'ya yönlendirir. Routing kuralı
# yoksa veya eşleşmiyorsa default (misafir folyo) döner.
# ──────────────────────────────────────────────────────────────────────

# RoutingInstructions UI kategorileri ↔ ChargeCategory enum eşleme.
# UI tarafında 'fb' ve 'telephone'/'business_center' gibi kategoriler var;
# backend ChargeCategory enum'una çevirip kuralı charge_category alanı
# üzerinden eşleştirebilelim.
_ROUTING_CATEGORY_ALIASES: dict[str, set[str]] = {
    "room": {"room"},
    "fb": {"food", "beverage"},
    "minibar": {"minibar"},
    "laundry": {"laundry"},
    "telephone": {"phone"},
    "spa": {"spa"},
    "parking": {"other"},
    "business_center": {"internet", "other"},
    "other": {"other"},
}


def _rule_matches_category(rule_category: str | None, charge_category: str) -> bool:
    """UI kategori → ChargeCategory eşleşmesi. Eşleşme yoksa False."""
    if not rule_category:
        return False
    aliases = _ROUTING_CATEGORY_ALIASES.get(rule_category.lower(), {rule_category.lower()})
    return charge_category.lower() in aliases


async def _resolve_routed_folio(
    tenant_id: str,
    booking: dict,
    target: str,
) -> dict | None:
    """Routing target ('company', 'travel_agent', 'group_master') için
    açık folyoyu bulur veya gerekiyorsa oluşturur. 'guest' veya bilinmeyen
    target için None döner (default akış misafir folyosu).
    """
    booking_id = booking.get("id")
    if not booking_id or target == "guest":
        return None

    async def _lazy_upsert_folio(folio_type: str, party_id: str, note: str) -> dict:
        """Atomik açık folyo bul-veya-oluştur. Eşzamanlı charge'larda
        race condition'ı önlemek için find_one_and_update + upsert
        kullanılır; aynı (tenant, booking, type, party) için yalnızca tek
        açık folyo oluşur. AFTER document'ı döner.
        """
        from pymongo import ReturnDocument

        filter_doc = {
            "tenant_id": tenant_id,
            "booking_id": booking_id,
            "folio_type": folio_type,
            "company_id": party_id,
            "status": "open",
        }
        set_on_insert = {
            "id": str(uuid.uuid4()),
            "folio_number": await generate_folio_number(tenant_id),
            "guest_id": booking.get("guest_id"),
            "balance": 0.0,
            "notes": note,
            "created_at": datetime.now(UTC).isoformat(),
            "closed_at": None,
        }
        doc = await db.folios.find_one_and_update(
            filter_doc,
            {"$setOnInsert": set_on_insert},
            upsert=True,
            return_document=ReturnDocument.AFTER,
            projection={"_id": 0},
        )
        return doc

    if target == "company":
        company_id = booking.get("company_id")
        if not company_id:
            return None
        return await _lazy_upsert_folio("company", company_id, "Auto-created by routing rule")

    if target == "travel_agent":
        agency_id = booking.get("agency_id") or booking.get("travel_agent_id")
        if not agency_id:
            return None
        return await _lazy_upsert_folio("agency", agency_id, "Auto-created by routing rule (travel agent)")

    if target == "group_master":
        group_id = booking.get("group_id") or booking.get("group_booking_id")
        if not group_id:
            return None
        # Grup master folyosu booking_id yerine group_id ile saklanır.
        existing = await db.folios.find_one(
            {
                "tenant_id": tenant_id,
                "group_id": group_id,
                "folio_type": "guest",
                "status": "open",
            },
            {"_id": 0},
        )
        return existing  # Group master folyo manuel açılır; otomatik yaratmıyoruz.

    return None


def _is_payor_target(target: str | None) -> bool:
    """company / travel_agent / group_master → master/payor folyosu sayılır.
    Kuruş artığı önceliği bu hedeflere verilir (misafiri fazla yüklememek için).
    """
    return target in ("company", "travel_agent", "group_master")


async def _resolve_routing_allocations(
    tenant_id: str,
    booking: dict,
    charge_category: str,
    default_folio: dict,
    net_amount: float,
) -> list[dict]:
    """Booking.routing_rules içinden charge_category'ye uyan ilk aktif kurala
    göre charge'ın hangi folyo(lar)a ne kadar yazılacağını döner.

    Dönen her allocation: {"folio": <folio dict>, "amount": float, "rule": dict|None}.

    - Kural yok / eşleşme yok → tek allocation: default (misafir) folyo, tam tutar.
    - split_type yok (tam yönlendirme) → tek allocation: hedef folyo (resolve
      edilemezse default), tam tutar. (Mevcut davranış korunur.)
    - split_type "percentage" | "equal" → birden çok allocation; kuruş-tam
      dağıtım (split_kurus); arta kalan kuruş ilk payor (şirket/acente/grup
      master) folyosuna, yoksa default misafir folyosuna yazılır. Aynı folyoya
      düşen paylar tek satırda birleştirilir; sıfır tutarlı satır atlanır.
    """
    amount = round(float(net_amount), 2)
    rules = booking.get("routing_rules") or []
    matched = None
    for rule in rules:
        if rule.get("active") is False:
            continue
        if _rule_matches_category(rule.get("category"), charge_category):
            matched = rule
            break
    if matched is None:
        return [{"folio": default_folio, "amount": amount, "rule": None}]

    split_type = matched.get("split_type")
    splits = matched.get("splits")
    splits = splits if isinstance(splits, list) else []

    # Tam yönlendirme (split yok): mevcut davranış korunur.
    if split_type not in ("percentage", "equal") or not splits:
        target = matched.get("target")
        if not target and splits:
            target = splits[0].get("target")
        routed = await _resolve_routed_folio(tenant_id, booking, target) if target else None
        folio = routed or default_folio
        return [
            {
                "folio": folio,
                "amount": amount,
                "rule": {"category": matched.get("category"), "target": target, "split_type": None},
            }
        ]

    # Split: her parçanın hedef folyosunu çöz; aynı folyoya düşenleri birleştir.
    order: list[str] = []
    merged: dict[str, dict] = {}
    for s in splits:
        target = s.get("target")
        routed = await _resolve_routed_folio(tenant_id, booking, target) if target else None
        folio = routed or default_folio
        weight = float(s.get("percentage", 0) or 0) if split_type == "percentage" else 1.0
        is_payor = bool(routed) and _is_payor_target(target)
        fid = folio["id"]
        if fid not in merged:
            merged[fid] = {"folio": folio, "weight": 0.0, "is_payor": False, "targets": []}
            order.append(fid)
        merged[fid]["weight"] += weight
        merged[fid]["is_payor"] = merged[fid]["is_payor"] or is_payor
        merged[fid]["targets"].append(target)

    entries = [merged[fid] for fid in order]
    weights = [e["weight"] for e in entries]

    # Arta kalan kuruş hedefi: ilk payor (şirket/acente/grup master) folyosu;
    # yoksa default misafir folyosu; o da yoksa ilk satır.
    remainder_index = next((i for i, e in enumerate(entries) if e["is_payor"]), None)
    if remainder_index is None:
        remainder_index = next(
            (i for i, e in enumerate(entries) if e["folio"]["id"] == default_folio["id"]),
            0,
        )

    if sum(int(round(w * 100)) for w in weights) <= 0:
        # Dejenere (tüm ağırlıklar 0) → fail-safe: tam tutar default folyoya.
        return [
            {
                "folio": default_folio,
                "amount": amount,
                "rule": {
                    "category": matched.get("category"),
                    "split_type": split_type,
                    "degenerate": True,
                },
            }
        ]

    shares = split_kurus(int(round(amount * 100)), weights, remainder_index)
    allocations: list[dict] = []
    for e, sh in zip(entries, shares):
        if sh == 0:
            continue
        allocations.append(
            {
                "folio": e["folio"],
                "amount": round(sh / 100.0, 2),
                "rule": {
                    "category": matched.get("category"),
                    "split_type": split_type,
                    "targets": e["targets"],
                    "weight": e["weight"],
                },
            }
        )
    if not allocations:
        allocations.append(
            {
                "folio": entries[remainder_index]["folio"],
                "amount": amount,
                "rule": {"category": matched.get("category"), "split_type": split_type},
            }
        )
    return allocations


async def _post_charge_allocations(
    tenant_id: str,
    booking_id: str,
    category_value: str,
    description: str,
    unit_price: float,
    quantity: float,
    net_amount: float,
    default_folio: dict,
    allocations: list[dict],
    is_split: bool,
    split_group_id: str | None,
    now_iso: str,
    posted_by: str | None,
    *,
    currency: str = "TRY",
    full_comp: bool = False,
    session=None,
) -> list[dict]:
    """Her allocation icin folio_charges insert + ilgili folio balance $inc.
    session verilirse tum yazimlar tek transaction icinde (atomik). Cagiran
    taraf transaction sarmalamasini ve fallback'i yonetir.
    """
    created: list[dict] = []
    for alloc in allocations:
        folio = alloc["folio"]
        original_amount = round(float(alloc["amount"]), 2)
        amt = 0.0 if full_comp else original_amount
        charge_doc = {
            "id": str(uuid.uuid4()),
            "tenant_id": tenant_id,
            "folio_id": folio["id"],
            "booking_id": booking_id,
            "charge_category": category_value,
            "description": description,
            "unit_price": 0.0 if full_comp else (amt if is_split else unit_price),
            "quantity": 1.0 if is_split else quantity,
            "amount": amt,
            "tax_amount": 0.0,
            "total": amt,
            "currency": currency,
            "posted_by": posted_by,
            "posted_at": now_iso,
            "date": now_iso,
        }
        if full_comp:
            charge_doc.update(
                is_complimentary=True,
                complimentary_scope="full",
                complimentary_original_amount=original_amount,
            )
        # Wall-clock time can be weeks ahead during controlled business-date
        # recovery. Charge reports must follow the same open day as payments.
        await stamp_open_business_date(db, tenant_id, charge_doc)
        # Routed flag — UI'da "şirkete yönlendirildi" rozeti için.
        if folio["id"] != default_folio["id"]:
            charge_doc["routed_from_folio_id"] = default_folio["id"]
            charge_doc["routed_to_folio_id"] = folio["id"]
        # Rule-match audit: hangi kural/kategori/split bu satırı üretti.
        if alloc.get("rule"):
            charge_doc["routing_rule"] = alloc["rule"]
        # Split audit: kardeş satırları bağla + orijinal toplam.
        if split_group_id:
            charge_doc["split_group_id"] = split_group_id
            charge_doc["split_total_amount"] = net_amount
        from modules.pms_core.automatic_folio_routing import route_new_charge

        folio = await route_new_charge(db, tenant_id, charge_doc, session=session) or folio
        await db.folio_charges.insert_one(dict(charge_doc), session=session)
        await db.folios.update_one(
            {"id": folio["id"], "tenant_id": tenant_id},
            {"$inc": {"balance": amt}},
            session=session,
        )
        created.append(charge_doc)
    return created


@router.post("/frontdesk/folio/{booking_id}/charge")
async def add_folio_charge(
    booking_id: str,
    payload: FolioChargeRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_charge")),  # v97 DW
):
    if payload.amount <= 0 or payload.quantity <= 0:
        raise HTTPException(status_code=400, detail="amount ve quantity 0'dan büyük olmalı")

    category = payload.charge_category
    if category is None and payload.charge_type:
        key = payload.charge_type.lower()
        if key in _LEGACY_CHARGE_MAP:
            category = _LEGACY_CHARGE_MAP[key]
        else:
            try:
                category = ChargeCategory(key)
            except ValueError:
                category = ChargeCategory.OTHER
    if category is None:
        raise HTTPException(status_code=400, detail="charge_category gerekli")

    booking = await _ensure_booking(current_user.tenant_id, booking_id)
    default_folio = await _ensure_open_folio(current_user.tenant_id, booking_id, booking.get("guest_id"))
    currency = str(booking.get("currency") or default_folio.get("currency") or "TRY").upper()
    unit_price = float(payload.amount)
    quantity = float(payload.quantity)
    net_amount = round(unit_price * quantity, 2)
    full_comp = bool(booking.get("is_complimentary") and booking.get("complimentary_scope") == "full")

    # Idempotency-Key replay koruması (çift tıklama / ağ retry). Header yoksa
    # davranış aynen korunur. Tüm split satırları tek mantıksal işlem altında.
    idem_key = get_idempotency_key(request)
    idem_lock_id = None
    if idem_key:
        claim = await claim_idempotency(
            db,
            tenant_id=current_user.tenant_id,
            scope=f"folio_charge:{booking_id}",
            idempotency_key=idem_key,
        )
        if claim["status"] == "replay":
            return claim["response"]
        if claim["status"] == "in_flight":
            raise HTTPException(
                status_code=409,
                detail="Aynı Idempotency-Key ile başka bir istek işleniyor",
            )
        idem_lock_id = claim["lock_id"]

    try:
        # Routing rules: kategori-bazlı yönlendirme + (varsa) oransal/eşit bölme.
        # Hedef yoksa veya resolve edilemezse default (misafir) folyoya düşer.
        # Full-comp services belong on the guest account as auditable zero-value
        # consumption; routing must not turn an included service into company debt.
        allocations = [{"folio": default_folio, "amount": net_amount}] if full_comp else await _resolve_routing_allocations(
            current_user.tenant_id, booking, category.value, default_folio, net_amount,
        )
        if any(str(alloc["folio"].get("currency") or currency).upper() != currency for alloc in allocations):
            raise HTTPException(409, "Masraf farklı para birimindeki folyoya yönlendirilemez")
        is_split = len(allocations) > 1
        split_group_id = str(uuid.uuid4()) if is_split else None
        now_iso = datetime.now(UTC).isoformat()

        def _build_response(charges: list[dict]) -> dict:
            if is_split:
                return {
                    "split_group_id": split_group_id,
                    "total_amount": net_amount,
                    "charges": charges,
                }
            return charges[0]

        # Tüm split satırları (insert + balance $inc) VE idempotency completion
        # tek atomik birim. Replica set varsa transaction; biri patlarsa rollback
        # → kısmi yazım/dengesiz bakiye imkansız. Completion da transaction'a
        # dahil: "yazımlar commit" ⟺ "key completed" — commit-sonrası-complete-
        # fail penceresi (çifte charge) yapısal olarak kapanır. Standalone
        # Mongo'da procurement/mice ile aynı fail-closed fallback (operatör
        # açıkça opt-in etmediyse 503).
        response: dict
        try:
            async with await db.client.start_session() as session:
                async with session.start_transaction():
                    created = await _post_charge_allocations(
                        current_user.tenant_id,
                        booking_id,
                        category.value,
                        payload.description,
                        unit_price,
                        quantity,
                        net_amount,
                        default_folio,
                        allocations,
                        is_split,
                        split_group_id,
                        now_iso,
                        current_user.name,
                        currency=currency,
                        full_comp=full_comp,
                        session=session,
                    )
                    response = _build_response(created)
                    if idem_lock_id:
                        await complete_idempotency(
                            db,
                            lock_id=idem_lock_id,
                            response_body=response,
                            session=session,
                        )
            # Transaction commit edildi → yazımlar + completion birlikte durable.
            idem_lock_id = None
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", None)
            if code == 112 or "WriteConflict" in str(exc):
                raise HTTPException(
                    status_code=409,
                    detail="Folyo eş zamanlı güncellendi; lütfen tekrar deneyin",
                )
            if not is_replica_set_unavailable(exc):
                raise
            if not standalone_fallback_allowed():
                raise HTTPException(
                    status_code=503,
                    detail="Masraf kaydı atomik garanti sağlayamıyor (Mongo replica set gerekli).",
                )
            # Dev opt-in: best-effort transaction'sız fallback. UYARI: bu yolda
            # yazımlar ile completion atomik DEĞİL; nadir bir commit-sonrası-
            # complete-fail penceresinde retry çifte charge üretebilir. Yalnızca
            # operatör STANDALONE_FALLBACK'i açıkça açtığında (geliştirme) etkin;
            # üretim replica set ile fail-closed olduğundan bu risk taşınmaz.
            created = await _post_charge_allocations(
                current_user.tenant_id,
                booking_id,
                category.value,
                payload.description,
                unit_price,
                quantity,
                net_amount,
                default_folio,
                allocations,
                is_split,
                split_group_id,
                now_iso,
                current_user.name,
                currency=currency,
                full_comp=full_comp,
                session=None,
            )
            response = _build_response(created)
            if idem_lock_id:
                try:
                    await complete_idempotency(db, lock_id=idem_lock_id, response_body=response)
                except Exception:  # noqa: BLE001
                    logger.exception("folio_charge idempotency complete failed (non-tx fallback)")
                idem_lock_id = None
        return response
    except HTTPException:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id)
        raise
    except Exception as exc:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id, error=str(exc))
        raise


@router.post("/frontdesk/folio/{booking_id}/payment")
async def add_folio_payment(
    booking_id: str,
    payload: FolioPaymentRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v94 DW
):
    if payload.amount <= 0:
        raise HTTPException(status_code=400, detail="amount 0'dan büyük olmalı")
    from modules.pms_core.enterprise_billing import manual_collection_method

    manual_collection_method(payload.method)
    if str(getattr(payload.payment_type, "value", payload.payment_type)) == "refund":
        raise HTTPException(422, "İade tahsilat olarak kaydedilemez; ayrı iade akışını kullanın")

    amount = float(payload.amount)
    method_value = payload.method.value if hasattr(payload.method, "value") else str(payload.method)
    type_value = payload.payment_type.value if hasattr(payload.payment_type, "value") else str(payload.payment_type)

    # FolioDialog ve hızlı ödeme paneli aynı endpoint'i kullanır. İstemcinin
    # gönderdiği anahtar hem çift tıklamayı hem de ağ retry'ını tek ödeme
    # kaydına indirger; aynı anahtar farklı payload ile yeniden kullanılamaz.
    idem_key = get_idempotency_key(request)
    idem_lock_id = None
    if idem_key:
        claim = await claim_idempotency(
            db,
            tenant_id=current_user.tenant_id,
            scope=f"frontdesk_folio_payment:{booking_id}",
            idempotency_key=idem_key,
            request_hash=build_request_hash(payload.model_dump(mode="json")),
        )
        if claim["status"] == "replay":
            return claim["response"]
        if claim["status"] == "in_flight":
            raise HTTPException(status_code=409, detail="Aynı ödeme isteği halen işleniyor")
        if claim["status"] == "mismatch":
            raise HTTPException(status_code=409, detail="Aynı ödeme anahtarı farklı bilgilerle kullanılamaz")
        idem_lock_id = claim["lock_id"]

    try:
        booking = await _ensure_booking(current_user.tenant_id, booking_id)
        if payload.currency and payload.currency.upper() != str(booking.get("currency") or "TRY").upper():
            raise HTTPException(422, "Ödeme tutarı folyonun para biriminde olmalı; alınan dövizi ayrı alana girin")
        from modules.pms_core.folio_selection import select_booking_folio

        folio = await select_booking_folio(db, current_user.tenant_id, booking_id, payload.folio_id)
        if not folio:
            folio = await _ensure_open_folio(current_user.tenant_id, booking_id, booking.get("guest_id"))
        now_iso = datetime.now(UTC).isoformat()
        payment_doc = {
            "id": str(uuid.uuid4()),
            "tenant_id": current_user.tenant_id,
            "folio_id": folio["id"],
            "booking_id": booking_id,
            "amount": amount,
            "currency": str(payload.currency or booking.get("currency") or "TRY").upper(),
            "received_currency": str(payload.received_currency or payload.currency or booking.get("currency") or "TRY").upper(),
            "received_amount": float(payload.received_amount if payload.received_amount is not None else amount),
            "exchange_rate": float(payload.exchange_rate if payload.exchange_rate is not None else 1),
            "received_to_try_rate": payload.received_to_try_rate,
            "method": method_value,
            "payment_type": type_value,
            "status": "paid",
            "voided": False,
            "reference": payload.reference,
            "notes": payload.notes,
            "processed_by": current_user.name,
            "processed_at": now_iso,
        }
        await stamp_open_business_date(db, current_user.tenant_id, payment_doc)
        stamp_reporting_values(payment_doc)
        from modules.pms_core.payment_cashier_snapshot import cashier_values

        cash_snapshot = cashier_values(payment_doc)
        # Vardiya kontrolü: nakit ödemede aktif vardiya zorunlu
        from domains.pms.cashier_service import ensure_active_shift, record_cash_transaction

        await ensure_active_shift(current_user.tenant_id, method_value)

        try:
            await db.payments.insert_one(dict(payment_doc))
        except DuplicateKeyError as exc:
            # Keep the unique-index race guard, but return an actionable
            # conflict before any folio/booking/cashier mutation. A matching
            # idempotency-key replay was already reconciled above.
            raise HTTPException(409, "Bu ödeme referansı zaten kullanılmış. Yeni tahsilat eklemeden önce mevcut ödeme kaydını kontrol edin.") from exc
        await db.folios.update_one(
            {"id": folio["id"], "tenant_id": current_user.tenant_id},
            {"$inc": {"balance": -amount}},
        )
        await db.bookings.update_one(
            {"id": booking_id, "tenant_id": current_user.tenant_id},
            {"$inc": {"paid_amount": amount}},
        )

        # Kasa hareketine yaz — cash için race-safe rollback
        is_cash = method_value.lower() == "cash"
        try:
            await record_cash_transaction(
                tenant_id=current_user.tenant_id,
                **cash_snapshot,
                method=method_value,
                direction="in",
                description=f"Folio ödemesi - Oda {booking.get('room_number', '?')}",
                txn_type="folio_payment",
                ref_type="payment",
                ref_id=payment_doc["id"],
                created_by=current_user.email,
                created_by_name=getattr(current_user, "name", None) or current_user.email,
                idempotency_key=f"payment:{payment_doc['id']}",
                require_open_shift=is_cash,
            )
        except HTTPException as he:
            if is_cash and he.status_code == 409:
                try:
                    await db.payments.delete_one({"id": payment_doc["id"], "tenant_id": current_user.tenant_id})
                    await db.folios.update_one(
                        {"id": folio["id"], "tenant_id": current_user.tenant_id},
                        {"$inc": {"balance": amount}},
                    )
                    await db.bookings.update_one(
                        {"id": booking_id, "tenant_id": current_user.tenant_id},
                        {"$inc": {"paid_amount": -amount}},
                    )
                except Exception:
                    logger.exception("payment rollback failed after cashier 409")
            raise
        except Exception:
            logger.exception("cashier txn record failed")

        if idem_lock_id:
            await complete_idempotency(
                db,
                lock_id=idem_lock_id,
                response_body=payment_doc,
            )
            idem_lock_id = None
        from core.booking_payment_state import refresh_booking_payment_state

        await refresh_booking_payment_state(db, current_user.tenant_id, booking_id)
        return payment_doc
    except HTTPException:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id)
        raise
    except Exception as exc:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id, error=str(exc))
        raise


@router.get("/frontdesk/folio/{booking_id}")
async def get_folio(booking_id: str, current_user: User = Depends(get_current_user)):
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.get_folio(ctx, booking_id)
    if not result.ok:
        code = 404 if result.code == "NOT_FOUND" else 400
        raise HTTPException(status_code=code, detail=result.error)
    return result.data


# rbac-allow: operational read — FO arrivals (FO/HK/manager)
@router.get("/frontdesk/arrivals")
async def get_arrivals(date: str | None = None, current_user: User = Depends(get_current_user)):
    ctx = OperationContext.from_user(current_user)
    try:
        result = await frontdesk_service.get_arrivals(ctx, date)
    except ValueError as exc:
        raise HTTPException(400, "Geçersiz tarih (YYYY-MM-DD)") from exc
    return result.data


# rbac-allow: operational read — FO departures
@router.get("/frontdesk/departures")
async def get_departures(date: str | None = None, current_user: User = Depends(get_current_user)):
    ctx = OperationContext.from_user(current_user)
    try:
        result = await frontdesk_service.get_departures(ctx, date)
    except ValueError as exc:
        raise HTTPException(400, "Geçersiz tarih (YYYY-MM-DD)") from exc
    return result.data


# rbac-allow: operational read — FO inhouse
@router.get("/frontdesk/inhouse")
async def get_inhouse_guests(current_user: User = Depends(get_current_user)):
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.get_inhouse(ctx)
    return result.data


# ============= REPORTING =============

# ============= MANAGEMENT REPORTS =============


@router.post("/frontdesk/passport-scan")
async def scan_passport(
    request: PassportScanRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """
    Scan passport and extract data automatically
    Uses OCR to extract passport information
    """
    # In production, integrate with OCR service like:
    # - OCR.space
    # - Google Cloud Vision
    # - Azure Computer Vision
    # - Amazon Textract

    # For MVP, we'll simulate OCR response
    # In real implementation, send image_base64 to OCR service

    try:
        # Simulated OCR extraction (in production, call actual OCR API)
        # Example with Google Vision or OCR.space would be:
        # response = await ocr_service.extract_passport(request.image_base64)

        extracted_data = PassportScanData(passport_number="", name="", surname="", nationality="", date_of_birth="", expiry_date="", sex="")

        return {
            "success": True,
            "extracted_data": extracted_data.model_dump(),
            "confidence": 0,
            "message": "Pasaport tarama altyapisi hazir. Lutfen OCR servis entegrasyonunu yapilandiriniz.",
            "requires_ocr_config": True,
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Passport scan failed: {str(e)}")


@router.post("/frontdesk/walk-in-booking")
async def create_walk_in_booking(
    req: WalkInBookingRequest,
    http_request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """
    Quick walk-in booking - create guest, booking, and check-in with one click
    """
    from core.occupancy_pricing import find_occupancy_rule
    from modules.pms_core.room_occupancy import enforce_room_capacity
    from shared_kernel.idempotency import begin_idempotency

    # Idempotency-Key request-replay (additive: no-op without the header).
    guard, replay = await begin_idempotency(
        db,
        http_request,
        tenant_id=current_user.tenant_id,
        scope="frontdesk.walk_in_booking",
        payload=req.model_dump(),
    )
    if replay is not None:
        return replay
    try:
        # 1. Check room availability
        room = await db.rooms.find_one({"id": req.room_id, "tenant_id": current_user.tenant_id})

        if not room:
            # Pre-write validation failure -> release so the key can be retried.
            await guard.release()
            raise HTTPException(status_code=404, detail="Room not found")

        if room.get("is_active") is False or room.get("is_virtual") is True:
            await guard.release()
            raise HTTPException(400, "Walk-in requires an active physical room")

        if room.get("status") not in ["available", "inspected", "clean"]:
            # Pre-write validation failure -> release so the key can be retried.
            await guard.release()
            raise HTTPException(status_code=400, detail=f"Room {room.get('room_number')} is not available (status: {room.get('status')})")

        # Normalize values before the first durable write. Browser number inputs
        # and legacy clients can still serialize them as strings.
        try:
            nights, rate, total_amount = _normalize_walk_in_terms(req, room)
            enforce_room_capacity(room, req.adults, req.children, await find_occupancy_rule(db, current_user.tenant_id, room))
        except HTTPException:
            await guard.release()
            raise

        from core.kbs_readiness import identity_issues
        managed_kbs = bool(await db.kbs_cloud_configs.find_one(
            {'tenant_id': current_user.tenant_id, 'id': 'kbs_cloud_jandarma'}, {'_id': 1}))
        if managed_kbs and req.adults + req.children > 1:
            await guard.release()
            raise HTTPException(422, 'Her konaklayan için kimlik kaydı gerekli; önce rezervasyonu ve tüm konaklayanları ekleyin.')
        if managed_kbs:
            missing_identity = identity_issues({'guest_name': req.guest_name, 'nationality': req.nationality,
                'id_type': req.id_type, 'id_number': req.guest_id_number,
                'passport_number': req.passport_number, 'birth_date': req.birth_date, 'gender': req.gender})
            if missing_identity:
                await guard.release()
                raise HTTPException(422, {'error': 'kbs_payload_incomplete', 'missing_fields': missing_identity})

        # 2. Create or find guest
        guest_email = req.guest_email or f"walkin_{uuid.uuid4().hex[:8]}@hotel.local"

        # Try to find existing guest by phone or email (dual-read: encrypted
        # _hash_ token OR legacy plaintext for unmigrated rows).
        from security.encrypted_lookup import guest_pii_or_conditions

        existing_guest = await db.guests.find_one(
            {
                "tenant_id": current_user.tenant_id,
                "$or": (guest_pii_or_conditions("phone", req.guest_phone) if req.guest_phone else []) + guest_pii_or_conditions("email", guest_email),
            }
        )

        if existing_guest:
            guest_id = existing_guest["id"]
            if managed_kbs:
                from security.encrypted_lookup import decrypt_guest_doc
                canonical = decrypt_guest_doc(existing_guest)
                missing_identity = identity_issues({**canonical, 'guest_name': canonical.get('name'),
                    'birth_date': canonical.get('birth_date') or canonical.get('date_of_birth')})
                if missing_identity:
                    await guard.release()
                    raise HTTPException(422, {'error': 'kbs_payload_incomplete', 'missing_fields': missing_identity,
                        'message': 'Eşleşen mevcut misafirin kimlik bilgilerini önce tamamlayın.'})
        else:
            from modules.pms_core.guest_identity import ensure_valid_national_id

            ensure_valid_national_id({"id_number": req.guest_id_number, "id_type": req.id_type, "nationality": req.nationality})
            # Create new guest
            new_guest = Guest(
                tenant_id=current_user.tenant_id,
                name=req.guest_name,
                email=guest_email,
                phone=req.guest_phone,
                id_number=req.guest_id_number or "",
                nationality=req.nationality,
                passport_number=req.passport_number,
                id_type=req.id_type,
                birth_date=req.birth_date,
                gender=req.gender,
            )

            guest_dict = new_guest.model_dump()
            guest_dict["created_at"] = guest_dict["created_at"].isoformat()
            from security.guest_write import encrypt_guest_insert

            guest_dict = encrypt_guest_insert(guest_dict)
            await db.guests.insert_one(guest_dict)
            guest_id = new_guest.id

        # 3. Calculate dates and amount
        day = await ensure_business_date_initialized(db, current_user.tenant_id)
        check_in = datetime.fromisoformat(day["business_date"]).replace(hour=14, tzinfo=UTC)
        check_out = check_in + timedelta(days=nights)

        # 4. Create booking
        new_booking = Booking(
            tenant_id=current_user.tenant_id,
            guest_id=guest_id,
            room_id=req.room_id,
            check_in=check_in.date().isoformat(),
            check_out=check_out.date().isoformat(),
            adults=req.adults,
            children=req.children,
            children_ages=[],
            guests_count=req.adults + req.children,
            total_amount=total_amount,
            currency=req.currency,
            status=BookingStatus.CONFIRMED,
            channel=ChannelType.DIRECT,
            special_requests=req.special_requests,
        )

        booking_dict = new_booking.model_dump()
        # Booking validates dates as datetime objects; the atomic inventory
        # boundary and overlap queries require ISO calendar-date strings.
        booking_dict["check_in"] = new_booking.check_in.date().isoformat()
        booking_dict["check_out"] = new_booking.check_out.date().isoformat()
        booking_dict["created_at"] = booking_dict["created_at"].isoformat()
        from core.atomic_booking import BookingConflictError, create_booking_atomic

        try:
            # Past this point a booking may be durably created; do NOT release the
            # idempotency slot on later failures (the room-night unique lock is the
            # duplicate backstop, and the slot's TTL frees a genuinely stuck key).
            await create_booking_atomic(tenant_id=current_user.tenant_id, booking_doc=booking_dict)
        except BookingConflictError as e:
            raise HTTPException(status_code=409, detail=str(e))

        # 5. Atomic check-in (booking + room + folio + audit + outbox in one transaction)
        from core.atomic_checkin_checkout import CheckInError, check_in_booking_atomic

        try:
            checkin_result = await check_in_booking_atomic(
                booking_id=new_booking.id,
                tenant_id=current_user.tenant_id,
                actor_id=current_user.id,
                actor_name=current_user.name,
            )
        except CheckInError as e:
            raise HTTPException(status_code=400, detail=f"Walk-in booking created but check-in failed: {e}")

        # The atomic check-in already enqueues KBS. A random local reference
        # is NOT an authority receipt and must never mark this stay as sent.
        kbs_notified = False
        kbs_reference = None

        result = {
            "success": True,
            "message": "Walk-in booking created and checked in successfully",
            "booking_id": new_booking.id,
            "guest_id": guest_id,
            "room_number": room.get("room_number"),
            "check_in": check_in.isoformat(),
            "check_out": check_out.isoformat(),
            "total_amount": total_amount,
            "checked_in_at": checkin_result.get("checked_in_at"),
            "kbs_notified": kbs_notified,
            "kbs_reference": kbs_reference,
            'kbs_queued': checkin_result.get('kbs_queued', False),
            'kbs_missing_fields': checkin_result.get('kbs_missing_fields', []),
            'kbs_unregistered_occupants': checkin_result.get('kbs_unregistered_occupants', 0),
        }
        await guard.complete(result)
        return result

    except HTTPException:
        raise
    except Exception:
        logger.exception("walk_in_booking_failed")
        raise HTTPException(status_code=500, detail="Walk-in booking failed")


@router.get("/frontdesk/guest-alerts/{guest_id}")
async def get_guest_alerts(guest_id: str, current_user: User = Depends(get_current_user)):
    """Get all active alerts for a guest"""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.get_guest_alerts(ctx, guest_id)
    if not result.ok:
        raise HTTPException(status_code=404, detail=result.error)
    return result.data


@router.post("/frontdesk/guest-alerts")
async def create_guest_alert(
    guest_id: str,
    alert_type: str,
    title: str,
    description: str,
    priority: str = "normal",
    expires_days: int | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Create a custom alert for a guest"""
    expires_at = None
    if expires_days:
        expires_at = datetime.now(UTC) + timedelta(days=expires_days)

    alert = GuestAlert(tenant_id=current_user.tenant_id, guest_id=guest_id, alert_type=alert_type, priority=priority, title=title, description=description, expires_at=expires_at)

    alert_dict = alert.model_dump()
    alert_dict["created_at"] = alert_dict["created_at"].isoformat()
    if alert_dict.get("expires_at"):
        alert_dict["expires_at"] = alert_dict["expires_at"].isoformat()

    await db.guest_alerts.insert_one(alert_dict)

    return {"success": True, "alert_id": alert.id, "message": "Guest alert created successfully"}


@router.delete("/frontdesk/guest-alerts/{alert_id}")
async def delete_guest_alert(
    alert_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    result = await db.guest_alerts.delete_one({"id": alert_id, "tenant_id": current_user.tenant_id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Alert not found")
    return {"success": True, "message": "Alert deleted"}


# ============= HOUSEKEEPING ENHANCEMENTS =============


@router.post("/self-checkin/generate-door-qr")
async def generate_door_qr_code(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """
    Generate QR code for door lock
    - Digital key
    - Time-limited access
    - Room entry tracking
    """
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": current_user.tenant_id})

    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    qr_data = {
        "booking_id": booking_id,
        "room_id": booking.get("room_id"),
        "valid_from": booking.get("check_in"),
        "valid_until": booking.get("check_out"),
        "access_token": str(uuid.uuid4()),
        "generated_at": datetime.now(UTC).isoformat(),
    }

    import qrcode

    qr = qrcode.QRCode(version=1, box_size=10, border=5)
    qr.add_data(json.dumps(qr_data))
    qr.make(fit=True)

    img = qr.make_image(fill_color="black", back_color="white")
    buffered = io.BytesIO()
    img.save(buffered, format="PNG")
    qr_base64 = base64.b64encode(buffered.getvalue()).decode()

    return {
        "success": True,
        "booking_id": booking_id,
        "qr_code_base64": qr_base64,
        "qr_data": qr_data,
        "valid_from": qr_data["valid_from"],
        "valid_until": qr_data["valid_until"],
    }


@router.post("/self-checkin/digital-signature")
async def capture_digital_signature(
    booking_id: str,
    signature_base64: str,
    registration_card_data: dict[str, Any],
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """
    Capture digital signature
    - Guest signs registration card
    - Legally binding
    - Stored with booking
    """
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": current_user.tenant_id})

    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    signature_record = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "booking_id": booking_id,
        "signature_base64": signature_base64,
        "registration_card_data": registration_card_data,
        "signed_at": datetime.now(UTC).isoformat(),
        "ip_address": None,
        "device_type": "kiosk",
    }

    await db.digital_signatures.insert_one(signature_record)

    await db.bookings.update_one({"id": booking_id, "tenant_id": current_user.tenant_id}, {"$set": {"digital_signature_id": signature_record["id"]}})

    return {"success": True, "signature_id": signature_record["id"], "message": "Digital signature captured successfully"}


@router.post("/self-checkin/police-notification")
async def auto_police_notification(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
):
    """Compatibility route: enqueue; never invent a police acceptance."""
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not booking:
        raise HTTPException(404, "Booking not found")
    if booking.get("status") not in {"checked_in", "checked_out"}:
        raise HTTPException(409, "KBS bildirimi için gerçek giriş işlemi gerekli")
    from core.kbs_auto_enqueue import auto_enqueue_kbs
    jobs = await auto_enqueue_kbs(current_user.tenant_id, booking_id, "checkin", actor=f"user:{current_user.id}")
    return {"success": bool(jobs), "status": "queued" if jobs else "not_sent",
        "kbs_queued": bool(jobs), "reference_number": None,
        "message": "Kurum kabulü henüz doğrulanmadı; KBS bildirim durumundan takip edin."}

# ============= NIGHT AUDIT SYSTEM =============


@router.post("/keycard/issue")
async def issue_keycard(
    request: KeycardIssueRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Issue a new keycard for a booking"""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.issue_keycard(ctx, request.booking_id, request.card_type, request.validity_hours)
    if not result.ok:
        code_map = {"NOT_FOUND": 404, "INVALID_STATUS": 400, "NO_ROOM": 400}
        raise HTTPException(status_code=code_map.get(result.code, 400), detail=result.error)
    return result.data


@router.put("/keycard/{keycard_id}/deactivate")
async def deactivate_keycard(
    keycard_id: str,
    reason: str = "checkout",
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Deactivate/cancel a keycard"""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.deactivate_keycard(ctx, keycard_id, reason)
    if not result.ok:
        raise HTTPException(status_code=404, detail=result.error)
    return result.data


@router.get("/keycard/booking/{booking_id}")
async def get_booking_keycards(booking_id: str, current_user: User = Depends(get_current_user)):
    """Get all keycards for a booking"""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.get_booking_keycards(ctx, booking_id)
    return result.data


# ============================================================================
# UNIFIED ARRIVALS/DEPARTURES - SHARED ACROSS ALL DEPARTMENTS
# ============================================================================


@router.get("/frontdesk/business-day")
async def get_frontdesk_business_day(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
):
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.get_business_day_movements(ctx)
    return result.data


@router.get("/unified/today-arrivals")
async def get_today_arrivals_unified(current_user: User = Depends(get_current_user)):
    """Unified endpoint for today's arrivals"""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.get_unified_arrivals(ctx)
    return result.data


@router.get("/unified/today-departures")
async def get_today_departures_unified(current_user: User = Depends(get_current_user)):
    """Unified endpoint for today's departures"""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.get_unified_departures(ctx)
    return result.data


@router.get("/unified/in-house")
async def get_in_house_unified(current_user: User = Depends(get_current_user)):
    """Unified endpoint for in-house guests"""
    ctx = OperationContext.from_user(current_user)
    result = await frontdesk_service.get_unified_inhouse(ctx)
    return result.data


# ============================================================================
# CLEANING REQUESTS - GUEST TO HOUSEKEEPING INTEGRATION
# ============================================================================
