"""
Unified Rate Manager Router — Tek Noktadan Fiyat, Musaitlik, Kontenjan Yonetimi
================================================================================
Otelde aktif olan kanal saglayiciyi (HotelRunner veya Exely) otomatik tespit eder.
Guncelleme yapildiginda:
  1. PMS veritabanina kaydeder
  2. Aktif kanal saglayiciya push eder
  3. Secilen acentelere fiyat/musaitlik iletir

Endpoints:
  GET  /detect-provider          — Aktif saglayiciyi tespit et
  GET  /grid                     — Takvim grid (aktif saglayicidan)
  GET  /room-types               — Oda tipleri ve fiyat planlari
  POST /bulk-grid-update         — Toplu guncelle + kanal push + acente push
  GET  /agencies                 — Fiyat iletilecek acenteleri listele
  GET  /agency-rates             — Acente bazli ozel fiyatlari getir
  POST /agency-rates             — Acente bazli ozel fiyat tanimla
  DELETE /agency-rates/{agency_id} — Acente ozel fiyatini sil
  GET  /push-providers           — Push saglayici durumu
  GET  /pricing-settings         — Fiyatlandirma tipi ayarlari
  PUT  /pricing-settings         — Fiyatlandirma tipi guncelle
  GET  /holidays                 — Tatil donemleri
  GET  /stop-sale-summary        — Stop sale ozet
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictInt
from pymongo import UpdateOne

from core.audit import log_audit_event
from core.database import db
from core.entitlement import require_tenant_module
from core.occupancy_pricing import (
    OccupancyPricingError,
    calculate_occupancy_quote,
    normalize_occupancy_rule,
)
from core.security import get_current_user
from core.tenant_currency import get_tenant_currency
from core.tenant_db import get_system_db
from domains.channel_manager.calendar_inventory import (
    booking_room_type as _grid_booking_room_type,
)
from domains.channel_manager.calendar_inventory import (
    build_sold_count_index as _build_sold_count_index,
)
from domains.channel_manager.calendar_inventory import calendar_remaining_availability, lock_adjusted_capacities
from domains.channel_manager.calendar_inventory import (
    get_active_bookings as _calendar_active_bookings,
)
from domains.channel_manager.calendar_inventory import (
    get_room_counts as _calendar_room_counts,
)
from domains.channel_manager.providers.exely.batch_policy import plan_rate_envelopes, price_upload_allowed, single_envelope_error
from domains.channel_manager.providers.exely.production_safety import (
    ari_write_block_reason as exely_ari_write_block_reason,
)
from domains.channel_manager.providers.exely.rate_placements import compile_guest_prices, normalize_placements, validate_guest_prices, validate_placement_inventory
from domains.channel_manager.providers.exely.security import exely_connection_projection
from domains.channel_manager.providers.hotelrunner.production_safety import (
    ari_write_block_reason as hotelrunner_ari_write_block_reason,
)
from models.schemas import User
from modules.pms_core.role_permission_service import require_op  # v96 DW
from services.cm_provider import _detect_active_provider, _tenant_configured_provider

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/channel-manager/unified-rate-manager",
    tags=["Unified Rate Manager"],
)


async def _active_agency_docs_for_tenant(tenant_id: str) -> list[dict]:
    """Return every agency that can currently sell this hotel.

    Marketplace partnerships live in the system database, while legacy PMS
    agencies live in the tenant database. The rate manager must use the same
    contract source as marketplace search or a hotel can be sellable in the
    agency portal while appearing disconnected here.
    """
    from routers.agency_contracts import list_active_agencies_for_tenant

    contract_ids = await list_active_agencies_for_tenant(tenant_id)
    today = datetime.now(UTC).date().isoformat()
    legacy_contract_ids = await db.agency_contracts.distinct('agency_id', {
        'tenant_id': tenant_id, 'is_active': True, 'start_date': {'$lte': today}, 'end_date': {'$gte': today},
    })
    marketplace_docs: list[dict] = []
    if contract_ids:
        marketplace_docs = await get_system_db().marketplace_agencies.find(
            {"id": {"$in": contract_ids}, "status": "active"},
            {"_id": 0, "id": 1, "name": 1, "contact_name": 1, "commission_rate": 1},
        ).to_list(len(contract_ids))

    legacy_docs = await db.agencies.find(
        {"tenant_id": tenant_id, "status": "active", "id": {"$in": list(set(contract_ids) | set(legacy_contract_ids))}},
        {"_id": 0, "id": 1, "name": 1, "contact_name": 1, "commission_rate": 1},
    ).to_list(200)

    merged: dict[str, dict] = {}
    for agency in [*marketplace_docs, *legacy_docs]:
        agency_id = agency.get("id")
        if agency_id:
            merged[agency_id] = agency
    return list(merged.values())


# ── Request / Response Models ────────────────────────────────────


class RoomTypeValuesItem(BaseModel):
    room_type_code: str
    rate_plan_codes: list[str]
    rate: float | None = None
    rate_number_of_guests: int | None = Field(None, ge=1, le=20, strict=True)
    rate_guest_prices: list[dict] | None = Field(None, max_length=101)
    availability: int | None = None
    min_stay: StrictInt | None = None
    min_los_arrival: StrictInt | None = None
    max_stay: StrictInt | None = None
    stop_sell: bool | None = None
    cta: bool | None = None
    ctd: bool | None = None


class RoomTypeSelection(BaseModel):
    room_type_code: str
    rate_plan_codes: list[str]


class UnifiedBulkUpdateRequest(BaseModel):
    provider: str | None = None
    room_type_codes: list[str] | None = None
    rate_plan_codes: list[str] | None = None
    selections: list[RoomTypeSelection] | None = None
    per_room_values: list[RoomTypeValuesItem] | None = None
    start_date: str
    end_date: str
    selected_days: list[int] | None = None
    rate: float | None = None
    rate_number_of_guests: int | None = Field(None, ge=1, le=20, strict=True)
    rate_guest_prices: list[dict] | None = Field(None, max_length=101)
    availability: int | None = None
    min_stay: StrictInt | None = None
    min_los_arrival: StrictInt | None = None
    max_stay: StrictInt | None = None
    stop_sell: bool | None = None
    cta: bool | None = None
    ctd: bool | None = None
    update_fields: list[str] = []
    agency_ids: list[str] | None = None
    # Syroce agency extranet distribution only: PMS room types, the hotel's
    # sale currency, and no write to the channel manager or its calendar.
    agencies_only: bool = False
    # OTA hedefleri hiçbir zaman istemcinin serbest metin listesi değildir.
    # HotelRunner'dan doğrulanmış bağlı kanal kodları burada seçilir. Boş liste
    # yalnızca PMS yerel takvimini günceller; otomatik olarak tüm OTA'lara gitmez.
    channel_codes: list[str] | None = Field(default=None, max_length=100)


class RemainingRoomTypeValuesItem(RoomTypeValuesItem):
    availability: int | None = Field(default=None, ge=0, le=999, strict=True)


class RemainingBulkUpdateRequest(UnifiedBulkUpdateRequest):
    availability: int | None = Field(default=None, ge=0, le=999, strict=True)
    per_room_values: list[RemainingRoomTypeValuesItem] | None = None


class AgencyRateOverride(BaseModel):
    agency_id: str
    room_type_code: str
    rate_plan_code: str | None = None  # null = tum planlar
    rate_multiplier: float | None = None  # ornegin 0.90 = %10 indirim
    fixed_rate: float | None = None  # sabit fiyat
    start_date: str | None = None
    end_date: str | None = None


class AgencyRateOverrideRequest(BaseModel):
    overrides: list[AgencyRateOverride]


class ChildAgeBandItem(BaseModel):
    min_age: int = Field(..., ge=0, le=17, strict=True)
    max_age: int = Field(..., ge=0, le=17, strict=True)
    pricing_mode: str
    value: float = Field(0, ge=0, le=1e12)


class PricingSettingItem(BaseModel):
    room_type_code: str
    pricing_type: str
    base_occupancy: int = Field(2, ge=1, le=20)
    extra_adult_rate_type: str = Field("fixed", pattern="^(fixed|percentage)$")
    extra_adult_rate: float = Field(0, ge=0, le=1e12)
    extra_child_rate: float = Field(0, ge=0, le=1e12)
    child_free_age_max: int = Field(0, ge=0, le=17, strict=True)
    child_age_bands: list[ChildAgeBandItem] | None = Field(None, max_length=18)
    max_occupancy: int | None = Field(None, ge=1, le=50)
    provider_pricing_verified: bool = False
    provider_pricing_note: str | None = Field(None, max_length=500)
    # Currency the hotel saw while entering fixed supplements (agency-only
    # mode shows the sale currency, channel mode the channel's currency).
    currency: str | None = Field(None, pattern="^[A-Z]{3}$")
    exely_price_placements: list[dict] = Field(default_factory=list, max_length=100)
    exely_placements_reviewed: bool = False


class PricingSettingsRequest(BaseModel):
    settings: list[PricingSettingItem]


class OccupancyPricePreviewRequest(BaseModel):
    room_type_code: str
    base_nightly_rate: float = Field(..., ge=0, le=1e12)
    nights: int = Field(1, ge=1, le=750)
    adults: int = Field(1, ge=1, le=50)
    children_ages: list[Annotated[int, Field(ge=0, le=17, strict=True)]] = Field(default_factory=list, max_length=50)


def _pricing_payload(docs: list[dict], *, provider: str | None = None) -> tuple[dict[str, str], dict[str, dict]]:
    settings: dict[str, str] = {}
    rules: dict[str, dict] = {}
    for doc in docs:
        room_type_code = doc.get("room_type_code")
        if not room_type_code:
            continue
        policy_invalid = False
        try:
            rule = normalize_occupancy_rule(doc)
            rule["exely_price_placements"] = normalize_placements(doc.get("exely_price_placements", []), rule["base_occupancy"])
            rule["exely_placements_reviewed"] = doc.get("exely_placements_reviewed") is True
        except (OccupancyPricingError, TypeError, ValueError):
            policy_invalid = True
            rule = normalize_occupancy_rule({"pricing_type": doc.get("pricing_type", "per_room")})
        settings[room_type_code] = rule["pricing_type"]
        rule["policy_invalid"] = policy_invalid
        rule["base_occupancy_explicit"] = type(doc.get("base_occupancy")) is int and 1 <= doc["base_occupancy"] <= 20
        rule["provider_pricing_verified"] = not policy_invalid and bool(doc.get("provider_pricing_verified", False)) and (
            provider != "exely" or doc.get("provider_pricing_verification_source") == "operator"
        )
        rule["provider_pricing_verified_at"] = doc.get("provider_pricing_verified_at")
        rule["provider_pricing_verified_by"] = doc.get("provider_pricing_verified_by")
        rule["provider_pricing_note"] = doc.get("provider_pricing_note")
        rule["currency"] = doc.get("currency")
        rule["provider_sync_state"] = "INVALID_POLICY" if policy_invalid else (
            "EXPLICIT_PLACEMENTS_READY" if provider == "exely" and rule["pricing_type"] == "per_person" and rule.get("exely_price_placements") and rule.get("exely_placements_reviewed") else
            "VERIFIED" if rule["pricing_type"] != "per_person" or rule["provider_pricing_verified"] else "MANUAL_CONFIGURATION_REQUIRED"
        )
        rules[room_type_code] = rule
    return settings, rules


def _unsafe_hotelrunner_room_types(
    selected_room_types: list[str],
    mappings: list[dict],
    pricing_docs: list[dict],
) -> list[str]:
    """Return rate-write targets without a safe provider-side pricing attestation."""
    remote_by_local = {str(row["pms_room_type"]): str(row["hr_inv_code"]) for row in mappings if row.get("pms_room_type") and row.get("hr_inv_code")}
    pricing_by_code = {str(row["room_type_code"]): row for row in pricing_docs if row.get("room_type_code")}
    unsafe = []
    for local_code in selected_room_types:
        rule = pricing_by_code.get(local_code) or pricing_by_code.get(remote_by_local.get(local_code, ""))
        if not rule or (rule.get("pricing_type", "per_person") == "per_person" and not rule.get("provider_pricing_verified", False)):
            unsafe.append(local_code)
    return unsafe


def _unsafe_exely_room_types(selected_room_types: list[str], mappings: list[dict], pricing_docs: list[dict]) -> list[str]:
    """A base-rate write cannot install an explicitly configured child policy."""
    unsafe = []
    for selected in selected_room_types:
        codes = {str(selected)}
        for mapping in mappings:
            aliases = {str(mapping.get(key) or "") for key in ("pms_room_type", "exely_room_code", "pms_api_room_code")}
            if codes & aliases:
                codes |= aliases - {""}
        rules = [doc for doc in pricing_docs if str(doc.get("room_type_code")) in codes]
        try:
            for rule in rules:
                normalize_occupancy_rule(rule)
        except (OccupancyPricingError, TypeError, ValueError):
            unsafe.append(selected)
            continue
        if any(rule.get("pricing_type") == "per_person" and not (
            (rule.get("exely_price_placements") and rule.get("exely_placements_reviewed") is True)
            or (rule.get("provider_pricing_verified") and rule.get("provider_pricing_verification_source") == "operator")
        ) for rule in rules):
            unsafe.append(selected)
    return unsafe


def _exely_price_occupancy(code, mappings, pricing_docs, requested):
    """Resolve the saved PMS base-price placement, never a default/max capacity.

    Exely v1.17.1 p41 defines an omitted NumberOfGuests as maximum main
    occupancy. The editor instead sends its reviewed, saved adult occupancy.
    Reject stale reviews and conflicting aliases before saving any rates.
    """
    aliases = {str(code)}
    for mapping in mappings:
        candidates = {str(mapping.get(key) or "") for key in ("pms_room_type", "exely_room_code", "pms_api_room_code")}
        if aliases & candidates:
            aliases |= candidates - {""}
    rules = [doc for doc in pricing_docs if str(doc.get("room_type_code")) in aliases]
    counts = {doc.get("base_occupancy") for doc in rules if type(doc.get("base_occupancy")) is int and 1 <= doc["base_occupancy"] <= 20}
    if not rules or len(counts) != 1 or any(type(doc.get("base_occupancy")) is not int or not 1 <= doc["base_occupancy"] <= 20 for doc in rules):
        raise HTTPException(422, detail={
            "error_code": "EXELY_RATE_OCCUPANCY_REQUIRED", "provider_write_count": 0,
            "message": "Önce odanın fiyat kuralındaki fiyata dahil ana yatak yetişkin sayısını açıkça kaydedin; hiçbir kayıt değiştirilmedi.",
        })
    count = next(iter(counts))
    if type(requested) is not int or requested != count:
        raise HTTPException(422, detail={
            "error_code": "EXELY_RATE_OCCUPANCY_REVIEW_REQUIRED", "provider_write_count": 0,
            "message": "Fiyatın yetişkin sayısı eksik veya kayıtlı kuralla değişmiş. Ekranı yenileyip kişi sayısıyla birlikte yeniden önizleyin; hiçbir kayıt değiştirilmedi.",
        })
    return count


def _exely_guest_prices(code, mappings, docs, count, rate, currency, requested):
    aliases = {str(code)}
    for mapping in mappings:
        candidates = {str(mapping.get(key) or "") for key in ("pms_room_type", "exely_room_code", "pms_api_room_code")}
        if aliases & candidates:
            aliases |= candidates - {""}
    rules = [row for row in docs if str(row.get("room_type_code")) in aliases]
    try:
        variants = [compile_guest_prices({**row, "base_occupancy": count}, rate, currency) for row in rules]
        if not variants or any(prices != variants[0] for prices in variants):
            raise ValueError("Oda kodları altında çelişkili Exely yerleşim tarifeleri var")
        prices = variants[0]
        if requested is not None:
            validate_guest_prices(requested)
        # Old base-only clients cannot silently overwrite a newly configured
        # multi-placement tariff. New clients echo the exact reviewed amounts.
        if requested != prices and (requested is not None or len(prices) > 1):
            raise ValueError("Yerleşim tarifeleri önizlemeden sonra değişmiş; ekranı yenileyip yeniden önizleyin")
    except ValueError as exc:
        raise HTTPException(422, detail={"error_code": "EXELY_RATE_PLACEMENTS_REVIEW_REQUIRED",
            "provider_write_count": 0, "message": str(exc) + "; hiçbir kayıt değiştirilmedi."}) from exc
    return prices


async def _add_pms_rule_aliases(tenant_id: str, provider: str, rules: dict) -> dict:
    """Expose provider-code rules under their mapped PMS room type as well."""
    aliased = dict(rules)
    if provider == "hotelrunner":
        mappings = await db.hotelrunner_room_mappings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)
        pairs = ((m.get("hr_inv_code"), m.get("pms_room_type")) for m in mappings)
    else:
        mappings = await db.exely_room_mappings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)
        pairs = ((m.get("exely_room_code"), m.get("pms_room_type")) for m in mappings)
    for remote_code, pms_type in pairs:
        if remote_code in rules and pms_type:
            aliased.setdefault(str(pms_type), rules[remote_code])
    return aliased


async def _validated_hotelrunner_channel_codes(tenant_id: str, requested_codes: list[str] | None) -> list[str]:
    """Return explicitly selected, provider-verified HotelRunner channels.

    The connected-channel list is the channel-manager authority. A stale list
    cannot safely authorise an outbound rate write, and a missing selection is
    deliberately local-only instead of silently fanning out to every OTA.
    """
    if not requested_codes:
        return []

    from domains.channel_manager.channel_connections_router import _load_active_hotelrunner_channels

    connection = await db.hotelrunner_connections.find_one(
        {"tenant_id": tenant_id, "is_active": True},
        {"_id": 0, "connected_channels": 1, "connected_channels_refreshed_at": 1, "is_active": 1},
    )
    active_channels, stale, _refreshed_at = await _load_active_hotelrunner_channels(tenant_id, connection)
    if stale:
        raise HTTPException(
            status_code=409,
            detail={"error_code": "CHANNEL_LIST_STALE", "message": "Bağlı OTA listesi doğrulanamadı; gönderim güvenlik nedeniyle durduruldu."},
        )

    code_index = {
        str(channel.get("code") or "").strip().casefold(): str(channel.get("code") or "").strip()
        for channel in active_channels
        if str(channel.get("code") or "").strip()
    }
    requested = [str(code).strip() for code in requested_codes if str(code).strip()]
    unknown = [code for code in requested if code.casefold() not in code_index]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "CHANNEL_NOT_CONNECTED", "channels": unknown, "message": "Seçilen OTA, kanal yöneticisinde bağlı ve aktif değil."},
        )
    return list(dict.fromkeys(code_index[code.casefold()] for code in requested))


def _ari_write_block_for_targets(targets: list[dict]) -> str:
    """Resolve runtime write gates without credentials or provider access."""
    for target in targets:
        provider = target.get("provider")
        if provider == "hotelrunner":
            reason = hotelrunner_ari_write_block_reason()
        elif provider == "exely":
            reason = exely_ari_write_block_reason()
            if not reason and (target.get("connection") or {}).get("ari_write_enabled") is not True:
                reason = "EXELY_ARI_WRITE_DISABLED"
        else:
            reason = "UNSUPPORTED_CHANNEL_PROVIDER"
        if reason:
            return reason
    return ""


def _provider_delivery_summary(results: list[dict]) -> dict:
    pending = [result for result in results if result.get("task_count", 0) > 0 or result.get("delivery_state") == "UNKNOWN"]
    errors = [code for result in results for code in result.get("error_codes", []) if code]
    outcome_unknown = any(result.get("outcome_unknown") for result in results)
    if not pending:
        return {
            "provider_verified": False,
            "provider_delivery_state": "UNCHANGED" if results and all(result["delivery_state"] == "UNCHANGED" for result in results) else "NOT_SENT",
            "provider_write_count": 0,
            "provider_error_codes": errors,
        }

    states = {result["delivery_state"] for result in pending}
    verified = all(result.get("provider_verified") is True for result in pending)
    return {
        "provider_verified": verified,
        "provider_delivery_state": "UNKNOWN" if "UNKNOWN" in states else states.pop() if len(states) == 1 else "PENDING",
        "provider_write_count": (sum(int(result.get("provider_write_count") or 0) for result in pending) if verified else None),
        **({"provider_error_codes": errors} if errors else {}),
        **({"outcome_unknown": True} if outcome_unknown else {}),
    }


# ── Provider Detection ───────────────────────────────────────────


# ── Detect Provider Endpoint ─────────────────────────────────────


@router.get("/detect-provider")
async def detect_provider(current_user: User = Depends(get_current_user)):
    """Return the single server-selected channel manager for the tenant."""
    tenant_id = current_user.tenant_id
    detection = await _detect_active_provider(tenant_id)
    provider = detection.get("provider")
    conn = detection.get("connection") or {}
    if not provider:
        if not detection.get("configuration_error"):
            room_count = len(await db.rooms.distinct("room_type", {"tenant_id": tenant_id, "is_active": {"$ne": False}}))
            return {
                "provider": "agency",
                "provider_name": "Acente Dağıtımı",
                "has_connection": False,
                "room_count": room_count,
                "available": [{"provider": "agency", "provider_name": "Acente Dağıtımı", "room_count": room_count}],
            }
        return {
            "provider": None,
            "provider_name": None,
            "has_connection": False,
            "room_count": 0,
            "available": [],
            "configuration_error": detection.get("configuration_error"),
        }

    provider_name = "HotelRunner" if provider == "hotelrunner" else "Exely"
    room_count = len(conn.get("cached_rooms", [])) if provider == "hotelrunner" else len(conn.get("room_types", []))
    selected = {
        "provider": provider,
        "provider_name": provider_name,
        "room_count": room_count,
    }
    return {
        "provider": provider,
        "provider_name": provider_name,
        "has_connection": True,
        "room_count": room_count,
        "available": [selected],
    }


# ── Unified Grid ─────────────────────────────────────────────────


@router.get("/grid")
async def get_unified_grid(
    start_date: str | None = None,
    end_date: str | None = None,
    provider: str | None = None,
    current_user: User = Depends(get_current_user),
):
    """Aktif saglayicinin takvim grid'ini dondurur.

    `provider`: opsiyonel — UI'daki sekmeye gore "hotelrunner" veya "exely"
    secilince o saglayicinin grid'i dondurulur. Belirtilmezse otomatik
    tespit (HR oncelikli).

    STRICT mode: explicit `provider=hotelrunner|exely` istenmis ve o
    saglayicinin aktif baglantisi yoksa, baska saglayiciya DUSULMEZ —
    bos grid donulur. Boylece UI'da yanlis sekme + yanlis veri eslesmesi
    olusmaz.
    """
    tenant_id = current_user.tenant_id
    if not start_date:
        start_date = datetime.now(UTC).date().isoformat()
    if not end_date:
        end_date = (datetime.now(UTC) + timedelta(days=14)).date().isoformat()
    # Calendar reads must fail before database/provider access for malformed,
    # inverted or unbounded ranges. The end date is an inclusive sellable night.
    try:
        start = datetime.strptime(start_date, "%Y-%m-%d").date()
        end = datetime.strptime(end_date, "%Y-%m-%d").date()
        if start.isoformat() != start_date or end.isoformat() != end_date or end.year == 9999:
            raise ValueError
    except ValueError as exc:
        raise HTTPException(422, "Geçerli YYYY-MM-DD tarihleri seçin.") from exc
    if end < start:
        raise HTTPException(422, "Bitiş tarihi başlangıçtan önce olamaz.")
    if (end - start).days > 365:
        raise HTTPException(422, "Tek görünümde en fazla 366 gün seçebilirsiniz.")
    if provider == 'agency':
        return await _build_agency_grid(tenant_id, start_date, end_date)
    explicit = provider in ("hotelrunner", "exely")
    detection = await _detect_active_provider(tenant_id, prefer=provider)

    if explicit and detection["provider"] != provider:
        return {
            "grid": [],
            "room_types": [],
            "rate_plans": [],
            "pricing_settings": {},
            "occupancy_pricing_rules": {},
            "currency": "TRY",
            "start_date": start_date,
            "end_date": end_date,
            "provider": provider,
        }

    if not detection["provider"]:
        if not detection.get("configuration_error"):
            return await _build_agency_grid(tenant_id, start_date, end_date)
        return {
            "grid": [],
            "room_types": [],
            "rate_plans": [],
            "pricing_settings": {},
            "occupancy_pricing_rules": {},
            "currency": "TRY",
            "start_date": start_date,
            "end_date": end_date,
            "provider": None,
        }

    provider_type = detection["provider"]
    conn = detection["connection"]

    if provider_type == "hotelrunner":
        return await _build_hr_grid(tenant_id, conn, start_date, end_date)
    else:
        return await _build_exely_grid(tenant_id, conn, start_date, end_date)


async def _build_agency_grid(tenant_id, start_date, end_date):
    """Build an OTA-independent grid for direct agency distribution."""
    rooms = await db.rooms.find(
        {"tenant_id": tenant_id, "is_active": {"$ne": False}},
        {"_id": 0, "room_type": 1},
    ).to_list(500)
    names = sorted({str(room.get("room_type") or "").strip() for room in rooms if room.get("room_type")})
    room_types = [{"code": name, "name": name} for name in names]
    rate_plans = [{"code": "AGENCY", "name": "Acente Satış"}]
    calendar_task = db.rate_calendar.find(
        {
            "tenant_id": tenant_id,
            "room_type_code": {"$in": names},
            "rate_plan_code": "AGENCY",
            "date": {"$gte": start_date, "$lte": end_date},
        },
        {"_id": 0},
    ).to_list(5000)
    room_counts_task = _get_room_counts(tenant_id)
    bookings_task = _get_active_bookings(tenant_id, start_date, end_date)
    pricing_task = db.pricing_settings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)
    calendar_data, (room_counts, room_ids_by_type), active_bookings, pricing_docs = await asyncio.gather(
        calendar_task, room_counts_task, bookings_task, pricing_task
    )
    cal_index = {
        f"{entry['room_type_code']}|{entry['rate_plan_code']}|{entry['date']}": entry
        for entry in calendar_data
    }
    sold_counts = _build_sold_count_index(room_ids_by_type, active_bookings, start_date, end_date)
    grid = []
    for room_type in room_types:
        code = room_type["code"]
        counts = room_counts.get(code, {"total": 0, "available": 0})
        grid.append(
            {
                "room_type_code": code,
                "room_type_name": code,
                "rate_plan_code": "AGENCY",
                "rate_plan_name": "Acente Satış",
                "pms_room_type": code,
                "total_rooms": counts["total"],
                "dates": _build_dates(
                    start_date, end_date, code, "AGENCY", cal_index, code, counts, room_ids_by_type, active_bookings, sold_counts
                ),
            }
        )
    pricing_map, pricing_rules = _pricing_payload(pricing_docs)
    return {
        "grid": grid,
        "room_types": room_types,
        "rate_plans": rate_plans,
        "pricing_settings": pricing_map,
        "occupancy_pricing_rules": pricing_rules,
        "currency": await _agency_rate_currency(tenant_id, {'provider': 'agency', 'connection': {}}, True),
        "start_date": start_date,
        "end_date": end_date,
        "provider": "agency",
    }


async def _build_hr_grid(tenant_id, conn, start_date, end_date):
    """HotelRunner grid olustur."""
    cached_rooms = conn.get("cached_rooms", [])
    if not cached_rooms:
        return {
            "grid": [],
            "room_types": [],
            "rate_plans": [],
            "pricing_settings": {},
            "occupancy_pricing_rules": {},
            "currency": "TRY",
            "start_date": start_date,
            "end_date": end_date,
            "provider": "hotelrunner",
        }

    room_types, rate_plans = _extract_hr_room_types(cached_rooms)

    mappings_task = db.hotelrunner_room_mappings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(100)
    calendar_task = db.hr_rate_calendar.find(
        {"tenant_id": tenant_id, "date": {"$gte": start_date, "$lte": end_date}},
        {"_id": 0, "room_type_code": 1, "rate_plan_code": 1, "date": 1, "availability": 1, "rate": 1, "min_stay": 1, "stop_sell": 1},
    ).to_list(5000)
    room_counts_task = _get_room_counts(tenant_id)
    bookings_task = _get_active_bookings(tenant_id, start_date, end_date)
    pricing_task = db.hr_pricing_settings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)
    mappings, calendar_data, (room_counts, room_ids_by_type), active_bookings, pricing_docs = await asyncio.gather(
        mappings_task, calendar_task, room_counts_task, bookings_task, pricing_task
    )
    mapping_by_inv = {m.get("hr_inv_code", ""): m.get("pms_room_type", "") for m in mappings}

    cal_index = {}
    for entry in calendar_data:
        # Applied price suggestions are stored per room type, without channel codes.
        if not entry.get("room_type_code") or not entry.get("rate_plan_code"):
            continue
        key = f"{entry['room_type_code']}|{entry['rate_plan_code']}|{entry['date']}"
        cal_index[key] = entry
    sold_counts = _build_sold_count_index(room_ids_by_type, active_bookings, start_date, end_date)

    valid_pairs = set()
    for room in cached_rooms:
        inv_code = room.get("inv_code", "")
        rp_id = str(room.get("rate_plan_id", ""))
        if inv_code and rp_id:
            valid_pairs.add((inv_code, rp_id))

    grid = []
    for rt in room_types:
        pms_type = mapping_by_inv.get(rt["code"], "")
        counts = room_counts.get(pms_type, {"total": 0, "available": 0})

        for rp in rate_plans:
            if (rt["code"], rp["code"]) not in valid_pairs:
                continue
            dates_data = _build_dates(
                start_date,
                end_date,
                rt["code"],
                rp["code"],
                cal_index,
                pms_type,
                counts,
                room_ids_by_type,
                active_bookings,
                sold_counts,
            )
            grid.append(
                {
                    "room_type_code": rt["code"],
                    "room_type_name": rt["name"],
                    "rate_plan_code": rp["code"],
                    "rate_plan_name": rp["name"],
                    "pms_room_type": pms_type or rt["name"],
                    "total_rooms": counts["total"],
                    "dates": dates_data,
                }
            )

    pricing_map, pricing_rules = _pricing_payload(pricing_docs)

    currency = cached_rooms[0].get("sales_currency", "TRY") if cached_rooms else "TRY"

    return {
        "grid": grid,
        "room_types": room_types,
        "rate_plans": rate_plans,
        "pricing_settings": pricing_map,
        "occupancy_pricing_rules": pricing_rules,
        "currency": currency,
        "start_date": start_date,
        "end_date": end_date,
        "provider": "hotelrunner",
    }


def _exely_mapping_is_writable(mapping: dict) -> bool:
    # Read-only aliases still resolve historic reservations but must not appear
    # as a duplicate room/rate in an outbound editor.
    return any(mapping.get(field, True) for field in ("sync_availability", "sync_price", "sync_restrictions"))


async def _build_exely_grid(tenant_id, conn, start_date, end_date):
    """Exely grid olustur."""
    mappings = await db.exely_room_mappings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(100)
    mappings = [mapping for mapping in mappings if _exely_mapping_is_writable(mapping)]
    # Keep existing local calendar keys; discovery's SOAP API codes may differ.
    # The complete mapped API pair is resolved before outbound SOAP delivery.
    # Only explicit writable mappings belong in this editor.
    discovered_room_names = {str(row.get("code")): row.get("name") for row in conn.get("room_types", [])}
    discovered_rate_names = {str(row.get("code")): row.get("name") for row in conn.get("rate_plans", [])}
    room_types = []
    rate_plans = []
    mapped_pairs = set()
    known_room_codes = set()
    known_rate_codes = set()
    for mapping in mappings:
        room_code = str(mapping.get("exely_room_code") or "")
        rate_code = str(mapping.get("exely_rate_plan_code") or "")
        if room_code and rate_code:
            mapped_pairs.add((room_code, rate_code))
        if room_code and room_code not in known_room_codes:
            room_types.append({"code": room_code, "name": mapping.get("exely_room_name") or discovered_room_names.get(mapping.get("pms_api_room_code")) or room_code})
            known_room_codes.add(room_code)
        if rate_code and rate_code not in known_rate_codes:
            allowed = price_upload_allowed(conn, rate_code, mapping.get("pms_api_rate_plan_code"))
            rate_plans.append({"code": rate_code, "name": discovered_rate_names.get(mapping.get("pms_api_rate_plan_code")) or rate_code,
                               **({"price_upload_is_allowed": allowed} if allowed is not None else {})})
            known_rate_codes.add(rate_code)

    for rate in rate_plans:
        rate["price_sync_by_room"] = {
            room["code"]: any(
                str(mapping.get("exely_room_code")) == room["code"]
                and str(mapping.get("exely_rate_plan_code")) == rate["code"]
                and mapping.get("sync_price", True)
                for mapping in mappings
            ) for room in room_types
        }
        aliases = [str(mapping.get("pms_api_rate_plan_code") or "") for mapping in mappings
                   if str(mapping.get("exely_rate_plan_code")) == rate["code"]]
        allowed = price_upload_allowed(conn, rate["code"], *aliases)
        if allowed is not None:
            rate["price_upload_is_allowed"] = allowed

    calendar_task = db.rate_calendar.find(
        {"tenant_id": tenant_id, "date": {"$gte": start_date, "$lte": end_date}},
        {"_id": 0},
    ).to_list(5000)
    room_counts_task = _get_room_counts(tenant_id)
    bookings_task = _get_active_bookings(tenant_id, start_date, end_date)
    pricing_task = db.pricing_settings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)
    calendar_data, (room_counts, room_ids_by_type), active_bookings, pricing_docs = await asyncio.gather(
        calendar_task, room_counts_task, bookings_task, pricing_task
    )
    try:
        capacity_by_day = await lock_adjusted_capacities(
            db, tenant_id, room_counts, room_ids_by_type, active_bookings, start_date, end_date,
        )
    except Exception:
        raise HTTPException(503, detail={
            "error_code": "EXELY_GRID_INVENTORY_UNAVAILABLE",
            "message": "Güncel oda-gece kapasitesi okunamadı; müsaitlik doğrulanamıyor.",
        }) from None

    cal_index = {}
    for entry in calendar_data:
        # Applied price suggestions are stored per room type, without channel codes.
        if not entry.get("room_type_code") or not entry.get("rate_plan_code"):
            continue
        key = f"{entry['room_type_code']}|{entry['rate_plan_code']}|{entry['date']}"
        cal_index[key] = entry
    sold_counts = _build_sold_count_index(room_ids_by_type, active_bookings, start_date, end_date)

    # Inventory is category-wide. The availability-owner tariff is authoritative
    # (including after a manual-to-automatic/legacy reset). Every tariff shows it
    # without overwriting its independent rate/restriction cells.
    availability_index = {}
    for rt in room_types:
        owners = [m for m in mappings if str(m.get("exely_room_code")) == rt["code"] and m.get("sync_availability", True)]
        if len(owners) == 1:
            owner_rate = str(owners[0].get("exely_rate_plan_code"))
            for entry in calendar_data:
                if str(entry.get("room_type_code")) == rt["code"] and str(entry.get("rate_plan_code")) == owner_rate:
                    availability_index[(rt["code"], entry["date"])] = entry

    grid = []
    for rt in room_types:
        pms_type = None
        for m in mappings:
            if m.get("exely_room_code") == rt["code"]:
                pms_type = m.get("pms_room_type")
                break

        counts = room_counts.get(pms_type or rt["name"], {"total": 0, "available": 0})

        for rp in rate_plans:
            if (str(rt["code"]), str(rp["code"])) not in mapped_pairs:
                continue
            dates_data = _build_dates(
                start_date,
                end_date,
                rt["code"],
                rp["code"],
                cal_index,
                pms_type or rt["name"],
                counts,
                room_ids_by_type,
                active_bookings,
                sold_counts,
                capacity_by_day,
                availability_index,
            )
            grid.append(
                {
                    "room_type_code": rt["code"],
                    "room_type_name": rt["name"],
                    "rate_plan_code": rp["code"],
                    "rate_plan_name": rp["name"],
                    "pms_room_type": pms_type or rt["name"],
                    "total_rooms": counts["total"],
                    "dates": dates_data,
                }
            )

    pricing_map, pricing_rules = _pricing_payload(pricing_docs, provider="exely")
    # A policy may be stored under the PMS type or the SOAP API alias while
    # the editor shows panel IDs. Use that same saved policy, not a new
    # normalization default. Conflicts remain visible and fail server review.
    for room in room_types:
        code = room["code"]
        aliases = [str(mapping.get(key) or "") for mapping in mappings
                   if str(mapping.get("exely_room_code")) == code
                   for key in ("exely_room_code", "pms_api_room_code", "pms_room_type")]
        source = next((pricing_rules[alias] for alias in aliases if alias in pricing_rules), None)
        if source is not None:
            rule = dict(source)
            try:
                _exely_price_occupancy(code, mappings, pricing_docs, rule.get("base_occupancy"))
            except HTTPException:
                rule["base_occupancy_explicit"] = False
            pricing_rules[code] = rule
            pricing_map[code] = rule["pricing_type"]

    currency = conn.get("currency", "TRY")

    return {
        "grid": grid,
        "room_types": room_types,
        "rate_plans": rate_plans,
        "pricing_settings": pricing_map,
        "occupancy_pricing_rules": pricing_rules,
        "currency": currency,
        "start_date": start_date,
        "end_date": end_date,
        "provider": "exely",
        "exely_placement_tariffs_version": 1,
    }


# ── Shared Grid Helpers ──────────────────────────────────────────


async def _pms_room_type_names(tenant_id: str) -> list[str]:
    """Sellable PMS room types (virtual holder rooms excluded)."""
    rooms = await db.rooms.find(
        {"tenant_id": tenant_id, "is_active": {"$ne": False}, "is_virtual": {"$ne": True}}, {"_id": 0, "room_type": 1}
    ).to_list(500)
    return sorted({str(room.get("room_type") or "").strip() for room in rooms if room.get("room_type")})


def _provider_room_codes(detection: dict) -> set[str]:
    conn = detection.get("connection") or {}
    if detection.get("provider") == "hotelrunner":
        room_types, _ = _extract_hr_room_types(conn.get("cached_rooms", []))
    else:
        room_types = conn.get("room_types", [])
    return {str(item.get("code")) for item in room_types if item.get("code")}


async def _writable_provider_room_codes(tenant_id: str, detection: dict) -> set[str]:
    """Use the same explicit Exely local identifiers as the writable grid.

    Discovery returns PMS API aliases, not necessarily the panel identifiers
    used by room mappings and grid selections. Discovery alone must neither
    reject mapped grid rooms nor authorize an unmapped room for provider writes.
    """
    if detection.get("provider") != "exely":
        return _provider_room_codes(detection)
    mappings = await db.exely_room_mappings.find(
        {"tenant_id": tenant_id},
        {"_id": 0, "exely_room_code": 1, "exely_rate_plan_code": 1,
         "sync_availability": 1, "sync_price": 1, "sync_restrictions": 1},
    ).to_list(100)
    return {
        str(row["exely_room_code"])
        for row in mappings
        if row.get("exely_room_code") and row.get("exely_rate_plan_code") and _exely_mapping_is_writable(row)
    }


async def _agency_only_room_types(tenant_id: str, provider: str, provider_codes: set[str]) -> list[dict]:
    """PMS room types the channel manager does not know, offered for agency sale only."""
    if not await _active_agency_docs_for_tenant(tenant_id):
        return []
    collection, field = (
        ("hotelrunner_room_mappings", "hr_inv_code") if provider == "hotelrunner" else ("exely_room_mappings", "exely_room_code")
    )
    mappings = await db[collection].find({"tenant_id": tenant_id}, {"_id": 0, "pms_room_type": 1, field: 1}).to_list(200)
    mapped = {str(m.get("pms_room_type")) for m in mappings if m.get("pms_room_type") and str(m.get(field)) in provider_codes}
    return [
        {"code": name, "name": f"{name} (yalnız acente)", "agency_only": True}
        for name in await _pms_room_type_names(tenant_id)
        if name not in mapped and name not in provider_codes
    ]


async def _agency_rate_currency(tenant_id: str, detection: dict, agencies_only: bool) -> str:
    if agencies_only:
        from routers.marketplace_b2b import _sale_currency

        return await _sale_currency(tenant_id)
    return await _rate_currency(tenant_id, detection)


async def _rate_currency(tenant_id: str, detection: dict) -> str:
    """Currency of the rates entered in the grid (the provider's sale currency)."""
    conn = detection.get("connection") or {}
    if detection.get("provider") == "hotelrunner":
        cached = conn.get("cached_rooms") or []
        currency = cached[0].get("sales_currency") if cached else None
    elif detection.get("provider") == "exely":
        currency = conn.get("currency")
    else:
        currency = None
    if not currency:
        currency, _ = await get_tenant_currency(tenant_id)
    return str(currency or "TRY").upper()


def _extract_hr_room_types(cached_rooms):
    room_types_map = {}
    rate_plans_map = {}
    for room in cached_rooms:
        inv_code = room.get("inv_code", "")
        name = room.get("name", "")
        rp_id = str(room.get("rate_plan_id", ""))
        rp_name = room.get("rate_plan_name", "")
        if inv_code and inv_code not in room_types_map:
            room_types_map[inv_code] = {"code": inv_code, "name": name}
        if rp_id and rp_id not in rate_plans_map:
            rate_plans_map[rp_id] = {"code": rp_id, "name": rp_name}
    return list(room_types_map.values()), list(rate_plans_map.values())


async def _get_room_counts(tenant_id):
    return await _calendar_room_counts(db, tenant_id)


async def _get_active_bookings(tenant_id, start_date, end_date):
    return await _calendar_active_bookings(db, tenant_id, start_date, end_date)


def _count_sold(pms_room_type, day_str, room_ids_by_type, active_bookings):
    if pms_room_type not in room_ids_by_type:
        return 0
    room_type_by_id = {rid: rt for rt, ids in room_ids_by_type.items() for rid in ids}
    sold = 0
    for b in active_bookings:
        if _grid_booking_room_type(b, room_type_by_id, room_ids_by_type) != pms_room_type:
            continue
        ci = (b.get("check_in") or "")[:10]
        co = (b.get("check_out") or "")[:10]
        if ci <= day_str < co:
            sold += 1
    return sold


def _build_dates(start_date, end_date, rt_code, rp_code, cal_index, pms_type, counts, room_ids_by_type, active_bookings, sold_counts=None, capacity_by_day=None, availability_index=None):
    dates_data = []
    d = datetime.strptime(start_date, "%Y-%m-%d").date()
    end = datetime.strptime(end_date, "%Y-%m-%d").date()
    while d <= end:
        ds = d.strftime("%Y-%m-%d")
        key = f"{rt_code}|{rp_code}|{ds}"
        entry = cal_index.get(key, {})
        availability_entry = (availability_index or {}).get((rt_code, ds), entry)
        base_avail = availability_entry.get("availability")
        sold_count = (
            sold_counts.get((pms_type, ds), 0)
            if sold_counts is not None and pms_type
            else _count_sold(pms_type, ds, room_ids_by_type, active_bookings) if pms_type else 0
        )
        if base_avail is not None:
            real_avail = max(base_avail - sold_count, 0)
        else:
            real_avail = max(counts["total"] - sold_count, 0)
        if capacity_by_day is not None:
            real_avail = calendar_remaining_availability(availability_entry, sold_count, capacity_by_day.get((pms_type, ds), 0))
        dates_data.append(
            {
                "date": ds,
                "rate": entry.get("rate"),
                "availability": real_avail,
                "base_availability": base_avail if base_avail is not None else counts["total"],
                "availability_mode": availability_entry.get("availability_mode") or ("legacy" if base_avail is not None else "automatic"),
                "availability_updated_at": availability_entry.get("availability_updated_at"),
                "availability_updated_by": availability_entry.get("availability_updated_by"),
                "availability_source": availability_entry.get("availability_source"),
                "sold": sold_count,
                "min_stay": entry.get("min_stay", 1),
                "stop_sell": entry.get("stop_sell", False),
            }
        )
        d += timedelta(days=1)
    return dates_data


# ── Room Types ───────────────────────────────────────────────────


@router.get("/room-types")
async def get_unified_room_types(current_user: User = Depends(get_current_user)):
    """Aktif saglayicinin oda tiplerini dondurur."""
    tenant_id = current_user.tenant_id
    detection = await _detect_active_provider(tenant_id)

    if not detection["provider"]:
        if not detection.get("configuration_error"):
            names = await _pms_room_type_names(tenant_id)
            pricing_docs = await db.pricing_settings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)
            pricing_map, pricing_rules = _pricing_payload(pricing_docs)
            return {
                "room_types": [{"code": name, "name": name} for name in names],
                "rate_plans": [{"code": "AGENCY", "name": "Acente Satış"}],
                "pricing_settings": pricing_map,
                "occupancy_pricing_rules": pricing_rules,
                "provider": "agency",
            }
        return {
            "room_types": [],
            "rate_plans": [],
            "pricing_settings": {},
            "occupancy_pricing_rules": {},
            "provider": None,
        }

    conn = detection["connection"]
    if detection["provider"] == "hotelrunner":
        room_types, rate_plans = _extract_hr_room_types(conn.get("cached_rooms", []))
        pricing_docs = await db.hr_pricing_settings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)
    else:
        room_types = conn.get("room_types", [])
        rate_plans = conn.get("rate_plans", [])
        pricing_docs = await db.pricing_settings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)

    pricing_map, pricing_rules = _pricing_payload(pricing_docs, provider=detection["provider"])
    provider_codes = await _writable_provider_room_codes(tenant_id, detection)
    room_types = [*room_types, *await _agency_only_room_types(tenant_id, detection["provider"], provider_codes)]

    return {
        "room_types": room_types,
        # PMS room types for "agencies only" distribution, independent of the
        # channel manager's own room codes.
        "agency_room_types": [{"code": name, "name": name} for name in await _pms_room_type_names(tenant_id)],
        # Agency-only rates are stored in the hotel's sale currency, not the
        # channel manager's; the grid must show that currency in that mode.
        "agency_currency": await _agency_rate_currency(tenant_id, detection, True),
        "rate_plans": rate_plans,
        "pricing_settings": pricing_map,
        "occupancy_pricing_rules": pricing_rules,
        "provider": detection["provider"],
    }


# ── Bulk Grid Update ─────────────────────────────────────────────


def _validate_los_updates(request: UnifiedBulkUpdateRequest, provider: str) -> None:
    """Preflight explicit Exely-only removal before local or remote writes."""
    rows = request.per_room_values or [request]
    for row in rows:
        values = {}
        for field in ("min_stay", "min_los_arrival", "max_stay"):
            value = getattr(row, field) if field in request.update_fields else None
            if value is None:
                continue
            if value < 0:
                raise HTTPException(422, "Konaklama süresi negatif olamaz; hiçbir kayıt değiştirilmedi.")
            if value == 0 and (provider != "exely" or request.agencies_only or request.agency_ids):
                raise HTTPException(422, "Konaklama kısıtı kaldırma yalnız Exely hedefinde desteklenir; acente hedeflerini kaldırın. Hiçbir kayıt değiştirilmedi.")
            values[field] = value
        if values.get("min_stay", 0) > 0 and values.get("max_stay", 0) > 0 and values["max_stay"] < values["min_stay"]:
            raise HTTPException(422, "Maksimum konaklama minimumdan kısa olamaz; hiçbir kayıt değiştirilmedi.")


@router.post("/bulk-grid-update")
async def unified_bulk_grid_update(
    request: UnifiedBulkUpdateRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),
):
    return await _apply_unified_bulk_update(request, current_user)


@router.post("/bulk-remaining-update")
async def unified_remaining_grid_update(
    request: RemainingBulkUpdateRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),
):
    """Explicit Exely net-room contract; old servers fail 404, not silently base."""
    return await _apply_unified_bulk_update(request, current_user, remaining_availability=True)


async def _apply_unified_bulk_update(request, current_user, *, remaining_availability=False):
    """Toplu fiyat/musaitlik guncelle. Kanal saglayiciya + acentelere push."""
    tenant_id = current_user.tenant_id

    if request.agencies_only:
        if not request.agency_ids:
            raise HTTPException(status_code=422, detail="Yalnız acente gönderimi için en az bir acente seçin")
        if request.channel_codes:
            raise HTTPException(status_code=422, detail="Yalnız acente gönderiminde kanal seçilemez")

    # The browser never chooses the outbound provider. The superadmin tenant
    # configuration is authoritative; with one legacy connection we can still
    # auto-detect it, while two active unconfigured providers fail closed.
    detection = await _detect_active_provider(tenant_id)
    if remaining_availability and (request.agencies_only or detection["provider"] != "exely" or "availability" not in request.update_fields):
        raise HTTPException(409, detail={
            "error_code": "EXELY_REMAINING_MODE_REQUIRED",
            "message": "Net müsaitlik gönderimi yalnız aktif Exely bağlantısında kullanılabilir.",
            "delivery_state": "BLOCKED", "provider_write_count": 0,
        })
    if remaining_availability and not str(detection["connection"].get("hotel_code") or "").strip():
        raise HTTPException(409, detail={
            "error_code": "EXELY_PROPERTY_MAPPING_REQUIRED", "message": "Exely tesis kodu doğrulanamadı; hiçbir kayıt değiştirilmedi.",
            "delivery_state": "BLOCKED", "provider_write_count": 0,
        })
    if request.agencies_only:
        # Agency extranet distribution is independent of any third-party
        # channel manager (Exely, HotelRunner): nothing is sent there.
        detection = {"provider": "agency", "connection": {}}
    if not detection["provider"]:
        active_agencies = await _active_agency_docs_for_tenant(tenant_id)
        if active_agencies and request.agency_ids and not detection.get("configuration_error"):
            detection = {"provider": "agency", "connection": {}}
            targets = []
        else:
            error_code = detection.get("configuration_error") or "connection_missing"
            raise HTTPException(
                status_code=409 if error_code == "multiple_active_providers" else 404,
                detail={
                    "error_code": f"CHANNEL_MANAGER_{error_code.upper()}",
                    "delivery_state": "BLOCKED",
                    "provider_status_class": "NOT_SENT",
                    "provider_write_count": 0,
                },
            )
    else:
        targets = [] if request.agencies_only else [detection]

    selected_channel_codes: list[str] = []
    if request.channel_codes:
        if detection["provider"] != "hotelrunner":
            raise HTTPException(
                status_code=409,
                detail={"error_code": "CHANNEL_TARGETING_UNSUPPORTED", "message": "Seçili kanal yöneticisi OTA bazlı hedefli fiyat gönderimini desteklemiyor."},
            )
        selected_channel_codes = await _validated_hotelrunner_channel_codes(tenant_id, request.channel_codes)

    # A deliberately empty HotelRunner selection means "save locally only".
    # No remote ARI write is attempted, so a remote-runtime issue must not
    # prevent the hotel from maintaining its own PMS calendar.
    remote_delivery_requested = detection["provider"] != "hotelrunner" or bool(selected_channel_codes)

    # The screen opens with either module; each destination needs its own,
    # checked before anything is saved or sent.
    if targets and remote_delivery_requested:
        await require_tenant_module(tenant_id, "channel_manager", "OTA kanallarına fiyat göndermek için Kanal Yöneticisi modülü gerekli. Yalnız acentelere göndermeyi seçebilirsiniz.")
    if request.agency_ids:
        await require_tenant_module(tenant_id, "agency_extranet", "Acentelere fiyat paylaşmak için Acente Extranet modülü gerekli.")
        await _require_contracted_agency_targets(tenant_id, request.agency_ids, request.start_date, request.end_date)
    runtime_block = _ari_write_block_for_targets(targets) if remote_delivery_requested else ""
    if runtime_block:
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": runtime_block,
                "delivery_state": "BLOCKED",
                "provider_status_class": "NOT_SENT",
                "provider_write_count": 0,
            },
        )

    logger.info(
        "[UNIFIED] bulk-grid-update fan-out targets=%s tenant=%s primary=%s",
        [t["provider"] for t in targets],
        tenant_id,
        detection["provider"],
    )

    # Standalone agency distribution intentionally has no channel target. Keep
    # the synthetic provider selected above instead of indexing the empty
    # target list; downstream code only needs its provider type to choose the
    # local calendar collection.
    provider_type = detection["provider"]
    now = datetime.now(UTC).isoformat()

    # Build pairs
    per_room_map = {}
    if request.per_room_values:
        for prv in request.per_room_values:
            per_room_map[prv.room_type_code] = prv

    pairs = []
    if request.per_room_values:
        for prv in request.per_room_values:
            for rp_code in prv.rate_plan_codes:
                pairs.append((prv.room_type_code, rp_code))
    elif request.selections:
        for sel in request.selections:
            for rp_code in sel.rate_plan_codes:
                pairs.append((sel.room_type_code, rp_code))
    elif request.room_type_codes and request.rate_plan_codes:
        for rt_code in request.room_type_codes:
            for rp_code in request.rate_plan_codes:
                pairs.append((rt_code, rp_code))

    selected_days_set = set(request.selected_days) if request.selected_days is not None else None
    if selected_days_set is not None and not selected_days_set:
        raise HTTPException(status_code=422, detail="En az bir gün seçilmelidir")
    if selected_days_set is not None and not selected_days_set.issubset(set(range(7))):
        raise HTTPException(status_code=422, detail="Geçersiz gün seçimi")
    try:
        parsed_start = datetime.strptime(request.start_date, "%Y-%m-%d").date()
        parsed_end = datetime.strptime(request.end_date, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Geçersiz tarih biçimi") from exc
    if parsed_end < parsed_start:
        raise HTTPException(status_code=422, detail="Bitiş tarihi başlangıç tarihinden önce olamaz")
    if remaining_availability and (parsed_start.isoformat() != request.start_date or parsed_end.isoformat() != request.end_date):
        raise HTTPException(422, detail="Geçerli YYYY-MM-DD tarihleri seçin.")
    update_fields = set(request.update_fields)
    _validate_los_updates(request, provider_type)
    _validate_agency_restrictions(request.agency_ids, update_fields)

    # PMS-only room types (not known to the channel manager) are sold to
    # agencies only and must never be sent to the provider.
    provider_pairs = pairs
    if provider_type in ("exely", "hotelrunner"):
        provider_codes = await _writable_provider_room_codes(tenant_id, detection)
        provider_pairs = [pair for pair in pairs if pair[0] in provider_codes]
        if len(provider_pairs) != len(pairs) and not request.agency_ids:
            raise HTTPException(status_code=422, detail="Yalnız acente oda tipleri için en az bir acente seçin; bu tipler kanal yöneticisine gönderilmez.")

    # HotelRunner's public inventory API accepts only the base rate. Guest and
    # child supplements are derived from the property's HotelRunner pricing
    # setup. Fail closed for rate writes until an operator has explicitly
    # attested that the provider-side rule matches the Syroce rule.
    if "rate" in update_fields and any(t["provider"] == "hotelrunner" for t in targets):
        selected_room_types = sorted({room_type for room_type, _ in pairs})
        mappings = await db.hotelrunner_room_mappings.find(
            {"tenant_id": tenant_id, "pms_room_type": {"$in": selected_room_types}},
            {"_id": 0, "pms_room_type": 1, "hr_inv_code": 1},
        ).to_list(200)
        remote_by_local = {str(row["pms_room_type"]): str(row["hr_inv_code"]) for row in mappings if row.get("pms_room_type") and row.get("hr_inv_code")}
        candidate_codes = sorted(set(selected_room_types) | set(remote_by_local.values()))
        pricing_docs = await db.hr_pricing_settings.find(
            {"tenant_id": tenant_id, "room_type_code": {"$in": candidate_codes}},
            {"_id": 0, "room_type_code": 1, "pricing_type": 1, "provider_pricing_verified": 1},
        ).to_list(200)
        unsafe_room_types = _unsafe_hotelrunner_room_types(selected_room_types, mappings, pricing_docs)
        if unsafe_room_types:
            codes = ", ".join(unsafe_room_types)
            raise HTTPException(
                status_code=409,
                detail=(f"HotelRunner yalnız taban fiyat kabul eder. Önce HotelRunner panelindeki ek yetişkin/çocuk kurallarının Syroce ile eşleştiğini doğrulayın: {codes}"),
            )

    if "rate" in update_fields and provider_pairs and any(t["provider"] == "exely" for t in targets):
        pricing_docs = await db.pricing_settings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)
        mappings = await db.exely_room_mappings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)
        unsafe = _unsafe_exely_room_types(sorted({code for code, _ in provider_pairs}), mappings, pricing_docs)
        if unsafe:
            raise HTTPException(status_code=409, detail="Önce Exely yerleşim tarifelerini ve çocuk yaş aralıklarını kontrol edip kaydedin; yalnız taban fiyat kullanıyorsanız mevcut kişi/çocuk kurallarının Exely paneliyle eşleşmesini onaylayın: " + ", ".join(unsafe))
        for code in sorted({code for code, _ in provider_pairs}):
            rv = per_room_map.get(code)
            _exely_price_occupancy(code, mappings, pricing_docs, rv.rate_number_of_guests if rv else request.rate_number_of_guests)

    remaining_plan = None
    if remaining_availability:
        from domains.channel_manager.remaining_availability import prepare_exely_remaining_values

        if len(per_room_map) != len(request.per_room_values or []):
            raise HTTPException(422, detail="Aynı oda tipi birden fazla gönderilemez.")
        remaining_plan = await prepare_exely_remaining_values(
            db, tenant_id, pairs,
            {rt: per_room_map[rt].availability if rt in per_room_map else request.availability for rt, _ in pairs},
            request.start_date, request.end_date, selected_days_set,
        )

    # Build and validate every mapped envelope before any local/agency write.
    # Keep small selections together; larger price selections use coarse
    # plan groups without dropping any room, period or accommodation price.
    exely_plan = None
    if provider_pairs and any(target["provider"] == "exely" for target in targets):
        exely_target = next(target for target in targets if target["provider"] == "exely")
        exely_plan = await _prepare_exely_push(
            tenant_id, exely_target["connection"], request, provider_pairs, per_room_map,
            update_fields, selected_days_set,
            remaining_values=remaining_plan.remaining_values if remaining_plan is not None else None,
        )
        exely_plan = _validate_exely_push_plan(exely_plan)

    # Determine which calendar collection to use
    cal_collection = "hr_rate_calendar" if provider_type == "hotelrunner" else "rate_calendar"

    total_room_types_set = set()
    bulk_ops = []
    saved = 0

    for rt_code, rp_code in pairs:
        total_room_types_set.add(rt_code)
        rv = per_room_map.get(rt_code)

        v_rate = rv.rate if rv else request.rate
        v_avail = rv.availability if rv else request.availability
        v_min = rv.min_stay if rv else request.min_stay
        v_min_arrival = rv.min_los_arrival if rv else request.min_los_arrival
        v_max = rv.max_stay if rv else request.max_stay
        v_stop = rv.stop_sell if rv else request.stop_sell
        v_cta = rv.cta if rv else request.cta
        v_ctd = rv.ctd if rv else request.ctd

        d = datetime.strptime(request.start_date, "%Y-%m-%d").date()
        end = datetime.strptime(request.end_date, "%Y-%m-%d").date()

        while d <= end:
            js_dow = d.isoweekday() % 7
            if selected_days_set is not None and js_dow not in selected_days_set:
                d += timedelta(days=1)
                continue

            ds = d.strftime("%Y-%m-%d")
            set_fields = {
                "tenant_id": tenant_id,
                "room_type_code": rt_code,
                "rate_plan_code": rp_code,
                "date": ds,
                "updated_at": now,
                "updated_by": current_user.id,
            }

            if "rate" in update_fields and v_rate is not None:
                set_fields["rate"] = v_rate
                if exely_plan and rt_code in exely_plan.get("price_occupancies", {}):
                    set_fields["rate_number_of_guests"] = exely_plan["price_occupancies"][rt_code]
                    set_fields["rate_guest_prices"] = exely_plan["price_guest_prices"][rt_code]
            if "availability" in update_fields:
                if remaining_plan is not None:
                    set_fields["availability"] = remaining_plan.base_values[(rt_code, ds)]
                    set_fields["availability_mode"] = remaining_plan.modes[rt_code]
                elif v_avail is not None:
                    set_fields["availability"] = v_avail
                    # A legacy client must not accidentally inherit a prior
                    # operator's explicit overbooking authorization.
                    set_fields["availability_mode"] = None
                if "availability" in set_fields:
                    # Price/restriction edits also change updated_at. Keep
                    # inventory provenance independent so later divergence
                    # investigations can identify the actual stock edit.
                    set_fields.update({
                        "availability_updated_at": now,
                        "availability_updated_by": current_user.id,
                        "availability_source": "unified_remaining" if remaining_plan is not None else "unified_base",
                    })
            if "min_stay" in update_fields and v_min is not None:
                set_fields["min_stay"] = v_min
            if "min_los_arrival" in update_fields and v_min_arrival is not None:
                set_fields["min_los_arrival"] = v_min_arrival
            if "max_stay" in update_fields and v_max is not None:
                set_fields["max_stay"] = v_max
            if "stop_sell" in update_fields and v_stop is not None:
                set_fields["stop_sell"] = v_stop
            if "cta" in update_fields and v_cta is not None:
                set_fields["cta"] = v_cta
            if "ctd" in update_fields and v_ctd is not None:
                set_fields["ctd"] = v_ctd

            bulk_ops.append(
                UpdateOne(
                    {"tenant_id": tenant_id, "room_type_code": rt_code, "rate_plan_code": rp_code, "date": ds},
                    {"$set": set_fields},
                    upsert=True,
                )
            )
            saved += 1
            d += timedelta(days=1)

    # Save to main rate calendar (the hotel/channel calendar). Agency-only
    # distribution must not change the hotel's own or channel prices.
    if bulk_ops and not request.agencies_only:
        await db[cal_collection].bulk_write(bulk_ops, ordered=False)
    if request.agencies_only:
        saved = 0

    # Push to every resolved channel provider (background)
    channel_push_count = 0
    provider_delivery_results: list[dict] = []
    for tgt in (targets if provider_pairs else []):
        # Rate Manager eskiden kanal seçimi olmadan HotelRunner'a gönderiyor ve
        # sağlayıcının tüm bağlı OTA'larına yayılıyordu. Seçim yoksa bu işlem
        # yalnızca yerel takvimi günceller; kullanıcı açıkça OTA seçmelidir.
        if tgt["provider"] == "hotelrunner" and not selected_channel_codes:
            provider_delivery_results.append(
                {"provider": "hotelrunner", "delivery_state": "NOT_SENT", "task_count": 0}
            )
            continue
        try:
            if tgt["provider"] == "hotelrunner":
                cnt = await _push_to_hotelrunner(
                    tenant_id,
                    request,
                    provider_pairs,
                    per_room_map,
                    update_fields,
                    selected_days_set,
                    selected_channel_codes,
                )
                delivery_state = "SCHEDULED" if cnt else "NOT_SENT"
            else:
                exely_delivery = await _push_to_exely(
                    tenant_id,
                    tgt["connection"],
                    request,
                    provider_pairs,
                    per_room_map,
                    update_fields,
                    selected_days_set,
                    remaining_values=remaining_plan.remaining_values if remaining_plan is not None else None,
                    prepared_plan=exely_plan,
                )
                cnt = exely_delivery["task_count"]
                delivery_state = exely_delivery["delivery_state"]
            channel_push_count += cnt or 0
            delivery_result = {
                "provider": tgt["provider"],
                "delivery_state": delivery_state,
                "task_count": cnt or 0,
            }
            if tgt["provider"] == "exely":
                delivery_result.update(exely_delivery)
            provider_delivery_results.append(delivery_result)
        except Exception as e:
            logger.error("[UNIFIED] %s push exception_class=%s", tgt["provider"], type(e).__name__)
            provider_delivery_results.append(
                {
                    "provider": tgt["provider"],
                    "delivery_state": "NOT_SENT",
                    "task_count": 0,
                }
            )

    # Push to agencies (background)
    agency_push_count = 0
    if request.agency_ids:
        agency_push_count = await _push_to_agencies(
            tenant_id,
            request.agency_ids,
            pairs,
            per_room_map,
            request,
            update_fields,
            selected_days_set,
            now,
            current_user.id,
            rate_currency=await _agency_rate_currency(tenant_id, detection, request.agencies_only),
        )

    delivery_summary = _provider_delivery_summary(provider_delivery_results)
    msg = f"{saved} kayit guncellendi"
    if delivery_summary["provider_verified"]:
        msg += ", provider teslimati dogrulandi"
    elif delivery_summary["provider_delivery_state"] == "PARTIAL":
        msg += ", provider teslimati kismen tamamlandi"
    elif channel_push_count > 0:
        msg += ", kanal teslimati kuyruga alindi; provider sonucu henuz dogrulanmadi"
    else:
        msg += ", provider teslimati baslatilmadi"
    if agency_push_count > 0:
        msg += f", {agency_push_count} acenteye fiyat iletildi"

    return {
        "saved": saved,
        "price_occupancies": exely_plan.get("price_occupancies", {}) if exely_plan else {},
        "price_guest_prices": exely_plan.get("price_guest_prices", {}) if exely_plan else {},
        "availability_input_mode": "remaining" if remaining_availability else "base",
        "availability_modes": remaining_plan.modes if remaining_plan is not None else {},
        "provider": provider_type,
        "channel_push_count": channel_push_count,
        "provider_delivery": provider_delivery_results,
        **delivery_summary,
        "agency_push_count": agency_push_count,
        "selected_channel_codes": selected_channel_codes,
        "total_room_types": len(total_room_types_set),
        "message": msg,
    }


async def _push_to_hotelrunner(tenant_id, request, pairs, per_room_map, update_fields, selected_days_set, selected_channel_codes):
    """HotelRunner'a arka planda push gonder."""
    try:
        from domains.channel_manager.providers.hotelrunner.factory import get_provider as _get_provider

        logger.info("[UNIFIED] HR delivery preparation started")
        provider, conn = await _get_provider(tenant_id)
        if not provider:
            logger.warning("[UNIFIED] HR provider unavailable")
            return 0
        logger.info("[UNIFIED] HR provider alindi, environment=%s", conn.get("environment", "?"))
    except Exception as e:
        logger.error("[UNIFIED] HR provider creation failed: %s", type(e).__name__)
        return 0

    cached_rooms = conn.get("cached_rooms", [])
    pms_to_inv = {}
    for cr in cached_rooms:
        pms_code = cr.get("pms_code", "")
        inv = cr.get("inv_code", "")
        if pms_code and inv:
            pms_to_inv[pms_code] = inv
    logger.info("[UNIFIED] HR room mappings loaded: count=%d", len(pms_to_inv))

    from domains.channel_manager.hr_push_queue_worker import enqueue_failed_push, schedule_auto_retry
    from domains.channel_manager.hr_rate_manager_router import _push_with_retry

    pushed_room_types = set()
    push_tasks = []

    for rt_code, _ in pairs:
        if rt_code in pushed_room_types:
            continue
        pushed_room_types.add(rt_code)

        hr_inv_code = pms_to_inv.get(rt_code, rt_code)

        rv = per_room_map.get(rt_code)
        push_rate = (rv.rate if rv else request.rate) if "rate" in update_fields else None
        push_avail = (rv.availability if rv else request.availability) if "availability" in update_fields else None
        push_stop = (rv.stop_sell if rv else request.stop_sell) if "stop_sell" in update_fields else None
        push_min = (rv.min_stay if rv else request.min_stay) if "min_stay" in update_fields else None
        push_max = (rv.max_stay if rv else request.max_stay) if "max_stay" in update_fields else None
        push_cta = (rv.cta if rv else request.cta) if "cta" in update_fields else None
        push_ctd = (rv.ctd if rv else request.ctd) if "ctd" in update_fields else None

        push_tasks.append(
            {
                "rt": hr_inv_code,
                "pms_rt": rt_code,
                "rate": push_rate,
                "avail": push_avail,
                "stop": push_stop,
                "minstay": push_min,
                "maxstay": push_max,
                "cta": push_cta,
                "ctd": push_ctd,
                "start_date": request.start_date,
                "end_date": request.end_date,
                "days": sorted(selected_days_set) if selected_days_set else None,
                "channel_codes": selected_channel_codes,
            }
        )

    if push_tasks:

        async def _single_push(t, prov, tenant):
            try:
                logger.info("[UNIFIED] HR delivery started")
                result = await _push_with_retry(
                    prov,
                    tenant,
                    t["rt"],
                    t["start_date"],
                    t["end_date"],
                    rate=t["rate"],
                    avail=t["avail"],
                    stop=t["stop"],
                    minstay=t["minstay"],
                    maxstay=t["maxstay"],
                    cta=t["cta"],
                    ctd=t["ctd"],
                    days=t["days"],
                    channel_codes=t["channel_codes"],
                )
                logger.info(
                    "[UNIFIED] HR delivery finished: state=%s",
                    result.get("delivery_state", "unknown"),
                )
                return t, result
            except Exception as e:
                logger.error("[UNIFIED] HR delivery failed: %s", type(e).__name__)
                return t, {
                    "success": False,
                    "error": f"ARI_DELIVERY_{type(e).__name__.upper()}",
                    "delivery_state": "ambiguous",
                }

        async def _bg(tasks, prov, t_id):
            logger.info("[UNIFIED] HR background delivery starting: tasks=%d", len(tasks))
            for index, task in enumerate(tasks):
                _, result = await _single_push(task, prov, t_id)
                if result.get("success"):
                    continue
                if result.get("provider_status_class") == "RATE_LIMITED":
                    retry_after = result.get("retry_after_seconds", 65)
                    for remaining in tasks[index:]:
                        await enqueue_failed_push(
                            t_id,
                            remaining["rt"],
                            remaining["start_date"],
                            remaining["end_date"],
                            rate=remaining["rate"],
                            avail=remaining["avail"],
                            stop=remaining["stop"],
                            minstay=remaining["minstay"],
                            maxstay=remaining["maxstay"],
                            cta=remaining["cta"],
                            ctd=remaining["ctd"],
                            days=remaining.get("days"),
                            channel_codes=remaining.get("channel_codes"),
                            error=result.get("error", ""),
                            retry_after_seconds=retry_after,
                        )
                    await schedule_auto_retry(t_id, retry_after + 5)
                break
            logger.info("[UNIFIED] HR background push tamamlandi")

        asyncio.create_task(_bg(push_tasks, provider, tenant_id))

    return len(push_tasks)


def _selected_date_ranges(start_date: str, end_date: str, selected_days_set: set[int] | None) -> list[tuple[str, str]]:
    """Return only selected calendar days, merged into contiguous ranges."""
    cursor = datetime.strptime(start_date, "%Y-%m-%d").date()
    end = datetime.strptime(end_date, "%Y-%m-%d").date()
    ranges: list[tuple[str, str]] = []
    range_start = None
    previous = None
    while cursor <= end:
        selected = selected_days_set is None or cursor.isoweekday() % 7 in selected_days_set
        if selected:
            if range_start is None:
                range_start = cursor
            previous = cursor
        elif range_start is not None:
            ranges.append((range_start.isoformat(), previous.isoformat()))
            range_start = previous = None
        cursor += timedelta(days=1)
    if range_start is not None:
        ranges.append((range_start.isoformat(), previous.isoformat()))
    return ranges


async def _prepare_exely_push(tenant_id, conn, request, pairs, per_room_map, update_fields, selected_days_set, *, remaining_values=None):
    """Prepare exact Exely envelopes without local or provider mutation.

    Frontend grid'i HotelRunner tabanli oda kodlari (HR:xxx) ile geliyor.
    Exely'nin kendi room_code + rate_plan_code'larina ceviriyoruz:
      HR:xxx -> hotelrunner_room_mappings.pms_room_type_name -> exely_room_mappings.exely_room_code
      rate_plan -> Exely connection'daki rate_plans listesi.
    """
    hotel_code = str(conn.get("hotel_code") or "")
    if not hotel_code:
        logger.warning("[UNIFIED] Exely mapping_state=missing mapping_type=property")
        return {"task_count": 0, "delivery_state": "NOT_SENT", "provider_verified": False, "provider_write_count": 0}
    # ── HR room code (HR:xxx / xxx) -> pms_room_type -> exely_room_code ──
    # Birincil kaynak: HotelRunner connection.cached_rooms
    hr_to_pms: dict[str, str] = {}
    try:
        hr_conn = await db.hotelrunner_connections.find_one(
            {"tenant_id": tenant_id},
            {"_id": 0, "cached_rooms": 1},
        )
        if hr_conn:
            for cr in hr_conn.get("cached_rooms") or []:
                inv = cr.get("inv_code") or ""
                pms = cr.get("pms_code") or ""
                if not inv or not pms:
                    continue
                # Hem "HR:1271568" hem "1271568" formatlarini kaydet
                hr_to_pms[inv] = pms
                if inv.startswith("HR:"):
                    hr_to_pms[inv.split(":", 1)[1]] = pms
    except Exception as exc:
        logger.warning("[UNIFIED] Exely room_cache_read_failed exception_class=%s", type(exc).__name__)

    # Fallback: birlesik room_mappings (provider=hotelrunner)
    rt_codes_norm = sorted({rt for rt, _ in pairs} | {rt.split(":", 1)[1] for rt, _ in pairs if rt.startswith("HR:")})
    missing = [c for c in rt_codes_norm if c not in hr_to_pms]
    if missing:
        rm = await db.room_mappings.find(
            {"tenant_id": tenant_id, "provider": "hotelrunner", "provider_room_code": {"$in": missing}, "is_active": True},
            {"_id": 0, "provider_room_code": 1, "pms_room_type_name": 1, "pms_room_type_id": 1},
        ).to_list(200)
        for m in rm:
            pms_name = m.get("pms_room_type_name") or m.get("pms_room_type_id")
            code = m.get("provider_room_code")
            if pms_name and code and code not in hr_to_pms:
                hr_to_pms[code] = pms_name

    pms_types = sorted(set(hr_to_pms.values()))
    pms_to_exely_codes: dict[str, list[str]] = {}
    mapping_controls: dict[tuple[str, str], dict] = {}
    # 1) Birincil: exely_room_mappings (legacy/exely_router seması)
    exely_mappings = await db.exely_room_mappings.find(
        {"tenant_id": tenant_id},
        {
            "_id": 0,
            "pms_room_type": 1,
            "exely_room_code": 1,
            "exely_rate_plan_code": 1,
            "pms_api_room_code": 1,
            "pms_api_rate_plan_code": 1,
            "sync_availability": 1,
            "sync_price": 1,
            "sync_restrictions": 1,
        },
    ).to_list(200)
    for m in exely_mappings:
        rc = m.get("exely_room_code", "")
        rp = m.get("exely_rate_plan_code", "")
        pt = m.get("pms_room_type", "")
        if rc and pt:
            if rc not in pms_to_exely_codes.get(pt, []):
                pms_to_exely_codes.setdefault(pt, []).append(rc)
        if rc and rp:
            mapping_controls[(str(rc), str(rp))] = m
    # 2) Birlesik room_mappings (provider=exely): provider_room_id -> Exely API kodu
    rm_exely = await db.room_mappings.find(
        {"tenant_id": tenant_id, "provider": "exely", "provider_room_code": {"$in": pms_types}, "is_active": True},
        {"_id": 0, "provider_room_code": 1, "provider_room_id": 1},
    ).to_list(200)
    for m in rm_exely:
        ex_code = m.get("provider_room_id") or m.get("provider_room_code")
        pt = m.get("provider_room_code", "")
        if ex_code and pt and ex_code not in pms_to_exely_codes.get(pt, []):
            pms_to_exely_codes.setdefault(pt, []).append(ex_code)

    # Exely connection'in kendi room_code'lari (Exely sekmesinden gelen pair'lar zaten bu formatta)
    native_exely_codes: set[str] = set()
    for rt in conn.get("room_types") or []:
        c = rt.get("code")
        if c:
            native_exely_codes.add(str(c))
    for codes in pms_to_exely_codes.values():
        for c in codes:
            native_exely_codes.add(str(c))

    # Frontend hangi rate plan'lari sectiyse onlari kullan (Exely sekmesinden geldigi icin
    # rate_plan_code zaten Exely plan ID'si). Liste bossa connection'daki tum planlara fallback.
    selected_exely_plans = sorted({str(rp_code) for _, rp_code in pairs if rp_code})
    conn_exely_plans = [rp.get("code") for rp in (conn.get("rate_plans") or []) if rp.get("code")]
    # The persisted room/rate mapping is the authorization source for ARI.
    # Discovery data may be stale, so it must never exclude an explicitly
    # mapped Exely rate plan from a price or restriction update.
    mapped_plan_set = {rate_code for _room_code, rate_code in mapping_controls}
    valid_plan_set = {str(p) for p in conn_exely_plans} | mapped_plan_set
    if valid_plan_set and selected_exely_plans:
        # Only accept plans known either by current discovery or a persisted
        # explicit mapping.  This still fails closed for an arbitrary plan.
        filtered = [p for p in selected_exely_plans if str(p) in valid_plan_set]
        if not filtered:
            logger.warning("[UNIFIED] Exely mapping_state=missing mapping_type=rate_plan")
            return {"task_count": 0, "delivery_state": "NOT_SENT", "provider_verified": False, "provider_write_count": 0}
        exely_rate_plans = filtered
    else:
        exely_rate_plans = conn_exely_plans

    if not exely_rate_plans:
        logger.warning("[UNIFIED] Exely mapping_state=missing mapping_type=rate_plan")
        return {"task_count": 0, "delivery_state": "NOT_SENT", "provider_verified": False, "provider_write_count": 0}

    logger.info(
        "[UNIFIED] Exely mapping_state=ready room_mapping_count=%d rate_plan_count=%d",
        len(pms_to_exely_codes),
        len(exely_rate_plans),
    )

    # rt_code -> liste[Exely room code] cevirisini yap (HR akisi VEYA dogrudan Exely akisi)
    seen_exely_for_rt: dict[str, list[str]] = {}
    for rt_code, _rp_code_ignored in pairs:
        if rt_code in seen_exely_for_rt:
            continue
        rt_str = str(rt_code)
        # 1) Dogrudan Exely kodu mu? (Exely sekmesinden gelen kayit)
        if rt_str in native_exely_codes:
            seen_exely_for_rt[rt_code] = [rt_str]
            continue
        # 2) HR akisi: HR:xxx / xxx -> PMS -> Exely
        hr_only = rt_str.split(":", 1)[1] if rt_str.startswith("HR:") else rt_str
        pms_type = hr_to_pms.get(hr_only)
        if not pms_type:
            logger.warning("[UNIFIED] Exely mapping_state=missing mapping_type=room")
            continue
        exely_codes = pms_to_exely_codes.get(pms_type) or []
        if not exely_codes:
            logger.warning("[UNIFIED] Exely mapping_state=missing mapping_type=provider_room")
            continue
        seen_exely_for_rt[rt_code] = exely_codes

    mapped_targets: list[tuple[str, str, str]] = []
    mapped_seen: set[tuple[str, str]] = set()
    for rt_code, requested_plan in pairs:
        exely_codes = seen_exely_for_rt.get(rt_code) or []
        plans = [str(requested_plan)] if requested_plan else [str(plan) for plan in exely_rate_plans]
        for ex_code in exely_codes:
            for rp in plans:
                if valid_plan_set and rp not in valid_plan_set:
                    continue
                remote_key = (str(ex_code), rp)
                # A provider room/rate pair must be explicitly mapped. Cached
                # discovery data alone is not authorization to write ARI.
                if remote_key not in mapping_controls:
                    logger.warning("[UNIFIED] Exely mapping_state=missing mapping_type=room_rate_pair")
                    continue
                if remote_key in mapped_seen:
                    continue
                mapped_seen.add(remote_key)
                mapped_targets.append((str(rt_code), str(ex_code), rp))

    _cur_code, _ = await get_tenant_currency(tenant_id)
    push_currency = conn.get("currency") or _cur_code
    date_ranges = _selected_date_ranges(request.start_date, request.end_date, selected_days_set)
    price_occupancies = {}
    price_guest_prices = {}
    if "rate" in update_fields:
        pricing_docs = await db.pricing_settings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)
        for code, _ex_code, _rp in mapped_targets:
            rv = per_room_map.get(code)
            price_occupancies[code] = _exely_price_occupancy(
                code, exely_mappings, pricing_docs, rv.rate_number_of_guests if rv else request.rate_number_of_guests,
            )
            price_guest_prices[code] = _exely_guest_prices(
                code, exely_mappings, pricing_docs, price_occupancies[code],
                rv.rate if rv else request.rate, push_currency,
                rv.rate_guest_prices if rv else request.rate_guest_prices,
            )
    availability_messages = []
    rate_messages = []
    restriction_messages = []

    restriction_fields = {
        "stop_sell": "stop_sell",
        "min_stay": "min_los",
        "min_los_arrival": "min_los_arrival",
        "max_stay": "max_los",
        "cta": "cta",
        "ctd": "ctd",
    }
    invalid_mapping_targets = 0
    price_blocked_plans = []
    for rt_code, ex_code, rp in mapped_targets:
        controls = mapping_controls[(ex_code, rp)]
        api_room_code = str(controls.get("pms_api_room_code") or "").strip()
        api_rate_code = str(controls.get("pms_api_rate_plan_code") or "").strip()
        # The grid uses Exely's displayed ARI IDs to identify an authorized
        # mapping, while PMSConnect writes use that mapping's PMS API pair.
        # Never combine one API alias with one displayed identifier.
        if bool(api_room_code) != bool(api_rate_code):
            logger.warning("[UNIFIED] Exely mapping_state=invalid mapping_type=partial_api_pair")
            invalid_mapping_targets += 1
            continue
        wire_room_code = api_room_code or ex_code
        wire_rate_code = api_rate_code or rp
        if rt_code in price_guest_prices:
            try:
                validate_placement_inventory(price_guest_prices[rt_code], conn, ex_code, wire_room_code)
            except ValueError as exc:
                raise HTTPException(422, detail={"error_code": "EXELY_RATE_PLACEMENT_INVENTORY_MISMATCH",
                    "provider_write_count": 0, "message": str(exc) + "; hiçbir kayıt değiştirilmedi."}) from exc
        rv = per_room_map.get(rt_code)
        values = {
            "availability": rv.availability if rv else request.availability,
            "rate": rv.rate if rv else request.rate,
            "stop_sell": rv.stop_sell if rv else request.stop_sell,
            "min_stay": rv.min_stay if rv else request.min_stay,
            "min_los_arrival": rv.min_los_arrival if rv else request.min_los_arrival,
            "max_stay": rv.max_stay if rv else request.max_stay,
            "cta": rv.cta if rv else request.cta,
            "ctd": rv.ctd if rv else request.ctd,
        }
        for range_start, range_end in date_ranges:
            base = {
                "room_type_code": wire_room_code,
                "rate_plan_code": wire_rate_code,
                "start_date": range_start,
                "end_date": range_end,
            }
            if remaining_values is None and controls.get("sync_availability", True) and "availability" in update_fields and values["availability"] is not None:
                availability_messages.append({**base, "availability": values["availability"]})
            if controls.get("sync_price", True) and "rate" in update_fields and values["rate"] is not None:
                if price_upload_allowed(conn, rp, wire_rate_code) is False:
                    price_blocked_plans.append(rp)
                else:
                    rate_messages.append({**base, "rate_amount": values["rate"], "currency": push_currency,
                                          "number_of_guests": price_occupancies[rt_code],
                                          "guest_prices": price_guest_prices[rt_code]})
            for field, operation in restriction_fields.items():
                if controls.get("sync_restrictions", True) and field in update_fields and values[field] is not None:
                    restriction_messages.append({**base, "operation": operation, "value": values[field]})

        if remaining_values is not None and controls.get("sync_availability", True) and "availability" in update_fields:
            from domains.channel_manager.availability_auto_sync import _group_consecutive_dates_with_same_avail

            daily_values = {day: value for (room, day), value in remaining_values.items() if room == rt_code}
            for range_start, range_end, value in _group_consecutive_dates_with_same_avail(sorted(daily_values), daily_values):
                availability_messages.append({"room_type_code": wire_room_code, "rate_plan_code": wire_rate_code,
                                              "start_date": range_start, "end_date": range_end, "availability": value})

    failures = ["EXELY_PARTIAL_API_PAIR"] if invalid_mapping_targets else []
    batches = (
        ("availability_batch", availability_messages),
        ("rate_batch", rate_messages),
        ("restriction_batch", restriction_messages),
    )
    return {"tenant_id": tenant_id, "hotel_code": hotel_code, "batches": batches, "failures": failures,
            "price_occupancies": price_occupancies,
            "price_guest_prices": price_guest_prices,
            "price_blocked_plans": sorted(set(price_blocked_plans))}


def _validate_exely_push_plan(plan):
    if not plan.get("batches"):
        return plan
    if plan.get("price_blocked_plans"):
        raise HTTPException(409, detail={
            "error_code": "EXELY_RATE_PLAN_PRICE_UPLOAD_DISABLED",
            "rate_plan_codes": plan["price_blocked_plans"],
            "message": "Exely seçili fiyat planına doğrudan fiyat yüklemeye izin vermiyor. Oda satırını açıp bu planı seçimden çıkarın; hiçbir kayıt değiştirilmedi.",
            "delivery_state": "BLOCKED", "provider_write_count": 0,
        })
    from domains.channel_manager.providers.exely.ari_delivery import preview_exely_ari

    batches = []
    for operation, messages in plan["batches"]:
        # Validate the entire source, including a later group, before splitting
        # or writing anything. The delivery validator accepts up to 200 rows.
        for offset in range(0, len(messages), 200):
            preview = preview_exely_ari(operation, {
                "tenant_id": plan["tenant_id"], "property_id": plan["hotel_code"], "value": messages[offset:offset + 200],
            })
            if preview.error_code:
                raise HTTPException(422, detail={
                    "error_code": preview.error_code,
                    "message": "Exely gönderim değerleri geçersiz; hiçbir kayıt değiştirilmedi.",
                    "delivery_state": "BLOCKED", "provider_write_count": 0,
                })
        groups = plan_rate_envelopes(messages) if operation == "rate_batch" else [messages]
        for group in groups:
            error = single_envelope_error(operation, group)
            if error:
                raise HTTPException(422, detail={**error, "delivery_state": "BLOCKED", "provider_write_count": 0})
            if group:
                batches.append((operation, group))
    return {**plan, "batches": batches}


async def _wait_exely_batch_slot():
    # Different envelopes must not consume one category's second window
    # together. The Redis quota still coordinates concurrent operators/workers
    # and enforces all longer windows; this wait does not bypass a rejection.
    await asyncio.sleep(1.05)


async def _push_to_exely(tenant_id, conn, request, pairs, per_room_map, update_fields, selected_days_set, *, remaining_values=None, prepared_plan=None):
    from domains.channel_manager.providers.exely.ari_delivery import deliver_exely_ari

    plan = prepared_plan if prepared_plan is not None else await _prepare_exely_push(
        tenant_id, conn, request, pairs, per_room_map, update_fields, selected_days_set, remaining_values=remaining_values,
    )
    if not plan.get("batches"):
        return plan
    plan = _validate_exely_push_plan(plan)
    batches = plan["batches"]
    hotel_code = plan["hotel_code"]
    failures = list(plan["failures"])
    resend_token = str(uuid.uuid4())
    confirmed_messages = 0
    confirmed_writes = 0
    confirmed_batches = 0
    unchanged_batches = 0
    outcome_unknown = False
    for index, (operation, messages) in enumerate(batches):
        if messages:
            if index:
                await _wait_exely_batch_slot()
            try:
                result = await deliver_exely_ari(
                    tenant_id,
                    operation,
                    {
                        "property_id": hotel_code,
                        "value": messages,
                        "operation_identity": f"unified-rate-manager:{resend_token}:{operation}:{index}",
                    },
                    **({"changed_prices_only": True} if operation == "rate_batch" else {}),
                )
            except Exception:
                # Preserve earlier confirmations, never retry an unknown write
                # or relabel the whole selection as NOT_SENT after an exception.
                failures.append("EXELY_ARI_WRITE_OUTCOME_UNKNOWN")
                outcome_unknown = True
                break
            if result.state == "unchanged":
                unchanged_batches += 1
            elif result.success:
                confirmed_messages += result.message_count if result.message_count is not None else len(messages)
                confirmed_writes += result.provider_write_count
                confirmed_batches += 1
            else:
                failures.append(result.error_code or result.state)
                outcome_unknown = result.state in {"ambiguous", "reconciliation_pending", "prepared"} or result.provider_status_class == "WRITE_OUTCOME_UNKNOWN"
                logger.error(
                    "[UNIFIED] Exely batch failed operation=%s delivery_state=%s error_code=%s",
                    operation,
                    result.state,
                    result.error_code,
                )
                # Do not cascade provider cooldown/quota failures or continue
                # after an ambiguous write. An explicit later action is separate.
                break

    task_count = confirmed_messages
    provider_verified = confirmed_batches > 0 and confirmed_batches + unchanged_batches == len(batches) and not failures
    if provider_verified:
        delivery_state = "CONFIRMED"
    elif unchanged_batches and unchanged_batches == len(batches) and not failures:
        delivery_state = "UNCHANGED"
    elif confirmed_messages > 0:
        delivery_state = "PARTIAL"
    elif outcome_unknown:
        delivery_state = "UNKNOWN"
    else:
        delivery_state = "NOT_SENT"
    return {
        "task_count": task_count,
        "delivery_state": delivery_state,
        "provider_verified": provider_verified,
        "provider_write_count": confirmed_writes if provider_verified else None,
        "error_codes": failures,
        "batch_count": len(batches),
        "confirmed_batch_count": confirmed_batches,
        "outcome_unknown": outcome_unknown,
    }


# Every field below is enforced by marketplace_b2b._marketplace_stay_price.
AGENCY_SUPPORTED_FIELDS = frozenset(
    {"rate", "availability", "min_stay", "min_los_arrival", "max_stay", "stop_sell", "cta", "ctd"}
)


async def _require_contracted_agency_targets(tenant_id, agency_ids, start_date, end_date):
    """All-or-nothing authorization, before any local or remote calendar write."""
    from routers.agency_contracts import has_active_contract
    active = {agency['id'] for agency in await _active_agency_docs_for_tenant(tenant_id)}
    for agency_id in set(agency_ids or []):
        if agency_id not in active:
            raise HTTPException(403, 'Seçilen acentelerden en az birinin bu tarih aralığı için yürürlükte sözleşmesi yok; hiçbir hedefe gönderim yapılmadı')
        contract = await has_active_contract(agency_id, tenant_id, start_date, end_date)
        if not contract:
            contract = await db.agency_contracts.find_one({'tenant_id': tenant_id, 'agency_id': agency_id,
                'is_active': True, 'start_date': {'$lte': start_date}, 'end_date': {'$gte': end_date}}, {'_id': 0, 'id': 1})
        if not contract:
            raise HTTPException(403, 'Seçilen acentelerden en az birinin bu tarih aralığı için yürürlükte sözleşmesi yok; hiçbir hedefe gönderim yapılmadı')


def _validate_agency_restrictions(agency_ids, update_fields):
    unsupported = set(update_fields) - AGENCY_SUPPORTED_FIELDS
    if agency_ids and unsupported:
        raise HTTPException(422, "Acente hedefinde henüz desteklenmeyen alanlar: " + ", ".join(sorted(unsupported)) + ". Bu alanları kaldırın veya acente hedeflerini seçimden çıkarın; hiçbir kayıt gönderilmedi.")


async def _push_to_agencies(tenant_id, agency_ids, pairs, per_room_map, request, update_fields, selected_days_set, now, user_id, rate_currency=None):
    """Secilen acentelere fiyat/musaitlik bilgisi kaydet."""
    if not agency_ids:
        return 0
    _validate_agency_restrictions(agency_ids, update_fields)
    await _require_contracted_agency_targets(tenant_id, agency_ids, request.start_date, request.end_date)

    # Verify agencies exist and are active
    active_agencies = await _active_agency_docs_for_tenant(tenant_id)
    selected_ids = set(agency_ids)
    agencies = [agency for agency in active_agencies if agency.get("id") in selected_ids]

    if {a['id'] for a in agencies} != selected_ids:
        raise HTTPException(403, 'Yalnız yürürlükte sözleşmesi olan aktif acentelere fiyat ve müsaitlik paylaşılabilir')

    valid_agency_ids = [a["id"] for a in agencies]

    # Check for agency-specific rate overrides
    overrides = await db.agency_rate_overrides.find(
        {"tenant_id": tenant_id, "agency_id": {"$in": valid_agency_ids}},
        {"_id": 0},
    ).to_list(1000)

    override_map = {}
    for o in overrides:
        key = f"{o['agency_id']}|{o.get('room_type_code', '*')}"
        override_map[key] = o

    bulk_ops = []
    for agency_id in valid_agency_ids:
        for rt_code, rp_code in pairs:
            rv = per_room_map.get(rt_code)
            v_rate = rv.rate if rv else request.rate
            v_avail = rv.availability if rv else request.availability
            v_min = rv.min_stay if rv else request.min_stay
            v_min_arrival = rv.min_los_arrival if rv else request.min_los_arrival
            v_max = rv.max_stay if rv else request.max_stay
            v_stop = rv.stop_sell if rv else request.stop_sell
            v_cta = rv.cta if rv else request.cta
            v_ctd = rv.ctd if rv else request.ctd

            # Apply agency override if exists
            override_key = f"{agency_id}|{rt_code}"
            override_any = f"{agency_id}|*"
            override = override_map.get(override_key) or override_map.get(override_any)

            if override and v_rate is not None and "rate" in update_fields:
                if override.get("fixed_rate") is not None:
                    v_rate = override["fixed_rate"]
                elif override.get("rate_multiplier") is not None:
                    v_rate = round(v_rate * override["rate_multiplier"], 2)

            d = datetime.strptime(request.start_date, "%Y-%m-%d").date()
            end = datetime.strptime(request.end_date, "%Y-%m-%d").date()

            while d <= end:
                js_dow = d.isoweekday() % 7
                if selected_days_set is not None and js_dow not in selected_days_set:
                    d += timedelta(days=1)
                    continue

                ds = d.strftime("%Y-%m-%d")
                set_fields = {
                    "tenant_id": tenant_id,
                    "agency_id": agency_id,
                    "room_type_code": rt_code,
                    "rate_plan_code": rp_code,
                    "date": ds,
                    "updated_at": now,
                    "updated_by": user_id,
                }

                if "rate" in update_fields and v_rate is not None:
                    set_fields["rate"] = v_rate
                    if rate_currency:
                        set_fields["currency"] = rate_currency
                if "availability" in update_fields and v_avail is not None:
                    set_fields["availability"] = v_avail
                if "min_stay" in update_fields and v_min is not None:
                    set_fields["min_stay"] = v_min
                if "stop_sell" in update_fields and v_stop is not None:
                    set_fields["stop_sell"] = v_stop
                if "min_los_arrival" in update_fields and v_min_arrival is not None:
                    set_fields["min_los_arrival"] = v_min_arrival
                if "max_stay" in update_fields and v_max is not None:
                    set_fields["max_stay"] = v_max
                if "cta" in update_fields and v_cta is not None:
                    set_fields["cta"] = v_cta
                if "ctd" in update_fields and v_ctd is not None:
                    set_fields["ctd"] = v_ctd

                bulk_ops.append(
                    UpdateOne(
                        {"tenant_id": tenant_id, "agency_id": agency_id, "room_type_code": rt_code, "rate_plan_code": rp_code, "date": ds},
                        {"$set": set_fields},
                        upsert=True,
                    )
                )
                d += timedelta(days=1)

    if bulk_ops:
        await db.agency_rate_calendar.bulk_write(bulk_ops, ordered=False)

    # Notify subscribed agency webhooks (rates.updated / availability.updated)
    # so external programs (e.g. Syroce Agency) can invalidate their cache
    # instead of polling. Best-effort; webhook_retry_service handles DLQ.
    try:
        from routers.webhook_retry_service import fire_webhooks_with_retry

        events_to_fire = []
        if "rate" in update_fields:
            events_to_fire.append("rates.updated")
        if set(update_fields) & {"availability", "stop_sell", "min_stay", "min_los_arrival", "max_stay", "cta", "ctd"}:
            events_to_fire.append("availability.updated")
        if events_to_fire:
            payload_base = {
                "tenant_id": tenant_id,
                "date_range": {"start": request.start_date, "end": request.end_date},
                "room_type_codes": sorted({rt for rt, _ in pairs}),
                "rate_plan_codes": sorted({rp for _, rp in pairs}),
                "fields_changed": sorted(update_fields),
                "updated_at": now,
            }
            for agency_id in valid_agency_ids:
                payload = dict(payload_base, agency_id=agency_id)
                for ev in events_to_fire:
                    asyncio.create_task(fire_webhooks_with_retry(tenant_id, agency_id, ev, payload))
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("agency rates webhook dispatch failed: %s", exc)

    return len(valid_agency_ids)


# ── Agency Endpoints ─────────────────────────────────────────────


@router.get("/agencies")
async def list_agencies_for_rates(current_user: User = Depends(get_current_user)):
    """Fiyat iletilecek sözleşmeli acenteler; kararlar beş dakika önbellekte kalmaz."""
    tenant_id = current_user.tenant_id

    agencies = await _active_agency_docs_for_tenant(tenant_id)

    # Get override counts per agency
    for agency in agencies:
        override_count = await db.agency_rate_overrides.count_documents({"tenant_id": tenant_id, "agency_id": agency["id"]})
        agency["has_custom_rates"] = override_count > 0
        agency["override_count"] = override_count

        # Last rate push date
        last_push = await db.agency_rate_calendar.find_one(
            {"tenant_id": tenant_id, "agency_id": agency["id"]},
            {"_id": 0, "updated_at": 1},
            sort=[("updated_at", -1)],
        )
        agency["last_rate_push"] = last_push.get("updated_at") if last_push else None

    return {"agencies": agencies}


@router.get("/agency-rates/{agency_id}")
async def get_agency_rate_overrides(
    agency_id: str,
    current_user: User = Depends(get_current_user),
):
    """Acente bazli ozel fiyat tanimlarini getir."""
    tenant_id = current_user.tenant_id

    overrides = await db.agency_rate_overrides.find(
        {"tenant_id": tenant_id, "agency_id": agency_id},
        {"_id": 0},
    ).to_list(200)

    return {"agency_id": agency_id, "overrides": overrides}


@router.post("/agency-rates")
async def set_agency_rate_overrides(
    request: AgencyRateOverrideRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),  # v101 DW
):
    """Acente bazli ozel fiyat tanimla."""
    tenant_id = current_user.tenant_id
    await require_tenant_module(tenant_id, "agency_extranet", "Acenteye özel fiyat için Acente Extranet modülü gerekli.")
    today = datetime.now(UTC).date().isoformat()
    await _require_contracted_agency_targets(tenant_id, [item.agency_id for item in request.overrides], today, today)
    now = datetime.now(UTC).isoformat()
    saved = 0

    for override in request.overrides:
        doc = {
            "tenant_id": tenant_id,
            "agency_id": override.agency_id,
            "room_type_code": override.room_type_code,
            "rate_plan_code": override.rate_plan_code or "*",
            "updated_at": now,
            "updated_by": current_user.id,
        }
        if override.rate_multiplier is not None:
            doc["rate_multiplier"] = override.rate_multiplier
        if override.fixed_rate is not None:
            doc["fixed_rate"] = override.fixed_rate
        if override.start_date:
            doc["start_date"] = override.start_date
        if override.end_date:
            doc["end_date"] = override.end_date

        await db.agency_rate_overrides.update_one(
            {
                "tenant_id": tenant_id,
                "agency_id": override.agency_id,
                "room_type_code": override.room_type_code,
                "rate_plan_code": override.rate_plan_code or "*",
            },
            {"$set": doc},
            upsert=True,
        )
        saved += 1

    return {"saved": saved, "message": f"{saved} acente fiyat tanimi kaydedildi"}


@router.delete("/agency-rates/{agency_id}")
async def delete_agency_rate_overrides(
    agency_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),  # v101 DW
):
    """Acentenin tum ozel fiyat tanimlarini sil."""
    tenant_id = current_user.tenant_id
    await require_tenant_module(tenant_id, "agency_extranet", "Acenteye özel fiyat için Acente Extranet modülü gerekli.")
    result = await db.agency_rate_overrides.delete_many({"tenant_id": tenant_id, "agency_id": agency_id})
    return {"deleted": result.deleted_count, "message": f"{result.deleted_count} fiyat tanimi silindi"}


# ── Push Providers ───────────────────────────────────────────────


@router.get("/push-providers")
async def get_push_providers(current_user: User = Depends(get_current_user)):
    """Aktif push saglayicilarini dondurur."""
    tenant_id = current_user.tenant_id
    providers = []

    hr_conn = await db.hotelrunner_connections.find_one({"tenant_id": tenant_id, "is_active": True}, {"_id": 0})
    exely_conn = await db.exely_connections.find_one(
        {"tenant_id": tenant_id, "is_active": True},
        exely_connection_projection(),
    )

    hr_flags = await db.connector_flags.find_one({"tenant_id": tenant_id, "provider": "hotelrunner"}, {"_id": 0})

    def _derive_mode(flags, conn_doc):
        if flags:
            if not flags.get("connector_enabled", False):
                return "inactive"
            shadow = flags.get("shadow_mode", True)
            write = flags.get("write_enabled", False) and not shadow
            return "shadow" if shadow else ("live" if write else "read_only")
        return conn_doc.get("push_mode", "shadow")

    # Otel icin super_admin bir altyapi sectiyse YALNIZCA o listelenir
    # ("otel basina tek saglayici"); secim yoksa (configured=None) eski liste
    # aynen korunur (pilot_drift=0). Syroce B2B her zaman ayri eklenir.
    configured = await _tenant_configured_provider(tenant_id)

    if hr_conn and configured in (None, "hotelrunner"):
        hr_mode = _derive_mode(hr_flags, hr_conn)
        if hr_mode != "inactive":
            providers.append({"slug": "hotelrunner", "name": "HotelRunner", "mode": hr_mode})

    if exely_conn and configured in (None, "exely"):
        # The unified editor writes through the native Exely delivery service,
        # not the legacy v2 connector/flags. Report the gate it actually uses.
        reason = _ari_write_block_for_targets([{"provider": "exely", "connection": exely_conn}])
        providers.append({
            "slug": "exely", "name": "Exely", "mode": "read_only" if reason else "live",
            "write_enabled": not bool(reason), "block_reason": reason,
            "settings_path": "/exely",
        })

    # Syroce B2B provider — aktif acente varsa ekle
    active_agency_count = await db.agencies.count_documents({"tenant_id": tenant_id, "status": "active"})
    if active_agency_count > 0:
        api_key_count = await db.agency_api_keys.count_documents({"tenant_id": tenant_id, "is_active": True})
        providers.append(
            {
                "slug": "syroce_b2b",
                "name": "Syroce B2B",
                "mode": "live",
                "agency_count": active_agency_count,
                "api_key_count": api_key_count,
            }
        )

    return {"providers": providers}


# ── Pricing Settings ─────────────────────────────────────────────


@router.get("/pricing-settings")
async def get_pricing_settings(current_user: User = Depends(get_current_user)):
    tenant_id = current_user.tenant_id
    detection = await _detect_active_provider(tenant_id)

    # Fail-closed: secili saglayici yapilandirilmis ama aktif baglantisi yok ->
    # yanlis (digerine ait) yerel koleksiyona DUSME, bos don. configured=None
    # (legacy) tenant'larda configuration_error olusmaz -> eski davranis korunur.
    if detection.get("configuration_error"):
        return {"settings": {}, "rules": {}}

    if detection["provider"] == "hotelrunner":
        docs = await db.hr_pricing_settings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)
    else:
        docs = await db.pricing_settings.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(200)

    settings, rules = _pricing_payload(docs, provider=detection["provider"])
    rules = await _add_pms_rule_aliases(tenant_id, detection["provider"], rules)
    return {"settings": settings, "rules": rules}


@router.put("/pricing-settings")
async def update_pricing_settings(
    request: PricingSettingsRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),  # v99 DW
):
    tenant_id = current_user.tenant_id
    detection = await _detect_active_provider(tenant_id)

    # Fail-closed: secili saglayicinin aktif baglantisi yoksa yanlis (digerine
    # ait) yerel koleksiyona YAZMA. configured=None (legacy) -> eski davranis.
    if detection.get("configuration_error"):
        raise HTTPException(status_code=409, detail="Secili kanal saglayicinin aktif baglantisi yok")

    now = datetime.now(UTC).isoformat()
    updated = 0

    collection = "hr_pricing_settings" if detection["provider"] == "hotelrunner" else "pricing_settings"

    # Reject the entire malformed policy batch before persisting any sibling.
    normalized_items = []
    for item in request.settings:
        try:
            rule = normalize_occupancy_rule(item.model_dump())
            rule["exely_price_placements"] = normalize_placements(item.exely_price_placements, rule["base_occupancy"])
            rule["exely_placements_reviewed"] = item.exely_placements_reviewed
        except (OccupancyPricingError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        normalized_items.append((item, rule))

    for item, rule in normalized_items:
        existing = await db[collection].find_one(
            {"tenant_id": tenant_id, "room_type_code": item.room_type_code},
            {"_id": 0, "provider_pricing_verified": 1, "provider_pricing_verification_source": 1},
        )
        verified = bool(item.provider_pricing_verified)
        rule_currency = item.currency or (await _rate_currency(tenant_id, detection) if detection["provider"] else None)
        previously_verified = bool((existing or {}).get("provider_pricing_verified", False)) and (
            detection["provider"] != "exely" or (existing or {}).get("provider_pricing_verification_source") == "operator"
        )
        verification_changed = verified != previously_verified
        await db[collection].update_one(
            {"tenant_id": tenant_id, "room_type_code": item.room_type_code},
            {
                "$set": {
                    "tenant_id": tenant_id,
                    "room_type_code": item.room_type_code,
                    **rule,
                    "provider_pricing_verified": verified,
                    "provider_pricing_verification_source": "operator" if verified else None,
                    "provider_pricing_verified_at": now if verified else None,
                    "provider_pricing_verified_by": current_user.id if verified else None,
                    "provider_pricing_note": (item.provider_pricing_note or "").strip() or None,
                    "currency": rule_currency,
                    "updated_at": now,
                    "updated_by": current_user.id,
                }
            },
            upsert=True,
        )
        if detection["provider"] in {"hotelrunner", "exely"} and verification_changed:
            await log_audit_event(
                tenant_id=tenant_id,
                user_id=current_user.id,
                action=f"{detection['provider']}_occupancy_pricing_attestation_updated",
                entity_type="hr_pricing_setting" if detection["provider"] == "hotelrunner" else "exely_pricing_setting",
                entity_id=item.room_type_code,
                details="Kanal yöneticisi kişi/çocuk fiyat kuralı operatör doğrulaması güncellendi",
                after_value={"provider_pricing_verified": verified},
                db=db,
            )
        updated += 1

    return {"updated": updated, "message": f"{updated} fiyatlandirma ayari guncellendi"}


@router.post("/occupancy-price-preview")
async def preview_occupancy_price(
    request: OccupancyPricePreviewRequest,
    current_user: User = Depends(get_current_user),
):
    """Calculate a read-only PMS quote from the stored occupancy rule."""

    tenant_id = current_user.tenant_id
    detection = await _detect_active_provider(tenant_id)
    if detection.get("configuration_error"):
        raise HTTPException(status_code=409, detail="Secili kanal saglayicinin aktif baglantisi yok")
    collection = "hr_pricing_settings" if detection["provider"] == "hotelrunner" else "pricing_settings"
    rule = await db[collection].find_one(
        {"tenant_id": tenant_id, "room_type_code": request.room_type_code},
        {"_id": 0},
    )
    if not rule:
        raise HTTPException(status_code=404, detail="Bu oda tipi icin kisi fiyatlandirma kurali bulunamadi")
    try:
        return calculate_occupancy_quote(
            base_nightly_rate=request.base_nightly_rate,
            nights=request.nights,
            adults=request.adults,
            children_ages=request.children_ages,
            rule=rule,
        )
    except OccupancyPricingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── Stop Sale Summary ────────────────────────────────────────────


@router.get("/circuit-breakers")
async def get_circuit_breakers(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),
):
    """Return per-provider circuit breaker status, scoped to this tenant.

    Strict tenant scope: only breaker keys prefixed with this tenant's id
    (`hotelrunner:{tenant_id}:...` / `exely:{tenant_id}:...`) are aggregated.
    Foreign tenants' breaker keys and identifiers are NEVER returned, even
    in the same process — prevents cross-tenant observability leakage.

    Severity rule: per provider, the worst state across this tenant's
    breakers wins (OPEN > HALF_OPEN > CLOSED). When no breaker has been
    touched yet for a provider, defaults to CLOSED with failure_count=0.
    `connection_id` in the response strips the tenant prefix to avoid
    leaking the full key shape.
    """
    from domains.channel_manager.provider_failover import CircuitState, provider_failover

    tenant_id = current_user.tenant_id
    raw = await provider_failover.get_all_status_shared()

    severity = {
        CircuitState.CLOSED.value: 0,
        CircuitState.HALF_OPEN.value: 1,
        CircuitState.OPEN.value: 2,
    }
    by_provider: dict[str, dict] = {}
    for entry in raw:
        key = entry.get("provider", "")
        if ":" not in key:
            continue
        provider_name, conn_id = key.split(":", 1)
        if provider_name not in ("hotelrunner", "exely"):
            continue
        # Tenant scope: conn_id MUST start with current tenant's id.
        # Legacy `_default` keys (no tenant prefix) are always excluded
        # from per-tenant views.
        if not conn_id.startswith(f"{tenant_id}:"):
            continue
        local_conn_suffix = conn_id[len(tenant_id) + 1 :]
        cur = by_provider.get(provider_name)
        if cur is None or severity.get(entry["state"], 0) > severity.get(cur["state"], 0):
            by_provider[provider_name] = {
                "provider": provider_name,
                "state": entry["state"],
                "failure_count": entry["failure_count"],
                "failure_threshold": entry["failure_threshold"],
                "recovery_timeout": entry["recovery_timeout"],
                "last_failure": entry["last_failure"],
                "connection_id": local_conn_suffix,
            }

    for p in ("hotelrunner", "exely"):
        by_provider.setdefault(
            p,
            {
                "provider": p,
                "state": CircuitState.CLOSED.value,
                "failure_count": 0,
                "failure_threshold": 5,
                "recovery_timeout": 60,
                "last_failure": None,
                "connection_id": "",
            },
        )

    return {"breakers": list(by_provider.values())}


@router.get("/stop-sale-summary")
async def get_stop_sale_summary(
    start_date: str | None = None,
    end_date: str | None = None,
    current_user: User = Depends(get_current_user),
):
    tenant_id = current_user.tenant_id
    if not start_date:
        start_date = datetime.now(UTC).date().isoformat()
    if not end_date:
        end_date = (datetime.now(UTC) + timedelta(days=14)).date().isoformat()
    detection = await _detect_active_provider(tenant_id)

    # Fail-closed: secili saglayicinin aktif baglantisi yoksa yanlis (digerine
    # ait) yerel takvimi OKUMA, bos don. configured=None (legacy) -> eski davranis.
    if detection.get("configuration_error"):
        return {"stops": []}

    cal_collection = "hr_rate_calendar" if detection["provider"] == "hotelrunner" else "rate_calendar"

    pipeline = [
        {"$match": {"tenant_id": tenant_id, "date": {"$gte": start_date, "$lte": end_date}, "stop_sell": True}},
        {"$group": {"_id": "$room_type_code", "dates": {"$addToSet": "$date"}, "count": {"$sum": 1}}},
    ]
    results = await db[cal_collection].aggregate(pipeline).to_list(500)

    conn = detection.get("connection")
    rt_map = {}
    if conn and detection["provider"] == "hotelrunner":
        for room in conn.get("cached_rooms", []):
            rt_map[room.get("inv_code", "")] = room.get("name", "")
    elif conn:
        for rt in conn.get("room_types", []):
            rt_map[rt.get("code", "")] = rt.get("name", rt.get("code", ""))

    stops = []
    for r in results:
        code = r["_id"]
        stops.append(
            {
                "room_type_code": code,
                "room_type_name": rt_map.get(code, code),
                "dates": sorted(r["dates"]),
                "count": r["count"],
            }
        )

    return {"stops": stops}


# ── Stop Sale Schedules (CRUD) ───────────────────────────────────


class StopSaleScheduleCreate(BaseModel):
    name: str
    holiday_key: str | None = None
    start_date: str
    end_date: str
    room_type_codes: list[str] = []
    auto_apply: bool = False


class StopSaleScheduleUpdate(BaseModel):
    name: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    room_type_codes: list[str] | None = None
    auto_apply: bool | None = None


@router.get("/stop-sale-schedules")
async def list_unified_stop_sale_schedules(
    current_user: User = Depends(get_current_user),
):
    tenant_id = current_user.tenant_id
    docs = await db.stop_sale_schedules.find({"tenant_id": tenant_id}, {"_id": 0}).sort("start_date", 1).to_list(200)
    return {"schedules": docs}


@router.post("/stop-sale-schedules")
async def create_unified_stop_sale_schedule(
    request: StopSaleScheduleCreate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),  # v101 DW
):
    tenant_id = current_user.tenant_id
    now = datetime.now(UTC).isoformat()
    schedule = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "name": request.name,
        "holiday_key": request.holiday_key,
        "start_date": request.start_date,
        "end_date": request.end_date,
        "room_type_codes": request.room_type_codes,
        "auto_apply": request.auto_apply,
        "applied": False,
        "created_at": now,
        "updated_at": now,
        "created_by": current_user.id,
    }
    await db.stop_sale_schedules.insert_one(schedule)
    schedule.pop("_id", None)
    return {"schedule": schedule, "message": "Zamanlayici olusturuldu"}


@router.delete("/stop-sale-schedules/{schedule_id}")
async def delete_unified_stop_sale_schedule(
    schedule_id: str,
    remove_stop_sale: bool = False,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),  # v101 DW
):
    tenant_id = current_user.tenant_id
    result = await db.stop_sale_schedules.delete_one({"tenant_id": tenant_id, "id": schedule_id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Zamanlayici bulunamadi")
    return {"message": "Zamanlayici silindi"}


@router.patch("/stop-sale-schedules/{schedule_id}")
async def update_unified_stop_sale_schedule(
    schedule_id: str,
    request: StopSaleScheduleUpdate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),  # v101 DW
):
    tenant_id = current_user.tenant_id
    now = datetime.now(UTC).isoformat()
    update_fields = {"updated_at": now}
    if request.name is not None:
        update_fields["name"] = request.name
    if request.start_date is not None:
        update_fields["start_date"] = request.start_date
    if request.end_date is not None:
        update_fields["end_date"] = request.end_date
    if request.room_type_codes is not None:
        update_fields["room_type_codes"] = request.room_type_codes
    if request.auto_apply is not None:
        update_fields["auto_apply"] = request.auto_apply
    result = await db.stop_sale_schedules.update_one(
        {"tenant_id": tenant_id, "id": schedule_id},
        {"$set": update_fields},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Zamanlayici bulunamadi")
    return {"message": "Zamanlayici guncellendi"}


# ── Holidays ─────────────────────────────────────────────────────


@router.get("/holidays")
async def get_holidays(current_user: User = Depends(get_current_user)):
    """Tatil donemlerini dondurur."""
    # Import from existing router to reuse logic
    from datetime import date

    try:
        from domains.channel_manager.rate_utils import get_holiday_periods as _get_holiday_periods

        now = date.today()
        all_periods = []
        for y in [now.year, now.year + 1]:
            all_periods.extend(_get_holiday_periods(y))
        upcoming = [p for p in all_periods if p["end_date"] >= now.isoformat()]
        return {"holidays": upcoming}
    except Exception:
        return {"holidays": []}
