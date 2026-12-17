"""MICE — Meetings, Incentives, Conferences & Events / Banquet.

Mirrors the Opera/Protel banquet management spine:
* Function spaces (rooms/halls) with capacities per setup style
* Events with proper sales lifecycle (lead → tentative → definite →
  confirmed → cancelled / completed) and conflict-checked space holds
* Resource lines (F&B menus, AV equipment, decor) per event
* Auto-computed quote totals
* Function diary (calendar)
* BEO (Banquet Event Order) summary endpoint
* Charge-to-master integration emitting Xchange POSTING_CHARGE
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pymongo.errors import DuplicateKeyError

from cache_manager import cache as _cache
from cache_manager import cached as _cached
from core.audit import log_audit_event
from core.booking_atomicity import (
    is_replica_set_unavailable,
    standalone_fallback_allowed,
    with_resource_locks,
)
from core.entitlements.enforcement import get_tenant_limit, require_feature
from core.entitlements.quota import release_quota, reserve_quota
from core.mice_integrity import instant, local_instant, money, overlaps, peak_usage, price_breakdown, protect_paid_schedule, rounded, seating_needs_review, space_leaves
from core.mice_operations import can_manage_operations, can_work_task, task_notice
from core.security import JWT_ALGORITHM, JWT_SECRET, _is_super_admin, get_current_user
from core.spa_mice_authz import require_catalog, require_finance, require_mice_ops
from core.tenant_currency import get_tenant_currency
from core.tenant_db import get_system_db
from models.schemas import User
from modules.pms_core.role_permission_service import RolePermissionService, require_op  # v94 DW
from routers.mice_documents import operational_snapshot, prepare_document_deliveries, published_document
from shared_kernel import index_backstops as _index_backstops
from shared_kernel.gl_posting import GLPostingError, post_journal_entry
from shared_kernel.idempotency import (
    claim_idempotency,
    complete_idempotency,
    get_idempotency_key,
    release_idempotency,
)

router = APIRouter(prefix="/api/mice", tags=["mice"])

_indexes_ready = False
_EVENT_READ_PROJECTION = dict.fromkeys(("_id", "actuals", "cover_settlement", "document_history", "finance_pending", "generated_costs", "stock_consumption_jobs", "operations_tasks", "document_deliveries"), 0)


def _event_response(event):
    return {key: value for key, value in event.items() if key not in _EVENT_READ_PROJECTION}


class MiceInput(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, str_strip_whitespace=True)


def _normalize_currency(value: str | None, fallback: str) -> str:
    """Return a strict ISO-style currency code without silently inventing TRY."""
    code = str(value or fallback).strip().upper()
    if len(code) != 3 or not code.isascii() or not code.isalpha():
        raise HTTPException(status_code=422, detail="Para birimi 3 harfli bir kod olmalıdır (örn. TRY, EUR, USD)")
    return code


async def _tenant_currency_code(tenant_id: str) -> str:
    code, _symbol = await get_tenant_currency(tenant_id)
    return _normalize_currency(code, "TRY")


async def _currency_payload(payload: BaseModel, tenant_id: str) -> dict[str, Any]:
    data = payload.model_dump()
    data["currency"] = _normalize_currency(data.get("currency"), await _tenant_currency_code(tenant_id))
    return data

# Task #231: unique-index "backstops" that self-heal. The non-unique index
# batch is built once (gated by ``_indexes_ready``); the unique duplicate-
# prevention indexes below are retried on every call (subject to the helper's
# retry throttle) until they actually build, so cleaning legacy duplicate data
# re-enables the safeguard without a restart. Each is registered so ops can see
# whether the backstop is active or off.
_MICE_UNIQUE_BACKSTOPS = (
    ("tax_no", "uniq_mice_acc_client_taxno"),
    ("email", "uniq_mice_acc_client_email"),
)
for _f, _n in _MICE_UNIQUE_BACKSTOPS:
    _index_backstops.register_expected(_n, collection="mice_accounts", fields=["tenant_id", _f])


async def _build_mice_unique_backstops(db) -> None:
    """(Re)attempt the partial unique indexes that back ``_assert_account_unique``.

    A pre-existing duplicate only disables *its own* backstop (each is wrapped
    individually) and the build self-heals on a later attempt once the duplicate
    rows are cleaned — see ``shared_kernel.index_backstops``.
    """
    for field, idx_name in _MICE_UNIQUE_BACKSTOPS:

        async def _build(field=field, idx_name=idx_name) -> None:
            await db.mice_accounts.create_index(
                [("tenant_id", 1), (field, 1)],
                unique=True,
                partialFilterExpression={
                    "account_type": "client",
                    field: {"$gt": "", "$type": "string"},
                },
                name=idx_name,
            )

        await _index_backstops.attempt_backstop(idx_name, collection="mice_accounts", fields=["tenant_id", field], build=_build)


async def _ensure_indexes() -> None:
    global _indexes_ready
    if _indexes_ready:
        # Non-unique batch already built; still (re)attempt any unique backstop
        # that is deferred so it self-heals once the duplicate data is cleaned.
        await _build_mice_unique_backstops(get_system_db())
        return
    db = get_system_db()
    try:
        await db.mice_events.create_index([("tenant_id", 1), ("status", 1), ("start_date", 1)], name="mice_evt_status_date")
        await db.mice_events.create_index([("tenant_id", 1), ("start_date", 1), ("end_date", 1)], name="mice_evt_date_range")
        await db.mice_events.create_index([("tenant_id", 1), ("space_bookings.space_id", 1), ("status", 1)], name="mice_evt_space_status")
        await db.mice_spaces.create_index([("tenant_id", 1), ("active", 1)])
        await db.mice_menus.create_index([("tenant_id", 1), ("type", 1)])
        await db.mice_locks.create_index([("tenant_id", 1), ("kind", 1), ("resource_id", 1)], unique=True, name="uniq_mice_lock")
        # Sprint 24 banquet collections
        await db.mice_accounts.create_index([("tenant_id", 1), ("name", 1)], name="mice_acc_name")
        await db.mice_accounts.create_index([("tenant_id", 1), ("tax_no", 1)], name="mice_acc_taxno")
        await db.mice_contacts.create_index([("tenant_id", 1), ("account_id", 1)], name="mice_ctc_acc")
        await db.mice_resources.create_index([("tenant_id", 1), ("type", 1), ("active", 1)], name="mice_res_type")
        await db.mice_events.create_index([("tenant_id", 1), ("resources.inventory_id", 1), ("status", 1)], name="mice_evt_inv_status")
        # F&B kitchen production orders (BEO → kitchen send surface)
        await db.mice_fnb_orders.create_index([("tenant_id", 1), ("event_id", 1), ("sent_at", -1)], name="mice_fnb_order_event")
        _indexes_ready = True
    except Exception as exc:  # noqa: BLE001
        import logging

        logging.getLogger("mice").warning("Index creation deferred: %s", exc)
        return
    # Task #205/#231: DB-level partial unique indexes close the read-then-insert
    # race in `_assert_account_unique`. Built (and self-healed) separately so a
    # pre-existing duplicate only disables its own backstop — and is retried on a
    # later call once the duplicate data is cleaned, rather than cached as
    # "ready" and never retried until a restart.
    await _build_mice_unique_backstops(db)


# ── Function spaces ──────────────────────────────────────────────
class FunctionSpaceIn(MiceInput):
    name: str = Field(min_length=1, max_length=200)
    location: str | None = None  # floor / wing
    area_m2: float = Field(0, ge=0)
    capacity_theatre: int = Field(0, ge=0)
    capacity_classroom: int = Field(0, ge=0)
    capacity_banquet: int = Field(0, ge=0)
    capacity_cocktail: int = Field(0, ge=0)
    capacity_u_shape: int = Field(0, ge=0)
    capacity_boardroom: int = Field(0, ge=0)
    hourly_rate: float = Field(0, ge=0)
    client_request_id: str | None = None
    daily_rate: float = Field(0, ge=0)
    currency: str | None = Field(None, min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$")
    amenities: list[str] = Field(default_factory=list)  # ["projector","stage",...]
    active: bool = True
    component_space_ids: list[str] = Field(default_factory=list, max_length=20)


def _invalidate_mice_spaces_cache(tenant_id: str) -> None:
    _cache.safe_invalidate(tenant_id, "mice_spaces")


def _invalidate_mice_menus_cache(tenant_id: str) -> None:
    _cache.safe_invalidate(tenant_id, "mice_menus")


def _invalidate_mice_accounts_cache(tenant_id: str) -> None:
    _cache.safe_invalidate(tenant_id, "mice_accounts")


def _invalidate_mice_resources_cache(tenant_id: str) -> None:
    _cache.safe_invalidate(tenant_id, "mice_resources")


def _invalidate_mice_events_cache(tenant_id: str) -> None:
    _cache.safe_invalidate(tenant_id, "mice_events")


# rbac-allow: cache-rbac — toplantı salonları operasyonel listesi tüm rolelere açık
# v97 perf — TTL 30s → 300s. Function space envanteri günde birkaç
# kez değişir; 5 dk cache UX'i akıcılaştırır (1.9s → <50ms cache hit).
@router.get("/spaces")
@_cached(ttl=300, key_prefix="mice_spaces")
async def list_spaces(current_user: User = Depends(get_current_user)) -> dict:
    await _ensure_indexes()
    db = get_system_db()
    cur = db.mice_spaces.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("name", 1)
    docs = await cur.to_list(length=None)
    tenant_currency = await _tenant_currency_code(current_user.tenant_id)
    for doc in docs:
        doc["currency"] = _normalize_currency(doc.get("currency"), tenant_currency)
    # GET must never invent demo venues or bypass the purchased space quota.
    return {"spaces": docs}


async def _seed_spaces(tenant_id: str) -> list[dict]:
    db = get_system_db()
    tenant_currency = await _tenant_currency_code(tenant_id)
    seeds = [
        ("Grand Balo Salonu", "Bodrum kat", 480, 500, 280, 320, 450, 0, 0, 8000, 35000),
        ("Bosphorus Toplantı Salonu", "1. kat", 120, 120, 70, 80, 100, 50, 40, 2500, 12000),
        ("Boardroom", "1. kat", 35, 0, 0, 0, 0, 0, 14, 1500, 6000),
        ("Teras Etkinlik Alanı", "Çatı", 220, 0, 0, 150, 250, 0, 0, 3500, 18000),
    ]
    docs = []
    for s in seeds:
        n, loc, area, th, cl, bq, ck, us, br, hr, dr = s
        docs.append(
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tenant_id,
                "name": n,
                "location": loc,
                "area_m2": area,
                "capacity_theatre": th,
                "capacity_classroom": cl,
                "capacity_banquet": bq,
                "capacity_cocktail": ck,
                "capacity_u_shape": us,
                "capacity_boardroom": br,
                "hourly_rate": hr,
                "daily_rate": dr,
                "currency": tenant_currency,
                "amenities": ["wifi", "projector", "ses-sistemi"],
                "active": True,
                "created_at": datetime.now(UTC).isoformat(),
            }
        )
    await db.mice_spaces.insert_many(docs)
    for d in docs:
        d.pop("_id", None)
    return docs


@router.post("/spaces")
async def create_space(
    body: FunctionSpaceIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_catalog(current_user)
    db = get_system_db()

    body_dict = await _currency_payload(body, current_user.tenant_id)
    client_request_id = body_dict.pop("client_request_id", None)
    space_id = str(uuid.uuid4())
    resource_id = client_request_id or space_id

    limit = await get_tenant_limit(current_user.tenant_id, "mice", "spaces_limit")
    if limit is not None:
        from core.entitlements.quota import QuotaExceededException

        try:
            await reserve_quota(current_user.tenant_id, "mice", "spaces_limit", resource_id, limit)
        except QuotaExceededException:
            raise HTTPException(403, "Mekan limiti aşıldı. Lütfen paketinizi yükseltin.")

    doc = {"id": space_id, "tenant_id": current_user.tenant_id, **body_dict, "created_at": datetime.now(UTC).isoformat()}
    if client_request_id:
        doc["client_request_id"] = client_request_id
        doc["_id"] = f"mice-space-request:{uuid.uuid5(uuid.NAMESPACE_URL, repr((current_user.tenant_id, client_request_id)))}"

    try:
        if body.component_space_ids:
            async def insert_combined(session):
                spaces = {s["id"]: s async for s in db.mice_spaces.find({"tenant_id": current_user.tenant_id}, session=session)}
                try:
                    topology = {**spaces, space_id: doc}
                    space_leaves(space_id, {sid: {**sp, "active": True} for sid, sp in topology.items()})
                    if body.active:
                        space_leaves(space_id, topology)
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
                await db.mice_spaces.insert_one(doc, session=session)
            await _catalog_lock(db, current_user.tenant_id, "space", space_id, insert_combined)
        else:
            await db.mice_spaces.insert_one(doc)
    except DuplicateKeyError:
        if client_request_id:
            existing = await db.mice_spaces.find_one({"tenant_id": current_user.tenant_id, "client_request_id": client_request_id})
            if existing:
                existing.pop("_id", None)
                return existing
        if limit is not None:
            await release_quota(current_user.tenant_id, "mice", "spaces_limit", resource_id)
        raise HTTPException(status_code=409, detail="Mekan eklenirken çakışma oluştu.")
    except Exception as e:
        if limit is not None:
            await release_quota(current_user.tenant_id, "mice", "spaces_limit", resource_id)
        raise e

    doc.pop("_id", None)
    _invalidate_mice_spaces_cache(current_user.tenant_id)
    return doc


async def _catalog_lock(db, tenant_id: str, kind: str, resource_id: str, callback):
    await _ensure_indexes()
    try:
        resources = ([("space_topology", "all")] if kind == "space" else []) + [(kind, resource_id)]
        return await with_resource_locks(client=db.client, db=db, tenant_id=tenant_id, locks_collection="mice_locks", resources=resources, callback=callback)
    except Exception as exc:
        if not is_replica_set_unavailable(exc):
            raise
        if not standalone_fallback_allowed():
            raise HTTPException(503, "Katalog değişikliği atomik garanti gerektirir; tekrar deneyin") from exc
        return await callback(None)


@router.put("/spaces/{space_id}")
async def update_space(
    space_id: str,
    body: FunctionSpaceIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    data = await _currency_payload(body, current_user.tenant_id)
    # This token identifies the original creation, not an editable catalog
    # property. Writing a default None enrolls legacy rows in the partial
    # unique index and makes the second legacy edit fail with E11000.
    data.pop("client_request_id", None)
    async def update_locked(session):
        spaces = {s["id"]: s async for s in db.mice_spaces.find({"tenant_id": current_user.tenant_id}, session=session)}
        original = spaces.get(space_id)
        if not original:
            raise HTTPException(404, "Mekan bulunamadı")
        if set(original.get("component_space_ids") or []) != set(body.component_space_ids) and await db.mice_events.find_one({"tenant_id": current_user.tenant_id, "space_bookings.space_id": space_id}, session=session):
            raise HTTPException(409, "Etkinlik geçmişi olan salonun fiziksel bileşimi değiştirilemez; yeni salon tanımı açın")
        topology = {**spaces, space_id: {**data, "id": space_id}}
        try:
            historic = {sid: {**sp, "active": True} for sid, sp in topology.items()}
            for sid, sp in topology.items():
                space_leaves(sid, historic)
                if sp.get("active") is not False:
                    space_leaves(sid, topology)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        async for event in db.mice_events.find({"tenant_id": current_user.tenant_id, "status": {"$in": list(ACTIVE_QUOTA_STATUSES)}, "space_bookings.space_id": space_id}, session=session):
            for booking in event.get("space_bookings", []):
                if booking.get("space_id") != space_id:
                    continue
                cap = data.get(_SETUP_TO_CAP.get(booking.get("setup_style", "theatre")), 0)
                pax = booking.get("expected_pax") or event.get("expected_pax") or 0
                if not body.active or pax > cap or (event.get("currency") and event["currency"] != data["currency"]):
                    raise HTTPException(409, "Aktif etkinliğin salon kapasitesi/para birimi ihlal edilemez; önce etkinlik planını güncelleyin")
        result = await db.mice_spaces.update_one({"id": space_id, "tenant_id": current_user.tenant_id}, {"$set": data}, session=session)
        if not result.matched_count:
            raise HTTPException(404, "Mekan bulunamadı")
    await _catalog_lock(db, current_user.tenant_id, "space", space_id, update_locked)
    _invalidate_mice_spaces_cache(current_user.tenant_id)
    return {"ok": True}


@router.delete("/spaces/{space_id}")
async def delete_space(
    space_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    async def delete_locked(session):
        if await db.mice_spaces.find_one({"tenant_id": current_user.tenant_id, "component_space_ids": space_id}, session=session):
            raise HTTPException(409, "Başka bir birleşik salonun bileşeni olan mekan silinemez")
        if await db.mice_events.find_one({"tenant_id": current_user.tenant_id, "space_bookings.space_id": space_id}, session=session):
            raise HTTPException(409, "Etkinliklerde kullanılan mekan silinemez; geçmiş kayıtları korumak için pasife alın")
        return await db.mice_spaces.delete_one({"id": space_id, "tenant_id": current_user.tenant_id}, session=session)
    res = await _catalog_lock(db, current_user.tenant_id, "space", space_id, delete_locked)
    if res.deleted_count > 0:
        from core.entitlements.quota import release_quota

        await release_quota(current_user.tenant_id, "mice", "spaces_limit", space_id)
    _invalidate_mice_spaces_cache(current_user.tenant_id)
    return {"ok": True}


# ── Catalog: F&B menus and AV/decor packages ────────────────────
class MenuCourseIn(BaseModel):
    course_type: str  # appetizer / soup / main / side / dessert / beverage / canapé / break
    name: str
    description: str | None = None


class MenuPackageIn(MiceInput):
    name: str = Field(min_length=1, max_length=200)
    type: str = "fb"  # fb / av / decor / ddr  (DDR = Daily Delegate Rate bundle)
    price_per_person: float = Field(0, ge=0)
    flat_price: float = Field(0, ge=0)
    currency: str | None = Field(None, min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$")
    description: str | None = None
    active: bool = True
    # Banquet-grade enrichment (all optional → backwards compatible)
    courses: list[MenuCourseIn] = Field(default_factory=list)
    allergens: list[str] = Field(default_factory=list)  # nuts/gluten/dairy/egg/soy/...
    dietary_tags: list[str] = Field(default_factory=list)  # vegan/vegetarian/halal/kosher/gluten_free
    min_guests: int = Field(0, ge=0)
    prep_lead_minutes: int = Field(30, ge=0)  # kitchen lead-time

    @model_validator(mode="after")
    def one_price_basis(self):
        if self.price_per_person > 0 and self.flat_price > 0:
            raise ValueError("Kişi başı veya sabit fiyat seçin; ikisi aynı anda kullanılamaz")
        return self


@_cached(ttl=30, key_prefix="mice_menus")
async def _list_menus_cached(current_user: User) -> dict:
    """Pure DB read (tenant-scoped). Wrapped by `list_menus` so that the
    seed-on-empty branch (role-dependent) stays OUT of the cache —
    otherwise a non-catalog user could pin an empty payload that a catalog
    user would later see (would block the seed bootstrap for TTL window)."""
    db = get_system_db()
    cur = db.mice_menus.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("type", 1)
    menus = await cur.to_list(length=None)
    tenant_currency = await _tenant_currency_code(current_user.tenant_id)
    for menu in menus:
        menu["currency"] = _normalize_currency(menu.get("currency"), tenant_currency)
    return {"menus": menus}


@router.get("/menus")
async def list_menus(current_user: User = Depends(get_current_user)) -> dict:
    return await _list_menus_cached(current_user=current_user)


async def _seed_menus(tenant_id: str) -> list[dict]:
    db = get_system_db()
    tenant_currency = await _tenant_currency_code(tenant_id)
    seeds = [
        ("Coffee Break (Standart)", "fb", 250, 0),
        ("Açık Büfe Öğle Yemeği", "fb", 950, 0),
        ("Gala Akşam Yemeği (4 Kap)", "fb", 1850, 0),
        ("AV Paketi (projeksiyon+ses)", "av", 0, 4500),
        ("Çiçek & Sahne Dekorasyonu", "decor", 0, 12000),
    ]
    docs = []
    for n, t, pp, fp in seeds:
        docs.append(
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tenant_id,
                "name": n,
                "type": t,
                "price_per_person": pp,
                "flat_price": fp,
                "currency": tenant_currency,
                "description": None,
                "active": True,
                "created_at": datetime.now(UTC).isoformat(),
            }
        )
    await db.mice_menus.insert_many(docs)
    for d in docs:
        d.pop("_id", None)
    return docs


@router.post("/menus")
async def create_menu(
    body: MenuPackageIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v99 DW
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        **await _currency_payload(body, current_user.tenant_id),
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.mice_menus.insert_one(doc)
    doc.pop("_id", None)
    _invalidate_mice_menus_cache(current_user.tenant_id)
    return doc


@router.put("/menus/{menu_id}")
async def update_menu(
    menu_id: str,
    body: MenuPackageIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v96 DW
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.mice_menus.update_one(
        {"id": menu_id, "tenant_id": current_user.tenant_id},
        {"$set": await _currency_payload(body, current_user.tenant_id)},
    )
    if not res.matched_count:
        raise HTTPException(404, "Menü bulunamadı")
    _invalidate_mice_menus_cache(current_user.tenant_id)
    return {"ok": True}


@router.delete("/menus/{menu_id}")
async def delete_menu(
    menu_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v96 DW
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    await db.mice_menus.delete_one({"id": menu_id, "tenant_id": current_user.tenant_id})
    _invalidate_mice_menus_cache(current_user.tenant_id)
    return {"ok": True}


# ── Sales & Catering CRM: Accounts (corporate clients) ──────────
class AccountIn(BaseModel):
    name: str
    legal_name: str | None = None
    tax_no: str | None = None
    email: str | None = None
    address: str | None = None
    city: str | None = None
    country: str | None = "TR"
    industry: str | None = None  # corporate / wedding-planner / agency / govt
    credit_limit: float = Field(0, ge=0)
    currency: str | None = Field(None, min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$")
    payment_terms_days: int = Field(0, ge=0)
    notes: str | None = None
    active: bool = True


async def _assert_account_unique(db: Any, tenant_id: str, body: AccountIn, exclude_id: str | None = None) -> None:
    """Tenant-scoped duplicate guard for CRM client accounts.

    Rejects (409) a create/update whose ``tax_no`` or ``email`` collides with
    another *client* account in the same tenant. Scoped via ``_CLIENT_ACCT_FILTER``
    so piggybacked rows (e.g. banquet competitors) never produce false positives.
    Blank values are ignored — uniqueness only applies to populated identifiers.
    """
    checks: list[tuple[str, str]] = []
    if body.tax_no and body.tax_no.strip():
        checks.append(("tax_no", body.tax_no.strip()))
    if body.email and body.email.strip():
        checks.append(("email", body.email.strip()))
    for field, value in checks:
        flt: dict[str, Any] = {
            "tenant_id": tenant_id,
            field: value,
            **_CLIENT_ACCT_FILTER,
        }
        if exclude_id:
            flt["id"] = {"$ne": exclude_id}
        dup = await db.mice_accounts.find_one(flt, {"_id": 0, "id": 1})
        if dup:
            raise HTTPException(409, f"Bu {field} ile kayıtlı müşteri zaten var")


@router.get("/accounts")
@_cached(ttl=30, key_prefix="mice_accounts")
async def list_accounts(
    q: str | None = Query(None, description="Free-text search on name/tax_no"),
    current_user: User = Depends(get_current_user),
) -> dict:
    await _ensure_indexes()
    db = get_system_db()
    # Exclude alternate account_type rows (e.g. banquet_competitor records
    # piggybacking on this collection) so the CRM client list stays clean.
    flt: dict[str, Any] = {
        "tenant_id": current_user.tenant_id,
        "$or": [{"account_type": {"$exists": False}}, {"account_type": "client"}],
    }
    if q:
        # Index-serviceable anchored prefix search on the `<field>_lower`
        # companion fields (backed by (tenant_id, <field>_lower) indexes),
        # replacing the un-indexable unanchored case-insensitive regex scan.
        from security.search_normalize import prefix_conditions

        conds = prefix_conditions(["name", "legal_name", "tax_no"], q)
        if conds:
            # Compose with the existing $or above using $and so both filters
            # are honoured.
            flt = {
                "tenant_id": current_user.tenant_id,
                "$and": [
                    {"$or": [{"account_type": {"$exists": False}}, {"account_type": "client"}]},
                    {"$or": conds},
                ],
            }
    cur = db.mice_accounts.find(flt, {"_id": 0}).sort("name", 1).limit(500)
    accounts = await cur.to_list(length=None)
    tenant_currency = await _tenant_currency_code(current_user.tenant_id)
    for account in accounts:
        account["currency"] = _normalize_currency(account.get("currency"), tenant_currency)
    return {"accounts": accounts}


_CLIENT_ACCT_FILTER = {
    "$or": [{"account_type": {"$exists": False}}, {"account_type": "client"}],
}


@router.post("/accounts")
async def create_account(
    body: AccountIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_mice_ops(current_user)
    db = get_system_db()
    await _assert_account_unique(db, current_user.tenant_id, body)
    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "account_type": "client",  # discriminator; isolates piggybacked rows
        **await _currency_payload(body, current_user.tenant_id),
        "created_at": datetime.now(UTC).isoformat(),
        "created_by": current_user.username,
    }
    from security.search_normalize import apply_collection_normalized_fields

    apply_collection_normalized_fields(doc, collection="mice_accounts")
    try:
        await db.mice_accounts.insert_one(doc)
    except DuplicateKeyError as exc:
        # Lost the read-then-insert race: a concurrent request inserted the same
        # tax_no/email first. Surface the identical field-specific 409 the
        # app-level guard would have raised.
        field = "tax_no" if "taxno" in str(exc) else "email"
        raise HTTPException(409, f"Bu {field} ile kayıtlı müşteri zaten var")
    doc.pop("_id", None)
    _invalidate_mice_accounts_cache(current_user.tenant_id)
    return doc


@router.put("/accounts/{account_id}")
async def update_account(
    account_id: str,
    body: AccountIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_mice_ops(current_user)
    db = get_system_db()
    await _assert_account_unique(db, current_user.tenant_id, body, exclude_id=account_id)
    # Discriminator guard: never mutate non-client docs (e.g. banquet
    # competitors stored in the same collection) via the CRM endpoint.
    from security.search_normalize import normalized_set_for_update

    account_data = await _currency_payload(body, current_user.tenant_id)
    _norm = normalized_set_for_update(account_data, collection="mice_accounts")
    try:
        res = await db.mice_accounts.update_one(
            {"id": account_id, "tenant_id": current_user.tenant_id, **_CLIENT_ACCT_FILTER},
            {"$set": {**account_data, **_norm, "account_type": "client", "updated_at": datetime.now(UTC).isoformat()}},
        )
    except DuplicateKeyError as exc:
        # Concurrent update raced us to the same tax_no/email — same 409.
        field = "tax_no" if "taxno" in str(exc) else "email"
        raise HTTPException(409, f"Bu {field} ile kayıtlı müşteri zaten var")
    if not res.matched_count:
        raise HTTPException(404, "Hesap bulunamadı")
    _invalidate_mice_accounts_cache(current_user.tenant_id)
    return {"ok": True}


@router.delete("/accounts/{account_id}")
async def delete_account(
    account_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_mice_ops(current_user)
    db = get_system_db()
    # Refuse if any active event uses this account
    in_use = await db.mice_events.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "client_account_id": account_id,
            "status": {"$nin": ["cancelled"]},
        }
    )
    if in_use:
        raise HTTPException(409, "Bu hesap aktif etkinliklere bağlı, silinemez.")
    # Discriminator guard mirrors update_account above.
    res = await db.mice_accounts.delete_one({"id": account_id, "tenant_id": current_user.tenant_id, **_CLIENT_ACCT_FILTER})
    if not res.deleted_count:
        raise HTTPException(404, "Hesap bulunamadı")
    await db.mice_contacts.delete_many({"tenant_id": current_user.tenant_id, "account_id": account_id})
    _invalidate_mice_accounts_cache(current_user.tenant_id)
    return {"ok": True}


# ── Sales & Catering CRM: Contacts (people inside an account) ──
class ContactIn(BaseModel):
    account_id: str
    name: str
    title: str | None = None
    email: str | None = None
    phone: str | None = None
    is_primary: bool = False
    notes: str | None = None


@router.get("/accounts/{account_id}/contacts")
async def list_contacts(account_id: str, current_user: User = Depends(get_current_user)) -> dict:
    db = get_system_db()
    cur = db.mice_contacts.find(
        {"tenant_id": current_user.tenant_id, "account_id": account_id},
        {"_id": 0},
    ).sort("name", 1)
    contacts = await cur.to_list(length=None)
    return {"contacts": contacts}


@router.post("/accounts/{account_id}/contacts")
async def create_contact(
    account_id: str,
    body: ContactIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_mice_ops(current_user)
    if body.account_id != account_id:
        raise HTTPException(400, "account_id eşleşmiyor")
    db = get_system_db()
    doc = {"id": str(uuid.uuid4()), "tenant_id": current_user.tenant_id, **body.model_dump(), "created_at": datetime.now(UTC).isoformat()}
    await db.mice_contacts.insert_one(doc)
    doc.pop("_id", None)
    return doc


@router.put("/contacts/{contact_id}")
async def update_contact(
    contact_id: str,
    body: ContactIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_mice_ops(current_user)
    db = get_system_db()
    res = await db.mice_contacts.update_one({"id": contact_id, "tenant_id": current_user.tenant_id}, {"$set": body.model_dump()})
    if not res.matched_count:
        raise HTTPException(404, "Kişi bulunamadı")
    return {"ok": True}


@router.delete("/contacts/{contact_id}")
async def delete_contact(
    contact_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_mice_ops(current_user)
    db = get_system_db()
    await db.mice_contacts.delete_one({"id": contact_id, "tenant_id": current_user.tenant_id})
    return {"ok": True}


# ── Resource Inventory (AV equipment, decor, linens, etc.) ──────
class ResourceInventoryIn(MiceInput):
    name: str = Field(min_length=1, max_length=200)
    type: str = "av"  # av / decor / linen / furniture / other
    total_stock: float = Field(0, ge=0)
    unit: str = "unit"  # unit / set / pcs
    unit_price: float = Field(0, ge=0)
    currency: str | None = Field(None, min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$")
    notes: str | None = None
    active: bool = True


@router.get("/resources")
@_cached(ttl=30, key_prefix="mice_resources")
async def list_resources(current_user: User = Depends(get_current_user)) -> dict:
    await _ensure_indexes()
    db = get_system_db()
    cur = db.mice_resources.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("type", 1)
    resources = await cur.to_list(length=None)
    tenant_currency = await _tenant_currency_code(current_user.tenant_id)
    for resource in resources:
        resource["currency"] = _normalize_currency(resource.get("currency"), tenant_currency)
    return {"resources": resources}


@router.post("/resources")
async def create_resource(
    body: ResourceInventoryIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        **await _currency_payload(body, current_user.tenant_id),
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.mice_resources.insert_one(doc)
    doc.pop("_id", None)
    _invalidate_mice_resources_cache(current_user.tenant_id)
    return doc


@router.put("/resources/{resource_id}")
async def update_resource(
    resource_id: str,
    body: ResourceInventoryIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    data = await _currency_payload(body, current_user.tenant_id)
    async def update_locked(session):
        allocations = []
        windows = []
        async for event in db.mice_events.find({"tenant_id": current_user.tenant_id, "status": {"$in": list(ACTIVE_QUOTA_STATUSES)}, "resources.inventory_id": resource_id}, session=session):
            uses = _inventory_allocations(event.get("resources", []), event.get("space_bookings", [])).get(resource_id, [])
            if any(quantity for _, quantity in uses) and (not body.active or (event.get("currency") and event["currency"] != data["currency"])):
                raise HTTPException(409, "Aktif etkinliğe ayrılmış envanter pasife alınamaz veya para birimi değiştirilemez")
            allocations.extend(uses)
            windows.extend(window for booking_windows, _ in uses for window in booking_windows)
        if peak_usage(windows, allocations) > body.total_stock:
            raise HTTPException(409, "Stok, aktif etkinliklerde aynı anda ayrılmış miktarın altına düşürülemez")
        result = await db.mice_resources.update_one({"id": resource_id, "tenant_id": current_user.tenant_id}, {"$set": data}, session=session)
        if not result.matched_count:
            raise HTTPException(404, "Kaynak bulunamadı")
    await _catalog_lock(db, current_user.tenant_id, "resource", resource_id, update_locked)
    _invalidate_mice_resources_cache(current_user.tenant_id)
    return {"ok": True}


@router.delete("/resources/{resource_id}")
async def delete_resource(
    resource_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    async def delete_locked(session):
        if await db.mice_events.find_one({"tenant_id": current_user.tenant_id, "status": {"$in": list(ACTIVE_QUOTA_STATUSES)}, "resources.inventory_id": resource_id}, session=session):
            raise HTTPException(409, "Aktif etkinliğe ayrılmış envanter silinemez")
        await db.mice_resources.delete_one({"id": resource_id, "tenant_id": current_user.tenant_id}, session=session)
    await _catalog_lock(db, current_user.tenant_id, "resource", resource_id, delete_locked)
    _invalidate_mice_resources_cache(current_user.tenant_id)
    return {"ok": True}


# ── Events ──────────────────────────────────────────────────────
EVENT_STATUSES = {"lead", "tentative", "definite", "confirmed", "completed", "cancelled"}
ACTIVE_QUOTA_STATUSES = {"tentative", "definite", "confirmed"}


class SpaceBookingIn(MiceInput):
    space_id: str = Field(min_length=1)
    starts_at: datetime
    ends_at: datetime
    setup_style: str = "theatre"  # theatre/classroom/banquet/cocktail/u_shape/boardroom
    expected_pax: int = Field(0, ge=0)
    setup_minutes: int = Field(0, ge=0, le=1440)
    teardown_minutes: int = Field(0, ge=0, le=1440)

    @model_validator(mode="after")
    def valid_interval(self):
        # A datetime-local edit changes one endpoint to a property-local wall
        # time while the untouched endpoint retains the stored UTC offset.
        # Compare mixed pairs only after _property_clock resolves that wall time.
        if (self.starts_at.tzinfo is None) == (self.ends_at.tzinfo is None) and self.ends_at <= self.starts_at:
            raise ValueError("Mekan bitişi başlangıçtan sonra olmalıdır")
        if self.setup_style not in _SETUP_TO_CAP:
            raise ValueError("Geçersiz salon düzeni")
        return self


class ResourceLineIn(MiceInput):
    menu_id: str | None = None  # link to mice_menus catalog item
    inventory_id: str | None = None  # link to mice_resources stocked inventory
    space_id: str | None = Field(None, min_length=1, max_length=100)
    name: str
    type: str = "fb"  # fb / av / decor / other
    quantity: float = Field(1, ge=0)
    quantity_mode: str | None = Field(None, pattern="^(explicit|event_pax)$")
    unit: str = "pax"  # pax / unit / hour
    unit_price: float = Field(0, ge=0)
    currency: str | None = Field(None, min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$")
    notes: str | None = None

    @model_validator(mode="after")
    def one_catalog(self):
        if self.menu_id and self.inventory_id:
            raise ValueError("Bir satır aynı anda menü ve envanter olamaz")
        if self.space_id and self.quantity_mode != "explicit":
            raise ValueError("Salona ayrılan kaynak veya menü için sabit miktar girin")
        return self


class AgendaItemIn(MiceInput):
    """Minute-level function-sheet line (Opera 'Function Sheet' equivalent)."""

    starts_at: datetime
    ends_at: datetime
    title: str = Field(min_length=1)
    location: str | None = None  # space name or external venue
    owner: str | None = None  # responsible person/department
    kind: str = "session"  # session/meal/break/setup/teardown/transfer/av_check
    notes: str | None = None

    @model_validator(mode="after")
    def valid_interval(self):
        if (self.starts_at.tzinfo is None) == (self.ends_at.tzinfo is None) and self.ends_at <= self.starts_at:
            raise ValueError("Program bitişi başlangıçtan sonra olmalıdır")
        return self


class PaymentScheduleItemIn(MiceInput):
    """Deposit & milestone payments (Opera deposit ledger equivalent)."""

    due_date: date
    label: str  # "Depozito %30" / "1. Taksit" / "Bakiye"
    amount: float = Field(0, ge=0)
    paid: bool = False
    paid_at: datetime | None = None
    reference: str | None = None  # bank ref / invoice no


class TechnicalRequirementsIn(BaseModel):
    """Structured technical/AV checklist for a banquet event.

    Free-text notes still live on the event itself; this struct lets the
    banquet ops team plan setup, hand-overs and printable BEO/ops sheets
    without parsing prose.
    """

    projector: bool = False
    screen: bool = False
    microphone_wired: int = Field(0, ge=0)
    microphone_wireless: int = Field(0, ge=0)
    sound_system: bool = False
    stage: bool = False
    lighting: bool = False
    livestream: bool = False
    internet_mbps: int = Field(0, ge=0)
    translation_booths: int = Field(0, ge=0)
    notes: str | None = None


class StaffAssignmentIn(MiceInput):
    """A single staff member assigned to an event."""

    role: str  # chef / server / technician / host / security / other
    name: str
    user_id: str | None = None  # link to internal user when known
    start_at: datetime | None = None
    end_at: datetime | None = None
    notes: str | None = None


class EntertainmentIn(MiceInput):
    """Music / entertainment booking attached to an event."""

    type: str = "none"  # dj / live_band / solo_artist / show / none
    name: str | None = None
    contact: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    requirements: str | None = None  # rider / technical asks
    fee: float = Field(0, ge=0)


class PricingPolicyIn(MiceInput):
    discount_percent: float = Field(0, ge=0, le=100)
    service_percent: float = Field(0, ge=0, le=100)
    tax_percent: float = Field(0, ge=0, le=100)
    tax_on_service: bool = True
    tax_inclusive: bool = False  # Missing legacy policies retain exclusive pricing.


class EventIn(MiceInput):
    client_request_id: str | None = None
    expected_revision: str | None = None

    name: str = Field(min_length=1, max_length=200)
    client_name: str = Field(min_length=1, max_length=200)
    client_email: str | None = None
    client_phone: str | None = None
    client_account_id: str | None = None  # link to mice_accounts
    client_contact_id: str | None = None  # link to mice_contacts
    organizer_user: str | None = None  # sales rep
    event_type: str = "meeting"  # meeting/conference/wedding/gala/training/other
    status: str = "lead"
    currency: str | None = Field(None, min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$")
    expected_pax: int = Field(0, ge=0)
    pricing: PricingPolicyIn | None = None
    start_date: date
    end_date: date
    space_bookings: list[SpaceBookingIn] = Field(default_factory=list)
    resources: list[ResourceLineIn] = Field(default_factory=list)
    agenda: list[AgendaItemIn] = Field(default_factory=list)
    payment_schedule: list[PaymentScheduleItemIn] = Field(default_factory=list)
    notes: str | None = None
    reservation_id: str | None = None  # link to room block / master folio
    folio_id: str | None = None  # explicit target when the stay has multiple windows
    group_block_id: str | None = None
    sales_opportunity_id: str | None = None
    timezone: str | None = None  # server resolves from the property, not the browser
    lost_reason: str | None = None  # populated when status=lost/cancelled
    # Banquet ops enrichment (all optional → backwards compatible)
    technical_requirements: TechnicalRequirementsIn | None = None
    staff_assignments: list[StaffAssignmentIn] = Field(default_factory=list)
    entertainment: EntertainmentIn | None = None

    @model_validator(mode="after")
    def valid_event(self):
        for key in ("client_account_id", "client_contact_id", "reservation_id", "folio_id", "group_block_id", "sales_opportunity_id"):
            setattr(self, key, getattr(self, key) or None)
        if self.end_date < self.start_date:
            raise ValueError("Etkinlik bitiş tarihi başlangıçtan önce olamaz")
        booked_spaces = {booking.space_id for booking in self.space_bookings}
        if any(line.space_id and line.space_id not in booked_spaces for line in self.resources):
            raise ValueError("Kaynak veya menü için etkinlikte ayrılmış bir salon seçin")
        for booking in self.space_bookings:
            if not booking.expected_pax:
                booking.expected_pax = self.expected_pax
        for item in [*self.space_bookings, *self.agenda]:
            if item.starts_at.tzinfo is None and item.ends_at.tzinfo is None and (item.starts_at.date() < self.start_date or item.ends_at.date() > self.end_date):
                raise ValueError("Salon ve program saatleri etkinlik tarih aralığı içinde olmalıdır")
        for i, left in enumerate(self.space_bookings):
            for right in self.space_bookings[i + 1:]:
                clocks = (left.starts_at, left.ends_at, right.starts_at, right.ends_at)
                comparable = len({clock.tzinfo is None for clock in clocks}) == 1
                if comparable and left.space_id == right.space_id and overlaps(left.model_dump(), right.model_dump()):
                    raise ValueError("Aynı etkinlik içinde salon saatleri çakışıyor")
        return self


async def _property_clock(body: EventIn, tenant_id: str) -> EventIn:
    settings = await get_system_db().tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "timezone": 1})
    timezone = (settings or {}).get("timezone") or "Europe/Istanbul"
    body = body.model_copy(deep=True)
    try:
        ZoneInfo(timezone)
        for line in [*body.space_bookings, *body.agenda]:
            line.starts_at = local_instant(line.starts_at, timezone)
            line.ends_at = local_instant(line.ends_at, timezone)
            if line.ends_at <= line.starts_at:
                raise ValueError("Salon/program bitişi başlangıçtan sonra olmalıdır")
            if line.starts_at.date() < body.start_date or line.ends_at.date() > body.end_date:
                raise ValueError("Salon/program saatleri tesis yerel takviminde etkinlik tarih aralığında olmalıdır")
        # Recheck all intra-event collisions in the resolved property clock;
        # neither browser offsets nor the server OS timezone decide availability.
        for i, left in enumerate(body.space_bookings):
            for right in body.space_bookings[i + 1:]:
                if left.space_id == right.space_id and overlaps(left.model_dump(), right.model_dump()):
                    raise ValueError("Aynı etkinlik içinde salon saatleri çakışıyor")
        for line in [*body.staff_assignments, *([body.entertainment] if body.entertainment else [])]:
            for field in ("start_at", "end_at"):
                if getattr(line, field, None):
                    setattr(line, field, local_instant(getattr(line, field), timezone))
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, f"Tesis saat dilimi/saat bilgisi geçersiz: {exc}") from exc
    body.timezone = timezone
    return body


def _line_total(r: dict) -> float:
    unit_price = r.get("unit_price")
    quantity = r.get("quantity")

    return rounded(money(unit_price) * money(1 if quantity is None else quantity))


def _compute_totals(event: dict, spaces_by_id: dict[str, dict]) -> dict:
    space_total = Decimal(0)
    for sb in event.get("space_bookings", []):
        sp = spaces_by_id.get(sb["space_id"])
        if not sp:
            continue
        # Use daily_rate when ≥6h, hourly_rate otherwise
        s, e = instant(sb["starts_at"]), instant(sb["ends_at"])
        hours = max(Decimal(1), Decimal(str((e - s).total_seconds())) / Decimal(3600))
        days = (hours / 24).to_integral_value(rounding=ROUND_CEILING)
        rates = sb.get("rate_snapshot") or sp
        amount = money(rates.get("daily_rate")) * days if hours >= 6 else money(rates.get("hourly_rate")) * hours
        space_total += money(rounded(amount))
    resources_total = sum((money(_line_total(r)) for r in event.get("resources", [])), Decimal(0))
    return _priced_totals(space_total, resources_total, event.get("pricing"))


def _priced_totals(space_total: Decimal, resources_total: Decimal, pricing: dict | None) -> dict:
    totals = {
        "space_total": rounded(space_total),
        "resources_total": rounded(resources_total),
        "grand_total": rounded(space_total + resources_total),
    }
    if pricing is not None:
        totals.update(price_breakdown(space_total + resources_total, pricing))
    return totals


# ── Setup-style capacity validation ─────────────────────────────
_SETUP_TO_CAP = {
    "theatre": "capacity_theatre",
    "classroom": "capacity_classroom",
    "banquet": "capacity_banquet",
    "cocktail": "capacity_cocktail",
    "u_shape": "capacity_u_shape",
    "boardroom": "capacity_boardroom",
}


async def _validate_setup_capacity(tenant_id: str, bookings: list[dict], *, session=None, event_currency: str | None = None) -> None:
    """Reject any space booking where expected_pax exceeds the capacity
    of the chosen setup style. Mirrors Opera S&C's setup-style guard."""
    db = get_system_db()
    space_ids = {sb["space_id"] for sb in bookings if sb.get("space_id")}
    if not space_ids:
        return
    _l = await db.mice_spaces.find({"tenant_id": tenant_id}, **({"session": session} if session is not None else {})).to_list(length=None)
    spaces = {s["id"]: s for s in _l}
    try:
        footprints = {sid: space_leaves(sid, spaces) for sid in space_ids}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    for i, left in enumerate(bookings):
        for right in bookings[i + 1:]:
            if footprints[left["space_id"]] & footprints[right["space_id"]] and overlaps(left, right):
                raise HTTPException(409, "Aynı etkinlikte birleşik salon ve alt mekan saatleri çakışıyor")
    for sb in bookings:
        sp = spaces.get(sb["space_id"])
        if not sp:
            raise HTTPException(422, "Seçilen mekan bu tesiste bulunamadı")
        if sp.get("active") is False:
            raise HTTPException(422, f"{sp['name']} pasif; başka mekan seçin")
        if event_currency and sp.get("currency") and sp["currency"].upper() != event_currency:
            raise HTTPException(409, "Salon para birimi değişti; teklifi yenileyin")
        pax = int(sb.get("expected_pax") or 0)
        style = sb.get("setup_style") or "theatre"
        cap_field = _SETUP_TO_CAP.get(style)
        if not cap_field:
            continue
        cap = int(sp.get(cap_field) or 0)
        if pax and (not cap or pax > cap):
            raise HTTPException(
                422,
                f"{sp['name']} mekanı '{style}' düzeninde en fazla {cap} kişi alır (talep: {pax}). Düzeni değiştirin veya başka mekan seçin.",
            )


def _inventory_allocations(resources, bookings):
    allocations = {}
    for resource in resources:
        if inventory_id := resource.get("inventory_id"):
            space_id = resource.get("space_id")
            windows = [booking for booking in bookings if not space_id or booking["space_id"] == space_id]
            allocations.setdefault(inventory_id, []).append((windows, money(resource.get("quantity"))))
    return allocations


async def _check_resource_inventory_conflict(
    tenant_id: str,
    resources: list[dict],
    bookings: list[dict],
    exclude_event_id: str | None = None,
    session=None,
) -> str | None:
    """Check peak usage during the windows in which each item is reserved."""
    requested = _inventory_allocations(resources, bookings)
    if not requested:
        return None
    if any(not windows for rows in requested.values() for windows, _ in rows):
        return "Envanter ayırmak için salon ve kullanım saatleri girilmelidir"

    db = get_system_db()
    inventories = {item["id"]: item async for item in db.mice_resources.find(
        {"tenant_id": tenant_id, "id": {"$in": list(requested)}}, session=session)}
    query = {
        "tenant_id": tenant_id,
        "status": {"$in": list(ACTIVE_QUOTA_STATUSES)},
        "resources.inventory_id": {"$in": list(requested)},
    }
    if exclude_event_id:
        query["id"] = {"$ne": exclude_event_id}
    allocations = {inventory_id: [] for inventory_id in requested}
    async for event in db.mice_events.find(query, session=session):
        for inventory_id, rows in _inventory_allocations(event.get("resources", []), event.get("space_bookings", [])).items():
            if inventory_id in allocations:
                allocations[inventory_id].extend(rows)

    for inventory_id, rows in requested.items():
        inventory = inventories.get(inventory_id)
        if not inventory:
            return "Seçilen envanter bu tesiste bulunamadı"
        if inventory.get("active") is False:
            return "Seçilen envanter pasife alınmış; etkinlik planını yenileyin"
        if inventory.get("currency") and any(r.get("currency") and r["currency"] != inventory["currency"].upper() for r in resources if r.get("inventory_id") == inventory_id):
            return "Envanter para birimi değişti; teklifi yenileyin"
        windows = [window for booking_windows, _ in rows for window in booking_windows]
        stock = money(inventory.get("total_stock"))
        peak = peak_usage(windows, allocations[inventory_id] + rows)
        if peak > stock:
            return f"{inventory['name']} envanteri yetersiz: stok {stock:g}, aynı anda gereken miktar {peak:g}."
    return None


def _event_lock_resources(
    space_ids: list[str],
    inv_ids: list[str],
) -> list[tuple[str, str]]:
    """Build the deduplicated (kind, resource_id) lock tuple list for an
    event: function spaces under kind="space" and stocked AV/decor
    inventory items under kind="resource". Holding the inventory lock
    inside the transaction serializes concurrent events contending for
    the same limited equipment, giving AV inventory the same idempotent
    over-subscription protection as OTA room-night locks.
    """
    seen: set[tuple[str, str]] = set()
    out: list[tuple[str, str]] = [("space_topology", "all")] if space_ids else []
    for sid in space_ids:
        key = ("space", sid)
        if sid and key not in seen:
            seen.add(key)
            out.append(key)
    for iid in inv_ids:
        key = ("resource", iid)
        if iid and key not in seen:
            seen.add(key)
            out.append(key)
    return out


async def _check_space_conflict(tenant_id: str, bookings: list[dict], exclude_event_id: str | None = None, session=None) -> str | None:
    db = get_system_db()
    spaces = {s["id"]: s async for s in db.mice_spaces.find({"tenant_id": tenant_id}, session=session)}
    # Include inactive historical definitions when reading old holds. New
    # reservations are checked against the active catalog separately.
    historic = {sid: {**s, "active": True} for sid, s in spaces.items()}
    for sb in bookings:
        try:
            occupied = space_leaves(sb["space_id"], historic)
            related = [sid for sid in historic if space_leaves(sid, historic) & occupied]
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        q = {
            "tenant_id": tenant_id,
            "status": {"$in": ["tentative", "definite", "confirmed"]},
            "space_bookings.space_id": {"$in": related},
        }
        if exclude_event_id:
            q["id"] = {"$ne": exclude_event_id}
        async for ev in db.mice_events.find(q, session=session):
            for other in ev.get("space_bookings", []):
                if other.get("space_id") not in related:
                    continue
                if overlaps(sb, other):
                    return f"Mekan çakışması (kurulum/söküm dahil): {ev.get('name')} ({other['starts_at'][:16]})"
    return None


@router.get("/events")
@_cached(ttl=30, key_prefix="mice_events")
async def list_events(
    status: str | None = Query(None),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    current_user: User = Depends(get_current_user),
    offset: int = 0,
    limit: int = 500,
) -> dict:
    db = get_system_db()
    q: dict[str, Any] = {"tenant_id": current_user.tenant_id}
    if offset < 0 or not 1 <= limit <= 500:
        raise HTTPException(422, "Geçersiz sayfalama")
    try:
        if date_from:
            date.fromisoformat(date_from)
        if date_to:
            date.fromisoformat(date_to)
        if date_from and date_to and date_from > date_to:
            raise ValueError("range")
    except (ValueError, TypeError):
        raise HTTPException(422, "Geçerli bir başlangıç/bitiş tarih aralığı girin") from None
    if status and status not in EVENT_STATUSES:
        raise HTTPException(422, "Geçersiz etkinlik durumu")
    if status:
        q["status"] = status
    if date_from:
        q["end_date"] = {"$gte": date_from}
    if date_to:
        q.setdefault("start_date", {})["$lte"] = date_to
    # v97 perf — events list, status aggregate ve 4 sibling count
    # sequential idi (1.1 sn). Tek asyncio.gather ile tüm reads
    # paralel; 4×count_documents N+1 kapatıldı.
    import asyncio as _asyncio

    tenant_currency = await _tenant_currency_code(current_user.tenant_id)

    # The summary covers exactly the events the list is filtered to (status,
    # period); without filters that is every event, as before.
    pipe = [
        {"$match": q},
        {"$group": {
            "_id": {"status": "$status", "currency": {"$toUpper": {"$ifNull": ["$currency", tenant_currency]}}},
            "n": {"$sum": 1},
            "total": {"$sum": "$totals.grand_total"},
        }},
    ]
    tid = current_user.tenant_id
    event_cursor = db.mice_events.find(q, _EVENT_READ_PROJECTION).sort([("start_date", 1), ("id", 1)])
    if offset:
        event_cursor = event_cursor.skip(offset)
    (
        items,
        summary_rows,
        cnt_accounts,
        cnt_spaces,
        cnt_menus,
        cnt_resources,
    ) = await _asyncio.gather(
        event_cursor.limit(limit).to_list(limit),
        db.mice_events.aggregate(pipe).to_list(None),
        db.mice_accounts.count_documents({"tenant_id": tid, **_CLIENT_ACCT_FILTER}),
        db.mice_spaces.count_documents({"tenant_id": tid}),
        db.mice_menus.count_documents({"tenant_id": tid}),
        db.mice_resources.count_documents({"tenant_id": tid}),
    )
    for item in items:
        item["currency"] = _normalize_currency(item.get("currency"), tenant_currency)
    summary: dict[str, dict] = {}
    for r in summary_rows:
        group = r.get("_id") or {}
        status_code = group.get("status") if isinstance(group, dict) else group
        currency = _normalize_currency(group.get("currency") if isinstance(group, dict) else None, tenant_currency)
        bucket = summary.setdefault(status_code, {"count": 0, "total_value": 0, "total_value_by_currency": {}})
        bucket["count"] += r["n"]
        amount = round(r.get("total", 0) or 0, 2)
        bucket["total_value_by_currency"][currency] = amount
        if currency == tenant_currency:
            bucket["total_value"] = amount
    counts = {
        "accounts": cnt_accounts,
        "spaces": cnt_spaces,
        "menus": cnt_menus,
        "resources": cnt_resources,
    }
    return {"events": items, "summary": summary, "counts": counts,
            "total_count": sum(row["count"] for row in summary.values()),
            "truncated": sum(row["count"] for row in summary.values()) > len(items),
            "offset": offset, "limit": limit,
            "summary_scope": {"status": status, "date_from": date_from, "date_to": date_to}}


async def _expand_resource_prices(
    tenant_id: str,
    resources: list[dict],
    pax: int,
    event_currency: str,
    tenant_currency: str,
) -> list[dict]:
    db = get_system_db()
    out = []
    for r in resources:
        line = dict(r)
        catalog_item = None
        if r.get("menu_id"):
            catalog_item = await db.mice_menus.find_one({"id": r["menu_id"], "tenant_id": tenant_id})
            if catalog_item:
                if catalog_item.get("price_per_person"):
                    line["unit_price"] = catalog_item["price_per_person"]
                    line["unit"] = "pax"
                    if not line.get("space_id") and (line.get("quantity_mode") == "event_pax" or (line.get("quantity_mode") is None and (line.get("quantity") is None or line["quantity"] == 1))):
                        line["quantity"] = pax
                        line["quantity_mode"] = "event_pax"
                elif catalog_item.get("flat_price"):
                    line["unit_price"] = catalog_item["flat_price"]
                    line["unit"] = "unit"
                    line["quantity"] = 1 if line.get("quantity") is None else line["quantity"]
                line["name"] = line.get("name") or catalog_item["name"]
                line["type"] = catalog_item.get("type", line.get("type", "fb"))
                line["menu_snapshot"] = {key: catalog_item.get(key) for key in ("courses", "allergens", "dietary_tags", "prep_lead_minutes")}
        elif r.get("inventory_id"):
            catalog_item = await db.mice_resources.find_one({"id": r["inventory_id"], "tenant_id": tenant_id})
            if catalog_item:
                line["unit_price"] = catalog_item.get("unit_price", line.get("unit_price", 0))
                line["unit"] = catalog_item.get("unit", line.get("unit", "unit"))
                line["name"] = line.get("name") or catalog_item["name"]
                line["type"] = catalog_item.get("type", line.get("type", "other"))
        if (r.get("menu_id") or r.get("inventory_id")) and not catalog_item:
            raise HTTPException(422, "Seçilen menü/envanter bu tesiste bulunamadı")
        if catalog_item and catalog_item.get("active") is False:
            raise HTTPException(422, f"{catalog_item.get('name')} pasif; başka kaynak seçin")
        if r.get("menu_id") and int((catalog_item or {}).get("min_guests") or 0) > pax:
            raise HTTPException(422, "Menünün minimum kişi sayısı karşılanmıyor")
        if r.get("quantity_mode") == "event_pax" and (not r.get("menu_id") or not (catalog_item or {}).get("price_per_person")):
            raise HTTPException(422, "Etkinlik kişi sayısı modu yalnız kişi başı fiyatlı menüler içindir")
        # Catalog prices inherit the tenant currency only for truly legacy
        # rows. A free-form line is authored inside the event and therefore
        # inherits the event currency itself.
        source_currency = _normalize_currency(
            (catalog_item or {}).get("currency") or line.get("currency"),
            tenant_currency if catalog_item else event_currency,
        )
        if source_currency != event_currency:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{line.get('name') or 'Kaynak'} {source_currency} fiyatlı; "
                    f"{event_currency} etkinliğe kur bilgisi olmadan eklenemez"
                ),
            )
        line["currency"] = event_currency
        line["quantity_mode"] = line.get("quantity_mode") or "explicit"
        if catalog_item and r.get("menu_id") and catalog_item.get("price_per_person"):
            line["billing_quantity_mode"] = line["quantity_mode"]
        out.append(line)
    return out


def _snapshot_space_rates(bookings: list[dict], spaces: dict, previous: list[dict] | None = None) -> None:
    for i, booking in enumerate(bookings):
        old = (previous or [])[i] if i < len(previous or []) else {}
        existing_rate = old.get("rate_snapshot") if old.get("space_id") == booking["space_id"] else None
        space = spaces.get(booking["space_id"], {})
        booking["rate_snapshot"] = existing_rate or {
            "hourly_rate": space.get("hourly_rate", 0), "daily_rate": space.get("daily_rate", 0),
            "currency": space.get("currency"), "policy": "hourly_min_1h_daily_from_6h_per_24h",
        }


async def _validate_event_links(body: EventIn, tenant_id: str) -> None:
    db = get_system_db()
    link_currency = _normalize_currency(body.currency, await _tenant_currency_code(tenant_id))
    if body.client_account_id and not await db.mice_accounts.find_one({"tenant_id": tenant_id, "id": body.client_account_id, **_CLIENT_ACCT_FILTER}):
        raise HTTPException(422, "Müşteri hesabı bu tesiste bulunamadı")
    if body.client_contact_id:
        query = {"tenant_id": tenant_id, "id": body.client_contact_id}
        if body.client_account_id:
            query["account_id"] = body.client_account_id
        if not await db.mice_contacts.find_one(query):
            raise HTTPException(422, "İlgili kişi seçilen müşteri hesabında bulunamadı")
    if body.reservation_id and not await db.bookings.find_one({"tenant_id": tenant_id, "id": body.reservation_id}):
        raise HTTPException(422, "Bağlı PMS rezervasyonu bu tesiste bulunamadı")
    if body.folio_id:
        if not body.reservation_id or body.group_block_id:
            raise HTTPException(422, "Folyo hedefi için tek bir bağlı rezervasyon gereklidir")
        from modules.pms_core.folio_selection import select_booking_folio
        folio = await select_booking_folio(db, tenant_id, body.reservation_id, body.folio_id)
        if str(folio.get("currency") or "").upper() != link_currency:
            raise HTTPException(409, "Etkinlik ve seçilen folyonun para birimleri farklı")
    if body.group_block_id:
        if body.reservation_id:
            raise HTTPException(422, "Etkinlik yalnız bir finansal ana hesaba bağlanabilir")
        group = await db.group_blocks.find_one({"tenant_id": tenant_id, "id": body.group_block_id, "status": {"$nin": ["cancelled", "released", "completed"]}})
        if not group:
            raise HTTPException(422, "Aktif grup oda bloğu bu tesiste bulunamadı")
        if not group.get("master_folio_id"):
            raise HTTPException(422, "Grup bloğu için ana folyo açılmalıdır")
        folio = await db.folios.find_one({"tenant_id": tenant_id, "id": group["master_folio_id"], "status": "open"})
        if not folio or folio.get("currency") != link_currency:
            raise HTTPException(409, "Grup ana folyosunun para birimi açıkça tanımlanmalı ve etkinlikle aynı olmalıdır")
    if body.sales_opportunity_id:
        opp = await db.mice_opportunities.find_one({"tenant_id": tenant_id, "id": body.sales_opportunity_id, "_kind": {"$ne": "lead"}})
        if not opp or opp.get("stage") == "lost":
            raise HTTPException(422, "Satış fırsatı bu tesiste bulunamadı veya kaybedilmiş")
        if opp.get("currency") != link_currency or (opp.get("account_id") or None) != body.client_account_id:
            raise HTTPException(409, "Fırsatın müşteri hesabı ve para birimi korunmalıdır")


def _validate_space_currencies(
    bookings: list[dict],
    spaces_by_id: dict[str, dict],
    event_currency: str,
    tenant_currency: str,
) -> None:
    for booking in bookings:
        space = spaces_by_id.get(booking.get("space_id"))
        if not space:
            continue
        space_currency = _normalize_currency(space.get("currency"), tenant_currency)
        if space_currency != event_currency:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{space.get('name') or 'Mekan'} {space_currency} fiyatlı; "
                    f"{event_currency} etkinliğe kur bilgisi olmadan eklenemez"
                ),
            )


@router.post("/events/quote-preview")
async def quote_event(body: EventIn, current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_sales")), event_id: str | None = None) -> dict:
    """Server-owned calculation; no holds, invoices, payment or side effects."""
    require_mice_ops(current_user)
    tid = current_user.tenant_id
    body = await _property_clock(body, tid)
    tenant_currency = await _tenant_currency_code(tid)
    currency = _normalize_currency(body.currency, tenant_currency)
    bookings = [b.model_dump(mode="json") for b in body.space_bookings]
    await _validate_setup_capacity(tid, bookings)
    spaces = {s["id"]: s async for s in get_system_db().mice_spaces.find({"tenant_id": tid})}
    _validate_space_currencies(bookings, spaces, currency, tenant_currency)
    previous = None
    if event_id:
        previous = await get_system_db().mice_events.find_one({"id": event_id, "tenant_id": tid})
        if not previous:
            raise HTTPException(404, "Etkinlik bulunamadı")
    _snapshot_space_rates(bookings, spaces, (previous or {}).get("space_bookings"))
    resources = await _expand_resource_prices(tid, [r.model_dump() for r in body.resources], body.expected_pax, currency, tenant_currency)
    totals = _compute_totals({"space_bookings": bookings, "resources": resources, "pricing": body.pricing.model_dump() if body.pricing else None}, spaces)
    return {"currency": currency, "totals": totals, "payment_schedule_total": rounded(sum((money(p.amount) for p in body.payment_schedule), Decimal(0))),
            "notice": ("Katalog tutarına vergi dahildir; vergi tutarın içinden ayrılır. Servis bedeli ayrıca eklenir." if body.pricing and body.pricing.tax_inclusive else "Net katalog fiyatı − indirim + servis + tanımlanan vergi.") + " Oranlar tesis tarafından belirlenir; bu teklif fatura, müsaitlik garantisi veya tahsilat değildir." if body.pricing else "Salon ve kaynak satış bedeli; müsaitlik garantisi veya tahsilat değildir. Vergi/servis bedeli ayrıca tanımlanmamıştır."}


@router.post("/events")
async def create_event(
    body: EventIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_mice_ops(current_user)
    await _ensure_indexes()
    if body.sales_opportunity_id:
        await require_feature("mice", "proposals_contracts")(None, current_user)
    if body.status not in EVENT_STATUSES:
        raise HTTPException(400, "Geçersiz durum")
    if body.status in {"completed", "cancelled"}:
        raise HTTPException(422, "Yeni etkinlik terminal durumda oluşturulamaz; durum akışını kullanın")
    try:
        protect_paid_schedule([], body.model_dump(mode="json")["payment_schedule"])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    db = get_system_db()
    tenant_id = current_user.tenant_id
    body = await _property_clock(body, tenant_id)
    tenant_currency = await _tenant_currency_code(tenant_id)
    event_currency = _normalize_currency(body.currency, tenant_currency)
    await _validate_event_links(body, tenant_id)

    client_request_id = f"sales-conversion:{body.sales_opportunity_id}" if body.sales_opportunity_id else body.client_request_id
    if client_request_id:
        existing_request = await db.mice_events.find_one({"tenant_id": tenant_id, "client_request_id": client_request_id}, {"_id": 0})
        if existing_request:
            return _event_response(existing_request)
    event_id = str(uuid.uuid4())
    resource_id = client_request_id or event_id

    bookings = [b.model_dump() for b in body.space_bookings]
    for b in bookings:
        b["starts_at"] = b["starts_at"].isoformat() if isinstance(b["starts_at"], datetime) else b["starts_at"]
        b["ends_at"] = b["ends_at"].isoformat() if isinstance(b["ends_at"], datetime) else b["ends_at"]

    # Setup-style capacity guard (422 with friendly TR message)
    await _validate_setup_capacity(tenant_id, bookings)

    resources = await _expand_resource_prices(
        tenant_id,
        [r.model_dump() for r in body.resources],
        body.expected_pax,
        event_currency,
        tenant_currency,
    )

    spaces_by_id = {s["id"]: s async for s in db.mice_spaces.find({"tenant_id": tenant_id})}
    _validate_space_currencies(bookings, spaces_by_id, event_currency, tenant_currency)
    _snapshot_space_rates(bookings, spaces_by_id)
    # mode="json" ⇒ pydantic, tüm date/datetime'leri ISO string'e serileştirir;
    # bu şekilde agenda[].starts_at ve payment_schedule[].due_date BSON için
    # geçerli kalır (PyMongo native `datetime.date`'i kabul etmez).
    event_doc = {
        "id": event_id,
        "tenant_id": tenant_id,
        **body.model_dump(mode="json", exclude={"space_bookings", "resources", "client_request_id", "expected_revision"}),
        "space_bookings": bookings,
        "resources": resources,
        "created_at": datetime.now(UTC).isoformat(),
        "created_by": current_user.username,
    }
    event_doc["currency"] = event_currency
    event_doc["totals"] = _compute_totals(event_doc, spaces_by_id)

    holds_active = body.status in {"tentative", "definite", "confirmed"}
    space_ids = [b["space_id"] for b in bookings if b.get("space_id")]
    inv_ids = [r["inventory_id"] for r in resources if r.get("inventory_id")]

    if client_request_id:
        event_doc["client_request_id"] = client_request_id
        event_doc["_id"] = f"mice-event-request:{uuid.uuid5(uuid.NAMESPACE_URL, repr((tenant_id, client_request_id)))}"

    # Reserve only after every deterministic validation; invalid quotes must
    # not consume the property's concurrency quota.
    reserved = False
    if body.status in ACTIVE_QUOTA_STATUSES:
        limit = await get_tenant_limit(tenant_id, "mice", "concurrent_events")
        if limit is not None:
            from core.entitlements.quota import QuotaExceededException
            try:
                await reserve_quota(tenant_id, "mice", "concurrent_events", resource_id, limit)
                reserved = True
            except QuotaExceededException:
                raise HTTPException(403, "Eşzamanlı etkinlik limiti aşıldı. Lütfen paketinizi yükseltin.")

    async def _do_insert(session) -> dict:
        if holds_active:
            await _validate_setup_capacity(tenant_id, bookings, session=session, event_currency=event_currency)
            conflict = await _check_space_conflict(tenant_id, bookings, session=session)
            if conflict:
                raise HTTPException(409, conflict)
            inv_err = await _check_resource_inventory_conflict(tenant_id, resources, bookings, session=session)
            if inv_err:
                raise HTTPException(409, inv_err)
        if body.sales_opportunity_id:
            opp = await db.mice_opportunities.find_one({"tenant_id": tenant_id, "id": body.sales_opportunity_id, "_kind": {"$ne": "lead"}}, session=session)
            if not opp or opp.get("converted_event_id") or opp.get("stage") == "lost":
                raise HTTPException(409, "Fırsat zaten etkinliğe dönüştürüldü veya değişti; yenileyin")
            await db.mice_opportunities.update_one({"tenant_id": tenant_id, "id": body.sales_opportunity_id}, {"$set": {"converted_event_id": event_id, "group_block_id": body.group_block_id, "updated_at": event_doc["created_at"]}}, session=session)
        try:
            await db.mice_events.insert_one(event_doc, session=session)
        except DuplicateKeyError as de:
            raise de
        return event_doc

    try:
        await with_resource_locks(
            client=db.client,
            db=db,
            tenant_id=tenant_id,
            locks_collection="mice_locks",
            resources=_event_lock_resources(space_ids, inv_ids) if holds_active else [],
            callback=_do_insert,
        )
    except DuplicateKeyError:
        if client_request_id:
            existing = await db.mice_events.find_one({"tenant_id": tenant_id, "client_request_id": client_request_id})
            if existing:
                return _event_response(existing)
        if reserved:
            await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
        raise HTTPException(status_code=409, detail="Etkinlik eklenirken çakışma oluştu.")
    except HTTPException:
        if reserved:
            await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
        raise
    except Exception as exc:  # noqa: BLE001
        if not is_replica_set_unavailable(exc):
            if reserved:
                await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
            raise
        # Standalone fallback
        if body.sales_opportunity_id or body.group_block_id or not standalone_fallback_allowed():
            if reserved:
                await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
            raise HTTPException(status_code=503, detail="Cluster unavailable")

        try:
            if holds_active:
                conflict = await _check_space_conflict(tenant_id, bookings, session=None)
                if conflict:
                    raise HTTPException(409, conflict)
                inv_err = await _check_resource_inventory_conflict(tenant_id, resources, bookings, session=None)
                if inv_err:
                    raise HTTPException(409, inv_err)
            await db.mice_events.insert_one(event_doc, session=None)
        except DuplicateKeyError:
            # Idempotent case: duplicate key but it might be our own request
            if client_request_id:
                existing = await db.mice_events.find_one({"tenant_id": tenant_id, "client_request_id": client_request_id})
                if existing:
                    return _event_response(existing)
            raise HTTPException(status_code=409, detail="Etkinlik eklenirken çakışma oluştu.")
        except Exception as se:
            if reserved:
                await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
            raise se

    event_doc.pop("_id", None)
    await log_audit_event(tenant_id=tenant_id, user_id=current_user.username, action="create", entity_type="mice_event", entity_id=event_id,
                          details=f"Etkinlik oluşturuldu: {event_doc['name']}", after_value=event_doc, db=db)
    _invalidate_mice_events_cache(tenant_id)
    return event_doc


@router.get("/events/{event_id}")
async def get_event(
    event_id: str,
    current_user: User = Depends(get_current_user),
) -> dict:
    db = get_system_db()
    ev = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, _EVENT_READ_PROJECTION)
    if not ev:
        raise HTTPException(404, "Etkinlik bulunamadı")
    ev["currency"] = _normalize_currency(ev.get("currency"), await _tenant_currency_code(current_user.tenant_id))
    return ev


@router.put("/events/{event_id}")
async def update_event(
    event_id: str,
    body: EventIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    try:
        return await _update_event_impl(event_id, body, current_user)
    except Exception as exc:
        if isinstance(exc, HTTPException) and exc.status_code < 500:
            raise
        import logging

        logging.getLogger(__name__).exception("Banquet event update failed for %s", event_id)
        raise


async def _update_event_impl(
    event_id: str,
    body: EventIn,
    current_user: User,
) -> dict:
    require_mice_ops(current_user)
    await _ensure_indexes()
    if body.status not in EVENT_STATUSES:
        raise HTTPException(400, "Geçersiz durum")
    db = get_system_db()
    tenant_id = current_user.tenant_id
    existing = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id}, {"_id": 0})
    if not existing:
        raise HTTPException(404, "Etkinlik bulunamadı")
    if body.expected_revision and body.expected_revision != (existing.get("updated_at") or existing.get("created_at")):
        raise HTTPException(409, "Etkinlik siz formu açtıktan sonra değişti; yenileyip tekrar deneyin")
    if existing.get("status") != body.status:
        raise HTTPException(409, "Durum değişikliği için etkinlik durum işlemini kullanın")
    if any(existing.get(key) != getattr(body, key) for key in ("sales_opportunity_id", "group_block_id")):
        raise HTTPException(409, "Satış kaynağı ve grup ana hesap bağlantısı genel formdan değiştirilemez")
    if existing.get("finance_pending") or existing.get("settlement_count"):
        raise HTTPException(409, "Tahsilat geçmişi bulunan veya finans işlemi bekleyen etkinlik genel formdan değiştirilemez")
    if existing.get("status") in {"completed", "cancelled"} or existing.get("signature") or existing.get("gl_journal_entry_id") or existing.get("gl_posting_state") == "pending":
        raise HTTPException(409, "Kapanmış, imzalanmış veya muhasebeleştirilmiş etkinlik değiştirilemez")
    body = await _property_clock(body, tenant_id)
    try:
        protect_paid_schedule(existing.get("payment_schedule") or [], body.model_dump(mode="json")["payment_schedule"])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    tenant_currency = await _tenant_currency_code(tenant_id)
    event_currency = _normalize_currency(body.currency, tenant_currency)
    await _validate_event_links(body, tenant_id)
    bookings = [b.model_dump() for b in body.space_bookings]
    for b in bookings:
        b["starts_at"] = b["starts_at"].isoformat() if isinstance(b["starts_at"], datetime) else b["starts_at"]
        b["ends_at"] = b["ends_at"].isoformat() if isinstance(b["ends_at"], datetime) else b["ends_at"]
    await _validate_setup_capacity(tenant_id, bookings)
    resources = await _expand_resource_prices(
        tenant_id,
        [r.model_dump() for r in body.resources],
        body.expected_pax,
        event_currency,
        tenant_currency,
    )
    spaces_by_id = {s["id"]: s async for s in db.mice_spaces.find({"tenant_id": tenant_id})}
    _validate_space_currencies(bookings, spaces_by_id, event_currency, tenant_currency)
    _snapshot_space_rates(bookings, spaces_by_id, existing.get("space_bookings"))
    update = {
        **body.model_dump(mode="json", exclude={"space_bookings", "resources", "client_request_id", "expected_revision"}),
        "start_date": body.start_date.isoformat(),
        "end_date": body.end_date.isoformat(),
        "space_bookings": bookings,
        "resources": resources,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    update["currency"] = event_currency
    update["totals"] = _compute_totals(update, spaces_by_id)
    # An unsigned approval link belongs to one version, not future edits.
    update["signature_request"] = None
    update["active_document_id"] = None
    if existing.get("operations_publication"):
        update["operations_publication"] = {**existing["operations_publication"], "stale": True}

    holds_active = body.status in {"tentative", "definite", "confirmed"}
    space_ids = [b["space_id"] for b in bookings if b.get("space_id")]
    inv_ids = [r["inventory_id"] for r in resources if r.get("inventory_id")]
    state: dict[str, dict | None] = {"before": None, "after": None}

    async def _do_update(session) -> dict:
        if holds_active:
            await _validate_setup_capacity(tenant_id, bookings, session=session, event_currency=event_currency)
            conflict = await _check_space_conflict(tenant_id, bookings, exclude_event_id=event_id, session=session)
            if conflict:
                raise HTTPException(409, conflict)
            # AV/decor inventory aggregation INSIDE the tx so the lock we
            # hold serializes concurrent contenders for the same equipment.
            inv_err = await _check_resource_inventory_conflict(tenant_id, resources, bookings, exclude_event_id=event_id, session=session)
            if inv_err:
                raise HTTPException(409, inv_err)
        before = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id}, {"_id": 0}, session=session)
        if not before or before.get("updated_at") != existing.get("updated_at") or before.get("status") != existing.get("status"):
            raise HTTPException(409, "Etkinlik başka bir kullanıcı tarafından değiştirildi; yenileyin")
        res = await db.mice_events.update_one(
            {"id": event_id, "tenant_id": tenant_id, "status": existing["status"], "updated_at": existing.get("updated_at")},
            {"$set": update}, session=session,
        )
        if not res.matched_count:
            raise HTTPException(409, "Etkinlik değişti; yenileyip tekrar deneyin")
        after = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id}, {"_id": 0}, session=session)
        state["before"], state["after"] = before, after
        return after

    try:
        await with_resource_locks(
            client=db.client,
            db=db,
            tenant_id=tenant_id,
            locks_collection="mice_locks",
            resources=_event_lock_resources(space_ids, inv_ids) if holds_active else [],
            callback=_do_update,
        )
    except HTTPException:
        raise
    except DuplicateKeyError:
        raise HTTPException(409, "Bu referans numarası ile zaten bir etkinlik oluşturulmuş.")
    except Exception as exc:  # noqa: BLE001
        if not is_replica_set_unavailable(exc):
            raise
        if not standalone_fallback_allowed():
            raise HTTPException(
                status_code=503,
                detail=("Etkinlik servisi şu anda atomik garanti sağlayamıyor (Mongo replica set gerekli)."),
            )
        # Dev opt-in: best-effort non-tx fallback (no serialization guarantee).
        if holds_active:
            conflict = await _check_space_conflict(tenant_id, bookings, exclude_event_id=event_id)
            if conflict:
                raise HTTPException(409, conflict)
            inv_err = await _check_resource_inventory_conflict(tenant_id, resources, bookings, exclude_event_id=event_id)
            if inv_err:
                raise HTTPException(409, inv_err)
        before = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id}, {"_id": 0})
        res = await db.mice_events.update_one(
            {"id": event_id, "tenant_id": tenant_id, "status": existing["status"], "updated_at": existing.get("updated_at")},
            {"$set": update},
        )
        if not res.matched_count:
            raise HTTPException(404, "Etkinlik bulunamadı")
        after = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id}, {"_id": 0})
        state["before"], state["after"] = before, after

    before, after = state["before"], state["after"]
    if after is None:
        raise HTTPException(
            status_code=500,
            detail="Etkinlik güncelleme sonucu okunamadı.",
        )

    if body.status == "completed":
        await _post_event_to_folio(tenant_id, after)

    await log_audit_event(
        tenant_id=tenant_id,
        user_id=current_user.username,
        action="update",
        entity_type="mice_event",
        entity_id=event_id,
        details=f"Etkinlik güncellendi: {after.get('name')}",
        before_value=before,
        after_value=after,
        db=db,
    )
    _invalidate_mice_events_cache(tenant_id)
    return {"ok": True, "totals": update["totals"]}


def _group_cover_settlement(event: dict) -> dict | None:
    """Price attendance-based menus from their contracted prices and final covers."""
    actuals = event.get("actuals") or {}
    lines = []
    difference = Decimal(0)
    for index, row in enumerate(event.get("resources") or []):
        if not row.get("menu_id") or row.get("unit") != "pax":
            continue
        mode = row.get("billing_quantity_mode")
        if mode is None:
            # Older versions persisted every resolved quantity as explicit,
            # including menus selected for the entire event.
            raise HTTPException(409, "Katılım / maliyet analizinde eski menünün faturalama türünü seçin: kuver veya sabit adet.")
        if mode != "event_pax":
            continue
        if actuals.get("actual_pax") is None or actuals.get("guaranteed_pax") is None:
            raise HTTPException(409, "Kapanış için servis edilen kuveri ve sözleşme asgarisini kaydedin.")
        served = actuals["actual_pax"]
        guaranteed = actuals["guaranteed_pax"]
        billed = max(served, guaranteed)
        difference += money(_line_total({**row, "quantity": billed})) - money(_line_total(row))
        lines.append({"index": index, "menu_id": row["menu_id"], "planned": row["quantity"], "billed": billed})
    if not lines:
        return None
    quoted = event["totals"]
    resources_total = money(quoted["resources_total"]) + difference
    totals = _priced_totals(money(quoted["space_total"]), resources_total, event.get("pricing"))
    return {"actual_pax": served, "guaranteed_pax": guaranteed, "lines": lines, "totals": totals}


class StatusUpdate(BaseModel):
    status: str
    reason: str | None = None  # required for cancelled (lost-business)


@router.post("/events/{event_id}/status")
async def change_status(
    event_id: str,
    body: StatusUpdate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_mice_ops(current_user)
    await _ensure_indexes()
    if body.status == "completed":
        require_finance(current_user)  # folio-impacting transition
    if body.status not in EVENT_STATUSES:
        raise HTTPException(400, "Geçersiz durum")
    db = get_system_db()
    tenant_id = current_user.tenant_id
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    cur_status = event.get("status", "lead")
    if event.get("finance_pending") or event.get("gl_posting_state") == "pending" or (body.status == "cancelled" and event.get("gl_journal_entry_id")):
        raise HTTPException(409, "Muhasebe aktarımı sürüyor veya ters muhasebe kaydı gerekiyor; etkinlik durumu değiştirilemez")
    if cur_status == body.status == "completed" and event.get("reservation_id") and not event.get("group_block_id"):
        # Explicit normal-API replay reconciles a legacy integration-only
        # handoff. The immutable source fingerprint prevents a second charge.
        await _post_event_to_folio(tenant_id, event, actor_id=current_user.id)
        _invalidate_mice_events_cache(tenant_id)
        return {"ok": True, "status": "completed", "reconciled": True}
    if cur_status == "cancelled" and body.status == "lead" and (event.get("signature") or event.get("gl_journal_entry_id")):
        raise HTTPException(409, "İmzalı veya muhasebeleşmiş sürüm yeniden açılamaz; yeni etkinlik/sözleşme gerekir")
    if body.status == "cancelled" and event.get("gl_journal_entry_id"):
        raise HTTPException(409, "Muhasebeleşmiş etkinlik için önce finansal ters kayıt gerekir")
    if body.status not in _MICE_TRANSITIONS.get(cur_status, set()):
        raise HTTPException(409, f"Geçersiz geçiş: {cur_status} → {body.status}")
    # Re-validate space + AV inventory conflicts whenever the target is an
    # active holding status (tentative/definite/confirmed) — mirrors
    # create_event's holds_active — so a non-active event promoted to a
    # holding status cannot over-book a space or over-subscribe limited
    # AV/decor equipment under a race. The conflict checks exclude this very
    # event (exclude_event_id), so re-validating a tentative→definite or
    # definite→confirmed step is self-safe (no false positive on its own hold)
    # while still serializing concurrent contenders via the resource lock.
    needs_lock = body.status in {"tentative", "definite", "confirmed"}
    bookings = event.get("space_bookings", [])
    if needs_lock:
        await _validate_setup_capacity(tenant_id, bookings)
    resources = event.get("resources", [])
    space_ids = [b["space_id"] for b in bookings if b.get("space_id")]
    inv_ids = [r["inventory_id"] for r in resources if r.get("inventory_id")]
    # Lost-business / cancellation requires a reason (≥10 chars) for KPI
    # tracking — mirrors Opera S&C's "lost business" reason code.
    if body.status == "cancelled":
        reason = (body.reason or "").strip()
        if len(reason) < 10:
            raise HTTPException(
                422,
                "İptal/lost-business için en az 10 karakter sebep girilmelidir.",
            )
    resource_id = event.get("client_request_id") or event_id
    was_counted = cur_status in ACTIVE_QUOTA_STATUSES
    will_be_counted = body.status in ACTIVE_QUOTA_STATUSES

    reserved = False
    if will_be_counted and not was_counted:
        limit = await get_tenant_limit(tenant_id, "mice", "concurrent_events")
        if limit is not None:
            from core.entitlements.quota import QuotaExceededException

            try:
                await reserve_quota(tenant_id, "mice", "concurrent_events", resource_id, limit)
                reserved = True
            except QuotaExceededException:
                raise HTTPException(403, "Eşzamanlı etkinlik limiti aşıldı. Lütfen paketinizi yükseltin.")

    update = {"status": body.status, "updated_at": datetime.now(UTC).isoformat()}
    if cur_status == "cancelled" and body.status == "lead":
        update.update(lost_reason=None, lost_at=None, signature=None, signature_request=None)
    if body.status == "cancelled":
        update["lost_reason"] = body.reason.strip()
        update["lost_at"] = datetime.now(UTC).isoformat()
        if event.get("operations_publication"):
            update["operations_publication"] = {**event["operations_publication"], "stale": True}
    if body.status == "completed":
        update["completed_at"] = datetime.now(UTC).isoformat()

    async def _do_status(session) -> None:
        await _validate_setup_capacity(tenant_id, bookings, session=session, event_currency=event.get("currency"))
        conflict = await _check_space_conflict(tenant_id, bookings, exclude_event_id=event_id, session=session)
        if conflict:
            raise HTTPException(409, conflict)
        inv_err = await _check_resource_inventory_conflict(tenant_id, resources, bookings, exclude_event_id=event_id, session=session)
        if inv_err:
            raise HTTPException(409, inv_err)
        # IMPORTANT: tenant_id in write filter (cross-tenant safety).
        result = await db.mice_events.update_one({"id": event_id, "tenant_id": tenant_id, "status": cur_status, "updated_at": event.get("updated_at")}, {"$set": update}, session=session)
        if getattr(result, "matched_count", getattr(result, "modified_count", 0)) == 0:
            raise HTTPException(409, "Etkinlik durumu değişti; sayfayı yenileyin")

    group_completion = body.status == "completed" and bool(event.get("group_block_id"))
    reservation_completion = (body.status == "completed" and not group_completion and
        bool(event.get("reservation_id")) and (event.get("totals") or {}).get("grand_total", 0) > 0)
    if group_completion:
        from routers.mice_group_bridge import post_group_event

        if (event.get("operations_publication") or {}).get("stale"):
            raise HTTPException(409, "Grup folyosuna aktarmadan önce güncel banket emrini operasyon ve faturalamaya yayımlayın")
        settlement = _group_cover_settlement(event)
        if settlement:
            update["cover_settlement"] = settlement

        async def complete_group(session):
            result = await db.mice_events.update_one({"id": event_id, "tenant_id": tenant_id, "status": cur_status, "updated_at": event.get("updated_at")}, {"$set": update}, session=session)
            if result.matched_count != 1:
                raise HTTPException(409, "Etkinlik durumu değişti; sayfayı yenileyin")
            await post_group_event(db, tenant_id, {**event, **update}, session=session)
            return {"ok": True}
        await with_resource_locks(client=db.client, db=db, tenant_id=tenant_id, locks_collection="mice_locks", resources=[("event", event_id), ("group_folio", event["group_block_id"])], callback=complete_group)
    elif reservation_completion:
        await _post_event_to_folio(tenant_id, {**event, **update}, actor_id=current_user.id, completion=(event, update))
    elif needs_lock:
        try:
            await with_resource_locks(
                client=db.client,
                db=db,
                tenant_id=tenant_id,
                locks_collection="mice_locks",
                resources=_event_lock_resources(space_ids, inv_ids),
                callback=_do_status,
            )
        except HTTPException:
            if reserved:
                await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
            raise
        except Exception as exc:  # noqa: BLE001
            if not is_replica_set_unavailable(exc):
                if reserved:
                    await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
                raise
            if not standalone_fallback_allowed():
                if reserved:
                    await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
                raise HTTPException(
                    status_code=503,
                    detail=("Etkinlik servisi şu anda atomik garanti sağlayamıyor (Mongo replica set gerekli)."),
                )
            # Dev opt-in: best-effort non-tx fallback.
            conflict = await _check_space_conflict(tenant_id, bookings, exclude_event_id=event_id)
            if conflict:
                if reserved:
                    await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
                raise HTTPException(409, conflict)
            inv_err = await _check_resource_inventory_conflict(tenant_id, resources, bookings, exclude_event_id=event_id)
            if inv_err:
                if reserved:
                    await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
                raise HTTPException(409, inv_err)
            try:
                await _do_status(None)
            except Exception as se:
                if reserved:
                    await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
                raise se
    else:
        # IMPORTANT: tenant_id in write filter (cross-tenant safety).
        try:
            result = await db.mice_events.update_one({"id": event_id, "tenant_id": tenant_id, "status": cur_status, "updated_at": event.get("updated_at")}, {"$set": update})
            if getattr(result, "matched_count", getattr(result, "modified_count", 0)) == 0:
                raise HTTPException(409, "Etkinlik durumu değişti; sayfayı yenileyin")
        except Exception as se:
            if reserved:
                await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
            raise se

    after = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id}, {"_id": 0})
    if body.status == "completed" and not group_completion and not reservation_completion:
        try:
            await _post_event_to_folio(tenant_id, after, actor_id=current_user.id)
        except Exception:
            # A terminal event must not hide a failed financial handoff. The
            # deterministic folio posting id also makes an uncertain retry safe.
            await db.mice_events.update_one(
                {"id": event_id, "tenant_id": tenant_id, "status": "completed", "updated_at": update["updated_at"]},
                {"$set": {"status": cur_status}, "$unset": {"completed_at": ""}},
            )
            _invalidate_mice_events_cache(tenant_id)
            raise
    if was_counted and not will_be_counted:
        await release_quota(tenant_id, "mice", "concurrent_events", resource_id)
    before_clean = {k: v for k, v in event.items() if k != "_id"}
    await log_audit_event(
        tenant_id=tenant_id,
        user_id=current_user.username,
        action=f"status:{body.status}",
        entity_type="mice_event",
        entity_id=event_id,
        details=(f"{event.get('name')}: {cur_status} → {body.status}" + (f" — {body.reason}" if body.reason else "")),
        before_value=before_clean,
        after_value=after,
        db=db,
    )
    _invalidate_mice_events_cache(tenant_id)
    return {"ok": True, "status": body.status}


_MICE_TRANSITIONS: dict[str, set[str]] = {
    "lead": {"tentative", "cancelled"},
    "tentative": {"definite", "cancelled", "lead"},
    "definite": {"confirmed", "tentative", "cancelled"},
    "confirmed": {"completed", "cancelled"},
    "completed": set(),
    "cancelled": {"lead"},  # allow re-opening a cancelled lead
}


async def _post_event_to_folio(tenant_id: str, event: dict, actor_id: str | None = None, *, completion=None) -> None:
    if event.get("group_block_id"):
        from routers.mice_group_bridge import post_group_event
        await post_group_event(get_system_db(), tenant_id, event)
        return
    db = get_system_db()
    event_currency = _normalize_currency(event.get("currency"), await _tenant_currency_code(tenant_id))
    total = float((event.get("totals") or {}).get("grand_total", 0))
    if total <= 0 or not event.get("reservation_id"):
        return
    from core.department_folio import post_mice_event

    result = await post_mice_event(db, tenant_id, event["id"], actor_id or event.get("created_by") or "system", completion=completion)
    if result["replayed"]:
        return
    charge = result["charge"]
    try:
        from integrations.xchange.bus import bus
        from integrations.xchange.schemas import MessageType

        await bus.publish(
            tenant_id=tenant_id,
            message_type=MessageType.POSTING_CHARGE,
            payload={
                "posting_id": charge["id"],
                "reservation_id": charge["booking_id"],
                "folio_id": charge["folio_id"],
                "folio_charge_id": charge["id"],
                "posting_type": "CHARGE",
                "transaction_code": "MICE",
                "description": charge["description"],
                "amount": charge["total"],
                "currency": event_currency,
                "posted_at": charge["posted_at"],
            },
            message_id=f"mice-{event['id']}",
        )
    except Exception as exc:  # noqa: BLE001
        import logging

        logging.getLogger("mice").warning("Xchange POSTING_CHARGE publish failed (best-effort): %s", exc)


@router.delete("/events/{event_id}")
async def delete_event(
    event_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
) -> dict:
    require_mice_ops(current_user)
    db = get_system_db()
    tid = current_user.tenant_id

    async def remove(session):
        scope = {"id": event_id, "tenant_id": tid}
        before = await db.mice_events.find_one(scope, {"_id": 0}, session=session)
        if not before:
            raise HTTPException(404, "Etkinlik bulunamadı")
        if before.get("status") not in {"lead", "tentative", "definite", "confirmed", "cancelled"}:
            raise HTTPException(409, "Tamamlanmış veya durumu belirsiz etkinlik silinemez; işlem geçmişi korunur")
        if before.get("finance_pending") or before.get("settlement_count") or before.get("folio_charge_id"):
            raise HTTPException(409, "Tahsilat/iade veya folyo geçmişi bulunan etkinlik silinemez")
        if before.get("sales_opportunity_id") or before.get("group_block_id"):
            raise HTTPException(409, "Satış veya grup bağlantısı bulunan etkinlik silinemez; iptal akışını kullanın")
        if before.get("operations_tasks") or before.get("last_kitchen_dispatch_at") or await db.mice_fnb_orders.find_one({"tenant_id": tid, "event_id": event_id}, session=session):
            raise HTTPException(409, "Görev veya mutfak üretim geçmişi olan etkinlik silinemez; iptal akışını kullanın")
        if (before.get("gl_posting_state") or before.get("document_history") or before.get("gl_journal_entry_id") or before.get("signature")
                or any(p.get("paid") for p in before.get("payment_schedule", []))):
            raise HTTPException(409, "Belge sürümü bulunan, imzalı, ödemeli veya muhasebeleşmiş etkinlik silinemez; iptal akışını kullanın")
        # Legacy header flags are not evidence that no money ever existed.
        # Reversed/voided/transferred sources still require their event history.
        references = [
            ("folio_charges", {"$or": [{"source_mice_event_id": event_id}, {"mice_event_id": event_id}]}),
            ("folio_postings", {"source": "mice_module", "reference": event_id}),
            ("payments", {"mice_event_id": event_id}),
            ("gl_journal_entries", {"source": {"$in": ["mice", "mice_settlement"]}, "source_ref": event_id}),
        ]
        for collection, reference in references:
            if await db[collection].find_one({"tenant_id": tid, **reference}, {"_id": 1}, session=session):
                raise HTTPException(409, "Mali hareketi bulunan etkinlik silinemez; işlem geçmişi korunur")
        res = await db.mice_events.delete_one({**scope, "updated_at": before.get("updated_at"), "status": before["status"]}, session=session)
        if res.deleted_count != 1:
            raise HTTPException(409, "Etkinlik değişti; yenileyin")
        # Audit failure must roll back deletion, not leave a vanished source.
        await log_audit_event(tenant_id=tid, user_id=current_user.username, action="delete", entity_type="mice_event",
            entity_id=event_id, details=f"Etkinlik silindi: {before.get('name')}", before_value=before, after_value=None, db=db, session=session)
        return before

    try:
        before = await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection="mice_locks",
            resources=[("event", event_id), ("finance", event_id)], callback=remove)
    except Exception as exc:
        if is_replica_set_unavailable(exc):
            raise HTTPException(503, "Etkinlik silme için işlem destekleyen veritabanı gereklidir") from exc
        raise
    # Release only after committed deletion; a completed/cancelled event's
    # quota was already released by its transition and must not be released twice.
    if before.get("status") in ACTIVE_QUOTA_STATUSES:
        await release_quota(tid, "mice", "concurrent_events", before.get("client_request_id") or event_id)
    _invalidate_mice_events_cache(tid)
    return {"ok": True}


# ── Function diary (calendar feed) ─────────────────────────────
@router.get("/diary")
async def diary(
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Etkinlik takvimi. Varsayılan: bugünden +30 gün."""
    from datetime import UTC as _UTC
    from datetime import datetime as _dt
    from datetime import timedelta as _td

    today = _dt.now(_UTC).date()
    if not date_from:
        date_from = today.isoformat()
    if not date_to:
        date_to = (today + _td(days=30)).isoformat()
    try:
        if date.fromisoformat(date_from) > date.fromisoformat(date_to):
            raise ValueError("date range")
    except ValueError:
        raise HTTPException(422, "Geçerli takvim tarih aralığı girin") from None
    db = get_system_db()
    cur = db.mice_events.find(
        {
            "tenant_id": current_user.tenant_id,
            "start_date": {"$lte": (date.fromisoformat(date_to) + timedelta(days=1)).isoformat()},
            "end_date": {"$gte": (date.fromisoformat(date_from) - timedelta(days=1)).isoformat()},
        },
        {
            "_id": 0,
            "name": 1,
            "status": 1,
            "client_name": 1,
            "expected_pax": 1,
            "start_date": 1,
            "end_date": 1,
            "space_bookings": 1,
            "id": 1,
            "totals": 1,
            "currency": 1,
        },
    )
    events = await cur.to_list(length=None)
    tenant_currency = await _tenant_currency_code(current_user.tenant_id)
    for event in events:
        event["currency"] = _normalize_currency(event.get("currency"), tenant_currency)
    return {"events": events}


# ── BEO (Banquet Event Order) ──────────────────────────────────
@router.get("/events/{event_id}/beo", dependencies=[Depends(require_feature("mice", "banquet_operations"))])
async def beo(event_id: str, current_user: User = Depends(get_current_user)) -> dict:
    db = get_system_db()
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    event["currency"] = _normalize_currency(event.get("currency"), await _tenant_currency_code(current_user.tenant_id))
    _l = await db.mice_spaces.find({"tenant_id": current_user.tenant_id}).to_list(length=None)
    spaces_by_id = {s["id"]: s for s in _l}
    space_lines = []
    for sb in event.get("space_bookings", []):
        sp = spaces_by_id.get(sb["space_id"], {})
        space_lines.append(
            {
                "space_name": sp.get("name", "—"),
                "space_id": sb["space_id"],
                "starts_at": sb["starts_at"],
                "ends_at": sb["ends_at"],
                "setup_style": sb.get("setup_style"),
                "expected_pax": sb.get("expected_pax"),
                "setup_minutes": sb.get("setup_minutes", 0),
                "teardown_minutes": sb.get("teardown_minutes", 0),
            }
        )
    return {
        "event": {
            k: event[k]
            for k in (
                "id",
                "name",
                "client_name",
                "client_email",
                "client_phone",
                "client_account_id",
                "client_contact_id",
                "group_block_id",
                "organizer_user",
                "event_type",
                "timezone",
                "status",
                "currency",
                "expected_pax",
                "start_date",
                "end_date",
                "notes",
                "totals",
                "pricing",
                "updated_at",
                "created_at",
                "signature",
                "gl_journal_entry_id",
                "lost_reason",
            )
            if k in event
        },
        "spaces": space_lines,
        "resources": [
            {**row, "space_name": spaces_by_id.get(row["space_id"], {}).get("name")} if row.get("space_id") else row
            for row in event.get("resources", [])
        ],
        "agenda": event.get("agenda", []),
        "payment_schedule": event.get("payment_schedule", []),
        # Banquet ops enrichment — included only when populated so legacy
        # consumers see the same shape as before for older events.
        "technical_requirements": event.get("technical_requirements") or None,
        "staff_assignments": event.get("staff_assignments") or [],
        "entertainment": event.get("entertainment") or None,
        "seating_plans": [{**p, "needs_review": seating_needs_review(p, event["space_bookings"][p["booking_index"]] if p["booking_index"] < len(event.get("space_bookings") or []) else None, spaces_by_id.get(p["space_id"]), event.get("expected_pax"))} for p in event.get("seating_plans") or []],
    }


class DocumentIssueIn(MiceInput):
    reason: str = Field(min_length=5, max_length=500)
    expected_revision: str | None = None
    client_request_id: str = Field(min_length=8, max_length=100)
    publish_operations: bool = False


def _revision(event: dict) -> str | None:
    return event.get("updated_at") or event.get("created_at")


async def _store_document(event: dict, user: User, reason: str, request_id: str, extra: dict | None = None, *, publish_operations=False) -> dict:
    """One CAS writes a bounded immutable snapshot and its approval request.

    Embedded history avoids an extra Atlas collection and makes version numbers
    and customer links atomic with the event. Never recursively snapshot history.
    """
    history = event.get("document_history") or []
    replay = next((d for d in history if d.get("request_id") == request_id), None)
    if replay:
        if replay.get("reason") != reason or bool(replay.get("published_operations")) != publish_operations:
            raise HTTPException(409, "Aynı belge istek anahtarı farklı içerikle kullanılamaz")
        return replay
    if len(history) >= 25:
        raise HTTPException(409, "Bu etkinlik 25 belge sürümüne ulaştı; geçmişi koruyarak yeni etkinlik açın")
    snapshot = await beo(event["id"], user)
    if _revision(snapshot["event"]) != _revision(event):
        raise HTTPException(409, "Etkinlik değişti; yenileyin")
    for key in ("signature", "gl_journal_entry_id"):
        snapshot["event"].pop(key, None)
    record = {"id": str(uuid.uuid4()), "number": len(history) + 1, "reason": reason,
              "request_id": request_id, "issued_at": datetime.now(UTC).isoformat(),
              "issued_by": user.username, "source_revision": _revision(event), "snapshot": snapshot}
    snapshot["document"] = {k: record[k] for k in ("id", "number", "issued_at", "reason")}
    values = {"active_document_id": record["id"], "updated_at": record["issued_at"], **(extra or {})}
    if values.get("signature_request"):
        values["signature_request"]["document_id"] = record["id"]
    db = get_system_db()
    selector = {"id": event["id"], "tenant_id": user.tenant_id, "updated_at": event.get("updated_at"),
                "document_history": event.get("document_history"), "status": event["status"], "signature": event.get("signature")}

    async def save(session):
        fields = dict(values)
        if publish_operations:
            latest = await db.mice_events.find_one({"id": event["id"], "tenant_id": user.tenant_id}, session=session)
            retry = next((row for row in (latest or {}).get("document_history") or [] if row.get("request_id") == request_id), None)
            if retry:
                if retry["reason"] != reason or not retry.get("published_operations"):
                    raise HTTPException(409, "Aynı belge istek anahtarı farklı içerikle kullanılamaz")
                return retry
            if not latest or _revision(latest) != _revision(event):
                raise HTTPException(409, "Etkinlik değişti; yenileyin")
            fields["document_deliveries"] = await prepare_document_deliveries(db, latest, record, user, session, coordinated=True)
            fields["operations_publication"] = {
                "document_id": record["id"], "number": record["number"], "issued_at": record["issued_at"],
                "start_date": event["start_date"], "end_date": event["end_date"], "stale": False,
            }
        result = await db.mice_events.update_one(selector, {"$set": fields, "$push": {"document_history": record}}, session=session)
        if not result.matched_count:
            raise HTTPException(409, "Etkinlik değişti; yenileyip tekrar deneyin")
        return record

    if publish_operations:
        record["published_operations"] = True
        record = await _catalog_lock(db, user.tenant_id, "event", event["id"], save)
    else:
        await save(None)
    _invalidate_mice_events_cache(user.tenant_id)
    return record


@router.get("/events/{event_id}/documents", dependencies=[Depends(require_feature("mice", "banquet_operations"))])
async def list_beo_documents(event_id: str, current_user: User = Depends(get_current_user)):
    event = await get_system_db().mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    publication = event.get("operations_publication")
    published = published_document(event)
    return {"documents": [{**{k: v for k, v in row.items() if k in {"id", "number", "reason", "issued_at", "issued_by", "source_revision", "amendment_reason", "published_operations"}},
                           **({"signature": {k: v for k, v in row["signature"].items() if k in {"name", "signed_at", "document_id"}}} if row.get("signature") else {})} for row in reversed(event.get("document_history") or [])],
            "active_document_id": event.get("active_document_id"),
            "operations_publication": {**publication, "totals": published["snapshot"]["event"].get("totals"),
                                       "currency": published["snapshot"]["event"].get("currency")} if published else None}


@router.post("/events/{event_id}/documents", dependencies=[Depends(require_feature("mice", "banquet_operations"))])
async def issue_beo_document(event_id: str, body: DocumentIssueIn, current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_sales"))):
    require_mice_ops(current_user)
    event = await get_system_db().mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    if event.get("signature") or event.get("status") in {"completed", "cancelled"}:
        raise HTTPException(409, "Onaylı veya kapanmış belge için yeni sürüm oluşturulamaz")
    if body.expected_revision and body.expected_revision != _revision(event) and not any(d.get("request_id") == body.client_request_id for d in event.get("document_history", [])):
        raise HTTPException(409, "Etkinlik değişti; yenileyin")
    if body.publish_operations and (event["status"] not in ACTIVE_QUOTA_STATUSES or not event.get("space_bookings") or not body.expected_revision):
        raise HTTPException(409, "Operasyona yayımlamak için salonu ayrılmış güncel bir etkinlik açın")
    record = await _store_document(event, current_user, body.reason, body.client_request_id, publish_operations=body.publish_operations)
    return {k: v for k, v in record.items() if k != "snapshot"}


@router.get("/events/{event_id}/documents/{document_id}/pdf", dependencies=[Depends(require_feature("mice", "banquet_operations"))])
async def beo_document_pdf(event_id: str, document_id: str, current_user: User = Depends(get_current_user)):
    from fastapi.responses import Response
    event = await get_system_db().mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    record = next((d for d in (event or {}).get("document_history", []) if d["id"] == document_id), None)
    if not record:
        raise HTTPException(404, "Belge bulunamadı")
    return Response(_beo_pdf_bytes(record["snapshot"]), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="beo-{event_id}-v{record["number"]}.pdf"'})


class AmendmentIn(MiceInput):
    reason: str = Field(min_length=10, max_length=500)
    expected_revision: str = Field(min_length=1)


@router.post("/events/{event_id}/amendment", dependencies=[Depends(require_feature("mice", "banquet_operations"))])
async def begin_beo_amendment(event_id: str, body: AmendmentIn, current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_sales"))):
    require_mice_ops(current_user)
    db = get_system_db()
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    if not event.get("signature") or event.get("status") in {"completed", "cancelled"} or event.get("gl_journal_entry_id") or event.get("gl_posting_state") == "pending":
        raise HTTPException(409, "Yalnız açık, müşteri onaylı ve muhasebeleştirilmemiş etkinlik revize edilebilir")
    if body.expected_revision != _revision(event):
        raise HTTPException(409, "Etkinlik değişti; yenileyin")
    doc_id = (event.get("signature_request") or {}).get("document_id")
    if not doc_id:
        raise HTTPException(409, "Eski onayın sürüm kaydı yok; onayı değiştirmeden yeni etkinlik açın")
    history = event.get("document_history") or []
    if not any(d["id"] == doc_id for d in history):
        raise HTTPException(409, "Onaylanan sürüm bulunamadı")
    # Preserve the accepted document and its signature. New edits require a NEW
    # customer acceptance; this never silently carries an old signature forward.
    for row in history:
        if row["id"] == doc_id:
            row["signature"] = event["signature"]
            row["amendment_reason"] = body.reason
    result = await db.mice_events.update_one(
        {"id": event_id, "tenant_id": current_user.tenant_id, "updated_at": event.get("updated_at"), "signature": event["signature"]},
        {"$set": {"document_history": history, "signature": None, "signature_request": None, "active_document_id": None,
                  "status": "definite", "updated_at": datetime.now(UTC).isoformat(),
                  **({"operations_publication.stale": True} if event.get("operations_publication") else {})}},
    )
    if not result.matched_count:
        raise HTTPException(409, "Etkinlik değişti; yenileyin")
    await log_audit_event(tenant_id=current_user.tenant_id, user_id=current_user.username, action="beo.amendment",
                          entity_type="mice_event", entity_id=event_id, details=body.reason, db=db)
    _invalidate_mice_events_cache(current_user.tenant_id)
    return {"ok": True, "notice": "Önceki onay arşivlendi; düzenleme sonrasında yeni müşteri onayı gerekir"}


class ActualCostLineIn(MiceInput):
    name: str = Field(min_length=1, max_length=200)
    category: str = Field(pattern="^(food|beverage|staff|equipment|entertainment|other)$")
    quantity: float = Field(ge=0)
    unit_cost: float = Field(ge=0)


class EventActualsIn(MiceInput):
    legacy_menu_modes: dict[int, Literal["event_pax", "explicit"]] = Field(default_factory=dict)
    actual_pax: int = Field(ge=0)
    guaranteed_pax: int = Field(0, ge=0)
    budget_cost: float = Field(0, ge=0)
    costs: list[ActualCostLineIn] = Field(default_factory=list, max_length=100)
    costs_complete: bool = False
    notes: str = Field("", max_length=2000)
    expected_revision: str | None = None


@router.get("/events/{event_id}/actuals", dependencies=[Depends(require_feature("mice", "advanced_reporting"))])
async def get_event_actuals(event_id: str, current_user: User = Depends(get_current_user), _perm=Depends(require_op("view_finance_reports"))):
    require_finance(current_user)
    event = await get_system_db().mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    from modules.pms_core.mice_actuals_reporting import event_financial_actuals

    return {"actuals": event.get("actuals"), "cover_settlement": event.get("cover_settlement"),
            "legacy_menus": [{"index": i, "name": row.get("name"), "quantity": row.get("quantity")}
                             for i, row in enumerate(event.get("resources") or [])
                             if event.get("group_block_id") and event.get("status") != "completed" and row.get("menu_id") and row.get("unit") == "pax" and not row.get("billing_quantity_mode")],
            "generated_costs": event.get("generated_costs") or [],
            "currency": event.get("currency"), "expected_revision": _revision(event),
            "report": await event_financial_actuals(get_system_db(), current_user.tenant_id, event),
            "notice": "Teklif ve kaydedilmiş gelir ayrı gösterilir. Kaydedilmiş gelir eksi maliyet operasyon katkısıdır, maliyetlerin muhasebeleştiği anlamına gelmez. Maliyetler etkinlik para biriminde, vergi hariçtir; tahsilat gelir sayılmaz."}


@router.put("/events/{event_id}/actuals", dependencies=[Depends(require_feature("mice", "advanced_reporting"))])
async def save_event_actuals(event_id: str, body: EventActualsIn, current_user: User = Depends(get_current_user), _perm=Depends(require_op("view_finance_reports"))):
    require_finance(current_user)
    db = get_system_db()
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    if body.expected_revision != _revision(event):
        raise HTTPException(409, "Etkinlik değişti; yenileyin")
    guaranteed = body.guaranteed_pax if "guaranteed_pax" in body.model_fields_set else (event.get("actuals") or {}).get("guaranteed_pax")
    settlement = event.get("cover_settlement")
    if settlement and (body.actual_pax, guaranteed) != (settlement["actual_pax"], settlement["guaranteed_pax"]):
        raise HTTPException(409, "Grup folyosuna işlenen kuverleri değiştirmek için mali düzeltme gerekir")
    actuals = {**body.model_dump(exclude={"expected_revision", "legacy_menu_modes"}), "recorded_by": current_user.username, "recorded_at": datetime.now(UTC).isoformat()}
    actuals["guaranteed_pax"] = guaranteed
    fields = {"actuals": actuals, "updated_at": actuals["recorded_at"]}
    resources = event.get("resources") or []
    for index, mode in body.legacy_menu_modes.items():
        row = resources[index] if 0 <= index < len(resources) else {}
        if (not event.get("group_block_id") or event.get("status") in {"completed", "cancelled"} or
                not row.get("menu_id") or row.get("unit") != "pax" or row.get("billing_quantity_mode")):
            raise HTTPException(409, "Menü satırı değişti. Katılım ve maliyet bilgilerini yenileyin.")
        fields[f"resources.{index}.billing_quantity_mode"] = mode
    result = await db.mice_events.update_one(
        {"id": event_id, "tenant_id": current_user.tenant_id, "updated_at": event.get("updated_at")},
        {"$set": fields},
    )
    if not result.matched_count:
        raise HTTPException(409, "Etkinlik değişti; yenileyin")
    await log_audit_event(tenant_id=current_user.tenant_id, user_id=current_user.username, action="mice.actuals",
                          entity_type="mice_event", entity_id=event_id, details="Gerçek katılım ve maliyetler kaydedildi", before_value=event.get("actuals"), after_value=actuals, db=db)
    return {"ok": True}


def _beo_html(payload: dict) -> str:
    """Render the BEO summary dict as a printable HTML document.

    Same shape as the JSON endpoint above so kitchen/AV/floor teams
    receive every section they already see in the modal.
    """
    from html import escape as _e

    ev = payload.get("event") or {}
    spaces = payload.get("spaces") or []
    resources = payload.get("resources") or []
    agenda = payload.get("agenda") or []
    schedule = payload.get("payment_schedule") or []
    tech = payload.get("technical_requirements") or {}
    staff = payload.get("staff_assignments") or []
    entertainment = payload.get("entertainment") or {}
    totals = ev.get("totals") or {}
    currency = _normalize_currency(ev.get("currency"), "TRY")

    def _money(v: Any) -> str:
        try:
            return f"{float(v or 0):,.2f} {currency}"
        except Exception:
            return f"0.00 {currency}"

    def _row(label: str, value: Any) -> str:
        return f"<tr><td class='k'>{_e(str(label))}</td><td>{_e('' if value is None else str(value))}</td></tr>"

    spaces_html = (
        "".join(
            f"<tr><td>{_e(s.get('space_name') or '—')}</td>"
            f"<td>{_e(s.get('setup_style') or '—')}</td>"
            f"<td class='r'>{_e(str(s.get('expected_pax') or '—'))}</td>"
            f"<td class='mono'>{_e((s.get('starts_at') or '')[:16])}</td>"
            f"<td class='mono'>{_e((s.get('ends_at') or '')[:16])}</td></tr>"
            for s in spaces
        )
        or "<tr><td colspan='5' class='muted'>Mekan tanımlı değil.</td></tr>"
    )

    agenda_html = (
        "".join(
            f"<tr><td class='mono'>{_e((a.get('starts_at') or '')[11:16])}–"
            f"{_e((a.get('ends_at') or '')[11:16])}</td>"
            f"<td>{_e(a.get('title') or '')}</td>"
            f"<td>{_e(a.get('kind') or '')}</td>"
            f"<td>{_e(a.get('owner') or '—')}</td></tr>"
            for a in agenda
        )
        or "<tr><td colspan='4' class='muted'>Ajanda boş.</td></tr>"
    )

    resources_html = (
        "".join(
            f"<tr><td>{_e(r.get('name') or '—')}{_e(' · ' + r['space_name']) if r.get('space_name') else ''}</td>"
            f"<td>{_e(r.get('type') or '—')}</td>"
            f"<td class='r'>{_e(str(r.get('quantity') or 0))}</td>"
            f"<td class='r'>{_money(r.get('unit_price'))}</td>"
            f"<td class='r'>{_money((r.get('quantity') or 0) * (r.get('unit_price') or 0))}</td></tr>"
            for r in resources
        )
        or "<tr><td colspan='5' class='muted'>Kaynak tanımlı değil.</td></tr>"
    )

    schedule_html = (
        "".join(
            f"<tr><td class='mono'>{_e(str(p.get('due_date') or ''))}</td>"
            f"<td>{_e(p.get('label') or '')}</td>"
            f"<td class='r'>{_money(p.get('amount'))}</td>"
            f"<td>{'Ödendi' if p.get('paid') else 'Bekliyor'}"
            f"{(' • Ref: ' + _e(str(p.get('reference')))) if p.get('reference') else ''}</td></tr>"
            for p in schedule
        )
        or "<tr><td colspan='4' class='muted'>Ödeme takvimi tanımlı değil.</td></tr>"
    )

    staff_html = (
        "".join(f"<tr><td>{_e(s.get('role') or '—')}</td><td>{_e(s.get('name') or s.get('user') or '—')}</td><td>{_e(s.get('notes') or '')}</td></tr>" for s in staff)
        or "<tr><td colspan='3' class='muted'>Personel ataması yok.</td></tr>"
    )

    # Field mapping mirrors `TechnicalRequirementsIn` (backend/routers/mice.py
    # line 642) so every checklist item the ops team captured is printed on
    # the hand sheet. Booleans render Var/Yok (incl. explicit Yok) and ints
    # render the requested count (0 → Yok, otherwise the count + unit).
    def _bool(v: Any) -> str:
        return "Var" if bool(v) else "Yok"

    if tech:
        tech_rows = [
            _row("Projeksiyon", _bool(tech.get("projector"))),
            _row("Perde / Ekran", _bool(tech.get("screen"))),
            _row("Kablolu Mikrofon", f"{int(tech.get('microphone_wired') or 0)} adet"),
            _row("Kablosuz Mikrofon", f"{int(tech.get('microphone_wireless') or 0)} adet"),
            _row("Ses Sistemi", _bool(tech.get("sound_system"))),
            _row("Sahne", _bool(tech.get("stage"))),
            _row("Aydınlatma", _bool(tech.get("lighting"))),
            _row("Canlı Yayın", _bool(tech.get("livestream"))),
            _row("İnternet (Mbps)", f"{int(tech.get('internet_mbps') or 0)} Mbps"),
            _row("Çeviri Kabini", f"{int(tech.get('translation_booths') or 0)} adet"),
        ]
        if tech.get("notes"):
            tech_rows.append(_row("Notlar", tech.get("notes")))
        tech_html = "<table>" + "".join(tech_rows) + "</table>"
    else:
        tech_html = "<p class='muted'>Teknik gereksinim girilmemiş.</p>"

    ent_html = ""
    if entertainment:
        ent_html = "<table>"
        for key, val in entertainment.items():
            ent_html += _row(key, val)
        ent_html += "</table>"

    seating_html = ""
    for plan in payload.get("seating_plans") or []:
        seating_html += "<h2>Masa yerleşimi (metre)</h2>"
        if plan.get("needs_review"):
            seating_html += "<p><strong>UYARI: Salon, saat, kişi veya düzen kapasitesi değişmiş; bu çizim yeniden doğrulanmalıdır.</strong></p>"
        seating_html += f"<p>Salon satırı {int(plan.get('booking_index', 0)) + 1} · {_e(str(plan.get('width')))} × {_e(str(plan.get('height')))} m. Operasyon çizimidir; yangın güvenliği onayı değildir.</p>"
        seating_html += "<table><tr><th>Masa</th><th>Kişi</th><th>X / Y (m)</th><th>Genişlik / Derinlik (m)</th></tr>"
        for table in plan.get("tables") or []:
            seating_html += f"<tr><td>{_e(str(table.get('label', '')))}</td><td>{_e(str(table.get('seats')))}</td><td>{_e(str(table.get('x')))} / {_e(str(table.get('y')))}</td><td>{_e(str(table.get('width')))} / {_e(str(table.get('height')))}</td></tr>"
        seating_html += "</table>"
    generated_at = datetime.now(UTC).isoformat()[:19]

    return f"""<!doctype html>
<html lang="tr"><head><meta charset="utf-8"/>
<title>BEO — {_e(ev.get("name") or "")}</title>
<style>
  @page {{ size: A4; margin: 18mm 14mm; }}
  body {{ font-family: 'Helvetica', 'Arial', sans-serif; color: #1f2937; font-size: 11px; }}
  h1 {{ font-size: 18px; margin: 0 0 4px 0; color: #111827; }}
  h2 {{ font-size: 13px; margin: 14px 0 6px 0; color: #1f2937;
        border-bottom: 1px solid #d1d5db; padding-bottom: 2px; }}
  .meta {{ color: #6b7280; font-size: 10px; margin-bottom: 8px; }}
  table {{ width: 100%; border-collapse: collapse; margin-bottom: 4px; }}
  th, td {{ border: 1px solid #d1d5db; padding: 4px 6px; vertical-align: top; }}
  th {{ background: #f3f4f6; text-align: left; font-weight: 600; }}
  td.k {{ background: #f9fafb; width: 35%; font-weight: 600; }}
  td.r, th.r {{ text-align: right; }}
  td.mono {{ font-family: 'Courier New', monospace; }}
  .muted {{ color: #9ca3af; font-style: italic; text-align: center; }}
  .totals td {{ font-weight: 600; }}
  .totals .grand {{ background: #eef2ff; color: #3730a3; font-size: 13px; }}
  .footer {{ margin-top: 18px; color: #9ca3af; font-size: 9px; text-align: center; }}
</style>
</head><body>
  <h1>Banquet Event Order — {_e(ev.get("name") or "—")}</h1>
  <div class="meta">Üretildi: {_e(generated_at)} UTC · Durum: {_e(ev.get("status") or "—")} · Belge sürümü: {_e(str((payload.get("document") or {}).get("number", "Taslak")))}</div>

  <h2>Etkinlik Bilgileri</h2>
  <table>
    {_row("Müşteri", ev.get("client_name"))}
    {_row("E-posta", ev.get("client_email"))}
    {_row("Telefon", ev.get("client_phone"))}
    {_row("Etkinlik Tipi", ev.get("event_type"))}
    {_row("Beklenen Pax", ev.get("expected_pax"))}
    {_row("Tarih", f"{ev.get('start_date') or ''} → {ev.get('end_date') or ''}")}
    {_row("Organizatör", ev.get("organizer_user"))}
    {_row("Notlar", ev.get("notes"))}
  </table>

  <h2>Mekanlar</h2>
  <table>
    <thead><tr><th>Mekan</th><th>Düzen</th><th class='r'>Pax</th>
      <th>Başla</th><th>Bitir</th></tr></thead>
    <tbody>{spaces_html}</tbody>
  </table>

  {seating_html}
  <h2>Ajanda / Fonksiyon Sheet</h2>
  <table>
    <thead><tr><th>Saat</th><th>Başlık</th><th>Tip</th><th>Sorumlu</th></tr></thead>
    <tbody>{agenda_html}</tbody>
  </table>

  <h2>Kaynaklar (F&amp;B + AV)</h2>
  <table>
    <thead><tr><th>Hat</th><th>Tip</th><th class='r'>Adet</th>
      <th class='r'>Birim</th><th class='r'>Toplam</th></tr></thead>
    <tbody>{resources_html}</tbody>
  </table>

  <h2>Ödeme Takvimi</h2>
  <table>
    <thead><tr><th>Vade</th><th>Etiket</th><th class='r'>Tutar</th>
      <th>Durum</th></tr></thead>
    <tbody>{schedule_html}</tbody>
  </table>

  <h2>Teknik Gereksinimler</h2>
  {tech_html}

  <h2>Personel Ataması</h2>
  <table>
    <thead><tr><th>Rol</th><th>Kişi</th><th>Not</th></tr></thead>
    <tbody>{staff_html}</tbody>
  </table>

  {("<h2>Eğlence / Program</h2>" + ent_html) if ent_html else ""}

  <h2>Toplamlar</h2>
  <table class="totals">
    <tr><td class='k'>Mekan Toplamı</td><td class='r'>{_money(totals.get("space_total"))}</td></tr>
    <tr><td class='k'>Kaynak Toplamı</td><td class='r'>{_money(totals.get("resources_total"))}</td></tr>
    {''.join(f"<tr><td class='k'>{label}</td><td class='r'>{_money(totals[key])}</td></tr>" for key, label in (("discount_total", "İndirim (−)"), ("net_total", "İndirim sonrası net"), ("service_total", "Servis (+)"), ("tax_total", "Vergi dökümü" if totals.get("tax_inclusive") else "Vergi (+)")) if key in totals)}
    <tr class='grand'><td class='k'>GRAND TOTAL</td><td class='r'>{_money(totals.get("grand_total"))}</td></tr>
  </table>

  <div class="footer">
    Syroce PMS · Banquet Event Order · Etkinlik ID: {_e(ev.get("id") or "")}
  </div>
</body></html>"""


def _beo_pdf_bytes(payload: dict) -> bytes:
    """Render BEO HTML → PDF via weasyprint (lazy import).

    Fails loudly when weasyprint is unavailable so the caller surfaces a
    clear error instead of returning an empty/silent response.
    """
    import logging

    # weasyprint native libs (libgobject/cairo/pango) load at IMPORT time; a
    # missing package (ImportError) or missing system lib (OSError "cannot load
    # library 'libgobject-2.0-0'") is an operator-actionable deploy/env problem,
    # so surface it as 503 — not a per-request 500 that pages Sentry. Render-time
    # failures stay 500 (type name only, no internal leak). Mirrors the
    # report_builder PDF-export split.
    try:
        from weasyprint import HTML  # type: ignore
    except (ImportError, OSError) as exc:
        logging.getLogger("mice").error("[BEO PDF] weasyprint renderer unavailable: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="PDF renderer (weasyprint) unavailable on this deployment. Install weasyprint + system deps (cairo, pango) or use the JSON BEO endpoint.",
        ) from exc
    try:
        return HTML(string=_beo_html(payload)).write_pdf()
    except Exception as exc:
        logging.getLogger("mice").exception("[BEO PDF] render failed: %s", exc)
        raise HTTPException(
            status_code=500,
            detail=f"PDF rendering failed: {type(exc).__name__}",
        ) from exc


@router.get(
    "/events/{event_id}/beo.pdf",
    dependencies=[Depends(require_feature("mice", "banquet_operations"))],
)
async def beo_pdf(event_id: str, current_user: User = Depends(get_current_user)):
    """Printable BEO sheet — same payload as JSON endpoint, rendered as PDF.

    Requires the ``banquet_operations`` feature (explicit guard mirrors the
    JSON BEO endpoint — the helper call alone is not sufficient because the
    dependency is resolved lazily via the call stack, not by the router).
    """
    from fastapi.responses import Response

    payload = await beo(event_id, current_user)  # tenant-scoped 404 inside
    pdf = _beo_pdf_bytes(payload)
    filename = f"beo-{event_id}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


class BeoEmailRequest(BaseModel):
    recipients: list[str] = Field(default_factory=list)
    note: str | None = None


@router.post(
    "/events/{event_id}/beo/email",
    dependencies=[Depends(require_feature("mice", "banquet_operations"))],
)
async def beo_email(
    event_id: str,
    body: BeoEmailRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
) -> dict[str, Any]:
    """E-mail the BEO PDF to one or more recipients.

    Mirrors the konaklama_vergisi `email_declaration` pattern: reuse the
    existing weasyprint render + per-recipient `send_email` send so each
    delivery gets its own provider trace. Tenant scope comes from the
    `beo()` helper which 404s when the event belongs to another tenant.
    """
    from core.email import _is_valid_email, send_email
    from core.mailing_safe import safe_html_value

    payload = await beo(event_id, current_user)  # tenant-scoped 404 inside
    ev = payload.get("event") or {}

    seen: set[str] = set()
    targets: list[str] = []
    for r in body.recipients or []:
        if not isinstance(r, str):
            continue
        rs = r.strip()
        if not rs or not _is_valid_email(rs):
            continue
        k = rs.lower()
        if k in seen:
            continue
        seen.add(k)
        targets.append(rs)
    if not targets:
        raise HTTPException(400, "Alıcı bulunamadı — en az bir geçerli e-posta adresi girin.")

    pdf_bytes = _beo_pdf_bytes(payload)
    event_name = ev.get("name") or "Etkinlik"
    safe_filename = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in (event_name or "beo")).strip("_") or "beo"
    filename = f"{safe_filename}-{event_id}.pdf"
    subject = f"Banquet Event Order — {event_name}"

    note_html = ""
    if body.note:
        note_html = f"<p style='margin:0 0 12px;color:#0f172a;'>{safe_html_value(body.note)}</p>"
    html = (
        "<div style='font-family:Helvetica,Arial,sans-serif;max-width:600px;"
        "margin:0 auto;padding:18px;color:#0f172a;'>"
        f"<h2 style='margin:0 0 8px;'>Banquet Event Order — "
        f"{safe_html_value(event_name)}</h2>"
        f"<p style='color:#64748b;margin:0 0 16px;'>"
        f"Tarih: <b>{safe_html_value(str(ev.get('start_date') or '-'))}</b> → "
        f"<b>{safe_html_value(str(ev.get('end_date') or '-'))}</b> &middot; "
        f"Pax: <b>{safe_html_value(str(ev.get('expected_pax') or '-'))}</b>"
        "</p>"
        f"{note_html}"
        "<p style='margin:0 0 8px;'>BEO detayları PDF olarak ekte yer "
        "almaktadır.</p>"
        "<p style='font-size:11px;color:#94a3b8;margin-top:18px;'>"
        "Syroce PMS · Otomatik üretilmiş bildirim"
        "</p></div>"
    )
    attachments = [
        {
            "filename": filename,
            "content": pdf_bytes,
            "content_type": "application/pdf",
        }
    ]

    sent_ok = 0
    failures: list[dict] = []
    for to in targets:
        res = await send_email(
            to=to,
            subject=subject,
            html=html,
            attachments=attachments,
        )
        if res.get("sent"):
            sent_ok += 1
        else:
            failures.append({"to": to, "error": res.get("error") or res.get("provider")})

    db = get_system_db()
    await log_audit_event(
        tenant_id=current_user.tenant_id,
        user_id=current_user.username,
        action="email",
        entity_type="mice_event_beo",
        entity_id=event_id,
        details=(f"BEO PDF gönderildi: {sent_ok}/{len(targets)} ({', '.join(targets)})"),
        before_value=None,
        after_value={"recipients": targets, "ok": sent_ok, "failures": failures, "note": body.note or None},
        db=db,
    )
    return {
        "sent": sent_ok,
        "total": len(targets),
        "recipients": targets,
        "failures": failures,
    }


# ── Payment schedule (deposit + milestones) ─────────────────────
class PaymentScheduleReplace(BaseModel):
    items: list[PaymentScheduleItemIn]


@router.post("/events/{event_id}/payment-schedule")
async def replace_payment_schedule(
    event_id: str,
    body: PaymentScheduleReplace,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v94 DW
) -> dict:
    require_mice_ops(current_user)
    db = get_system_db()
    existing = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id})
    if not existing:
        raise HTTPException(404, "Etkinlik bulunamadı")
    if existing.get("signature") or existing.get("gl_journal_entry_id") or existing.get("gl_posting_state") == "pending" or existing.get("status") in {"completed", "cancelled"}:
        raise HTTPException(409, "Kapanmış veya onaylanmış etkinliğin ödeme planı değiştirilemez")
    try:
        protect_paid_schedule(existing.get("payment_schedule") or [], [it.model_dump(mode="json") for it in body.items])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    items = []
    for it in body.items:
        d = it.model_dump()
        d["due_date"] = d["due_date"].isoformat() if hasattr(d["due_date"], "isoformat") else d["due_date"]
        if d.get("paid_at") and hasattr(d["paid_at"], "isoformat"):
            d["paid_at"] = d["paid_at"].isoformat()
        items.append(d)
    res = await db.mice_events.update_one(
        {"id": event_id, "tenant_id": current_user.tenant_id, "payment_schedule": existing.get("payment_schedule"), "updated_at": existing.get("updated_at")},
        {"$set": {"payment_schedule": items, "updated_at": datetime.now(UTC).isoformat(), "signature_request": None}},
    )
    if not res.matched_count:
        raise HTTPException(409, "Etkinlik veya ödeme planı değişti; yenileyin")
    _invalidate_mice_events_cache(current_user.tenant_id)
    return {"ok": True, "count": len(items)}


@router.post("/events/{event_id}/payment-schedule/{idx}/mark-paid")
async def mark_payment_paid(
    event_id: str,
    idx: int,
    reference: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v94 DW
) -> dict:
    require_finance(current_user)  # marking payment touches AR
    db = get_system_db()
    # Bound-check first.
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"payment_schedule": 1, "status": 1})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    sched_len = len(event.get("payment_schedule") or [])
    if idx < 0 or idx >= sched_len:
        raise HTTPException(404, "Ödeme satırı bulunamadı")
    item = event["payment_schedule"][idx]
    if item.get("paid"):
        return {"ok": True, "item": item, "already_paid": True}
    if event.get("status") == "cancelled":
        raise HTTPException(409, "İptal edilmiş etkinliğe ödeme işaretlenemez")
    # Atomic positional $set — yarış güvenli, başka bir taksitin
    # işaretlenmesini overwrite etmez.
    paid_at = datetime.now(UTC).isoformat()
    set_ops = {
        f"payment_schedule.{idx}.paid": True,
        f"payment_schedule.{idx}.paid_at": paid_at,
    }
    if reference:
        set_ops[f"payment_schedule.{idx}.reference"] = reference
    res = await db.mice_events.update_one(
        {"id": event_id, "tenant_id": current_user.tenant_id, "status": {"$ne": "cancelled"}, f"payment_schedule.{idx}": item},
        {"$set": {**set_ops, "updated_at": paid_at}},
    )
    if not res.matched_count:
        raise HTTPException(409, "Ödeme takvimi değişti; yenileyip tekrar deneyin")
    # Tek satırı oku ve döndür.
    fresh = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"payment_schedule": 1})
    _invalidate_mice_events_cache(current_user.tenant_id)
    return {"ok": True, "item": (fresh.get("payment_schedule") or [None])[idx]}


# ── Kitchen ticket (per-event, per-meal production sheet) ──────
@router.get("/events/{event_id}/kitchen-ticket")
async def kitchen_ticket(event_id: str, current_user: User = Depends(get_current_user)) -> dict:
    """Generate a kitchen production sheet for the event:
    every F&B menu line × pax, with course breakdown, allergen/dietary
    aggregation, and prep-by time = (earliest meal in agenda) − lead time.
    """
    db = get_system_db()
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")

    pax = int(event.get("expected_pax") or 0)
    menu_ids = [r["menu_id"] for r in event.get("resources", []) if r.get("menu_id")]
    _l = await db.mice_menus.find({"tenant_id": current_user.tenant_id, "id": {"$in": menu_ids}}).to_list(length=None)
    menus = {m["id"]: m for m in _l}

    # Earliest meal/break in the agenda → kitchen prep deadline.
    meals = [a for a in event.get("agenda", []) if a.get("kind") in {"meal", "break"}]
    earliest = min((a["starts_at"] for a in meals), default=None)

    tickets = []
    allergen_set: set[str] = set()
    dietary_set: set[str] = set()
    for r in event.get("resources", []):
        if r.get("type") != "fb" or not r.get("menu_id"):
            continue
        m = menus.get(r["menu_id"])
        if not m:
            continue
        m = {**m, **(r.get("menu_snapshot") or {})}
        qty = float(r["quantity"]) if r.get("quantity") is not None else pax
        if qty <= 0:
            continue
        prep = m.get("prep_lead_minutes") or 0
        prep_by = None
        if earliest:
            try:
                start_dt = datetime.fromisoformat(earliest)
                prep_by = (start_dt - timedelta(minutes=prep)).isoformat()
            except Exception:
                prep_by = None
        for a in m.get("allergens") or []:
            allergen_set.add(a)
        for d in m.get("dietary_tags") or []:
            dietary_set.add(d)
        tickets.append(
            {
                "menu_name": m["name"],
                "qty_pax": qty,
                "courses": m.get("courses") or [],
                "allergens": m.get("allergens") or [],
                "dietary_tags": m.get("dietary_tags") or [],
                "prep_lead_minutes": prep,
                "prep_by": prep_by,
                "notes": r.get("notes"),
                "menu_snapshot": r.get("menu_snapshot"),
                **({"space_id": r["space_id"]} if r.get("space_id") else {}),
            }
        )
    return {
        "event_id": event_id,
        "event_name": event.get("name"),
        "expected_pax": pax,
        "first_service_at": earliest,
        "tickets": tickets,
        "all_allergens": sorted(allergen_set),
        "all_dietary_tags": sorted(dietary_set),
    }


# ── F&B order send (BEO → kitchen production order) ─────────────
class FnbOrderSendRequest(MiceInput):
    """Send the event's F&B lines to the kitchen as a production order.

    `target` lets the banquet team route the order to a specific outlet /
    kitchen; `note` is a free-text production instruction.
    """

    target: str = Field("kitchen", min_length=1, max_length=100)
    note: str | None = Field(None, max_length=2000)
    replaces_order_id: str | None = Field(None, min_length=1, max_length=100)


def _fnb_fingerprint(event: dict) -> str:
    # Includes service times, pax and operational details, not payment/audit
    # timestamps. Financial annotations alone must not mark a meal obsolete.
    payload = {key: event.get(key) for key in ("expected_pax", "space_bookings", "agenda", "technical_requirements", "notes")}
    payload["lines"] = _build_fnb_lines(event)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _build_fnb_lines(event: dict) -> list[dict]:
    """Snapshot the event's F&B (type == 'fb') resource lines into an
    immutable order payload. Quantity falls back to the event pax when a
    line has no explicit quantity (mirrors kitchen-ticket behaviour)."""
    pax = int(event.get("expected_pax") or 0)
    lines: list[dict] = []
    for r in event.get("resources", []):
        if r.get("type") != "fb":
            continue
        qty = float(r["quantity"]) if r.get("quantity") is not None else pax
        if qty <= 0:
            continue
        lines.append(
            {
                "menu_id": r.get("menu_id"),
                "name": r.get("name"),
                "quantity": qty,
                "unit": r.get("unit") or "pax",
                "unit_price": float(r.get("unit_price") or 0),
                "notes": r.get("notes"),
                "menu_snapshot": r.get("menu_snapshot"),
                **({"space_id": r["space_id"]} if r.get("space_id") else {}),
            }
        )
    return lines


@router.post("/events/{event_id}/fnb-order/send")
async def send_fnb_order(
    event_id: str,
    body: FnbOrderSendRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # DW
) -> dict:
    """Send the event's F&B order lines to the kitchen as a production order.

    Builds an immutable snapshot from the event's F&B resource lines
    (type == "fb"), persists it to `mice_fnb_orders` (tenant-scoped) with
    status="sent", and returns it. This is an internal production-order
    record consumed by the kitchen-ticket / ops-sheet views — it makes NO
    external HTTP call.

    Guards:
      - Tenant-scoped 404 when the event belongs to another tenant.
      - RBAC: MICE ops roles only (`require_mice_ops`).
      - Status guard: only tentative/definite/confirmed/completed events may
        push a kitchen order; a `lead` (still pure inquiry) is rejected 409,
        a `cancelled` event 409.
      - Requires at least one F&B line, else 422.
      - Idempotent on Idempotency-Key (scoped per event) so a double-tap on
        the BEO "send order" button cannot create duplicate kitchen orders.
    """
    require_mice_ops(current_user)
    await _ensure_indexes()
    db = get_system_db()
    tenant_id = current_user.tenant_id

    event = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")

    publication = event.get("operations_publication") or {}
    if publication.get("stale"):
        raise HTTPException(409, "Üretim emri göndermeden önce güncel banket sürümünü yayımlayın")
    status = event.get("status", "lead")
    if status not in {"tentative", "definite", "confirmed", "completed"}:
        raise HTTPException(
            409,
            f"F&B siparişi yalnızca en az 'tentative' durumundaki etkinlikler için gönderilebilir (mevcut durum: {status}).",
        )

    lines = _build_fnb_lines(event)
    if not lines:
        raise HTTPException(422, "Etkinlikte gönderilecek F&B (yiyecek-içecek) satırı yok.")

    # Idempotency-Key replay protection (scoped per event).
    idem_key = get_idempotency_key(request)
    idem_lock_id = None
    if idem_key:
        claim = await claim_idempotency(db, tenant_id=tenant_id, scope=f"mice_fnb_order_send:{event_id}", idempotency_key=idem_key)
        if claim["status"] == "replay":
            return claim["response"]
        if claim["status"] == "in_flight":
            raise HTTPException(409, "Aynı Idempotency-Key ile başka bir istek işleniyor.")
        idem_lock_id = claim["lock_id"]

    try:
        order = {
            "id": str(uuid.uuid4()),
            "tenant_id": tenant_id,
            "event_id": event_id,
            "event_name": event.get("name"),
            "event_fingerprint": _fnb_fingerprint(event),
            "source_revision": _revision(event),
            "target": body.target,
            "status": "sent",
            "expected_pax": int(event.get("expected_pax") or 0),
            "currency": _normalize_currency(event.get("currency"), await _tenant_currency_code(tenant_id)),
            "lines": lines,
            "total": rounded(sum((money(_line_total(line_)) for line_ in lines), Decimal(0))),
            "note": body.note,
            "sent_at": datetime.now(UTC).isoformat(),
            "sent_by": current_user.username,
        }
        if publication:
            order["document_number"] = publication["number"]
            order["document_id"] = publication["document_id"]
        fingerprint = order["event_fingerprint"]
        order["replaces_order_id"] = body.replaces_order_id
        order["_id"] = f"mice-fnb:{uuid.uuid5(uuid.NAMESPACE_URL, repr((tenant_id, event_id, body.target, fingerprint, body.note, body.replaces_order_id)))}"

        async def persist_order(session):
            current = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id}, session=session)
            if not current or _fnb_fingerprint(current) != fingerprint or (current.get("operations_publication") or {}) != publication or current.get("status") not in {"tentative", "definite", "confirmed", "completed"}:
                raise HTTPException(409, "Etkinlik üretim bilgileri değişti; yenileyip tekrar gönderin")
            if body.replaces_order_id:
                prior = await db.mice_fnb_orders.find_one({"id": body.replaces_order_id, "tenant_id": tenant_id, "event_id": event_id, "target": body.target}, session=session)
                if not prior or prior.get("status") != "cancelled":
                    raise HTTPException(409, "Yeni sürüm için önce yerine geçilen emrin iptalini mutfağa onaylatın")
            replay = await db.mice_fnb_orders.find_one({"_id": order["_id"], "tenant_id": tenant_id}, {"_id": 0}, session=session)
            if replay:
                if replay.get("status") == "cancelled":
                    raise HTTPException(409, "Bu üretim sürümü iptal edilmiş; yerine geçilen sipariş numarasıyla yeni sürüm gönderin")
                return {**replay, "replayed": True}
            active = await db.mice_fnb_orders.find_one({"tenant_id": tenant_id, "event_id": event_id, "target": body.target,
                "status": {"$in": ["sent", "acknowledged", "cancel_requested"]}}, session=session)
            if active:
                raise HTTPException(409, "Bu mutfakta önceki üretim emri açık; iptalini mutfağa onaylatıp yeni sürümü gönderin")
            # Touch the event inside this transaction: concurrent cancellation
            # or revision must serialize with dispatch, not cause write skew.
            await db.mice_events.update_one({"id": event_id, "tenant_id": tenant_id}, {"$set": {"last_kitchen_dispatch_at": order["sent_at"]}}, session=session)
            await db.mice_fnb_orders.insert_one(order.copy(), session=session)
            return order

        try:
            order = await with_resource_locks(client=db.client, db=db, tenant_id=tenant_id, locks_collection="mice_locks",
                                               resources=[("dispatch", event_id)], callback=persist_order)
        except Exception as exc:
            if isinstance(exc, HTTPException):
                raise
            if isinstance(exc, DuplicateKeyError):
                raise HTTPException(409, "Üretim emri eşzamanlı gönderildi; sipariş listesini yenileyin") from exc
            if is_replica_set_unavailable(exc):
                raise HTTPException(503, "Mutfak gönderimi atomik garanti için Mongo replica set gerektiriyor") from exc
            raise
        order.pop("_id", None)
        await log_audit_event(
            tenant_id=tenant_id,
            user_id=current_user.username,
            action="fnb_order_send",
            entity_type="mice_event",
            entity_id=event_id,
            details=(f"F&B siparişi gönderildi: {event.get('name')} → {body.target} ({len(lines)} satır)"),
            before_value=None,
            after_value=order,
            db=db,
        )
        if idem_lock_id:
            await complete_idempotency(db, lock_id=idem_lock_id, response_body=order)
            idem_lock_id = None
        return order
    except HTTPException:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id)
        raise
    except Exception as exc:  # noqa: BLE001
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id, error=str(exc))
        raise


@router.get("/events/{event_id}/fnb-orders")
async def list_fnb_orders(
    event_id: str,
    current_user: User = Depends(get_current_user),
) -> dict:
    """List the F&B production orders sent for an event (tenant-scoped).

    404s when the event belongs to another tenant so a cross-tenant id can't
    confirm/deny the existence of another hotel's event."""
    db = get_system_db()
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    cur = db.mice_fnb_orders.find({"tenant_id": current_user.tenant_id, "event_id": event_id}, {"_id": 0}).sort("sent_at", -1)
    orders = await cur.to_list(length=None)
    for order in orders:
        order["needs_review"] = event.get("status") == "cancelled" or order.get("event_fingerprint") != _fnb_fingerprint(event)
        order["event_status"] = event.get("status")
    return {"orders": orders}


def _can_manage_kitchen_orders(user: User) -> bool:
    return _is_super_admin(user) or (
        can_manage_operations(user)
        and RolePermissionService().check_permission(user.role, "manage_sales", getattr(user, "granted_permissions", None))
    )


def _has_kitchen_department_permission(user: User) -> bool:
    return "mice_ops:kitchen" in (getattr(user, "granted_permissions", None) or [])


def _can_work_kitchen_order(user: User, event: dict) -> bool:
    return _can_manage_kitchen_orders(user) or any(
        task.get("department") == "kitchen"
        and task.get("kind") in {None, "task"}
        and task.get("status") != "cancelled"
        and (task.get("owner_user_id") == user.id or _has_kitchen_department_permission(user))
        for task in event.get("operations_tasks") or []
    )


@router.get("/fnb-orders/open")
async def list_open_fnb_orders(
    current_user: User = Depends(get_current_user),
) -> dict:
    """Cross-event kitchen board: all OPEN F&B production orders for the
    tenant, i.e. those still in `sent` or `acknowledged` status.

    Aggregates orders across every event so kitchen staff can see and work
    every open ticket from one panel instead of opening each event's modal.
    Completed (terminal) orders are excluded so they drop off the board once
    closed. Tenant-scoped — only the caller's own tenant's orders are
    returned. Sorted oldest-first so the kitchen works the longest-waiting
    ticket first."""
    db = get_system_db()
    event_scope = {"tenant_id": current_user.tenant_id}
    order_scope = {**event_scope, "status": {"$in": ["sent", "acknowledged", "cancel_requested"]}}
    is_manager = _can_manage_kitchen_orders(current_user)
    if not is_manager:
        task_scope = {"department": "kitchen", "status": {"$ne": "cancelled"}, "kind": {"$in": ["task", None]}}
        if not _has_kitchen_department_permission(current_user):
            task_scope["owner_user_id"] = current_user.id
        event_scope["operations_tasks"] = {"$elemMatch": task_scope}
        assigned = [event["id"] async for event in db.mice_events.find(event_scope, {"_id": 0, "id": 1})]
        order_scope["event_id"] = {"$in": assigned}
    cur = db.mice_fnb_orders.find(order_scope, {"_id": 0}).sort("sent_at", 1)
    orders = await cur.to_list(length=None)
    events = {e["id"]: e async for e in db.mice_events.find({**event_scope, "id": {"$in": list({o["event_id"] for o in orders})}}, {"_id": 0})}
    visible_orders = []
    for order in orders:
        event = events.get(order["event_id"])
        if not event and not is_manager:
            continue
        order["needs_review"] = not event or event.get("status") == "cancelled" or order.get("event_fingerprint") != _fnb_fingerprint(event)
        order["event_status"] = (event or {}).get("status", "missing")
        order["can_transition"] = bool(event) and _can_work_kitchen_order(current_user, event)
        visible_orders.append(order)
    publications = []
    release_query = {**event_scope, "status": {"$in": list(ACTIVE_QUOTA_STATUSES)},
                     "operations_publication.document_id": {"$exists": True}}
    current_version = {"$filter": {"input": {"$ifNull": ["$document_history", []]}, "as": "version",
                                   "cond": {"$eq": ["$$version.id", "$operations_publication.document_id"]}}}
    async for event in db.mice_events.aggregate([
        {"$match": release_query},
        {"$sort": {"operations_publication.issued_at": -1}},
        {"$project": {"_id": 0, "id": 1, "operations_publication": 1, "document_history": current_version}},
    ]):
        document = published_document(event)
        if document:
            publications.append({
                "event_id": event["id"], **event["operations_publication"],
                "order": operational_snapshot(document["snapshot"]),
            })
    return {"orders": visible_orders, "count": len(visible_orders), "publications": publications}


# ── F&B order lifecycle transition (kitchen ack → complete) ─────
# Allowed forward transitions: sent → acknowledged → completed.
# No transition is permitted out of a terminal (`completed`) state and a
# stage may not be skipped (e.g. sent → completed is rejected).
_FNB_ORDER_TRANSITIONS: dict[str, str] = {
    "sent": "acknowledged",
    "acknowledged": "completed",
    "cancel_requested": "cancelled",
}


class FnbOrderTransitionRequest(BaseModel):
    """Move an F&B production order to the next lifecycle stage.

    `status` is the target stage; it must be the immediate successor of the
    order's current stage (`sent` → `acknowledged` → `completed`)."""

    status: str
    note: str | None = None


@router.post("/events/{event_id}/fnb-orders/{order_id}/transition")
async def transition_fnb_order(
    event_id: str,
    order_id: str,
    body: FnbOrderTransitionRequest,
    current_user: User = Depends(get_current_user),
) -> dict:
    """Advance an F&B production order along its lifecycle so kitchen/banquet
    staff can acknowledge a received order and then close it out.

    Lifecycle: ``sent`` → ``acknowledged`` → ``completed``.

    Guards:
      - Tenant-scoped 404 when the event/order belongs to another tenant.
      - RBAC: authorized MICE managers or staff assigned a kitchen task on the event.
      - Status guard: only the immediate successor stage is accepted; any
        other target (skip-ahead, backward, or out of a terminal state) is
        rejected 409.
    """
    db = get_system_db()
    tenant_id = current_user.tenant_id

    event = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    if not _can_work_kitchen_order(current_user, event):
        raise HTTPException(403, "Bu etkinlikte mutfak üretim emrini işleme yetkiniz yok.")

    order = await db.mice_fnb_orders.find_one({"id": order_id, "event_id": event_id, "tenant_id": tenant_id}, {"_id": 0})
    if not order:
        raise HTTPException(404, "F&B siparişi bulunamadı")

    current = order.get("status", "sent")
    target = body.status
    expected = _FNB_ORDER_TRANSITIONS.get(current)
    if expected is None:
        raise HTTPException(
            409,
            f"'{current}' durumundaki bir F&B siparişi için geçiş yapılamaz.",
        )
    if target != expected:
        raise HTTPException(
            409,
            f"Geçersiz durum geçişi: '{current}' → '{target}'. İzin verilen sonraki durum: '{expected}'.",
        )
    if target != "cancelled" and (event.get("status") == "cancelled" or (order.get("event_fingerprint") and order["event_fingerprint"] != _fnb_fingerprint(event))):
        raise HTTPException(409, "Etkinlik iptal edilmiş veya üretim bilgileri değişmiş; önce eski siparişi iptal edip yeni sürümü gönderin")

    now_iso = datetime.now(UTC).isoformat()
    set_fields: dict[str, Any] = {"status": target}
    if target == "acknowledged":
        set_fields["acknowledged_at"] = now_iso
        set_fields["acknowledged_by"] = current_user.username
    elif target == "completed":
        set_fields["completed_at"] = now_iso
        set_fields["completed_by"] = current_user.username
    elif target == "cancelled":
        set_fields["cancelled_at"] = now_iso
        set_fields["cancelled_by"] = current_user.username
    if body.note is not None:
        set_fields[f"{target}_note"] = body.note

    async def transition_locked(session):
        fresh = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id}, session=session)
        if not fresh:
            raise HTTPException(404, "Etkinlik bulunamadı")
        if not _can_work_kitchen_order(current_user, fresh):
            raise HTTPException(403, "Bu etkinlikte mutfak üretim emrini işleme yetkiniz yok.")
        if target != "cancelled" and (fresh.get("status") == "cancelled" or (order.get("event_fingerprint") and order["event_fingerprint"] != _fnb_fingerprint(fresh))):
            raise HTTPException(409, "Etkinlik üretim bilgileri değişti; önce eski emri iptal edin")
        await db.mice_events.update_one({"id": event_id, "tenant_id": tenant_id}, {"$set": {"last_kitchen_action_at": now_iso}}, session=session)
        result = await db.mice_fnb_orders.update_one({"id": order_id, "tenant_id": tenant_id, "status": current}, {"$set": set_fields}, session=session)
        if not result.matched_count:
            raise HTTPException(409, "Mutfak siparişi başka bir kullanıcı tarafından değiştirildi; yenileyin")
    try:
        await with_resource_locks(client=db.client, db=db, tenant_id=tenant_id, locks_collection="mice_locks", resources=[("dispatch", event_id)], callback=transition_locked)
    except Exception as exc:
        if is_replica_set_unavailable(exc):
            raise HTTPException(503, "Mutfak geçişi atomik garanti için Mongo replica set gerektiriyor") from exc
        raise

    updated = await db.mice_fnb_orders.find_one({"id": order_id, "tenant_id": tenant_id}, {"_id": 0})
    await log_audit_event(
        tenant_id=tenant_id,
        user_id=current_user.username,
        action="fnb_order_transition",
        entity_type="mice_event",
        entity_id=event_id,
        details=(f"F&B siparişi durumu güncellendi: {order_id} {current} → {target}"),
        before_value={"status": current},
        after_value={"status": target},
        db=db,
    )
    return updated


class FnbCancelIn(MiceInput):
    reason: str = Field(min_length=10, max_length=1000)


@router.post("/events/{event_id}/fnb-orders/{order_id}/cancel")
async def request_fnb_cancellation(event_id: str, order_id: str, body: FnbCancelIn, current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_sales"))):
    require_mice_ops(current_user)
    db = get_system_db()
    order = await db.mice_fnb_orders.find_one({"tenant_id": current_user.tenant_id, "event_id": event_id, "id": order_id}, {"_id": 0})
    if not order:
        raise HTTPException(404, "Sipariş bulunamadı")
    if order["status"] in {"cancel_requested", "cancelled"}:
        return {"ok": True, "already_requested": True}
    if order["status"] not in {"sent", "acknowledged"}:
        raise HTTPException(409, "Tamamlanan üretim iptal edilemez; gerçekleşen maliyet kaydıyla düzeltin")
    result = await db.mice_fnb_orders.update_one({"id": order_id, "tenant_id": current_user.tenant_id, "status": order["status"]},
        {"$set": {"status": "cancel_requested", "cancel_reason": body.reason, "cancel_requested_at": datetime.now(UTC).isoformat(), "cancel_requested_by": current_user.username}})
    if not result.matched_count:
        raise HTTPException(409, "Sipariş değişti; yenileyin")
    await log_audit_event(tenant_id=current_user.tenant_id, user_id=current_user.username, action="fnb.cancel_request", entity_type="mice_event", entity_id=event_id, details=body.reason, db=db)
    return {"ok": True, "notice": "İptal talebi mutfak panosunda; mutfak onaylayana kadar iptal tamamlanmadı"}


class OperationTaskIn(MiceInput):
    title: str = Field(min_length=1, max_length=200)
    department: str = Field(pattern="^(banquet|kitchen|av|housekeeping|security|other)$")
    owner_name: str = Field(min_length=1, max_length=200)
    owner_user_id: str | None = None
    due_at: datetime | None = None
    notes: str = Field("", max_length=1000)
    kind: str = Field("task", pattern="^(task|equipment)$")
    inventory_id: str | None = None
    quantity: float = Field(1, gt=0)
    client_request_id: str = Field(min_length=8, max_length=100)


class OperationTaskTransitionIn(MiceInput):
    status: str = Field(pattern="^(acknowledged|completed|cancelled)$")
    reason: str = Field("", max_length=1000)


@router.get("/events/{event_id}/tasks", dependencies=[Depends(require_feature("mice", "banquet_operations"))])
async def list_operation_tasks(event_id: str, current_user: User = Depends(get_current_user)):
    event = await get_system_db().mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    manager = can_manage_operations(current_user)
    assignees = await get_system_db().users.find({"tenant_id": current_user.tenant_id, "is_active": {"$ne": False}, "role": {"$nin": ["guest", "agency_admin", "agency_agent"]}}, {"_id": 0, "id": 1, "name": 1}).to_list(None) if manager else []
    return {"tasks": [{**t, "can_transition": True} for t in event.get("operations_tasks") or [] if can_work_task(current_user, t)], "event_status": event["status"], "can_create": manager, "assignees": assignees,
            "equipment": [{"id": r["inventory_id"], "name": r["name"], "quantity": r.get("quantity", 0)} for r in event.get("resources", []) if r.get("inventory_id")],
            "notice": "Ekipman teslimi/iadesi işlem kaydıdır; rezerve stok miktarını veya kasa bakiyesini değiştirmez."}


@router.post("/events/{event_id}/tasks", dependencies=[Depends(require_feature("mice", "banquet_operations"))])
async def create_operation_task(event_id: str, body: OperationTaskIn, current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_sales"))):
    require_mice_ops(current_user)
    db = get_system_db()
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(404, "Etkinlik bulunamadı")
    if body.owner_user_id:
        assigned_user = await db.users.find_one({"tenant_id": current_user.tenant_id, "id": body.owner_user_id, "is_active": {"$ne": False}, "role": {"$nin": ["guest", "agency_admin", "agency_agent"]}})
        if not assigned_user:
            raise HTTPException(422, "Sorumlu kullanıcı bu tesiste aktif personel olmalıdır")
    tasks = event.get("operations_tasks") or []
    existing = next((t for t in tasks if t.get("client_request_id") == body.client_request_id), None)
    if existing:
        if any(existing.get(k) != v for k, v in body.model_dump(mode="json").items()):
            raise HTTPException(409, "Bu görev isteği daha önce kaydedildi; listeyi yenileyin ve farklı görev için yeni form açın")
        return existing
    if event["status"] in {"cancelled", "completed"} or len(tasks) >= 100:
        raise HTTPException(409, "Kapanmış etkinliğe veya 100 görevden fazla görev eklenemez")
    if body.kind == "equipment":
        reserved = sum((money(r.get("quantity")) for r in event.get("resources", []) if r.get("inventory_id") == body.inventory_id and body.inventory_id), Decimal(0))
        assigned = sum((money(t["quantity"]) for t in tasks if t.get("inventory_id") == body.inventory_id and t.get("kind") == "equipment" and t["status"] != "cancelled"), Decimal(0))
        if not body.inventory_id or reserved < assigned + money(body.quantity):
            raise HTTPException(409, "Teslim planı etkinliğe ayrılan ekipman miktarını aşamaz")
    task = {**body.model_dump(mode="json"), "id": str(uuid.uuid4()), "status": "pending", "created_at": datetime.now(UTC).isoformat(), "created_by": current_user.username}
    async def save_task(session):
        result = await db.mice_events.update_one({"id": event_id, "tenant_id": current_user.tenant_id, "updated_at": event.get("updated_at"), "operations_tasks": event.get("operations_tasks")},
            {"$push": {"operations_tasks": task}, "$set": {"updated_at": task["created_at"]}}, session=session)
        if not result.matched_count:
            raise HTTPException(409, "Etkinlik veya görev listesi değişti; yenileyin")
        await task_notice(db, current_user.tenant_id, event_id, task, "assigned", session)
        return task
    await _catalog_lock(db, current_user.tenant_id, "event", event_id, save_task)
    await log_audit_event(tenant_id=current_user.tenant_id, user_id=current_user.username, action="mice.task.create", entity_type="mice_event", entity_id=event_id, details=body.title, after_value=task, db=db)
    return task


@router.post("/events/{event_id}/tasks/{task_id}/transition", dependencies=[Depends(require_feature("mice", "banquet_operations"))])
async def transition_operation_task(event_id: str, task_id: str, body: OperationTaskTransitionIn, current_user: User = Depends(get_current_user)):
    db = get_system_db()
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    tasks = (event or {}).get("operations_tasks") or []
    idx = next((i for i, t in enumerate(tasks) if t["id"] == task_id), None)
    if idx is None:
        raise HTTPException(404, "Görev bulunamadı")
    task = tasks[idx]
    if not can_work_task(current_user, task):
        raise HTTPException(403, "Bu görev size veya yetkili departmanınıza atanmamış")
    if task["kind"] == "equipment" and body.status in {"acknowledged", "completed"}:
        request_id = f"legacy-{task_id}-{body.status}"
        prior = next((row for row in (task.get("handovers") or []) if row.get("request_id") == request_id), None)
        # Full delivery/return completes the remaining quantity, not the whole
        # original plan after a partial movement. Reuse the original amount on
        # retries so the handover's idempotency comparison remains stable.
        delivered = money(task.get("delivered_quantity", task["quantity"] if task["status"] == "acknowledged" and not task.get("handovers") else 0))
        returned = money(task.get("returned_quantity", 0))
        quantity = money(prior["quantity"]) if prior else (
            money(task["quantity"]) - delivered if body.status == "acknowledged" else delivered - returned)
        if quantity <= 0:
            if task["status"] == body.status:
                return {"ok": True, "unchanged": True}
            raise HTTPException(409, "Teslim veya iade edilecek kalan ekipman yok")
        return await record_equipment_handover(event_id, task_id, EquipmentHandoverIn(
            action="deliver" if body.status == "acknowledged" else "return", quantity=float(quantity),
            request_id=request_id), current_user)
    if task["status"] == body.status:
        return {"ok": True, "unchanged": True}
    allowed = {"pending": {"acknowledged", "cancelled"}, "acknowledged": {"completed", "cancelled"}}
    if body.status not in allowed.get(task["status"], set()):
        raise HTTPException(409, "Görev adımı atlanamaz veya kapanmış görev yeniden açılamaz")
    if body.status == "cancelled" and len(body.reason.strip()) < 10:
        raise HTTPException(422, "İptal için en az 10 karakter gerekçe girin")
    if task["kind"] == "equipment" and task["status"] == "acknowledged" and body.status == "cancelled":
        raise HTTPException(409, "Teslim edilen ekipman iptal edilemez; iade alındı işlemini kullanın")
    if event["status"] == "cancelled" and body.status != "cancelled" and not (task["kind"] == "equipment" and body.status == "completed"):
        raise HTTPException(409, "İptal edilen etkinlikte yalnız iptal veya teslim edilmiş ekipmanın iadesi kaydedilebilir")
    now = datetime.now(UTC).isoformat()
    updated = {**task, "status": body.status, f"{body.status}_at": now, f"{body.status}_by": current_user.username, f"{body.status}_note": body.reason}
    result = await db.mice_events.update_one({"id": event_id, "tenant_id": current_user.tenant_id, "updated_at": event.get("updated_at"), f"operations_tasks.{idx}": task},
        {"$set": {f"operations_tasks.{idx}": updated, "updated_at": now}})
    if not result.matched_count:
        raise HTTPException(409, "Görev başka kullanıcı tarafından değiştirildi; yenileyin")
    await log_audit_event(tenant_id=current_user.tenant_id, user_id=current_user.username, action="mice.task.transition", entity_type="mice_event", entity_id=event_id, details=f"{task['title']}: {task['status']} → {body.status}", db=db)
    return {"ok": True, "task": updated}


class EquipmentHandoverIn(MiceInput):
    action: str = Field(pattern="^(deliver|return)$")
    quantity: float = Field(gt=0)
    request_id: str = Field(min_length=8, max_length=150)


@router.post("/events/{event_id}/tasks/{task_id}/handover", dependencies=[Depends(require_feature("mice", "banquet_operations"))])
async def record_equipment_handover(event_id: str, task_id: str, body: EquipmentHandoverIn, current_user: User = Depends(get_current_user)):
    db, tid = get_system_db(), current_user.tenant_id
    async def apply(session):
        event = await db.mice_events.find_one({"id": event_id, "tenant_id": tid}, session=session)
        tasks = (event or {}).get("operations_tasks") or []
        index = next((i for i, t in enumerate(tasks) if t["id"] == task_id), None)
        if index is None:
            raise HTTPException(404, "Görev bulunamadı")
        task = tasks[index]
        if not can_work_task(current_user, task):
            raise HTTPException(403, "Bu ekipman görevi için yetkiniz yok")
        if task["kind"] != "equipment":
            raise HTTPException(422, "Bu görev ekipman teslimi değil")
        history = task.get("handovers") or []
        replay = next((h for h in history if h["request_id"] == body.request_id), None)
        if replay:
            if replay["action"] != body.action or replay["quantity"] != body.quantity:
                raise HTTPException(409, "Teslim istek anahtarı farklı işlemle kullanılamaz")
            return {"ok": True, "task": task, "replayed": True}
        if task["status"] in {"cancelled", "completed"} or len(history) >= 100:
            raise HTTPException(409, "Kapanmış veya 100 hareket içeren teslim planı değiştirilemez")
        delivered = money(task.get("delivered_quantity", task["quantity"] if task["status"] == "acknowledged" and not history else 0))
        returned = money(task.get("returned_quantity", 0))
        quantity = money(body.quantity)
        if body.action == "deliver":
            if event["status"] in {"cancelled", "completed"} or delivered + quantity > money(task["quantity"]):
                raise HTTPException(409, "Teslim kalan plan miktarını aşamaz veya kapanmış etkinliğe yapılamaz")
            delivered += quantity
        else:
            if returned + quantity > delivered:
                raise HTTPException(409, "İade eldeki teslim edilmiş miktarı aşamaz")
            returned += quantity
        now = datetime.now(UTC).isoformat()
        movement = {**body.model_dump(), "at": now, "by": current_user.username}
        task = {**task, "delivered_quantity": float(delivered), "returned_quantity": float(returned), "handovers": [*history, movement],
                "status": "completed" if returned == delivered == money(task["quantity"]) else "acknowledged"}
        if task["status"] == "completed":
            task.update(completed_at=now, completed_by=current_user.username)
        await db.mice_events.update_one({"id": event_id, "tenant_id": tid}, {"$set": {f"operations_tasks.{index}": task, "updated_at": now}}, session=session)
        await task_notice(db, tid, event_id, task, body.request_id, session, message=f"{task['department']} · {'Teslim edildi' if body.action == 'deliver' else 'İade alındı'}: {body.quantity:g}")
        return {"ok": True, "task": task, "replayed": False}
    return await _catalog_lock(db, tid, "event", event_id, apply)


# ── Daily operations sheet (banquet team daily ops) ─────────────
@router.get("/ops-sheet")
async def ops_sheet(
    date: str | None = Query(None, description="YYYY-MM-DD (default: today)"),
    current_user: User = Depends(get_current_user),
) -> dict:
    """All events whose date range covers *date*, with each space booking,
    setup style, pax, owner, and condensed agenda — printable per-day
    banquet team operations sheet."""
    # Tur 3: default — today when omitted
    if not date:
        from datetime import date as _d

        date = _d.today().isoformat()
    try:
        day_start = datetime.fromisoformat(date)
        if len(date) != 10:
            raise ValueError("date only")
    except ValueError:
        raise HTTPException(422, "Geçerli operasyon tarihi girin") from None
    db = get_system_db()
    first_day = (day_start - timedelta(days=1)).date().isoformat()
    last_day = (day_start + timedelta(days=1)).date().isoformat()
    q = {
        "tenant_id": current_user.tenant_id,
        "$or": [
            {"status": {"$in": ["definite", "confirmed", "completed"]}, "operations_publication": {"$exists": False},
             "start_date": {"$lte": last_day}, "end_date": {"$gte": first_day}},
            {"status": {"$in": ["tentative", "definite", "confirmed", "completed"]},
             "operations_publication.start_date": {"$lte": last_day}, "operations_publication.end_date": {"$gte": first_day}},
        ],
    }
    _l = await db.mice_spaces.find({"tenant_id": current_user.tenant_id}).to_list(length=None)
    spaces_by_id = {s["id"]: s for s in _l}
    rows = []
    async for ev in db.mice_events.find(q, {"_id": 0}):
        publication = ev.get("operations_publication") or {}
        saved = published_document(ev)
        snapshot = saved["snapshot"] if saved else {}
        info = snapshot.get("event", ev)
        timezone = info.get("timezone")
        start = day_start.replace(tzinfo=ZoneInfo(timezone)) if timezone else day_start
        end = start + timedelta(days=1)
        for sb in snapshot.get("spaces", ev.get("space_bookings", [])):
            if not overlaps(sb, {"starts_at": start, "ends_at": end}):
                continue
            space_id = sb.get("space_id")
            sp = spaces_by_id.get(space_id, {})
            rows.append(
                {
                    "event_id": ev["id"],
                    "event_name": info.get("name"),
                    "client_name": info.get("client_name"),
                    "organizer_user": info.get("organizer_user"),
                    "space_name": sb.get("space_name") or sp.get("name", "—"),
                    "starts_at": sb["starts_at"],
                    "ends_at": sb["ends_at"],
                    "setup_style": sb.get("setup_style"),
                    "expected_pax": sb.get("expected_pax"),
                    "setup_minutes": sb.get("setup_minutes", 0),
                    "teardown_minutes": sb.get("teardown_minutes", 0),
                    "agenda_summary": [{"starts_at": a["starts_at"], "title": a["title"], "kind": a.get("kind")} for a in (snapshot.get("agenda", ev.get("agenda")) or []) if str(a.get("starts_at", "")).startswith(date)],
                    "document_number": publication.get("number"),
                    "document_id": publication.get("document_id"),
                    "draft_pending": bool(publication.get("stale")),
                    "resources": [{k: r.get(k) for k in ("name", "quantity", "unit")} for r in snapshot.get("resources", [])
                                  if not r.get("space_id") or r["space_id"] == space_id],
                }
            )
    rows.sort(key=lambda r: (r["starts_at"], r["space_name"]))
    return {"date": date, "rows": rows, "count": len(rows)}


# ── BEO Client Signature Portal ──────────────────────────────────────


class SignatureRequestIn(MiceInput):
    client_email: str
    expires_in_days: int = Field(7, ge=1, le=90)


class SignatureSubmitIn(MiceInput):
    token: str = Field(..., min_length=1)
    signature_name: str = Field(..., min_length=1, max_length=200)
    signature_data: str = Field(..., min_length=1, max_length=100000)
    ip_address: str | None = Field(None, max_length=60)
    user_agent: str | None = Field(None, max_length=500)


@router.post("/events/{event_id}/signature/request", dependencies=[Depends(require_feature("mice", "banquet_operations"))])
async def create_beo_signature_request(
    event_id: str,
    payload: SignatureRequestIn,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    require_mice_ops(current_user)
    db = get_system_db()
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(status_code=404, detail="Etkinlik bulunamadı")

    if event.get("status") not in {"tentative", "definite", "confirmed"} or event.get("signature"):
        raise HTTPException(409, "Bu etkinlik için yeni müşteri onayı istenemez")
    if "@" not in payload.client_email or len(payload.client_email) > 254:
        raise HTTPException(422, "Geçerli müşteri e-postası girin")

    # Generate JWT token containing the details
    exp = datetime.now(UTC) + timedelta(days=payload.expires_in_days)
    claims = {"purpose": "beo_approval", "jti": str(uuid.uuid4()), "event_id": event_id, "tenant_id": current_user.tenant_id, "client_email": payload.client_email.strip().lower(), "exp": exp}
    token = jwt.encode(claims, JWT_SECRET, algorithm=JWT_ALGORITHM)

    # Store token in event for verification/revocation
    await _store_document(event, current_user, "Müşteri onayı için düzenlendi", claims["jti"], {
        "signature_request": {"client_email": payload.client_email.strip().lower(), "expires_at": exp.isoformat(), "token": token, "created_at": datetime.now(UTC).isoformat()}
    })

    return {"token": token, "signature_url": f"/public/mice/beo?token={token}"}


@router.get("/public/beo/verify")
async def verify_public_beo(token: str):
    try:
        claims = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=400, detail="İmza süresi dolmuş")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=400, detail="Geçersiz imza anahtarı")

    event_id = claims.get("event_id")
    tenant_id = claims.get("tenant_id")

    db = get_system_db()
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id}, {"_id": 0})
    if not event:
        raise HTTPException(status_code=404, detail="Etkinlik bulunamadı")

    req = event.get("signature_request") or {}
    if req.get("token") != token:
        raise HTTPException(status_code=400, detail="Geçersiz veya iptal edilmiş imza talebi")

    if req.get("document_id"):
        document = next((d for d in event.get("document_history", []) if d["id"] == req["document_id"]), None)
        if not document or event.get("active_document_id") != req["document_id"]:
            raise HTTPException(400, "Belge sürümü artık geçerli değil; yeni bağlantı isteyin")
        return {**document["snapshot"], "event": {**document["snapshot"]["event"], "status": event["status"]},
                "signed": bool(event.get("signature")), "signature": {k: v for k, v in (event.get("signature") or {}).items() if k in {"name", "signed_at", "document_id"}}}

    spaces_by_id = {s["id"]: s async for s in db.mice_spaces.find({"tenant_id": tenant_id})}
    space_lines = []
    for sb in event.get("space_bookings", []):
        sp = spaces_by_id.get(sb["space_id"], {})
        space_lines.append(
            {
                "space_name": sp.get("name", "—"),
                "starts_at": sb["starts_at"],
                "ends_at": sb["ends_at"],
                "setup_style": sb.get("setup_style"),
                "expected_pax": sb.get("expected_pax"),
            }
        )

    return {
        "event": {
            k: event[k]
            for k in (
                "id",
                "name",
                "client_name",
                "client_email",
                "client_phone",
                "client_account_id",
                "client_contact_id",
                "organizer_user",
                "event_type",
                "status",
                "expected_pax",
                "start_date",
                "end_date",
                "notes",
                "totals",
                "currency",
            )
            if k in event
        },
        "spaces": space_lines,
        "resources": event.get("resources", []),
        "agenda": event.get("agenda", []),
        "payment_schedule": event.get("payment_schedule", []),
        "technical_requirements": event.get("technical_requirements") or None,
        "staff_assignments": event.get("staff_assignments") or [],
        "signed": bool(event.get("signature")),
        "signature": event.get("signature"),
    }


@router.post("/public/beo/sign")
async def sign_public_beo(payload: SignatureSubmitIn, request: Request = None):
    try:
        claims = jwt.decode(payload.token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=400, detail="İmza süresi dolmuş")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=400, detail="Geçersiz imza anahtarı")

    event_id = claims.get("event_id")
    tenant_id = claims.get("tenant_id")

    db = get_system_db()
    event = await db.mice_events.find_one({"id": event_id, "tenant_id": tenant_id})
    if not event:
        raise HTTPException(status_code=404, detail="Etkinlik bulunamadı")

    req = event.get("signature_request") or {}
    if req.get("token") != payload.token:
        raise HTTPException(status_code=400, detail="Geçersiz veya iptal edilmiş imza talebi")

    if req.get("document_id") and req["document_id"] != event.get("active_document_id"):
        raise HTTPException(409, "Belge değişti; yeni onay bağlantısı isteyin")
    if event.get("status") == "confirmed" and event.get("signature"):
        return {"success": True, "already_signed": True}

    cur_status = event.get("status", "lead")
    if cur_status not in ("tentative", "definite", "confirmed"):
        raise HTTPException(status_code=409, detail=f"BEO imzalanamaz. Mevcut durum: {cur_status}")

    bookings = event.get("space_bookings", [])
    resources = event.get("resources", [])
    space_ids = [b["space_id"] for b in bookings if b.get("space_id")]
    inv_ids = [r["inventory_id"] for r in resources if r.get("inventory_id")]

    update = {
        "status": "confirmed",
        "updated_at": datetime.now(UTC).isoformat(),
        "confirmed_at": datetime.now(UTC).isoformat(),
        "signature": {
            "document_id": req.get("document_id"),
            "name": payload.signature_name.strip(),
            "signed_at": datetime.now(UTC).isoformat(),
            "ip_address": request.client.host if request and request.client else None,
            "user_agent": request.headers.get("user-agent", "")[:500] if request else None,
            "signature_data": payload.signature_data.strip(),
        },
    }

    async def _do_status(session) -> None:
        conflict = await _check_space_conflict(tenant_id, bookings, exclude_event_id=event_id, session=session)
        if conflict:
            raise HTTPException(409, conflict)
        inv_err = await _check_resource_inventory_conflict(tenant_id, resources, bookings, exclude_event_id=event_id, session=session)
        if inv_err:
            raise HTTPException(409, inv_err)
        result = await db.mice_events.update_one(
            {"id": event_id, "tenant_id": tenant_id, "status": cur_status, "updated_at": event.get("updated_at"), "signature_request.token": payload.token},
            {"$set": update}, session=session,
        )
        if not result.matched_count:
            raise HTTPException(409, "Etkinlik veya onay bağlantısı değişti; yeni bağlantı isteyin")

    try:
        await with_resource_locks(
            client=db.client,
            db=db,
            tenant_id=tenant_id,
            locks_collection="mice_locks",
            resources=_event_lock_resources(space_ids, inv_ids),
            callback=_do_status,
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        if not is_replica_set_unavailable(exc):
            raise
        if not standalone_fallback_allowed():
            raise HTTPException(
                status_code=503,
                detail="Etkinlik servisi şu anda atomik garanti sağlayamıyor.",
            )
        # fallback
        conflict = await _check_space_conflict(tenant_id, bookings, exclude_event_id=event_id)
        if conflict:
            raise HTTPException(409, conflict)
        inv_err = await _check_resource_inventory_conflict(tenant_id, resources, bookings, exclude_event_id=event_id)
        if inv_err:
            raise HTTPException(409, inv_err)
        await _do_status(None)

    # Log audit event
    await log_audit_event(
        tenant_id=tenant_id, user_id="client_portal", action="beo.sign", entity_type="mice_event", entity_id=event_id, details=f"BEO signed by client: {payload.signature_name}", severity="info", db=db
    )

    return {"success": True}


# ─────────────────────────────────────────────────────────────────────
# MICE / BEO -> Folio İşleme
# ─────────────────────────────────────────────────────────────────────
class BeoGLPostIn(MiceInput):
    exchange_rate: float | None = Field(
        None,
        gt=0,
        description="Etkinlik para biriminden TRY yevmiye tutarına dönüşüm kuru",
    )


@router.post("/events/{event_id}/post-to-folio")
async def post_beo_to_folio(
    event_id: str,
    payload: BeoGLPostIn | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    """Post a confirmed BEO using its server-owned total."""
    require_finance(current_user)
    db = get_system_db()
    tenant_id = current_user.tenant_id
    event_doc = await db.mice_events.find_one(
        {"id": event_id, "tenant_id": tenant_id},
        {"_id": 0},
    )
    if not event_doc:
        raise HTTPException(status_code=404, detail="Etkinlik bulunamadı")
    if event_doc.get("finance_pending"):
        raise HTTPException(409, "Önce bekleyen tahsilat/iade işlemini tamamlayın")
    if event_doc.get("status") not in {"definite", "confirmed", "completed"}:
        raise HTTPException(status_code=409, detail="Yalnız kesinleşmiş etkinlik muhasebeleştirilebilir")
    amount = round(float((event_doc.get("totals") or {}).get("grand_total", 0) or 0), 2)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Muhasebeleştirilecek etkinlik tutarı bulunamadı")
    if event_doc.get("reservation_id") or event_doc.get("group_block_id"):
        raise HTTPException(409, "Rezervasyon bağlantılı etkinlik tamamlanınca folyoya aktarılır; mükerrer gelir oluşturmamak için doğrudan yevmiye yazılamaz")
    if event_doc.get("gl_journal_entry_id"):
        return {"status": "success", "already_posted": True, "journal_entry_id": event_doc["gl_journal_entry_id"],
                "currency": event_doc.get("gl_currency"), "foreign_amount": event_doc.get("gl_foreign_amount"),
                "exchange_rate": event_doc.get("gl_exchange_rate"), "base_amount_try": event_doc.get("gl_base_amount")}
    tenant_currency = await _tenant_currency_code(tenant_id)
    event_currency = _normalize_currency(event_doc.get("currency"), tenant_currency)
    exchange_rate = payload.exchange_rate if payload else None
    if event_currency in {"TRY", "TRL"}:
        base_amount = amount
        foreign_fields: dict[str, Any] = {}
    else:
        if exchange_rate is None:
            raise HTTPException(
                status_code=409,
                detail=f"{event_currency} etkinlik için TRY muhasebe kuru zorunludur",
            )
        base_amount = rounded(money(amount) * money(exchange_rate))
        foreign_fields = {
            "currency": event_currency,
            "foreign_amount": amount,
            "exchange_rate": exchange_rate,
        }
    tax_value = (event_doc.get("totals") or {}).get("tax_total")
    if tax_value is None:
        raise HTTPException(409, "Muhasebe aktarımından önce etkinliğin vergi dökümünü tanımlayın; boş vergi sıfır sayılmaz")
    try:
        tax = money(tax_value)
        if tax > money(amount):
            raise ValueError("Vergi toplam tutarı aşamaz")
    except (ValueError, ArithmeticError, TypeError) as exc:
        raise HTTPException(409, "Etkinliğin vergi dökümü geçersiz; muhasebe aktarımından önce düzeltin") from exc
    rate = money(exchange_rate) if foreign_fields else Decimal(1)
    base_tax = rounded(tax * rate)
    revenue = rounded(money(base_amount) - money(base_tax))
    revenue_foreign = {**foreign_fields, "foreign_amount": rounded(money(amount) - tax)} if foreign_fields else {}
    credit_lines = [{"account_code": "600", "credit": revenue, "memo": "Etkinlik net geliri ve servis", **revenue_foreign}] if revenue else []
    if tax:
        credit_lines.append({"account_code": "391", "credit": base_tax, "memo": "Etkinlik vergi tutarı", **({**foreign_fields, "foreign_amount": float(tax)} if foreign_fields else {})})
    if event_doc.get("gl_posting_state") == "pending":
        if event_doc.get("gl_posting_exchange_rate") != exchange_rate:
            raise HTTPException(409, "Önceki muhasebe denemesini aynı kurla tamamlayın")
    elif not event_doc.get("gl_journal_entry_id"):
        claim = await db.mice_events.update_one(
            {"id": event_id, "tenant_id": tenant_id, "updated_at": event_doc.get("updated_at"), "status": event_doc["status"]},
            {"$set": {"gl_posting_state": "pending", "gl_posting_exchange_rate": exchange_rate, "updated_at": datetime.now(UTC).isoformat()}},
        )
        if not claim.matched_count:
            raise HTTPException(409, "Etkinlik değişti; muhasebe aktarımından önce yenileyin")
    try:
        entry = await post_journal_entry(
            db,
            tenant_id,
            date=(event_doc.get("end_date") or datetime.now(UTC).isoformat())[:10],
            memo=f"BEO muhasebeleştirme ({event_id})",
            lines=[
                {"account_code": "120", "debit": base_amount, "memo": "Etkinlik alacağı", **foreign_fields},
                *credit_lines,
            ],
            source="mice",
            source_ref=event_id,
            actor=str(getattr(current_user, "id", None) or "system"),
            idempotency_key=f"mice-event:{event_id}",
        )
    except GLPostingError as exc:
        await db.mice_events.update_one({"id": event_id, "tenant_id": tenant_id, "gl_posting_state": "pending"}, {"$unset": {"gl_posting_state": "", "gl_posting_exchange_rate": ""}})
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await db.mice_events.update_one(
        {"id": event_id, "tenant_id": tenant_id},
        {
            "$set": {
                "gl_journal_entry_id": entry["id"],
                "gl_posting_state": "posted",
                "gl_posted_at": datetime.now(UTC).isoformat(),
                "gl_currency": event_currency,
                "gl_foreign_amount": amount if foreign_fields else None,
                "gl_exchange_rate": exchange_rate,
                "gl_base_amount": base_amount,
            }
        },
    )
    return {
        "status": "success",
        "journal_entry_id": entry["id"],
        "currency": event_currency,
        "foreign_amount": amount if foreign_fields else None,
        "exchange_rate": exchange_rate,
        "base_amount_try": base_amount,
    }


from routers.mice_consumption import router as consumption_router  # noqa: E402
from routers.mice_documents import router as documents_router  # noqa: E402
from routers.mice_finance import router as finance_router  # noqa: E402
from routers.mice_seating import router as seating_router  # noqa: E402

router.include_router(finance_router)
router.include_router(documents_router)
router.include_router(consumption_router)
router.include_router(seating_router)
