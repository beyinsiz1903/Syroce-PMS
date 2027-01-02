"""Who may change what a stay costs.

Reception sells nights at the hotel's own price: it may extend or shorten a
stay, but only a user with the rate permission may set a different amount.
"""

import logging

from fastapi import HTTPException

from core.atomic_booking import _night_dates
from modules.pms_core.role_permission_service import RolePermissionService

logger = logging.getLogger(__name__)
_permissions = RolePermissionService()
PRICE_FIELDS = ("total_amount", "contracted_rate")


def may_set_rates(user) -> bool:
    return _permissions.check_permission(user.role, "override_rate", getattr(user, "granted_permissions", None))


def _differs(new, old) -> bool:
    try:
        return round(float(new or 0), 2) != round(float(old or 0), 2)
    except (TypeError, ValueError):
        return True


def _nights(booking: dict, changes: dict) -> list[str]:
    return _night_dates(str(changes.get("check_in") or booking["check_in"]), str(changes.get("check_out") or booking["check_out"]))


def authorize_plain_edit(user, booking: dict, changes: dict) -> None:
    """Edit without a nightly plan: the amount and the number of nights stay as agreed."""
    if changes.get("status") in {"cancelled", "no_show"} and changes["status"] != booking.get("status"):
        _permissions.enforce_user_permission(user, "cancel_booking")
    if may_set_rates(user):
        return
    if any(field in changes and _differs(changes[field], booking.get(field)) for field in PRICE_FIELDS):
        raise HTTPException(403, "Rezervasyon tutarını değiştirmek için fiyat değiştirme yetkisi gerekir")
    if {"check_in", "check_out"} & set(changes):
        try:
            added = len(_nights(booking, changes)) > len(_nights(booking, {}))
        except (KeyError, TypeError, ValueError):
            return  # malformed dates are rejected by the date validation itself
        if added:
            raise HTTPException(409, "Geceyi ücretsiz eklememek için konaklamayı takvimden veya rezervasyon ekranından uzatın")


async def _published_rates(user, room_type: str, first: str, last: str) -> dict[str, float]:
    """Lowest published price per night, exactly as the room calendar shows it."""
    from domains.channel_manager.unified_rate_manager_router import get_unified_grid

    try:
        grid = (await get_unified_grid(start_date=first, end_date=last, provider=None, current_user=user)).get("grid", [])
    except Exception:
        logger.warning("Published rates are unavailable; the agreed nightly rate is the floor", exc_info=True)
        return {}
    prices: dict[str, float] = {}
    for row in grid:
        if (row.get("pms_room_type") or row.get("room_type_name")) != room_type:
            continue
        for day in row.get("dates") or []:
            rate = float(day.get("rate") or 0)
            if day.get("date") and rate > 0:
                prices[day["date"]] = min(rate, prices.get(day["date"], rate))
    return prices


async def authorize_stay_rates(db, user, booking: dict, changes: dict, rates: list[dict]) -> None:
    """Nightly plan of a stay edit. Kept nights are protected by the save itself."""
    if may_set_rates(user):
        return
    _permissions.enforce_user_permission(user, "edit_booking")
    if "check_in" in changes and str(changes["check_in"])[:10] != str(booking["check_in"])[:10]:
        raise HTTPException(403, "Giriş tarihini fiyat planıyla değiştirmek için fiyat değiştirme yetkisi gerekir")
    agreed_nights = _nights(booking, {})
    added = {row["date"]: float(row["rate"]) for row in rates if row["date"] not in agreed_nights}
    if not added:
        return
    if booking.get("is_complimentary"):
        raise HTTPException(403, "Ücretsiz konaklamayı uzatmak için fiyat değiştirme yetkisi gerekir")
    room = await db.rooms.find_one({"tenant_id": booking["tenant_id"], "id": booking.get("room_id")}, {"_id": 0, "room_type": 1, "base_price": 1}) or {}
    last = await db.daily_rates.find_one({"tenant_id": booking["tenant_id"], "booking_id": booking["id"]}, {"_id": 0, "rate": 1}, sort=[("date", -1)])
    agreed = float((last or {}).get("rate") or 0) or float(booking.get("total_amount") or 0) / max(1, len(agreed_nights))
    base = float(room.get("base_price") or 0)
    published = await _published_rates(user, booking.get("room_type") or room.get("room_type") or "", min(added), max(added))
    for day, rate in sorted(added.items()):
        floor = published.get(day) or (min(agreed, base) if base > 0 else agreed)
        if round(rate, 2) < round(floor, 2):
            raise HTTPException(403, f"{day} gecesi otelin fiyatının altında eklenemez; fiyat değiştirme yetkisi gerekir")
