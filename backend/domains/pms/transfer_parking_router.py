"""
PMS / Transfer & Otopark — Kaynak Rezervasyonu → Folio
======================================================
Araç (transfer) ve park yeri (otopark) gibi sınırlı kaynakların çift-rezervasyon
korumalı planlanması + minibar deseniyle idempotent folio faturalaması.

Tasarım:
  1. Çift-rezervasyon kilidi: her dolu zaman dilimi için `transport_slot_locks`
     koleksiyonunda (tenant_id, resource_id, slot_key) UNIQUE bir doküman tutulur
     (room_night_locks deseni). Rezervasyon tüm dilimlerini sırayla claim eder;
     herhangi biri DuplicateKey verirse claim edilenler geri alınır ve 409 döner.
     UNIQUE index garantisi sayesinde iki rezervasyon asla aynı dilimi tutamaz.
  2. Folio: minibar (core.pos_folio_consumer) deseni — dedup
     (tenant_id, source_transport_booking_id, line_no) + ledger recalc (ASLA
     $inc). Açık guest folio yoksa kapalıya yazılmaz; görünür
     `transport_late_charges` kaydına yönlendirilir (fail-closed). Kaynak yine de
     rezerve kalır.
  3. İptal: dilim kilitleri serbest bırakılır, rezervasyon `cancelled` olur.

Tüm uçlar tenant-scoped; mutasyonlar RBAC ile sınırlı. PII/secret loglanmaz.
"""

import hashlib
import json
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from core.database import db
from core.entitlements.enforcement import get_tenant_limit, require_feature
from core.entitlements.quota import QuotaExceededException, release_quota, reserve_quota
from core.external_parking_settlement import ParkingSettlement, record_parking_settlement
from core.pos_folio_consumer import _recalc_folio_balance
from core.security import get_current_user
from core.tenant_currency import get_tenant_currency
from domains.pms.pos_extensions._idem import ensure_compound_unique
from models.schemas import User
from modules.pms_core.role_permission_service import require_op
from shared_kernel.idempotency import claim_idempotency, complete_idempotency, get_idempotency_key, release_idempotency

logger = logging.getLogger("domains.pms.transfer_parking")

router = APIRouter(prefix="/api/transfer-parking", tags=["PMS / Transfer & Parking"])

_BOOK_ROLES = {
    "super_admin",
    "admin",
    "supervisor",
    "front_desk",
    "night_auditor",
    "concierge",
    "staff",
}
_CATALOG_ROLES = {"super_admin", "admin", "supervisor"}

_LATE_CHARGE_COLLECTION = "transport_late_charges"

_KIND_TRANSFER = "transfer_vehicle"
_KIND_PARKING = "parking_spot"
_VALID_KINDS = {_KIND_TRANSFER, _KIND_PARKING}

# Deterministik (stabil) booking id türetmek için sabit namespace (idempotency).
_TRANSPORT_NS = uuid.UUID("9c2e7b14-3a8d-4f60-bd21-000000000000")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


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


def _serialize(doc: dict | None) -> dict | None:
    if not doc:
        return doc
    d = dict(doc)
    d.pop("_id", None)
    return d


def _stable_booking_id(tenant_id: str, idempotency_key: str) -> str:
    return str(uuid.uuid5(_TRANSPORT_NS, f"{tenant_id}:{idempotency_key}"))


async def _ensure_slot_lock_index() -> None:
    await ensure_compound_unique(
        db.transport_slot_locks,
        [("tenant_id", 1), ("resource_id", 1), ("slot_key", 1)],
        name="ux_transport_slot_locks",
    )


async def _ensure_charge_index() -> None:
    await ensure_compound_unique(
        db.folio_charges,
        [("tenant_id", 1), ("source_transport_booking_id", 1), ("line_no", 1)],
        partial_filter={"source_transport_booking_id": {"$type": "string"}},
        name="ux_folio_charges_transport_source",
    )


async def _find_active_booking_by_room_number(tenant_id: str, room_number: str) -> dict | None:
    if not room_number:
        return None
    room = await db.rooms.find_one({"tenant_id": tenant_id, "room_number": str(room_number).strip()})
    if not room:
        return None
    return await db.bookings.find_one(
        {
            "tenant_id": tenant_id,
            "room_id": room.get("id"),
            "status": {"$in": ["checked_in", "in_house"]},
        }
    )


# ─────────────────────────────────────────────────────────────────────
# Katalog — kaynaklar (araç / park yeri)
# ─────────────────────────────────────────────────────────────────────
class ResourceIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    kind: str = Field(..., max_length=30)
    price: float = Field(..., ge=0)
    capacity: int = Field(1, ge=1, le=999)
    active: bool = True


class ResourceUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    price: float | None = Field(None, ge=0)
    capacity: int | None = Field(None, ge=1, le=999)
    active: bool | None = None


@router.get("/resources")
async def list_resources(
    kind: str | None = Query(None),
    include_inactive: bool = Query(True),
    current_user: User = Depends(get_current_user),
):
    tenant_id = _tenant_of(current_user)
    q: dict = {"tenant_id": tenant_id}
    if kind:
        q["kind"] = kind
    if not include_inactive:
        q["active"] = True
    rows = await db.transport_resources.find(q, {"_id": 0}).sort("name", 1).to_list(1000)
    return {"resources": rows}


@router.post("/resources")
async def create_resource(
    request: Request,
    payload: ResourceIn,
    current_user: User = Depends(get_current_user),
):
    _require_role(current_user, _CATALOG_ROLES)
    tenant_id = _tenant_of(current_user)
    tenant_currency, _ = await get_tenant_currency(tenant_id)
    if payload.kind not in _VALID_KINDS:
        raise HTTPException(status_code=422, detail="Geçersiz kaynak tipi")

    idem_key = get_idempotency_key(request)
    lock_id = None
    intent_hash = hashlib.sha256(json.dumps(payload.model_dump(), sort_keys=True).encode()).hexdigest()
    doc_id = str(uuid.uuid5(_TRANSPORT_NS, f"resource:{tenant_id}:{idem_key}")) if idem_key else str(uuid.uuid4())
    if idem_key:
        claim = await claim_idempotency(db, tenant_id=tenant_id, scope="transfer_parking_create_resource",
            idempotency_key=idem_key, request_hash=intent_hash)
        if claim["status"] in {"in_flight", "mismatch"}:
            raise HTTPException(409, "İstek işleniyor veya aynı anahtar farklı bir kaynak için kullanılmış")
        if claim["status"] == "replay" and claim.get("response"):
            return claim["response"]
        lock_id = claim.get("lock_id")
        # Durable source identity also protects a retry after cache expiry or
        # a response-cache failure. Never create another vehicle in that gap.
        prior = await db.transport_resources.find_one({"tenant_id": tenant_id, "id": doc_id})
        if prior:
            if prior.get("request_fingerprint") != intent_hash:
                raise HTTPException(409, "Önceki kaynak bu istekle uyuşmuyor")
            response = {"resource": _serialize(prior)}
            if lock_id:
                await complete_idempotency(db, lock_id=lock_id, response_body=response)
            return response
        if claim["status"] == "replay":
            raise HTTPException(409, "Tamamlanmış isteğin kaynak kaydı doğrulanamadı")

    limit_key = "transfer_vehicles" if payload.kind == _KIND_TRANSFER else "parking_spots"
    limit_val = await get_tenant_limit(tenant_id, "parking", limit_key)

    now = _now_iso()

    # Quota reserve
    try:
        if payload.active and limit_val is not None:
            await reserve_quota(tenant_id, "parking", limit_key, doc_id, limit_val)
    except QuotaExceededException as exc:
        if lock_id:
            await release_idempotency(db, lock_id=lock_id)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    doc = {
        "_id": f"transport-resource:{tenant_id}:{doc_id}",
        "id": doc_id,
        "tenant_id": tenant_id,
        "name": payload.name.strip(),
        "kind": payload.kind,
        "price": round(float(payload.price), 2),
        "currency": tenant_currency,
        "capacity": payload.capacity,
        "active": payload.active,
        "created_at": now,
        "updated_at": now,
        "created_by": _actor_id(current_user),
        "request_fingerprint": intent_hash,
    }

    try:
        await db.transport_resources.insert_one(dict(doc))
    except Exception as exc:
        if payload.active and limit_val is not None:
            await release_quota(tenant_id, "parking", limit_key, doc_id)
        if lock_id:
            await release_idempotency(db, lock_id=lock_id)
        raise HTTPException(status_code=500, detail="Kaynak oluşturulamadı") from exc

    res_data = {"resource": _serialize(doc)}
    if lock_id:
        await complete_idempotency(db, lock_id=lock_id, response_body=res_data)

    return res_data


@router.put("/resources/{resource_id}")
async def update_resource(
    resource_id: str,
    payload: ResourceUpdate,
    current_user: User = Depends(get_current_user),
):
    _require_role(current_user, _CATALOG_ROLES)
    tenant_id = _tenant_of(current_user)

    current_resource = await db.transport_resources.find_one({"id": resource_id, "tenant_id": tenant_id})
    if not current_resource:
        raise HTTPException(status_code=404, detail="Kaynak bulunamadı")

    updates = dict(payload.model_dump(exclude_unset=True))

    # Handle quota when toggling active state
    limit_key = "transfer_vehicles" if current_resource.get("kind") == _KIND_TRANSFER else "parking_spots"
    is_activating = "active" in updates and updates["active"] and not current_resource.get("active", True)
    is_deactivating = "active" in updates and not updates["active"] and current_resource.get("active", True)

    if is_activating:
        limit_val = await get_tenant_limit(tenant_id, "parking", limit_key)
        try:
            if limit_val is not None:
                await reserve_quota(tenant_id, "parking", limit_key, resource_id, limit_val)
        except QuotaExceededException as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    if "name" in updates and updates["name"]:
        updates["name"] = updates["name"].strip()
    if "price" in updates and updates["price"] is not None:
        updates["price"] = round(float(updates["price"]), 2)
    if not updates:
        raise HTTPException(status_code=400, detail="Güncellenecek alan yok")

    updates["updated_at"] = _now_iso()

    try:
        res = await db.transport_resources.update_one({"id": resource_id, "tenant_id": tenant_id}, {"$set": updates})
        if res.matched_count == 0:
            if is_activating:
                await release_quota(tenant_id, "parking", limit_key, resource_id)
            raise HTTPException(status_code=404, detail="Kaynak bulunamadı")
    except Exception as exc:
        if is_activating:
            await release_quota(tenant_id, "parking", limit_key, resource_id)
        raise HTTPException(status_code=500, detail="Güncelleme hatası") from exc

    if is_deactivating and res.modified_count > 0:
        await release_quota(tenant_id, "parking", limit_key, resource_id)

    doc = await db.transport_resources.find_one({"id": resource_id, "tenant_id": tenant_id}, {"_id": 0})
    return {"resource": doc}


@router.delete("/resources/{resource_id}")
async def deactivate_resource(
    resource_id: str,
    current_user: User = Depends(get_current_user),
):
    """Soft-delete: kaynağı pasifleştirir (geçmiş rezervasyon referansları korunur)."""
    _require_role(current_user, _CATALOG_ROLES)
    tenant_id = _tenant_of(current_user)

    current_resource = await db.transport_resources.find_one({"id": resource_id, "tenant_id": tenant_id})
    if not current_resource:
        raise HTTPException(status_code=404, detail="Kaynak bulunamadı")

    res = await db.transport_resources.update_one(
        {"id": resource_id, "tenant_id": tenant_id, "active": {"$ne": False}},
        {"$set": {"active": False, "updated_at": _now_iso()}},
    )
    if res.modified_count == 1:
        limit_key = "transfer_vehicles" if current_resource.get("kind") == _KIND_TRANSFER else "parking_spots"
        await release_quota(tenant_id, "parking", limit_key, resource_id)

    return {"ok": True, "id": resource_id}


# ─────────────────────────────────────────────────────────────────────
# Rezervasyon → folio
# ─────────────────────────────────────────────────────────────────────
class BookingIn(BaseModel):
    customer_type: Literal["hotel_guest", "external"] = "hotel_guest"
    resource_id: str = Field(..., min_length=1)
    vat_rate: float | None = Field(None, ge=0, le=100, allow_inf_nan=False)
    guest_name: str | None = Field(None, max_length=200)
    room_number: str | None = Field(None, max_length=40)
    booking_id: str | None = Field(None, max_length=64)
    folio_id: str | None = Field(None, max_length=64)
    # Otopark: başlangıç günü + gün sayısı.
    start_date: str | None = Field(None, max_length=10)  # YYYY-MM-DD
    num_days: int | None = Field(None, ge=1, le=365)
    # Transfer: tek sefer kalkış zamanı.
    pickup_at: datetime | None = None
    note: str | None = Field(None, max_length=500)
    idempotency_key: str | None = Field(None, max_length=80)


def _compute_slots(resource: dict, payload: BookingIn) -> tuple[list[str], float, dict]:
    """Kaynak tipine göre dolu zaman dilimlerini + toplam tutarı hesaplar."""
    kind = resource.get("kind")
    unit_price = round(float(resource.get("price", 0)), 2)
    if kind == _KIND_PARKING:
        if not payload.start_date or not payload.num_days:
            raise HTTPException(status_code=400, detail="Otopark için başlangıç günü ve gün sayısı gerekli")
        try:
            start = date.fromisoformat(payload.start_date)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Geçersiz tarih (YYYY-MM-DD)") from exc
        slots = [f"D:{(start + timedelta(days=i)).isoformat()}" for i in range(payload.num_days)]
        total = round(unit_price * payload.num_days, 2)
        sched = {"start_date": start.isoformat(), "num_days": payload.num_days, "end_date": (start + timedelta(days=payload.num_days - 1)).isoformat()}
        return slots, total, sched
    if kind == _KIND_TRANSFER:
        if not payload.pickup_at:
            raise HTTPException(status_code=400, detail="Transfer için kalkış zamanı gerekli")
        pickup = payload.pickup_at if payload.pickup_at.tzinfo else payload.pickup_at.replace(tzinfo=UTC)
        # Saat kovasına yuvarla (aynı araç aynı saat diliminde tek sefer).
        bucket = pickup.replace(minute=0, second=0, microsecond=0)
        slots = [f"T:{bucket.isoformat()}"]
        total = unit_price
        sched = {"pickup_at": pickup.isoformat()}
        return slots, total, sched
    raise HTTPException(status_code=400, detail="Geçersiz kaynak tipi")


@router.get("/bookings")
async def list_bookings(
    resource_id: str | None = Query(None),
    status: str | None = Query(None),
    limit: int = Query(200, ge=1, le=500),
    current_user: User = Depends(get_current_user),
):
    tenant_id = _tenant_of(current_user)
    q: dict = {"tenant_id": tenant_id}
    if resource_id:
        q["resource_id"] = resource_id
    if status and status != "all":
        q["status"] = status
    rows = await db.transport_bookings.find(q, {"_id": 0}).sort("created_at", -1).to_list(limit)
    return {"bookings": rows}


async def _claim_slots(tenant_id: str, resource_id: str, booking_id: str, slots: list[str]) -> None:
    """Tüm dilimleri atomik claim eder; çakışma → claim edilenleri geri al + 409."""
    claimed: list[str] = []
    now = _now_iso()
    for slot_key in slots:
        try:
            await db.transport_slot_locks.insert_one(
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": tenant_id,
                    "resource_id": resource_id,
                    "slot_key": slot_key,
                    "booking_id": booking_id,
                    "created_at": now,
                }
            )
            claimed.append(slot_key)
        except DuplicateKeyError:
            # Rollback: bu rezervasyonun şimdiye dek aldığı kilitleri serbest bırak.
            for done in claimed:
                await db.transport_slot_locks.delete_one({"tenant_id": tenant_id, "resource_id": resource_id, "slot_key": done, "booking_id": booking_id})
            raise HTTPException(
                status_code=409,
                detail=f"Bu kaynak seçilen zaman diliminde dolu ({slot_key})",
            )


async def _post_booking_to_folio(tenant_id: str, actor: str, booking_doc: dict) -> dict:
    """Rezervasyonu açık guest folio'ya idempotent yazar (tek satır)."""
    tenant_currency, _ = await get_tenant_currency(tenant_id)
    booking_id = booking_doc.get("booking_id")
    pms_booking = None
    if not booking_id:
        pms_booking = await _find_active_booking_by_room_number(tenant_id, booking_doc.get("room_number", ""))
        booking_id = pms_booking.get("id") if pms_booking else None

    open_folio = None
    if booking_id:
        from modules.pms_core.folio_selection import select_booking_folio
        open_folio = await select_booking_folio(db, tenant_id, booking_id, booking_doc.get("folio_id"))

    # Sessiz degrade YOK: index kurulamazsa yükselt (çağıran rezervasyonu hiç
    # başlatmamış olur — pre-claim gate ile fail-closed).
    try:
        await _ensure_charge_index()
    except Exception as exc:  # noqa: BLE001
        logger.warning("transport charge index ensure başarısız: %r", exc)
        raise HTTPException(
            status_code=503,
            detail="Faturalama geçici olarak kullanılamıyor (index), tekrar deneyin",
        ) from exc

    src_id = booking_doc["id"]
    total = round(float(booking_doc.get("total", 0)), 2)
    currency = str(booking_doc.get("currency") or tenant_currency).upper()
    now = _now_iso()

    if open_folio:
        from core.department_folio import post_transport_charge
        result = await post_transport_charge(db, tenant_id,
            {**booking_doc, "booking_id": booking_id, "folio_id": open_folio["id"], "currency": currency}, actor)
        charge = result["charge"]
        return {"charged": True, "amount": charge["total"], "currency": currency,
                "folio_id": open_folio["id"], "charge_id": charge["id"], "replayed": result["replayed"]}

    # Açık folio yok → late-charge.
    any_folio = None
    if booking_id:
        any_folio = await db.folios.find_one(
            {"booking_id": booking_id, "folio_type": "guest", "tenant_id": tenant_id},
            sort=[("created_at", -1)],
        )
    await db[_LATE_CHARGE_COLLECTION].update_one(
        {"tenant_id": tenant_id, "source_transport_booking_id": src_id},
        {
            "$set": {
                "tenant_id": tenant_id,
                "source_transport_booking_id": src_id,
                "kind": booking_doc.get("kind"),
                "resource_id": booking_doc.get("resource_id"),
                "resource_name": booking_doc.get("resource_name"),
                "room_number": booking_doc.get("room_number"),
                "booking_id": booking_id,
                "guest_id": pms_booking.get("guest_id") if pms_booking else None,
                "folio_id": any_folio.get("id") if any_folio else None,
                "folio_status_at_apply": any_folio.get("status") if any_folio else "missing",
                "total": total,
                "currency": currency,
                "status": "pending_review",
                "updated_at": now,
            },
            "$setOnInsert": {"created_at": now},
        },
        upsert=True,
    )
    logger.warning(
        "Transport late-charge: booking=%s kaynak=%s folio açık değil → late-charge (total=%s tenant=%s)",
        booking_id,
        booking_doc.get("resource_id"),
        total,
        tenant_id,
    )
    return {"charged": False, "reason": "no_active_booking_or_folio"}


@router.post("/bookings")
async def create_booking(
    payload: BookingIn,
    current_user: User = Depends(get_current_user),
):
    _require_role(current_user, _BOOK_ROLES)
    tenant_id = _tenant_of(current_user)
    tenant_currency, _ = await get_tenant_currency(tenant_id)
    actor = _actor_id(current_user)

    external_fingerprint = hashlib.sha256(json.dumps(payload.model_dump(mode="json", exclude={"idempotency_key"}), sort_keys=True).encode()).hexdigest()
    # Idempotency: aynı anahtarla önceki rezervasyonu dön.
    if payload.idempotency_key:
        prior = await db.transport_bookings.find_one(
            {"tenant_id": tenant_id, "id": _stable_booking_id(tenant_id, payload.idempotency_key)},
            {"_id": 0},
        )
        if prior:
            if (payload.customer_type == "external" or prior.get("customer_type") == "external") and prior.get("external_fingerprint") != external_fingerprint:
                raise HTTPException(409, "Rezervasyon anahtarı farklı bir dış müşteri kaydı için kullanılmış")
            return {"booking": prior, "idempotent": True}

    resource = await db.transport_resources.find_one({"id": payload.resource_id, "tenant_id": tenant_id})
    if not resource:
        raise HTTPException(status_code=404, detail="Kaynak bulunamadı")
    if not resource.get("active", True):
        raise HTTPException(status_code=400, detail="Kaynak pasif")

    if payload.customer_type == "external":
        if resource.get("kind") != _KIND_PARKING or payload.room_number or payload.booking_id or payload.folio_id:
            raise HTTPException(422, "Dış otopark müşterisi oda/folyo ile bağlanamaz")
        if not payload.guest_name or not payload.guest_name.strip() or payload.vat_rate is None:
            raise HTTPException(422, "Dış müşteri adı ve toplama dahil KDV oranı gerekli")
    if payload.vat_rate is None:
        raise HTTPException(422, "Transfer/otopark hizmetinin KDV oranını belirtin; boş oranla mali kayıt oluşturulamaz")
    slots, total, sched = _compute_slots(resource, payload)

    booking_id = _stable_booking_id(tenant_id, payload.idempotency_key) if payload.idempotency_key else str(uuid.uuid4())

    # Slot kilidi index'i (fail-closed) — yoksa çift-rezervasyon riski.
    try:
        await _ensure_slot_lock_index()
    except Exception as exc:  # noqa: BLE001
        logger.warning("transport slot-lock index ensure başarısız: %r", exc)
        raise HTTPException(
            status_code=503,
            detail="Rezervasyon geçici olarak kullanılamıyor (index), tekrar deneyin",
        ) from exc

    # Faturalama idempotency index'ini de claim'den ÖNCE garanti et: index
    # kurulamazsa rezervasyonu hiç başlatma (fail-closed; reserved-but-billing-
    # degraded sahte-yeşili YOK).
    try:
        await _ensure_charge_index()
    except Exception as exc:  # noqa: BLE001
        logger.warning("transport charge index ensure başarısız: %r", exc)
        raise HTTPException(
            status_code=503,
            detail="Rezervasyon geçici olarak kullanılamıyor (index), tekrar deneyin",
        ) from exc

    # Atomik çift-rezervasyon koruması.
    await _claim_slots(tenant_id, payload.resource_id, booking_id, slots)

    now = _now_iso()
    doc = {
        "id": booking_id,
        "tenant_id": tenant_id,
        "resource_id": payload.resource_id,
        "resource_name": resource.get("name"),
        "customer_type": payload.customer_type,
        "external_fingerprint": external_fingerprint if payload.customer_type == "external" else None,
        "payment_status": "unpaid" if payload.customer_type == "external" else None,
        "kind": resource.get("kind"),
        "currency": str(resource.get("currency") or tenant_currency).upper(),
        "guest_name": (payload.guest_name or "").strip() or None,
        "room_number": (payload.room_number or "").strip() or None,
        "booking_id": payload.booking_id or None,
        "folio_id": payload.folio_id or None,
        "slots": slots,
        "schedule": sched,
        "total": total,
        "vat_rate": payload.vat_rate,
        "note": (payload.note or "").strip() or None,
        "idempotency_key": payload.idempotency_key,
        "status": "reserved",
        "folio_charged": False,
        "created_at": now,
        "updated_at": now,
        "created_by": actor,
    }

    # Folio faturalama (kaynak rezerve edildikten sonra).
    try:
        folio_charge = ({"charged": False, "reason": "external_customer"} if payload.customer_type == "external"
            else await _post_booking_to_folio(tenant_id, actor, doc))
    except Exception as exc:  # noqa: BLE001 — faturalama hatası rezervasyonu bozmaz
        logger.exception("Transport folio post hata booking=%s tenant=%s", booking_id, tenant_id)
        folio_charge = {"charged": False, "error": str(exc)[:120]}
    doc["folio_charged"] = bool(folio_charge and folio_charge.get("charged"))
    doc["folio_id"] = folio_charge.get("folio_id") if folio_charge else None

    try:
        await db.transport_bookings.insert_one(dict(doc))
    except Exception:
        if payload.customer_type == "external":
            await db.transport_slot_locks.delete_many({"tenant_id": tenant_id, "booking_id": booking_id})
        raise
    return {"booking": _serialize(doc), "folio_charge": folio_charge}


@router.delete("/bookings/{transport_booking_id}")
async def cancel_booking(
    transport_booking_id: str,
    current_user: User = Depends(get_current_user),
):
    """Rezervasyonu iptal eder ve tuttuğu zaman dilimi kilitlerini serbest bırakır."""
    _require_role(current_user, _BOOK_ROLES)
    tenant_id = _tenant_of(current_user)
    bk = await db.transport_bookings.find_one({"id": transport_booking_id, "tenant_id": tenant_id})
    if not bk:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    if bk.get("customer_type") == "external" and bk.get("payment_status") == "paid":
        raise HTTPException(409, "Ödenmiş otopark kaydını iptal etmeden önce modül içinden iadesini kaydedin")
    if bk.get("status") == "cancelled":
        return {"ok": True, "status": "cancelled"}
    if bk.get("customer_type") == "external":
        changed = await db.transport_bookings.update_one({"id": transport_booking_id, "tenant_id": tenant_id,
            "status": "reserved", "payment_status": {"$ne": "paid"}},
            {"$set": {"status": "cancelled", "updated_at": _now_iso()}})
        if changed.matched_count != 1:
            raise HTTPException(409, "Otopark ödeme durumu değişti; kaydı yenileyin")
    # Kilitleri serbest bırak.
    for slot_key in bk.get("slots", []):
        await db.transport_slot_locks.delete_one(
            {
                "tenant_id": tenant_id,
                "resource_id": bk.get("resource_id"),
                "slot_key": slot_key,
                "booking_id": transport_booking_id,
            }
        )
    await db.transport_bookings.update_one(
        {"id": transport_booking_id, "tenant_id": tenant_id},
        {"$set": {"status": "cancelled", "updated_at": _now_iso()}},
    )
    # A cancelled parking/transfer service must not remain as revenue on the
    # guest folio.  Keep the original row for auditability and void it.
    charge = await db.folio_charges.find_one(
        {
            "tenant_id": tenant_id,
            "source_transport_booking_id": transport_booking_id,
            "line_no": 0,
            "voided": {"$ne": True},
        }
    )
    if charge:
        await db.folio_charges.update_one(
            {"id": charge.get("id"), "tenant_id": tenant_id},
            {
                "$set": {
                    "voided": True,
                    "voided_at": _now_iso(),
                    "voided_by": _actor_id(current_user),
                    "void_reason": "Transfer/otopark rezervasyonu iptal edildi",
                }
            },
        )
        if charge.get("folio_id"):
            await _recalc_folio_balance(db, tenant_id, charge["folio_id"])
    await db[_LATE_CHARGE_COLLECTION].update_one(
        {"tenant_id": tenant_id, "source_transport_booking_id": transport_booking_id},
        {"$set": {"status": "cancelled", "updated_at": _now_iso()}},
    )
    return {"ok": True, "status": "cancelled", "folio_charge_voided": bool(charge)}


@router.get("/late-charges")
async def list_late_charges(
    status: str = Query("pending_review"),
    limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(get_current_user),
):
    tenant_id = _tenant_of(current_user)
    q: dict = {"tenant_id": tenant_id}
    if status and status != "all":
        q["status"] = status
    rows = await db[_LATE_CHARGE_COLLECTION].find(q, {"_id": 0}).sort("updated_at", -1).to_list(limit)
    return {"late_charges": rows}


# ─────────────────────────────────────────────────────────────────────
# Pro otopark operasyonları — vale, LPR ve analiz
# ─────────────────────────────────────────────────────────────────────
_VALET_TRANSITIONS = {
    "waiting": {"parked", "cancelled"},
    "parked": {"requested", "cancelled"},
    "requested": {"delivered", "cancelled"},
    "delivered": set(),
    "cancelled": set(),
}
_LPR_DIRECTIONS = {"in", "out"}


class ValetTicketIn(BaseModel):
    plate: str = Field(..., min_length=2, max_length=20)
    guest_name: str | None = Field(None, max_length=200)
    room_number: str | None = Field(None, max_length=40)
    vehicle_info: str | None = Field(None, max_length=160)
    parking_spot: str | None = Field(None, max_length=80)
    note: str | None = Field(None, max_length=500)


class ValetStatusIn(BaseModel):
    status: str = Field(..., max_length=20)
    parking_spot: str | None = Field(None, max_length=80)
    note: str | None = Field(None, max_length=500)


class LPREventIn(BaseModel):
    plate: str = Field(..., min_length=2, max_length=20)
    direction: str = Field(..., max_length=10)
    confidence: float | None = Field(None, ge=0, le=1)
    camera: str | None = Field(None, max_length=120)
    occurred_at: datetime | None = None


def _normalise_plate(value: str) -> str:
    return "".join(value.upper().split())


@router.get("/valet", dependencies=[Depends(require_feature("parking", "valet_service"))])
async def list_valet_tickets(
    status: str = Query("active"),
    limit: int = Query(200, ge=1, le=500),
    current_user: User = Depends(get_current_user),
):
    q: dict = {"tenant_id": _tenant_of(current_user)}
    if status == "active":
        q["status"] = {"$in": ["waiting", "parked", "requested"]}
    elif status != "all":
        q["status"] = status
    rows = await db.parking_valet_tickets.find(q, {"_id": 0}).sort("created_at", -1).to_list(limit)
    return {"tickets": rows}


@router.post("/valet", dependencies=[Depends(require_feature("parking", "valet_service"))])
async def create_valet_ticket(payload: ValetTicketIn, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _BOOK_ROLES)
    tenant_id = _tenant_of(current_user)
    plate = _normalise_plate(payload.plate)
    existing = await db.parking_valet_tickets.find_one(
        {"tenant_id": tenant_id, "plate": plate, "status": {"$in": ["waiting", "parked", "requested"]}},
        {"_id": 0},
    )
    if existing:
        raise HTTPException(status_code=409, detail="Bu plaka için açık vale kaydı zaten var")
    now = _now_iso()
    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "plate": plate,
        "guest_name": (payload.guest_name or "").strip() or None,
        "room_number": (payload.room_number or "").strip() or None,
        "vehicle_info": (payload.vehicle_info or "").strip() or None,
        "parking_spot": (payload.parking_spot or "").strip() or None,
        "note": (payload.note or "").strip() or None,
        "status": "waiting",
        "created_at": now,
        "updated_at": now,
        "created_by": _actor_id(current_user),
    }
    await db.parking_valet_tickets.insert_one(dict(doc))
    return {"ticket": _serialize(doc)}


@router.patch("/valet/{ticket_id}", dependencies=[Depends(require_feature("parking", "valet_service"))])
async def update_valet_ticket(ticket_id: str, payload: ValetStatusIn, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _BOOK_ROLES)
    if payload.status not in _VALET_TRANSITIONS:
        raise HTTPException(status_code=422, detail="Geçersiz vale durumu")
    tenant_id = _tenant_of(current_user)
    current = await db.parking_valet_tickets.find_one({"id": ticket_id, "tenant_id": tenant_id})
    if not current:
        raise HTTPException(status_code=404, detail="Vale kaydı bulunamadı")
    previous_status = current.get("status")
    if payload.status != previous_status and payload.status not in _VALET_TRANSITIONS.get(previous_status, set()):
        raise HTTPException(status_code=409, detail="Vale işleminin sırası geçersiz. Kaydı yenileyip tekrar deneyin.")
    now = _now_iso()
    updates = {"status": payload.status, "updated_at": now, "updated_by": _actor_id(current_user)}
    if payload.parking_spot is not None:
        updates["parking_spot"] = payload.parking_spot.strip() or None
    if payload.note is not None:
        updates["note"] = payload.note.strip() or None
    if payload.status != previous_status:
        updates[f"{payload.status}_at"] = now
    result = await db.parking_valet_tickets.update_one(
        {"id": ticket_id, "tenant_id": tenant_id, "status": previous_status}, {"$set": updates},
    )
    if not result.matched_count:
        raise HTTPException(status_code=409, detail="Vale kaydı değişti. Kaydı yenileyip tekrar deneyin.")
    row = await db.parking_valet_tickets.find_one({"id": ticket_id, "tenant_id": tenant_id}, {"_id": 0})
    return {"ticket": row}


@router.get("/lpr-events", dependencies=[Depends(require_feature("parking", "lpr_integration"))])
async def list_lpr_events(
    limit: int = Query(200, ge=1, le=500),
    current_user: User = Depends(get_current_user),
):
    rows = await db.parking_lpr_events.find({"tenant_id": _tenant_of(current_user)}, {"_id": 0}).sort("occurred_at", -1).to_list(limit)
    return {"events": rows}


@router.post("/lpr-events", dependencies=[Depends(require_feature("parking", "lpr_integration"))])
async def create_lpr_event(payload: LPREventIn, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _BOOK_ROLES)
    if payload.direction not in _LPR_DIRECTIONS:
        raise HTTPException(status_code=422, detail="Geçersiz geçiş yönü")
    now = _now_iso()
    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": _tenant_of(current_user),
        "plate": _normalise_plate(payload.plate),
        "direction": payload.direction,
        "confidence": payload.confidence,
        "camera": (payload.camera or "").strip() or None,
        "occurred_at": (payload.occurred_at or datetime.now(UTC)).isoformat(),
        "created_at": now,
        "created_by": _actor_id(current_user),
    }
    await db.parking_lpr_events.insert_one(dict(doc))
    return {"event": _serialize(doc)}


@router.get("/analytics", dependencies=[Depends(require_feature("parking", "parking_analytics"))])
async def parking_analytics(current_user: User = Depends(get_current_user), business_date: date | None = None):
    tenant_id = _tenant_of(current_user)
    tenant_currency, _ = await get_tenant_currency(tenant_id)
    resources = await db.transport_resources.find({"tenant_id": tenant_id, "active": True}, {"_id": 0}).to_list(1000)
    bookings = await db.transport_bookings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(5000)
    valet = await db.parking_valet_tickets.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(5000)
    lpr = await db.parking_lpr_events.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(5000)
    active_bookings = [row for row in bookings if row.get("status") == "reserved"]
    revenue_by_currency: dict[str, float] = {}
    for row in active_bookings:
        currency = str(row.get("currency") or tenant_currency).upper()
        revenue_by_currency[currency] = round(revenue_by_currency.get(currency, 0) + float(row.get("total", 0) or 0), 2)
    receipt_query = {"tenant_id": tenant_id, **({"business_date": business_date.isoformat()} if business_date else {})}
    receipts = await db.transport_payments.find(receipt_query, {"_id": 0}).to_list(None)
    external_payments = {}
    for receipt in receipts:
        code = receipt["currency"]
        bucket = external_payments.setdefault(code, {"receipts": 0, "refunds": 0, "net_receipts": 0, "net_revenue": 0, "vat": 0})
        sign = -1 if receipt["kind"] == "refund" else 1
        bucket["refunds" if sign == -1 else "receipts"] += receipt["amount"]
        bucket["net_receipts"] += sign * receipt["amount"]
        bucket["net_revenue"] += sign * receipt["net"]
        bucket["vat"] += sign * receipt["vat_amount"]
    external_payments = {code: {key: round(value, 2) for key, value in amounts.items()} for code, amounts in external_payments.items()}
    from core.external_parking_gl import validate_linked_journal
    journal_rows = await db.gl_journal_entries.find({'tenant_id': tenant_id,
        'idempotency_key': {'$in': ['external-parking-gl:' + row['id'] for row in receipts]}}, {'_id': 0}).to_list(None) if receipts else []
    journals = {row['idempotency_key']: row for row in journal_rows}
    payment_entries = []
    for receipt in receipts:
        try:
            journal = validate_linked_journal(journals.get('external-parking-gl:' + receipt['id']), receipt)
            gl = {'status': 'posted' if journal else 'pending', 'entry_no': journal['entry_no'] if journal else None}
        except HTTPException as exc:
            gl = {'status': 'conflict', 'error': exc.detail}
        payment_entries.append({**receipt, 'gl': gl})
    completed_valet = [row for row in valet if row.get("status") == "delivered"]
    return {
        "resources": {
            "parking_spots": sum(1 for row in resources if row.get("kind") == _KIND_PARKING),
            "transfer_vehicles": sum(1 for row in resources if row.get("kind") == _KIND_TRANSFER),
        },
        "bookings": {
            "total": len(bookings),
            "active": len(active_bookings),
            "cancelled": sum(1 for row in bookings if row.get("status") == "cancelled"),
            "folio_charged": sum(1 for row in bookings if row.get("folio_charged")),
            "revenue": round(sum(float(row.get("total", 0) or 0) for row in active_bookings), 2),
            "revenue_by_currency": revenue_by_currency,
            "currency": tenant_currency,
        },
        "external_payments_by_currency": external_payments,
        "external_payment_entries": payment_entries,
        "external_payment_business_date": business_date.isoformat() if business_date else None,
        "valet": {"active": sum(1 for row in valet if row.get("status") in {"waiting", "parked", "requested"}), "delivered": len(completed_valet)},
        "lpr": {"events": len(lpr), "entries": sum(1 for row in lpr if row.get("direction") == "in"), "exits": sum(1 for row in lpr if row.get("direction") == "out")},
    }




@router.post("/bookings/{transport_booking_id}/settlement")
async def settle_external_parking(transport_booking_id: str, payload: ParkingSettlement,
    current_user: User = Depends(get_current_user), _perm=Depends(require_op("post_payment"))):
    _require_role(current_user, _BOOK_ROLES)
    return await record_parking_settlement(db, _tenant_of(current_user), transport_booking_id,
        _actor_id(current_user), payload)


@router.post("/bookings/{transport_booking_id}/settlement/refund")
async def refund_external_parking(transport_booking_id: str, payload: ParkingSettlement,
    current_user: User = Depends(get_current_user), _perm=Depends(require_op("post_payment"))):
    _require_role(current_user, {"super_admin", "admin", "supervisor"})
    return await record_parking_settlement(db, _tenant_of(current_user), transport_booking_id,
        _actor_id(current_user), payload, refund=True)


@router.post("/external-payments/{payment_id}/post-to-gl")
async def post_external_parking_gl(payment_id: str, current_user: User = Depends(get_current_user)):
    _require_role(current_user, {"super_admin", "admin", "finance"})
    from core.external_parking_gl import post_parking_payment_to_gl
    return await post_parking_payment_to_gl(db, _tenant_of(current_user), payment_id, _actor_id(current_user))
