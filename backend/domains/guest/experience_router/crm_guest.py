"""
crm_guest

Auto-split sub-router (shared imports/classes inlined).
"""

"""
Domain Router: Guest Experience

Guest CRM, upsell AI, messaging, feedback/reviews, guest mobile app.
"""
import logging
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException

from common.legacy_data_normalization import (
    normalize_dimension_label,
    parse_utc_datetime,
    safe_decimal,
)
from core.database import db
from core.security import get_current_user
from core.tenant_currency import get_tenant_currency
from models.schemas import (
    User,
)
from modules.pms_core.role_permission_service import require_op  # v98 DW
from modules.reservations.services.room_planning import GuestRoomPreferences

DEFAULT_UPSELL_PRICES = {
    "early_checkin": 25.00,
    "late_checkout": 35.00,
    "airport_transfer": 50.00,
}


def _normalize_currency(value: object, fallback: str = "TRY") -> str:
    code = str(value or fallback or "TRY").strip().upper()
    return "TRY" if code == "TL" else code


async def _get_upsell_prices(tenant_id: str) -> dict:
    """Return per-tenant upsell prices, falling back to defaults for any missing key."""
    prices = dict(DEFAULT_UPSELL_PRICES)
    doc = await db.upsell_settings.find_one({"tenant_id": tenant_id}, {"_id": 0})
    if doc and isinstance(doc.get("prices"), dict):
        for k, v in doc["prices"].items():
            if k in prices:
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                if fv >= 0:
                    prices[k] = fv
    return prices


# ============= PHASE H: GUEST CRM + UPSELL AI + MESSAGING =============


_MANUAL_UPSELL_TYPES = {
    "early_checkin",
    "late_checkout",
    "airport_transfer",
    "room_upgrade",
    "spa_package",
    "dining_credit",
    "champagne",
    "custom",
}


async def check_rate_limit(tenant_id: str, channel: str, limit_per_hour: int = 100) -> bool:
    """Check if rate limit is exceeded for messaging"""
    one_hour_ago = (datetime.now(UTC) - timedelta(hours=1)).isoformat()

    count = await db.messages.count_documents({"tenant_id": tenant_id, "channel": channel, "sent_at": {"$gte": one_hour_ago}})

    return count < limit_per_hour


# Router will be included at the very end after ALL endpoints are defined

logger = logging.getLogger(__name__)


# ========================================

# 1. EXTERNAL REVIEW API INTEGRATION (Booking.com, Google, TripAdvisor)


# 2. IN-HOUSE SURVEY SYSTEM


# 3. DEPARTMENT-BASED SATISFACTION TRACKING


# ============= GUEST MOBILE APP ENDPOINTS =============

# rbac-allow: cache-rbac — GUEST portal — kendi rezervasyonları


router = APIRouter(prefix="/api", tags=["guest-experience"])


def normalize_guest_notes(value) -> list[dict]:
    """Return legacy scalar/object notes in the current list schema."""
    if value is None or value == "":
        return []
    values = value if isinstance(value, list) else [value]
    normalized = []
    for item in values:
        if isinstance(item, dict):
            normalized.append({
                "text": str(item.get("text") or item.get("note") or item.get("content") or ""),
                "created_by": item.get("created_by") or item.get("author") or "Sistem",
                "created_at": item.get("created_at"),
            })
        else:
            normalized.append({"text": str(item), "created_by": "Eski kayıt", "created_at": None})
    return [item for item in normalized if item["text"].strip()]


# ── GET /crm/guest/{guest_id} ──
@router.get("/crm/guest/{guest_id}")
async def get_guest_360(guest_id: str, current_user: User = Depends(get_current_user)):
    """Get 360° guest profile with all data"""
    # Get guest basic info
    from security.encrypted_lookup import decrypt_guest_doc

    guest = decrypt_guest_doc(await db.guests.find_one({"id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0}))

    if not guest:
        raise HTTPException(status_code=404, detail="Guest not found")

    guest["notes"] = normalize_guest_notes(guest.get("notes"))
    if not isinstance(guest.get("tags"), list):
        guest["tags"] = [str(guest["tags"])] if guest.get("tags") else []

    # Get all bookings
    bookings = await db.bookings.find({"guest_id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0}).sort("check_in", -1).to_list(100)
    room_ids = list({b["room_id"] for b in bookings if b.get("room_id")})
    if room_ids:
        rooms = await db.rooms.find(
            {"tenant_id": current_user.tenant_id, "id": {"$in": room_ids}},
            {"_id": 0, "id": 1, "room_number": 1},
        ).to_list(len(room_ids))
        room_numbers = {room["id"]: room.get("room_number") for room in rooms}
        bookings = [{**b, "room_number": room_numbers.get(b.get("room_id")) or b.get("room_number")} for b in bookings]

    tenant_currency, _ = await get_tenant_currency(current_user.tenant_id)
    tenant_currency = _normalize_currency(tenant_currency)

    # Calculate stats without adding unrelated currencies together.
    total_stays = len([b for b in bookings if b.get("status") in ["checked_out", "checked_in"]])
    total_nights = 0
    lifetime_value_by_currency: dict[str, float] = {}
    revenue_nights_by_currency: dict[str, int] = {}

    for booking in bookings:
        if booking.get("status") in ["checked_out", "checked_in", "confirmed"]:
            check_in = parse_utc_datetime(booking.get("check_in"))
            check_out = parse_utc_datetime(booking.get("check_out"))
            if check_in is None or check_out is None:
                continue
            nights = (check_out.date() - check_in.date()).days
            booking_total = float(safe_decimal(booking.get("total_amount")))
            currency = _normalize_currency(booking.get("currency"), tenant_currency)
            booking["currency"] = currency
            total_nights += nights
            lifetime_value_by_currency[currency] = lifetime_value_by_currency.get(currency, 0.0) + booking_total
            if nights > 0:
                revenue_nights_by_currency[currency] = revenue_nights_by_currency.get(currency, 0) + nights

    lifetime_value_by_currency = {
        currency: round(amount, 2)
        for currency, amount in sorted(lifetime_value_by_currency.items())
    }
    average_adr_by_currency = {
        currency: round(amount / revenue_nights_by_currency[currency], 2)
        for currency, amount in lifetime_value_by_currency.items()
        if revenue_nights_by_currency.get(currency, 0) > 0
    }
    lifetime_value = lifetime_value_by_currency.get(tenant_currency, 0.0)
    average_adr = average_adr_by_currency.get(tenant_currency, 0.0)

    # Get preferences
    preferences = await db.guest_preferences.find_one({"guest_id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0})

    # Get behavior
    behavior = await db.guest_behavior.find_one({"guest_id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0})

    # Get profile or create one
    profile = await db.guest_profiles.find_one({"guest_id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0})

    if not profile:
        # Create profile
        profile = {
            "id": str(uuid.uuid4()),
            "tenant_id": current_user.tenant_id,
            "guest_id": guest_id,
            "first_name": guest.get("name", "").split()[0] if guest.get("name") else "",
            "last_name": " ".join(guest.get("name", "").split()[1:]) if guest.get("name") and len(guest.get("name", "").split()) > 1 else "",
            "email": guest.get("email"),
            "phone": guest.get("phone"),
            "country": guest.get("country"),
            "total_stays": total_stays,
            "total_nights": total_nights,
            "lifetime_value": round(lifetime_value, 2),
            "average_adr": round(average_adr, 2),
            "currency": tenant_currency,
            "lifetime_value_by_currency": lifetime_value_by_currency,
            "average_adr_by_currency": average_adr_by_currency,
            "loyalty_status": guest.get("loyalty_tier", "standard"),
            "last_seen_date": bookings[0]["check_in"] if bookings else None,
            "tags": guest.get("tags", []),
            "notes": guest.get("notes", []),
            "created_at": datetime.now(UTC).isoformat(),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        await db.guest_profiles.update_one(
            {"guest_id": guest_id, "tenant_id": current_user.tenant_id},
            {"$setOnInsert": profile},
            upsert=True,
        )
        profile = (
            await db.guest_profiles.find_one(
                {"guest_id": guest_id, "tenant_id": current_user.tenant_id},
                {"_id": 0},
            )
            or profile
        )

    # Channel distribution
    channel_mix = {}
    for booking in bookings:
        channel = normalize_dimension_label(booking.get("ota_channel"))
        channel_mix[channel] = channel_mix.get(channel, 0) + 1

    # Recent upsells
    upsell_offers = await db.upsell_offers.find({"guest_id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0}).sort("created_at", -1).to_list(10)

    from security.guest_data_visibility import user_guest_data_visibility
    migration_policy, _ = user_guest_data_visibility(current_user)
    migration_role = getattr(current_user, "role", "")
    migration_role = str(getattr(migration_role, "value", migration_role))
    migration_archive_available = False
    if migration_role in {"admin", "super_admin"} and all(value == "full" for value in migration_policy.values()):
        migration_archive_available = bool(await db.migration_archive.find_one(
            {"tenant_id": current_user.tenant_id, "entity": "guests", "guest_id": guest_id}, {"_id": 1},
        ))

    return {
        "migration_archive_available": migration_archive_available,
        "guest": guest,
        "profile": profile,
        "preferences": preferences,
        "behavior": behavior,
        "stats": {
            "total_stays": total_stays,
            "total_nights": total_nights,
            "currency": tenant_currency,
            # Backward-compatible tenant-currency values for older clients.
            "lifetime_value": round(lifetime_value, 2),
            "average_adr": round(average_adr, 2),
            "lifetime_value_by_currency": lifetime_value_by_currency,
            "average_adr_by_currency": average_adr_by_currency,
            "channel_distribution": channel_mix,
        },
        # Keep the complete tenant-scoped history available to the PMS guest
        # profile. ``recent_bookings`` remains for older clients that expect a
        # compact payload section.
        "stay_history": bookings,
        "recent_bookings": bookings[:10],
        "recent_upsells": upsell_offers,
    }


@router.put("/crm/guest/{guest_id}/room-preferences")
async def save_guest_room_preferences(
    guest_id: str,
    body: GuestRoomPreferences,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("edit_booking")),
):
    preferences = body.model_dump()
    result = await db.guests.update_one(
        {"tenant_id": current_user.tenant_id, "id": guest_id, "archived": {"$ne": True}, "status": {"$ne": "deleted"}},
        {"$set": {f"room_preparation_preferences.{field}": value for field, value in preferences.items()}},
    )
    if not result.matched_count:
        raise HTTPException(404, "Misafir kaydı bulunamadı")
    return preferences


# ── POST /crm/guest/add-tag ──
@router.post("/crm/guest/add-tag")
async def add_guest_tag(
    guest_id: str,
    tag: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
):
    """Add tag to guest"""
    guest = await db.guests.find_one(
        {"id": guest_id, "tenant_id": current_user.tenant_id},
        {"_id": 0, "tags": 1},
    )
    if guest is None:
        raise HTTPException(status_code=404, detail="Guest not found")

    raw_tags = guest.get("tags")
    tags = raw_tags if isinstance(raw_tags, list) else ([str(raw_tags)] if raw_tags else [])
    if tag not in tags:
        tags.append(tag)
    result = await db.guests.update_one(
        {"id": guest_id, "tenant_id": current_user.tenant_id},
        {"$set": {"tags": tags}},
    )

    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Guest not found")

    return {"message": f'Tag "{tag}" added successfully'}


# ── POST /crm/guest/note ──
@router.post("/crm/guest/note")
async def add_guest_note(
    guest_id: str,
    note: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
):
    """Add note to guest"""
    note_obj = {"text": note, "created_by": current_user.name, "created_at": datetime.now(UTC).isoformat()}

    guest = await db.guests.find_one(
        {"id": guest_id, "tenant_id": current_user.tenant_id},
        {"_id": 0, "notes": 1},
    )
    if guest is None:
        raise HTTPException(status_code=404, detail="Guest not found")

    result = await db.guests.update_one(
        {"id": guest_id, "tenant_id": current_user.tenant_id},
        {"$set": {"notes": [*normalize_guest_notes(guest.get("notes")), note_obj]}},
    )

    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Guest not found")

    return {"message": "Note added successfully", "note": note_obj}


# ── DELETE /crm/guest/note ──
@router.delete("/crm/guest/note")
async def delete_guest_note(
    guest_id: str,
    note_index: int,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
):
    guest = await db.guests.find_one({"id": guest_id, "tenant_id": current_user.tenant_id})
    if not guest:
        raise HTTPException(status_code=404, detail="Guest not found")
    notes = normalize_guest_notes(guest.get("notes"))
    if note_index < 0 or note_index >= len(notes):
        raise HTTPException(status_code=400, detail="Invalid note index")
    notes.pop(note_index)
    await db.guests.update_one({"id": guest_id, "tenant_id": current_user.tenant_id}, {"$set": {"notes": notes}})
    return {"message": "Note deleted successfully"}
