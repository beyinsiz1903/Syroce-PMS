"""
PMS Bookings Router — Extracted from routers/pms.py (Stage 2 decomposition)
Booking CRUD, approval/rejection, multi-room bookings, room move history.
"""

import asyncio
import logging

from modules.pms_core.role_permission_service import require_module_role  # v97 DW

logger = logging.getLogger(__name__)
import hashlib
import json as _json
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPBearer
from pydantic import BaseModel, Field

from core.database import db
from core.helpers import create_audit_log, require_module
from core.occupancy_pricing import (
    OccupancyPricingError,
    calculate_occupancy_quote,
    find_occupancy_rule,
)
from core.pagination import PaginationParams, paginate
from core.security import get_current_user
from core.tenant_db import get_db_for_tenant
from core.utils import generate_folio_number, generate_qr_code, generate_time_based_qr_token
from modules.pms_core.guest_identity import find_existing_guest_by_identity
from modules.pms_core.role_permission_service import require_op  # v82 DR

try:
    from security.encrypted_lookup import decrypt_booking_doc

    _decrypt_booking = decrypt_booking_doc
except Exception:

    def _decrypt_booking(doc):
        return doc


from models.enums import (
    BookingStatus,
    CancellationPolicyType,
    ChannelType,
    ContractedRateType,
    FolioType,
    MarketSegment,
    RateType,
)
from models.schemas import (
    Booking,
    BookingCreate,
    Folio,
    Guest,
    GuestCreate,
    RateOverrideLog,
    User,
    _ensure_hotel_context,
)
from modules.messaging.form_consent import WhatsAppFormConsent, record_booking_consent
from modules.reservations.services.create_reservation_service import CreateReservationService
from modules.reservations.services.reservation_read_service import ReservationReadService
from modules.reservations.services.room_swap_service import RoomSwapError, room_swap_service
from modules.reservations.services.update_reservation_service import UpdateReservationService

try:
    from cache_manager import cached
except ImportError:

    def cached(ttl=300, key_prefix=""):
        def decorator(func):
            return func

        return decorator


router = APIRouter(prefix="/api", tags=["pms"])
security = HTTPBearer()

create_reservation_service = CreateReservationService()
reservation_read_service = ReservationReadService()
update_reservation_service = UpdateReservationService()

REJECTED_STATUS = "rejected"


async def _publish_multi_room_booking_created_events(
    tenant_id: str,
    property_id: str,
    bookings: list[dict],
) -> None:
    """Give multi-room bookings the same durable inventory path as single bookings.

    The UI uses the multi-room endpoint even when the reservation contains one
    room. Skipping these events therefore leaves channel availability unchanged
    for an ordinary reservation created from the main PMS screen.
    """
    from core.outbox_service import BOOKING_CREATED, enqueue_outbox_event
    from domains.channel_manager.availability_auto_sync import sync_availability_after_booking

    for booking in bookings:
        try:
            await enqueue_outbox_event(
                db,
                tenant_id=tenant_id,
                event_type=BOOKING_CREATED,
                entity_type="booking",
                entity_id=booking["id"],
                property_id=property_id,
                correlation_id=str(uuid.uuid4()),
                payload={
                    "booking_id": booking["id"],
                    "guest_id": booking["guest_id"],
                    "room_id": booking["room_id"],
                    "check_in": booking["check_in"],
                    "check_out": booking["check_out"],
                    "status": booking.get("status", "pending"),
                    "property_id": property_id,
                    "source_channel": booking.get("channel") or "direct",
                    "origin": "ui",
                },
            )
        except Exception as exc:
            # The booking is already durable at this point. Do not report a
            # failed creation and invite a duplicate retry; the immediate sync
            # below remains a best-effort recovery path.
            logger.error(
                "Multi-room booking outbox enqueue failed booking=%s error=%s",
                booking.get("id"),
                type(exc).__name__,
            )

        try:
            asyncio.create_task(
                sync_availability_after_booking(
                    tenant_id=tenant_id,
                    room_id=booking["room_id"],
                    check_in=booking["check_in"],
                    check_out=booking["check_out"],
                )
            )
        except Exception as exc:
            logger.error(
                "Multi-room booking immediate availability sync failed booking=%s error=%s",
                booking.get("id"),
                type(exc).__name__,
            )


# ── Local models ──

RejectReasonCode = Literal[
    "NO_AVAILABILITY",
    "PRICE_MISMATCH",
    "OVERBOOK",
    "POLICY",
    "OTHER",
]


class RejectRequest(BaseModel):
    reason_code: RejectReasonCode
    reason_note: str | None = Field(default=None, max_length=500)


class RoomSwapRequest(BaseModel):
    target_booking_id: str = Field(..., min_length=1, max_length=128)
    reason: str = Field(..., min_length=2, max_length=500)


class QuickBookingCreate(WhatsAppFormConsent):
    guest_name: str = Field(..., min_length=1, max_length=200)
    room_id: str
    check_in: str
    check_out: str
    total_amount: float = Field(..., ge=0, le=1e12)
    guest_id: str | None = None
    guest_email: str | None = Field(default=None, max_length=320)
    guest_phone: str | None = Field(default=None, max_length=50)
    guest_id_number: str | None = Field(default=None, max_length=50)
    guest_nationality: str | None = Field(default=None, max_length=60)
    guest_id_type: str | None = Field(default=None, max_length=50)
    guest_passport_number: str | None = Field(default=None, max_length=50)
    guest_birth_date: str | None = Field(default=None, max_length=30)
    guest_gender: str | None = Field(default=None, max_length=20)
    adults: int = Field(1, ge=0, le=50)
    children: int = Field(0, ge=0, le=50)
    daily_rate: float | None = Field(None, ge=0, le=1e12)


class MultiRoomBookingCreate(WhatsAppFormConsent):
    guest_id: str | None = None
    guest: GuestCreate | None = None
    arrival_date: str
    departure_date: str
    currency: str = Field(default="TRY", min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$")
    rooms: list[dict]
    company_id: str | None = None
    channel: ChannelType = ChannelType.DIRECT
    special_requests: str | None = None
    contracted_rate: ContractedRateType | None = None
    rate_type: RateType | None = None
    market_segment: MarketSegment | None = None
    cancellation_policy: CancellationPolicyType | None = None
    billing_address: str | None = None
    billing_tax_number: str | None = None
    billing_contact_person: str | None = None


# ── Routes ──


@router.post("/pms/bookings")
async def create_booking(
    booking_data: BookingCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
    _op=Depends(require_op("create_booking")),
):
    return await create_reservation_service.create(booking_data, current_user, request)


@router.post("/pms/quick-booking")
async def create_quick_booking(
    data: QuickBookingCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """Hizli rezervasyon: misafir adi + oda + tarih + fiyat ile tek adimda rezervasyon olustur."""
    tenant_id = current_user.tenant_id

    if any((data.guest_nationality, data.guest_id_type, data.guest_passport_number, data.guest_birth_date, data.guest_gender)):
        from core.kbs_readiness import identity_issues

        missing = identity_issues({'guest_name': data.guest_name, 'nationality': data.guest_nationality,
            'id_type': data.guest_id_type, 'id_number': data.guest_id_number,
            'passport_number': data.guest_passport_number, 'birth_date': data.guest_birth_date, 'gender': data.guest_gender})
        if missing:
            raise HTTPException(422, {'error': 'kbs_payload_incomplete', 'missing_fields': missing,
                'message': 'Rezervasyon öncesinde KBS kimlik bilgilerini tamamlayın.'})

    # Validate inputs
    if not data.guest_name.strip():
        raise HTTPException(status_code=400, detail="Misafir adi bos olamaz")
    if data.total_amount <= 0:
        raise HTTPException(status_code=400, detail="Gecerli bir fiyat giriniz")

    try:
        ci_dt = datetime.fromisoformat(data.check_in.replace("Z", "+00:00"))
        co_dt = datetime.fromisoformat(data.check_out.replace("Z", "+00:00"))
    except (ValueError, AttributeError, TypeError) as _e:
        raise HTTPException(status_code=400, detail=f"Gecersiz tarih formati: {_e}")
    if co_dt <= ci_dt:
        raise HTTPException(status_code=400, detail="Cikis tarihi giristen sonra olmalidir")

    # 1) Validate room exists
    room = await db.rooms.find_one({"id": data.room_id, "tenant_id": tenant_id}, {"_id": 0})
    if not room:
        raise HTTPException(status_code=404, detail="Oda bulunamadi")

    # 2) Use existing guest or create new one
    if data.guest_id:
        existing_guest = await db.guests.find_one({"id": data.guest_id, "tenant_id": tenant_id}, {"_id": 0})
        if not existing_guest:
            raise HTTPException(status_code=404, detail="Secilen misafir bulunamadi")
        guest_id = data.guest_id
    else:
        identity_candidate = {
            "name": data.guest_name.strip(),
            "email": (data.guest_email or "").strip(),
            "phone": (data.guest_phone or "").strip(),
            "id_number": (data.guest_id_number or "").strip(),
        }
        matched_guest = await find_existing_guest_by_identity(db.guests, tenant_id, identity_candidate)
        if matched_guest:
            guest_id = matched_guest["id"]
        else:
            # Deterministic guest_id from idempotency key so retries with the same
            # Idempotency-Key produce the same guest_id (otherwise the downstream
            # request_hash differs and idempotency check fails).
            idem_key = request.headers.get("Idempotency-Key") or request.headers.get("idempotency-key") or ""
            if idem_key:
                guest_id = str(uuid.uuid5(uuid.NAMESPACE_OID, f"{tenant_id}:walkin:{idem_key}"))
            else:
                guest_id = str(uuid.uuid4())
            existing_walkin = await db.guests.find_one({"id": guest_id, "tenant_id": tenant_id}, {"_id": 0})
            if not existing_walkin:
                now_ts = datetime.now(UTC)
                guest_doc = {
                    "id": guest_id,
                    "tenant_id": tenant_id,
                    "name": identity_candidate["name"],
                    "email": identity_candidate["email"] or f"walk-in-{guest_id[:8]}@placeholder.local",
                    "phone": identity_candidate["phone"],
                    "id_number": identity_candidate["id_number"],
                    'nationality': data.guest_nationality, 'id_type': data.guest_id_type,
                    'passport_number': data.guest_passport_number or '',
                    'birth_date': data.guest_birth_date, 'gender': data.guest_gender,
                    "vip_status": False,
                    "loyalty_points": 0,
                    "total_stays": 0,
                    "total_spend": 0.0,
                    "created_at": now_ts.isoformat(),
                }
                from security.guest_write import encrypt_guest_insert

                guest_doc = encrypt_guest_insert(guest_doc)
                await db.guests.insert_one(guest_doc)

    # 3) Build BookingCreate and delegate to the standard service
    guests_count = data.adults + data.children
    if guests_count < 1:
        raise HTTPException(status_code=400, detail="En az bir misafir gerekli")

    booking_data = BookingCreate(
        whatsapp_consent=data.whatsapp_consent,
        whatsapp_consent_phone=data.whatsapp_consent_phone,
        guest_id=guest_id,
        room_id=data.room_id,
        check_in=data.check_in,
        check_out=data.check_out,
        adults=data.adults,
        children=data.children,
        guests_count=guests_count,
        total_amount=data.total_amount,
        base_rate=data.daily_rate,
        channel="direct",
        source_channel="direct",
        origin="ui",
    )
    result = await create_reservation_service.create(booking_data, current_user, request)
    result["guest_name"] = data.guest_name.strip()
    result["room_number"] = room.get("room_number")
    return result


@router.get("/pms/arrivals")
async def get_arrivals(
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 200,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """Arrivals by check-in date.

    Filters bookings whose `check_in` falls between `start_date` and `end_date`
    (inclusive, ISO date strings). Defaults to today if no range is given.
    Status is restricted to confirmed / guaranteed / checked_in.
    """
    import zoneinfo
    from datetime import date, timedelta

    tz_name = "Europe/Istanbul"
    # Safely fetch timezone setting (ignoring schema proxy limits if any)
    try:
        from core.tenant_db import get_current_tenant_id

        tid = get_current_tenant_id() or current_user.tenant_id
        settings = await db.tenant_settings.find_one({"tenant_id": tid}, {"_id": 0, "timezone": 1})
        if settings and settings.get("timezone"):
            tz_name = settings["timezone"]
    except Exception:
        pass

    tz = zoneinfo.ZoneInfo(tz_name)
    today_str = datetime.now(tz).date().isoformat()
    start = start_date or today_str
    end = end_date or start

    # `check_in` may be stored as date-only ("YYYY-MM-DD") or datetime
    # ("YYYY-MM-DDTHH:MM:SS"). Use a date-only lower bound and an
    # exclusive next-day upper bound so both formats are matched
    # correctly via lexicographic comparison.
    try:
        end_date_obj = date.fromisoformat(end)
    except ValueError:
        end_date_obj = date.fromisoformat(today_str)
    upper_exclusive = (end_date_obj + timedelta(days=1)).isoformat()

    query = {
        "tenant_id": current_user.tenant_id,
        "check_in": {"$gte": start, "$lt": upper_exclusive},
        "status": {"$in": ["confirmed", "guaranteed", "checked_in"]},
    }

    safe_limit = max(1, min(int(limit or 200), 500))
    bookings = await db.bookings.find(query, {"_id": 0}).sort("check_in", 1).limit(safe_limit).to_list(length=safe_limit)

    # Enrich guest_name / room_number — guests koleksiyonu otorite.
    # bookings.guest_name eski sync artigi olabilir ("V4 Refund" gibi); guests'te
    # gercek isim varsa override et. (get_bookings ile ayni mantik.)
    all_guest_ids = {b["guest_id"] for b in bookings if b.get("guest_id")}
    missing_room_ids = {b["room_id"] for b in bookings if b.get("room_id") and not b.get("room_number")}

    if all_guest_ids:
        guest_name_map: dict[str, str] = {}
        async for g in db.guests.find(
            {"id": {"$in": list(all_guest_ids)}, "tenant_id": current_user.tenant_id},
            {"_id": 0, "id": 1, "name": 1, "first_name": 1, "last_name": 1},
        ):
            nm = g.get("name") or f"{g.get('first_name', '')} {g.get('last_name', '')}".strip()
            if nm:
                guest_name_map[g["id"]] = nm
        for b in bookings:
            if b.get("guest_id") and b["guest_id"] in guest_name_map:
                b["guest_name"] = guest_name_map[b["guest_id"]]

    if missing_room_ids:
        room_num_map: dict[str, str] = {}
        async for r in db.rooms.find(
            {"id": {"$in": list(missing_room_ids)}, "tenant_id": current_user.tenant_id},
            {"_id": 0, "id": 1, "room_number": 1},
        ):
            room_num_map[r["id"]] = r.get("room_number", "")
        for b in bookings:
            if b.get("room_id") and not b.get("room_number"):
                b["room_number"] = room_num_map.get(b["room_id"], "")

    # Enrich each booking with `online_checkin_id_photo_uploaded`: tells the
    # reception UI whether a guest-uploaded ID photo exists so the
    # "Kimlik fotoğrafını görüntüle" button is only shown when there is
    # actually a photo to view. Single batched query (no N+1).
    booking_ids = [b["id"] for b in bookings if b.get("id")]
    if booking_ids:
        photo_flags: dict[str, bool] = {}
        async for ci in db.online_checkins.find(
            {
                "booking_id": {"$in": booking_ids},
                "tenant_id": current_user.tenant_id,
            },
            {"_id": 0, "booking_id": 1, "id_photo_uploaded": 1, "id_photo": 1},
        ):
            has_photo = bool(ci.get("id_photo_uploaded") and isinstance(ci.get("id_photo"), dict) and ci["id_photo"].get("photo_id"))
            photo_flags[ci["booking_id"]] = photo_flags.get(ci["booking_id"], False) or has_photo
        for b in bookings:
            b["online_checkin_id_photo_uploaded"] = bool(photo_flags.get(b.get("id"), False))

    return {"bookings": bookings, "total": len(bookings), "start_date": start, "end_date": end}


async def _booking_search_extra_conditions(tenant_id: str, search: str) -> list[dict]:
    """Rezervasyon aramasına soyad, oda numarası ve rezervasyon no ekler.

    ``guest_name_lower`` üzerindeki önek araması yalnız adın başını bulur;
    "Yılmaz" yazınca "Ahmet Yılmaz" çıkmıyordu. Misafir aramasının kendisi
    (ad/soyad öneki, ad içinde geçen parça, telefon, e-posta, kimlik) misafir
    kayıtlarında yapılır ve bulunan misafirlerin rezervasyonları eklenir.
    Oda numarası ve rezervasyon kimliği tam eşleşmeyle aranır.
    """
    term = (search or "").replace("\x00", "").strip()
    if not term:
        return []
    conds: list[dict] = [{"id": term}]
    try:
        from routers.pms_guests import _find_guest_matches

        guests = await _find_guest_matches(tenant_id, term, 100)
    except Exception:  # arama asla 500 ile düşmemeli
        logger.exception("booking search guest lookup failed")
        guests = []
    guest_ids = [g["id"] for g in guests if g.get("id")]
    if guest_ids:
        conds.append({"guest_id": {"$in": guest_ids}})
    room_ids = [r["id"] async for r in db.rooms.find(
        {"tenant_id": tenant_id, "room_number": term}, {"_id": 0, "id": 1}
    ) if r.get("id")]
    if room_ids:
        conds.append({"room_id": {"$in": room_ids}})
    return conds


@router.get("/pms/bookings")
async def get_bookings(
    p: PaginationParams = Depends(paginate(default_limit=500, max_limit=1000)),
    start_date: str | None = None,
    end_date: str | None = None,
    status: str | None = None,
    search: str | None = None,
    full_history: bool = False,
    # Use FastAPI's dependency injection so `get_current_user` is shared
    # with the `require_module` dependency (FastAPI caches dependency
    # results within a single request). The previous code path took the
    # raw bearer credentials and then called `await get_current_user(...)`
    # manually, which DOES NOT participate in the dependency cache —
    # auth was therefore paying for two full JWT-decode + decrypt cycles
    # per request. Routing through Depends collapses that to one.
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """Get bookings - INSTANT RESPONSE"""
    limit, offset = p.limit, p.offset

    # If search is provided, do a text search across bookings
    if search and search.strip():
        # Index-serviceable anchored prefix match on the bookings
        # `<field>_lower` companion fields (backed by (tenant_id, <field>_lower)
        # indexes) — replaces the un-indexable unanchored case-insensitive regex
        # scan that drove Atlas query-targeting alerts. (#247 pattern; the
        # `room_number`/`id` substring branches are dropped because they have no
        # companion index, and `booking_number` prefix search is added.)
        from security.search_normalize import prefix_conditions

        conds = prefix_conditions(["guest_name", "booking_number"], search)
        from modules.pms_core.frontdesk_presentation import guest_alias_conditions

        alias_conditions = guest_alias_conditions(current_user.tenant_id, search)
        if alias_conditions:
            alias_ids = [guest["id"] async for guest in db.guests.find(
                {"tenant_id": current_user.tenant_id, "archived": {"$ne": True},
                 "status": {"$ne": "deleted"}, "$or": alias_conditions},
                {"_id": 0, "id": 1},
            )]
            if alias_ids:
                conds.append({"guest_id": {"$in": alias_ids}})
        conds += await _booking_search_extra_conditions(current_user.tenant_id, search)
        query = {"tenant_id": current_user.tenant_id}
        if conds:
            query["$or"] = conds
        bookings = await db.bookings.find(query, {"_id": 0}).sort("created_at", -1).limit(limit).to_list(length=limit)
        # Batch-fetch ALL guest names — guests koleksiyonu otorite. bookings.guest_name
        # eski sync/import artigi olabilir ("V4 Refund", "X" gibi); guests'te gercek
        # isim varsa onu tercih et, yoksa booking.guest_name fallback.
        all_guest_ids = {b["guest_id"] for b in bookings if b.get("guest_id")}
        missing_room_ids = {b["room_id"] for b in bookings if b.get("room_id") and not b.get("room_number")}
        from core.guest_name_utils import display_guest_name, is_placeholder_guest_name

        guest_name_map: dict[str, str] = {}
        if all_guest_ids:
            async for g in db.guests.find(
                {"id": {"$in": list(all_guest_ids)}, "tenant_id": current_user.tenant_id},
                {"_id": 0, "id": 1, "name": 1, "first_name": 1, "last_name": 1},
            ):
                nm = g.get("name") or f"{g.get('first_name', '')} {g.get('last_name', '')}".strip()
                # Walk-in placeholder ("C4", "V4 Refund", "X") reddet — fallback devreye girsin.
                if nm and not is_placeholder_guest_name(nm):
                    guest_name_map[g["id"]] = nm
        room_num_map: dict[str, str] = {}
        if missing_room_ids:
            async for r in db.rooms.find(
                {"id": {"$in": list(missing_room_ids)}, "tenant_id": current_user.tenant_id},
                {"_id": 0, "id": 1, "room_number": 1},
            ):
                room_num_map[r["id"]] = r.get("room_number", "")
        for b in bookings:
            if b.get("guest_id") and b["guest_id"] in guest_name_map:
                b["guest_name"] = guest_name_map[b["guest_id"]]
            elif is_placeholder_guest_name(b.get("guest_name")):
                b["guest_name"] = display_guest_name(b.get("guest_name"), b.get("guest_id"))
            if b.get("room_id") and not b.get("room_number"):
                b["room_number"] = room_num_map.get(b["room_id"], "")
        return {"bookings": bookings, "total": len(bookings)}

    # Check pre-warmed cache for default query (no filters)
    if not full_history and not start_date and not end_date and not status and offset == 0:
        from cache_warmer import cache_warmer

        if cache_warmer:
            cached_data = cache_warmer.get_cached(f"bookings:{current_user.tenant_id}")
            if cached_data:
                page = [dict(b) for b in cached_data[:limit]]
                # Batch-fetch guests and rooms once. Prefer the pre-warmed
                # tenant-scoped maps from cache_warmer (RAM, ~0ms). Fall back
                # to a tenant-filtered Atlas query only when the maps were
                # not warmed yet OR a booking references an id that wasn't
                # in the warm snapshot (newly-created guest, etc.). This is
                # what cuts the bookings endpoint from ~1.8s to ~200ms.
                # guests koleksiyonu otorite — bookings.guest_name eski sync artigi
                # ("V4 Refund" gibi) olabilir. TUM guest_id'ler icin lookup yap,
                # gercek isim varsa booking.guest_name'i override et.
                all_guest_ids = {b["guest_id"] for b in page if b.get("guest_id")}
                room_ids = {b["room_id"] for b in page if b.get("room_id")}

                warm_guest_map = cache_warmer.get_cached(f"guest_map:{current_user.tenant_id}") or {}
                warm_room_map = cache_warmer.get_cached(f"room_map:{current_user.tenant_id}") or {}

                from core.guest_name_utils import display_guest_name, is_placeholder_guest_name

                guest_map: dict[str, str] = {gid: warm_guest_map[gid] for gid in all_guest_ids if gid in warm_guest_map}
                room_map: dict[str, dict] = {rid: warm_room_map[rid] for rid in room_ids if rid in warm_room_map}

                # Atlas fallback ONLY for ids the warm snapshot didn't cover.
                still_missing_guests = all_guest_ids - guest_map.keys()
                if still_missing_guests:
                    # Always scope batch lookups by tenant_id — the cache key is
                    # tenant-scoped but the lookup must be too, both for
                    # multi-tenant isolation AND to hit the
                    # (tenant_id, id) compound index instead of scanning by id.
                    async for g in db.guests.find(
                        {"id": {"$in": list(still_missing_guests)}, "tenant_id": current_user.tenant_id},
                        {"_id": 0, "id": 1, "name": 1, "first_name": 1, "last_name": 1},
                    ):
                        nm = g.get("name") or f"{g.get('first_name', '')} {g.get('last_name', '')}".strip()
                        # Walk-in placeholder reddet — display fallback devreye girsin.
                        if nm and not is_placeholder_guest_name(nm):
                            guest_map[g["id"]] = nm
                still_missing_rooms = room_ids - room_map.keys()
                if still_missing_rooms:
                    async for r in db.rooms.find(
                        {"id": {"$in": list(still_missing_rooms)}, "tenant_id": current_user.tenant_id},
                        {"_id": 0, "id": 1, "room_number": 1, "room_type": 1},
                    ):
                        room_map[r["id"]] = r
                rate_map = {"advance_purchase": "promotional", "member": "promotional"}
                segment_map = {"business": "corporate"}
                bookings = []
                for booking in page:
                    if booking.get("guest_id") and booking["guest_id"] in guest_map:
                        booking["guest_name"] = guest_map[booking["guest_id"]]
                    elif is_placeholder_guest_name(booking.get("guest_name")):
                        # Placeholder ("C4", "V4 Refund", "X") veya bos → fallback
                        booking["guest_name"] = display_guest_name(booking.get("guest_name"), booking.get("guest_id"))
                    if booking.get("room_id"):
                        room = room_map.get(booking["room_id"])
                        if room:
                            booking["room_number"] = room.get("room_number", "Unknown Room")
                            if not booking.get("room_type"):
                                booking["room_type"] = room.get("room_type")
                        elif not booking.get("room_number"):
                            booking["room_number"] = "Unknown Room"
                    if booking.get("rate_type") in rate_map:
                        booking["rate_type"] = rate_map[booking["rate_type"]]
                    if booking.get("market_segment") in segment_map:
                        booking["market_segment"] = segment_map[booking["market_segment"]]
                    bookings.append(booking)
                return bookings

    return await reservation_read_service.list_reservations(
        tenant_id=current_user.tenant_id,
        limit=limit,
        offset=offset,
        start_date=start_date,
        end_date=end_date,
        status=status,
    )


@router.get("/bookings/{booking_id}/override-logs", response_model=list[RateOverrideLog])
@cached(ttl=600, key_prefix="booking_override_logs")  # Cache for 10 min
async def get_booking_override_logs(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),  # v82 DR: rate override audit = finance/manager
):
    """Get all rate override logs for a specific booking."""
    logs = await db.rate_override_logs.find({"booking_id": booking_id, "tenant_id": current_user.tenant_id}, {"_id": 0}).sort("timestamp", -1).to_list(100)
    return logs


@router.post("/bookings/{booking_id}/override")
@router.post("/bookings/{booking_id}/approve")
async def approve_booking(
    booking_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_approvals")),  # v95 DW
):
    """Approve a pending booking (hotel-side).

    - Only bookings with status=pending can be approved
    - Idempotent: if already confirmed, returns current state
    - Ownership: booking.tenant_id must match current_user.tenant_id
    """
    _ensure_hotel_context(current_user)

    tenant_id = current_user.tenant_id

    # Lookup booking
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tenant_id}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    # Idempotent: already confirmed
    if booking.get("status") == BookingStatus.CONFIRMED.value:
        return {"status": "ok", "booking": booking}

    if booking.get("status") != BookingStatus.PENDING.value:
        raise HTTPException(
            status_code=409,
            detail=f"Booking not in pending state: {booking.get('status')}",
        )

    now = datetime.now(UTC)

    # Atomic-ish: update only if still pending
    res = await db.bookings.update_one(
        {"id": booking_id, "tenant_id": tenant_id, "status": BookingStatus.PENDING.value},
        {
            "$set": {
                "status": BookingStatus.CONFIRMED.value,
                "approved_at": now,
                "messaging_pending.booking_confirmed": now,
                "approved_by_user_id": current_user.id,
                "updated_at": now,
            }
        },
    )

    if res.modified_count != 1:
        # Re-load and check final status
        fresh = await db.bookings.find_one({"id": booking_id, "tenant_id": tenant_id}, {"_id": 0})
        if fresh and fresh.get("status") == BookingStatus.CONFIRMED.value:
            return {"status": "ok", "booking": fresh}
        raise HTTPException(status_code=409, detail="Booking approval in progress")

    # Audit log (best-effort)
    try:
        await create_audit_log(
            tenant_id=tenant_id,
            user=current_user,
            action="BOOKING_APPROVED",
            entity_type="booking",
            entity_id=booking_id,
            changes={"status": BookingStatus.CONFIRMED.value},
            ip_address=request.client.host if request.client else None,
        )
    except Exception as e:
        logger.info(f"audit log failed (approve_booking): {e}")

    final = await db.bookings.find_one({"id": booking_id, "tenant_id": tenant_id}, {"_id": 0})

    # ── Messaging Automation: booking confirmed ──
    try:
        from modules.messaging.automation import fire_booking_event

        if final:
            await fire_booking_event(tenant_id, "booking_confirmed", final)
    except Exception:
        pass

    return {"status": "ok", "booking": final, "booking_id": booking_id}


@router.post("/bookings/{booking_id}/reject")
async def reject_booking(
    booking_id: str,
    payload: RejectRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_approvals")),  # v95 DW
):
    """Reject a pending booking with reason.

    - Only bookings with status=pending can be rejected
    - Idempotent: if already rejected, returns current state
    - Ownership: booking.tenant_id must match current_user.tenant_id
    """
    _ensure_hotel_context(current_user)

    tenant_id = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tenant_id}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    # Idempotent: already rejected
    if booking.get("status") == "rejected":
        return {"status": "ok", "booking": booking}

    if booking.get("status") == BookingStatus.CANCELLED.value:
        raise HTTPException(status_code=409, detail="Booking already cancelled")

    if booking.get("status") != BookingStatus.PENDING.value:
        raise HTTPException(
            status_code=409,
            detail=f"Booking not in pending state: {booking.get('status')}",
        )

    now = datetime.now(UTC)

    rejection_fields = {
        "status": REJECTED_STATUS,
        "rejected_at": now,
        "rejected_by_user_id": current_user.id,
        "rejection": {
            "reason_code": payload.reason_code,
            "reason_note": payload.reason_note,
        },
        "updated_at": now,
    }

    res = await db.bookings.update_one(
        {"id": booking_id, "tenant_id": tenant_id, "status": BookingStatus.PENDING.value},
        {"$set": rejection_fields},
    )

    if res.modified_count != 1:
        fresh = await db.bookings.find_one({"id": booking_id, "tenant_id": tenant_id}, {"_id": 0})
        if fresh and fresh.get("status") == REJECTED_STATUS:
            return {"status": "ok", "booking": fresh}
        raise HTTPException(status_code=409, detail="Booking rejection in progress")

    try:
        await create_audit_log(
            tenant_id=tenant_id,
            user=current_user,
            action="BOOKING_REJECTED",
            entity_type="booking",
            entity_id=booking_id,
            changes={
                "status": REJECTED_STATUS,
                "reason_code": payload.reason_code,
                "reason_note": payload.reason_note,
            },
            ip_address=request.client.host if request.client else None,
        )
    except Exception as e:
        logger.info(f"audit log failed (reject_booking): {e}")

    final = await db.bookings.find_one({"id": booking_id, "tenant_id": tenant_id}, {"_id": 0})
    return {"status": "ok", "booking": final, "booking_id": booking_id}


@router.put("/pms/bookings/{booking_id}")
async def update_booking(
    booking_id: str,
    booking_data: dict,
    request: Request,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """Update an existing booking while preserving the legacy response contract."""
    return await update_reservation_service.update(booking_id, booking_data, current_user, request)


@router.post("/pms/bookings/{booking_id}/swap-room")
async def swap_booking_rooms(
    booking_id: str,
    payload: RoomSwapRequest,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """Atomically exchange the assigned rooms of two active reservations."""
    try:
        return await room_swap_service.swap(
            tenant_id=current_user.tenant_id,
            booking_id=booking_id,
            target_booking_id=payload.target_booking_id,
            reason=payload.reason.strip(),
            moved_by=current_user.name,
            actor_id=current_user.id,
            is_impersonating=getattr(current_user, "is_impersonating", False),
        )
    except RoomSwapError as exc:
        raise HTTPException(
            status_code=409
            if exc.code
            in {
                "TARGET_ROOM_CONFLICT",
                "TARGET_LOCK_CONFLICT",
                "CONCURRENT_MODIFICATION",
                "CONCURRENT_ROOM_OCCUPANCY",
            }
            else 400,
            detail={"message": str(exc), "code": exc.code},
        ) from exc


@router.get("/pms/bookings/{booking_id}")
async def get_booking(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """Fetch a single booking by id (tenant-scoped, fail-closed).

    Returns the same enriched booking shape as the list endpoint
    (``guest_name`` resolved from the guests collection, ``room_number``/
    ``room_type`` resolved from the rooms collection) so it can feed the
    booking-detail dialog directly. Used by deep-links that open a
    reservation which may fall outside the loaded front-desk date window —
    e.g. the front-desk ``?edit=<id>`` flow and the TUIK
    missing-nationality report "Ac ve duzelt" action.
    """
    booking = await db.bookings.find_one(
        {"id": booking_id, "tenant_id": current_user.tenant_id},
        {"_id": 0},
    )
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    from core.guest_name_utils import display_guest_name, is_placeholder_guest_name

    if booking.get("guest_id"):
        guest = await db.guests.find_one(
            {"id": booking["guest_id"], "tenant_id": current_user.tenant_id},
            {"_id": 0, "name": 1, "first_name": 1, "last_name": 1},
        )
        nm = ""
        if guest:
            nm = guest.get("name") or (f"{guest.get('first_name', '')} {guest.get('last_name', '')}".strip())
        if nm and not is_placeholder_guest_name(nm):
            booking["guest_name"] = nm
        elif is_placeholder_guest_name(booking.get("guest_name")):
            booking["guest_name"] = display_guest_name(booking.get("guest_name"), booking.get("guest_id"))
    elif is_placeholder_guest_name(booking.get("guest_name")):
        booking["guest_name"] = display_guest_name(booking.get("guest_name"), booking.get("guest_id"))

    if booking.get("room_id") and not booking.get("room_number"):
        room = await db.rooms.find_one(
            {"id": booking["room_id"], "tenant_id": current_user.tenant_id},
            {"_id": 0, "room_number": 1, "room_type": 1},
        )
        if room:
            booking["room_number"] = room.get("room_number", "")
            if not booking.get("room_type"):
                booking["room_type"] = room.get("room_type")

    return booking


@router.post("/pms/room-move-history")
async def create_room_move_history(
    move_data: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v101 DW
):
    """Log room move history for audit trail.

    Normalises the incoming payload so that every record in
    ``room_move_history`` uses the canonical field names consumed by
    the reservation-detail reader (``from_room_number``,
    ``to_room_number``, ``moved_at``).
    """
    record = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "booking_id": move_data.get("booking_id", ""),
        "from_room_number": move_data.get("old_room"),
        "to_room_number": move_data.get("new_room"),
        "from_room_id": move_data.get("from_room_id"),
        "to_room_id": move_data.get("to_room_id"),
        "reason": move_data.get("reason", ""),
        "moved_by": move_data.get("moved_by", current_user.name),
        "moved_at": move_data.get("timestamp", datetime.now(UTC).isoformat()),
    }

    await db.room_move_history.insert_one({**record})

    return {"message": "Room move logged successfully", "history": record}


@router.post("/pms/bookings/multi-room")
async def create_multi_room_booking(
    payload: MultiRoomBookingCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
    _op=Depends(require_op("create_booking")),
):
    """Create a multi-room booking under one group_booking_id.

    - If guest_id is not provided but guest info is, creates the guest first.
    - Creates one Booking per room and links them with group_booking_id.
    - Auto-creates folio for each booking (same behavior as single booking).

    Bug Z fix: Idempotency-Key header verildiyse, aynı key + aynı payload retry'ı
    cached response döner; aynı key + farklı payload → 409. Hiç key yoksa
    her istek random group oluşturur (geri uyumlu).
    """
    # The endpoint is normally called under the request middleware's tenant
    # context. Use an explicit scoped handle as well: this saga is also called
    # by trusted internal workflows/tests, where a ContextVar can be absent or
    # lost across task boundaries. It must never fall back to an unscoped db.
    tenant_db = get_db_for_tenant(current_user.tenant_id)

    # ── Bug Z: Idempotency enforcement ──────────────────────────────────
    idem_key = (request.headers.get("Idempotency-Key") or request.headers.get("idempotency-key") or "").strip()
    payload_hash = None
    if idem_key:
        try:
            raw = _json.dumps(payload.model_dump(), sort_keys=True, default=str)
            payload_hash = hashlib.sha256(raw.encode()).hexdigest()
        except Exception:
            payload_hash = None
        deterministic_group = str(uuid.uuid5(uuid.NAMESPACE_OID, f"{current_user.tenant_id}:multiroom:{idem_key}"))
        existing = await tenant_db.bookings.find(
            {"group_booking_id": deterministic_group, "tenant_id": current_user.tenant_id},
            {"_id": 0},
        ).to_list(length=100)
        if existing:
            existing_hash = existing[0].get("idempotency_payload_hash")
            if payload_hash and existing_hash and existing_hash != payload_hash:
                raise HTTPException(status_code=409, detail="Idempotency-Key reused with different payload")
            # A worker crash or incomplete saga compensation can leave just
            # part of the group. Never turn that ambiguous result into 200 or
            # create replacement rows/locks on a retry; require reconciliation.
            expected_rooms = {row.get('room_id') for row in payload.rooms}
            existing_ids = [row['id'] for row in existing]
            folios = await tenant_db.folios.find({'tenant_id': current_user.tenant_id,
                'booking_id': {'$in': existing_ids}}, {'_id': 0, 'booking_id': 1}).to_list(length=1000)
            if (len(existing) != len(payload.rooms) or {row.get('room_id') for row in existing} != expected_rooms
                or {row['booking_id'] for row in folios} != set(existing_ids)):
                raise HTTPException(409, 'Rezervasyon grubu kısmen oluşmuş; mevcut kayıtları kontrol edin. Yeni kayıt açılmadı.')
            return existing
    else:
        deterministic_group = None
    # ────────────────────────────────────────────────────────────────────

    # Validate the complete group before creating a guest or any stay.
    guest_id = payload.guest_id
    if not guest_id and not payload.guest:
        raise HTTPException(status_code=400, detail="guest_id or guest details must be provided")
    if guest_id and not await tenant_db.guests.find_one({'id': guest_id, 'tenant_id': current_user.tenant_id}, {'_id': 0, 'id': 1}):
        raise HTTPException(404, 'Misafir bu tesiste bulunamadı')

    try:
        check_in_dt = datetime.fromisoformat(payload.arrival_date.replace("Z", "+00:00"))
        check_out_dt = datetime.fromisoformat(payload.departure_date.replace("Z", "+00:00"))
    except (ValueError, AttributeError, TypeError) as _e:
        raise HTTPException(status_code=400, detail=f"Gecersiz tarih formati: {_e}")
    if check_out_dt.date() <= check_in_dt.date() or (check_out_dt.date() - check_in_dt.date()).days > 365:
        raise HTTPException(status_code=400, detail="Cikis tarihi giristen sonra olmalidir")

    if not isinstance(payload.rooms, list) or not payload.rooms:
        raise HTTPException(status_code=400, detail="En az bir oda gerekli")
    if len(payload.rooms) > 50:
        raise HTTPException(status_code=400, detail="Cok fazla oda (max 50)")

    # PRE-VALIDATE: tum oda ID'leri once dogrula — partial booking olmasin
    requested_room_ids = []
    for room_data in payload.rooms:
        if not isinstance(room_data, dict):
            raise HTTPException(status_code=400, detail="Her oda bir obje olmalidir")
        rid = room_data.get("room_id")
        if not rid or not isinstance(rid, str):
            raise HTTPException(status_code=400, detail="Her oda icin gecerli room_id gerekli")
        from decimal import Decimal, InvalidOperation

        try:
            for field, default in (('adults', 1), ('children', 0)):
                value = room_data.get(field, default)
                if isinstance(value, bool):
                    raise ValueError
                number = Decimal(str(value))
                if not number.is_finite() or number != number.to_integral_value() or not 0 <= number <= 50:
                    raise ValueError
            amount = room_data.get('total_amount', 0)
            if isinstance(amount, bool):
                raise ValueError
            amount = Decimal(str(amount))
            if not amount.is_finite() or not 0 <= amount <= Decimal('1e12') or amount * 100 != (amount * 100).to_integral_value():
                raise ValueError
            if int(room_data.get('adults', 1)) + int(room_data.get('children', 0)) < 1:
                raise ValueError
            ages = room_data.get('children_ages', [])
            if not isinstance(ages, list) or any(type(age) is not int or not 0 <= age <= 17 for age in ages):
                raise ValueError
        except (ValueError, TypeError, InvalidOperation, OverflowError):
            raise HTTPException(422, 'Oda kişi sayısı ve tutarı geçersiz; kesirli kişi, negatif/sonlu olmayan tutar kabul edilmez') from None
        requested_room_ids.append(rid)
    if len(requested_room_ids) != len(set(requested_room_ids)):
        raise HTTPException(409, 'Aynı fiziksel oda gruba iki kez eklenemez')
    found_rooms = await tenant_db.rooms.find(
        {"id": {"$in": requested_room_ids}, "tenant_id": current_user.tenant_id,
            "is_active": {"$ne": False}, "deleted_at": None, "is_virtual": {"$ne": True}},
        {
            "id": 1,
            "room_type": 1,
            "room_type_code": 1,
            "room_type_name": 1,
            "type": 1,
            "_id": 0,
        },
    ).to_list(length=len(requested_room_ids))
    found_set = {r["id"] for r in found_rooms}
    found_by_id = {r["id"]: r for r in found_rooms}
    missing = [r for r in requested_room_ids if r not in found_set]
    if missing:
        raise HTTPException(status_code=404, detail=f"Oda(lar) bulunamadi: {missing[:5]}")

    revenue_quotes = {}
    for index, row in enumerate(payload.rooms):
        if row.get('apply_revenue_pricing') is not None and type(row.get('apply_revenue_pricing')) is not bool:
            raise HTTPException(422, 'Gelir planı seçimi boolean olmalıdır')
        if row.get('apply_revenue_pricing') is True:
            if row.get('apply_occupancy_pricing'):
                raise HTTPException(422, 'Gelir planı ve kişi bazlı fiyat aynı anda uygulanamaz')
            from modules.pms_core.revenue_booking_quote import accept_quote

            revenue_quotes[index] = await accept_quote(tenant_db, current_user.tenant_id, row['room_id'],
                payload.arrival_date, payload.departure_date, payload.currency, row.get('total_amount'), row.get('revenue_quote_hash'))

    if not guest_id:
        guest = Guest(tenant_id=current_user.tenant_id, **payload.guest.model_dump())
        guest_dict = guest.model_dump()
        guest_dict['created_at'] = guest_dict['created_at'].isoformat()
        from security.guest_write import encrypt_guest_insert

        await tenant_db.guests.insert_one(encrypt_guest_insert(guest_dict))
        guest_id = guest.id

    await record_booking_consent(tenant_db, current_user.tenant_id, guest_id, current_user.id, payload.whatsapp_consent, payload.whatsapp_consent_phone)
    group_id = deterministic_group or str(uuid.uuid4())
    created_bookings: list[Booking] = []

    async def _rollback_group(reason: str):
        """Saga compensation: release locks FIRST, then delete bookings+folios.

        Task #437 fix: gece kilitleri HER ZAMAN booking silinmeden ÖNCE bırakılır.
        release patlarsa booking SİLİNMEZ — kilit sahipsiz (orphan) kalmasın, böylece
        boş oda yanlışlıkla 'dolu' görünmez ve sonraki rezervasyon 409 ile reddedilmez.
        Bug Y fix: rollback failures artık sessiz yutulmuyor, logger ile rapor ediliyor."""
        from core.atomic_booking import release_booking_nights

        compensation_errors = []
        for b in created_bookings:
            bid = b.get("id")
            if not bid:
                continue
            try:
                # 1) Önce kilitleri bırak — bu başarısız olursa booking'i SİLME.
                await release_booking_nights(current_user.tenant_id, bid, reason=reason)
            except Exception as ce:
                # Kilit bırakılamadı: booking'i silmeyi atla ki kilit sahipsiz kalmasın.
                compensation_errors.append(f"booking={bid} release_failed (booking KORUNDU): {ce}")
                continue
            try:
                # 2) Kilitler bırakıldıktan sonra booking + folio'ları sil.
                await tenant_db.bookings.delete_one({"id": bid, "tenant_id": current_user.tenant_id})
                await tenant_db.folios.delete_many({"booking_id": bid, "tenant_id": current_user.tenant_id})
            except Exception as ce:
                compensation_errors.append(f"booking={bid} delete_failed: {ce}")
        if compensation_errors:
            logger.error("SAGA COMPENSATION PARTIAL FAILURE group=%s reason=%s errors=%s", group_id, reason, compensation_errors)

    for room_index, room_data in enumerate(payload.rooms):
        try:
            room_id = room_data.get("room_id")
            if not room_id:
                raise HTTPException(status_code=400, detail="room_id is required for each room")

            adults = int(room_data.get("adults", 1))
            children = int(room_data.get("children", 0))
            children_ages = room_data.get("children_ages", [])
            total_amount = float(room_data.get("total_amount", 0.0))
            base_rate = room_data.get("base_rate")
            rate_plan = room_data.get("rate_plan")
            package_code = room_data.get("package_code")
            pricing_quote = None
            pricing_rule = None
            if room_data.get("apply_occupancy_pricing"):
                if base_rate is None:
                    raise HTTPException(
                        status_code=400,
                        detail="Kisi bazli fiyatlandirma icin gecelik taban fiyat zorunludur",
                    )
                if len(children_ages) != children:
                    raise HTTPException(status_code=400, detail="Her cocuk icin yas bilgisi girilmelidir")
                pricing_rule = await find_occupancy_rule(
                    tenant_db,
                    current_user.tenant_id,
                    found_by_id[room_id],
                )
                if not pricing_rule or pricing_rule.get("pricing_type") != "per_person":
                    raise HTTPException(
                        status_code=409,
                        detail="Oda tipi icin etkin kisi bazli fiyatlandirma kurali bulunamadi",
                    )
                try:
                    pricing_quote = calculate_occupancy_quote(
                        base_nightly_rate=base_rate,
                        nights=(check_out_dt.date() - check_in_dt.date()).days,
                        adults=adults,
                        children_ages=children_ages,
                        rule=pricing_rule,
                    )
                except OccupancyPricingError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                total_amount = pricing_quote["total_amount"]

            # Booking modeli yalin (extra=ignore) oldugundan dict'i elle insa ediyoruz
            special_req = payload.special_requests
            if package_code:
                note = f"Package: {package_code}"
                special_req = f"{special_req} | {note}" if special_req else note

            booking_id = str(uuid.uuid4())
            qr_token = generate_time_based_qr_token(booking_id, expiry_hours=72)
            qr_data = f"booking:{booking_id}:token:{qr_token}"
            qr_code = generate_qr_code(qr_data)

            booking_dict = {
                "id": booking_id,
                "tenant_id": current_user.tenant_id,
                "guest_id": guest_id,
                "room_id": room_id,
                "check_in": check_in_dt.isoformat(),
                "check_out": check_out_dt.isoformat(),
                "adults": adults,
                "children": children,
                "children_ages": children_ages,
                "guests_count": adults + children,
                "total_amount": total_amount,
                "currency": payload.currency.upper(),
                "base_rate": base_rate,
                "rate_per_night": pricing_quote["nightly_total"] if pricing_quote else None,
                "apply_occupancy_pricing": bool(pricing_quote),
                "pricing_rule_version": pricing_quote["pricing_version"] if pricing_quote else None,
                "pricing_breakdown": pricing_quote,
                "pricing_rule_snapshot": pricing_rule,
                **({'pricing_source': 'revenue_controls', 'revenue_quote_snapshot': revenue_quotes[room_index]} if room_index in revenue_quotes else {}),
                "channel": getattr(payload.channel, "value", payload.channel) if payload.channel else "direct",
                "rate_plan": rate_plan or "Standard",
                "special_requests": special_req,
                "company_id": payload.company_id,
                "contracted_rate": getattr(payload.contracted_rate, "value", payload.contracted_rate) if payload.contracted_rate else None,
                "rate_type": getattr(payload.rate_type, "value", payload.rate_type) if payload.rate_type else None,
                "market_segment": getattr(payload.market_segment, "value", payload.market_segment) if payload.market_segment else None,
                "cancellation_policy": getattr(payload.cancellation_policy, "value", payload.cancellation_policy) if payload.cancellation_policy else None,
                "group_booking_id": group_id,
                "status": "pending",
                "qr_code": qr_code,
                "qr_code_data": qr_token,
                "created_at": datetime.utcnow().isoformat(),
                "paid_amount": 0.0,
            }
            if payload_hash:
                booking_dict["idempotency_payload_hash"] = payload_hash
            from core.atomic_booking import BookingConflictError, create_booking_atomic

            try:
                await create_booking_atomic(tenant_id=current_user.tenant_id, booking_doc=booking_dict)
            except BookingConflictError as e:
                await _rollback_group(reason="group_conflict_rollback")
                # F8N — structured detail (mirrors create_reservation_service).
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": str(e),
                        "conflicting_booking_id": getattr(e, "conflicting_booking_id", None),
                        "conflict_type": getattr(e, "conflict_type", "booking"),
                        "conflict_window": {
                            "room_id": room_id,
                            "check_in": check_in_dt.isoformat(),
                            "check_out": check_out_dt.isoformat(),
                        },
                    },
                )
            except Exception as e:
                await _rollback_group(reason="group_unknown_rollback")
                logger.exception("Multi-room booking atomic insert failed group=%s booking=%s: %s", group_id, booking_id, e)
                raise HTTPException(status_code=500, detail="Booking creation failed; group rolled back")

            # Folio insert — Saga: fail olursa az önceki booking + tüm grup geri al
            try:
                folio_number = await generate_folio_number(current_user.tenant_id)
                folio = Folio(
                    tenant_id=current_user.tenant_id,
                    booking_id=booking_id,
                    folio_number=folio_number,
                    folio_type=FolioType.GUEST,
                    guest_id=guest_id,
                    currency=payload.currency.upper(),
                )
                folio_dict = folio.model_dump()
                folio_dict["created_at"] = folio_dict["created_at"].isoformat()
                await tenant_db.folios.insert_one(folio_dict)
            except Exception as e:
                # Az önceki booking henüz created_bookings'e eklenmedi — onu da temizle.
                # Task #437: kilitleri ÖNCE bırak, sonra booking'i sil; release patlarsa
                # booking SİLİNMEZ ki kilit sahipsiz (orphan) kalmasın.
                from core.atomic_booking import release_booking_nights

                try:
                    await release_booking_nights(current_user.tenant_id, booking_id, reason="folio_insert_failed")
                    await tenant_db.bookings.delete_one({"id": booking_id, "tenant_id": current_user.tenant_id})
                except Exception as ce:
                    logger.error("Folio-fail cleanup partial failure booking=%s: %s (booking kilit sahipliği korunarak bırakıldı)", booking_id, ce)
                await _rollback_group(reason="folio_insert_failed")
                logger.exception("Multi-room folio insert failed group=%s booking=%s: %s", group_id, booking_id, e)
                raise HTTPException(status_code=500, detail="Folio creation failed; group rolled back")

            created_bookings.append(booking_dict)

        except HTTPException:
            # rollback grup, sonra orijinal HTTPException'i yeniden firlat
            await _rollback_group(reason="iter_http_error")
            raise
        except Exception as e:
            await _rollback_group(reason="iter_unexpected_error")
            logger.exception("Multi-room loop unexpected error: %s", e)
            raise HTTPException(status_code=500, detail="Multi-room booking failed; group rolled back")

    property_id = str(getattr(current_user, "property_id", None) or current_user.tenant_id)
    await _publish_multi_room_booking_created_events(
        current_user.tenant_id,
        property_id,
        created_bookings,
    )

    return created_bookings
