"""Auto-split from hotel_services.py — backward-compatible sub-router."""

import logging
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query

from core.database import db
from core.security import get_current_user
from domains.pms.maintenance_room_release import MAINTENANCE_STATUSES as _MAINTENANCE_STATUSES
from domains.pms.maintenance_room_release import cleaning_hold_reason
from models.schemas import User, _ensure_hotel_context
from modules.pms_core.role_permission_service import require_module_role, require_op

from ._common import (
    HotelSettingsUpdate,
    RoomStatusUpdate,
)

logger = logging.getLogger(__name__)
sub_router = APIRouter()

_HK_STATUSES = {"clean", "dirty", "cleaning", "inspected", "maintenance", "out_of_order"}
_VACANT_STATUSES = {"available", "clean", "dirty", "cleaning", "inspected"}


def _housekeeping_change(room, status, actor, now, *, release_maintenance=False):
    if status not in _HK_STATUSES:
        raise HTTPException(422, "Geçersiz temizlik durumu.")
    updates = {"housekeeping_status": status, "hk_status": status, "updated_at": now,
               "housekeeping_updated_at": now, "housekeeping_updated_by": actor}
    # Readiness may follow cleaning only for an unoccupied, unblocked room.
    # Keep occupancy ownership and maintenance restrictions authoritative:
    # a maintenance room is released only when the caller verified that no
    # open work order or manual block holds it (release_maintenance).
    vacant = room.get("status") in _VACANT_STATUSES or (
        release_maintenance and room.get("status") in _MAINTENANCE_STATUSES
    )
    if vacant and not room.get("current_booking_id"):
        updates["status"] = "available" if status == "clean" else status
        updates["room_status"] = updates["status"]
    if status == "clean":
        updates.update(last_cleaned=now, last_cleaned_at=now)
    return updates


def _housekeeping_scope(room, tid):
    # A concurrent check-in, checkout or block must be reread, never undone by
    # a cleaning action prepared against the old occupancy state.
    return {"id": room["id"], "tenant_id": tid, "status": room.get("status"),
            "current_booking_id": room.get("current_booking_id")}


def _housekeeping_state_matches(room, updates):
    # Replays may come from both the page and Background Sync. An identical
    # final state is already applied; do not duplicate timestamps/audit rows.
    keys = {"housekeeping_status", "hk_status", "status", "room_status", "housekeeping_notes"}
    return all(room.get(key) == value for key, value in updates.items() if key in keys)


def _invalidate_housekeeping(tid):
    from routers.housekeeping import _invalidate_hk_caches

    _invalidate_hk_caches(tid)


@sub_router.get("/housekeeping/rooms")
async def get_housekeeping_rooms(
    status_filter: str | None = None,
    floor: str | None = None,
    current_user: User = Depends(get_current_user),
):
    """Get all rooms with housekeeping status."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    from modules.pms_core.stay_night_metrics import is_physical_room

    query = {"tenant_id": tid}
    if floor:
        query["floor"] = floor
    rooms = await db.rooms.find(query, {"_id": 0}).sort("room_number", 1).to_list(length=None)
    rooms = [room for room in rooms if is_physical_room(room)]
    room_ids = [r["id"] for r in rooms if r.get("id")]
    candidates: dict[str, list[dict]] = {}
    if room_ids:
        async for booking in db.bookings.find(
            {"room_id": {"$in": room_ids}, "tenant_id": tid, "status": {"$in": ["checked_in", "in_house"]}},
            {"_id": 0, "id": 1, "room_id": 1, "guest_name": 1, "check_out": 1, "status": 1},
        ):
            candidates.setdefault(booking["room_id"], []).append(booking)

    statuses: dict[str, int] = {}
    for room in rooms:
        matches = candidates.get(room.get("id"), [])
        owner = room.get("current_booking_id")
        if owner:
            matches = [booking for booking in matches if booking.get("id") == owner]
        room["current_booking"] = {k: v for k, v in matches[0].items() if k != "room_id"} if len(matches) == 1 else None
        room["booking_conflict"] = len(matches) > 1 or bool(owner and not matches)
        status = room.get("housekeeping_status") or room.get("hk_status")
        if not status:
            # A room without a cleaning record must not look clean while its
            # room status says otherwise.
            status = room["status"] if room.get("status") in _HK_STATUSES else "clean"
        room["housekeeping_status"] = status
        statuses[status] = statuses.get(status, 0) + 1
    inventory_total = len(rooms)
    if status_filter:
        rooms = [room for room in rooms if room["housekeeping_status"] == status_filter]
    return {"rooms": rooms, "summary": statuses, "total": len(rooms),
            "inventory_total": inventory_total, "inventory_basis": "active_physical_rooms"}


@sub_router.put("/housekeeping/rooms/{room_id}/status")
async def update_room_housekeeping_status(
    room_id: str,
    data: RoomStatusUpdate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("housekeeping")),  # v99 DW
):
    """Update housekeeping status of a room."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    room = await db.rooms.find_one({"id": room_id, "tenant_id": tid})
    if not room:
        raise HTTPException(status_code=404, detail="Oda bulunamadi")

    old_status = room.get("housekeeping_status", "clean")

    hold_reason = None
    if room.get("status") in _MAINTENANCE_STATUSES and data.status not in _MAINTENANCE_STATUSES:
        hold_reason = await cleaning_hold_reason(room, tid, current_user, db)
    update_data = _housekeeping_change(
        room, data.status, current_user.name, datetime.now(UTC).isoformat(),
        release_maintenance=hold_reason is None,
    )
    if data.notes:
        update_data["housekeeping_notes"] = data.notes

    room_note = {"room_status": update_data.get("status", room.get("status")), "room_status_note": hold_reason}
    if _housekeeping_state_matches(room, update_data):
        return {"success": True, "room_id": room_id, "new_status": data.status, "idempotent": True, **room_note}

    result = await db.rooms.update_one(_housekeeping_scope(room, tid), {"$set": update_data})
    if result.matched_count != 1:
        current = await db.rooms.find_one({"id": room_id, "tenant_id": tid})
        if (current and current.get("current_booking_id") == room.get("current_booking_id")
                and _housekeeping_state_matches(current, update_data)):
            return {"success": True, "room_id": room_id, "new_status": data.status, "idempotent": True, **room_note}
        raise HTTPException(409, "Odanın durumu değişti; yenileyip tekrar kontrol edin.")
    _invalidate_housekeeping(tid)

    # Log the change
    log_entry = {
        "id": str(uuid.uuid4()),
        "tenant_id": tid,
        "room_id": room_id,
        "room_number": room.get("room_number"),
        "old_status": old_status,
        "new_status": data.status,
        "notes": data.notes,
        "changed_by": current_user.name,
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.housekeeping_log.insert_one(log_entry)
    log_entry.pop("_id", None)

    try:
        from websocket_server import broadcast_room_status_update

        await broadcast_room_status_update(room_id, data.status, tenant_id=tid)
    except Exception as exc:
        logger.warning("[HK-WS] room status yayini basarisiz room=%s: %s", room_id, exc)

    return {"success": True, "room_id": room_id, "new_status": data.status, **room_note}


@sub_router.put("/housekeeping/rooms/bulk-status")
async def bulk_update_room_status(
    # Ekran oda listesini sorgu parametresi olarak gönderiyor; Query olmadan
    # FastAPI listeyi gövdede bekliyor ve hiçbir oda güncellenmiyordu.
    room_ids: list[str] = Query(default=[]),
    status: str = "clean",
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("housekeeping")),  # tek oda ucu ile aynı yetki
):
    """Bulk update housekeeping status for multiple rooms."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    now = datetime.now(UTC).isoformat()
    if status not in _HK_STATUSES:
        raise HTTPException(422, "Geçersiz temizlik durumu.")
    rooms = await db.rooms.find({"id": {"$in": room_ids}, "tenant_id": tid}, {"_id": 0}).to_list(None)
    changed, conflicts = [], []
    for room in rooms:
        release = True
        if room.get("status") in _MAINTENANCE_STATUSES and status not in _MAINTENANCE_STATUSES:
            release = await cleaning_hold_reason(room, tid, current_user, db) is None
        updates = _housekeeping_change(room, status, current_user.name, now, release_maintenance=release)
        result = await db.rooms.update_one(_housekeeping_scope(room, tid), {"$set": updates})
        (changed if result.matched_count else conflicts).append(room["id"])
    _invalidate_housekeeping(tid)

    if changed:
        try:
            from websocket_server import broadcast_room_status_update
        except Exception as exc:
            broadcast_room_status_update = None
            logger.warning("[HK-WS] bulk room status yayini yuklenemedi: %s", exc)
        if broadcast_room_status_update:
            # Per-room try: tek odanin yayini patlasa da kalanlar yayinlanir.
            for rid in changed:
                try:
                    await broadcast_room_status_update(rid, status, tenant_id=tid)
                except Exception as exc:
                    logger.warning("[HK-WS] bulk room status yayini basarisiz room=%s: %s", rid, exc)

    return {"success": not conflicts, "updated_count": len(changed), "conflicted_room_ids": conflicts}


# ═══════════════════════════════════════════════════
# 2. WAKE-UP CALL MANAGEMENT
# ═══════════════════════════════════════════════════


@sub_router.get("/hotel-settings")
async def get_hotel_settings(
    current_user: User = Depends(get_current_user),
):
    """Get hotel settings including logo and invoice template."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    settings = await db.hotel_settings.find_one({"tenant_id": tid}, {"_id": 0})
    if not settings:
        # Return defaults
        tenant = await db.tenants.find_one({"id": tid}, {"_id": 0})
        if not tenant:
            tenant = await db.tenants.find_one({"tenant_id": tid}, {"_id": 0})
        settings = {
            "tenant_id": tid,
            "hotel_name": (tenant.get("property_name") or tenant.get("hotel_name") or tenant.get("name") or "") if tenant else "",
            "hotel_address": tenant.get("address", "") if tenant else "",
            "hotel_phone": tenant.get("phone", tenant.get("contact_phone", "")) if tenant else "",
            "hotel_email": tenant.get("email", tenant.get("contact_email", "")) if tenant else "",
            "tax_id": "",
            "tax_office": "",
            "logo_data": (tenant.get("logo_data") or tenant.get("logo_url")) if tenant else None,
            "invoice_header": "",
            "invoice_footer": "Konaklama hizmetlerinden memnun kaldiysa bizi tercih ettiginiz icin tesekkur ederiz.",
            "invoice_notes": "",
            "currency": "TRY",
            "currency_symbol": "₺",
            "default_accommodation_vat_rate": float(tenant.get("vat_rate", 10.0)) if tenant else 10.0,
        }

    return settings


@sub_router.put("/hotel-settings")
async def update_hotel_settings(
    data: HotelSettingsUpdate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_users")),  # v90 DW
):
    """Update hotel settings."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    updates = {"tenant_id": tid, "updated_at": datetime.now(UTC).isoformat()}
    for field in data.model_fields:
        val = getattr(data, field)
        if val is not None:
            updates[field] = val

    await db.hotel_settings.update_one(
        {"tenant_id": tid},
        {"$set": updates},
        upsert=True,
    )

    # Invalidate cached tenant currency so the next dashboard request reflects the new selection.
    try:
        from core.tenant_currency import invalidate_tenant_currency

        invalidate_tenant_currency(tid)
    except Exception:
        pass

    settings = await db.hotel_settings.find_one({"tenant_id": tid}, {"_id": 0})
    return {"success": True, "settings": settings}


# ═══════════════════════════════════════════════════
# 5. PDF INVOICE GENERATION FROM FOLIO
# ═══════════════════════════════════════════════════
