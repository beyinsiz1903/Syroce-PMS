"""Rules that protect a room while a guest is staying in it."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

IN_HOUSE_STATUSES = ["checked_in", "in_house"]
NOT_READY_ROOM_STATUSES = ["dirty", "cleaning", "maintenance", "out_of_order", "out_of_service", "blocked"]


async def guest_in_room(database: Any, tenant_id: str, room_id: str) -> bool:
    """The reservation, not the room document, decides whether a guest is in."""
    booking = await database.bookings.find_one(
        {"tenant_id": tenant_id, "room_id": room_id, "status": {"$in": IN_HOUSE_STATUSES}},
        {"_id": 0, "id": 1},
    )
    return bool(booking)


async def _staying_booking_id(
    database: Any, tenant_id: str, room_id: str, leaving_booking_id: str, session: Any = None
) -> str | None:
    """The in-house booking in the room other than the one that gives it up."""
    options = {"session": session} if session is not None else {}
    booking = await database.bookings.find_one(
        {
            "tenant_id": tenant_id,
            "room_id": room_id,
            "id": {"$ne": leaving_booking_id},
            "status": {"$in": IN_HOUSE_STATUSES},
        },
        {"_id": 0, "id": 1},
        **options,
    )
    staying_id = booking.get("id") if booking else None
    return staying_id if staying_id != leaving_booking_id else None


async def release_no_show_room(
    database: Any, tenant_id: str, room_id: str | None, booking_id: str, session: Any = None
) -> bool:
    """Give up the room a no-show was holding; return whether it was holding one.

    The guest never entered, so a room that another guest uses, or that waits
    for cleaning or repair, must not start to look sellable.
    """
    if not room_id or await _staying_booking_id(database, tenant_id, room_id, booking_id, session):
        return False
    options = {"session": session} if session is not None else {}
    held = {"id": room_id, "tenant_id": tenant_id, "current_booking_id": booking_id}
    released = await database.rooms.update_one(
        {**held, "status": {"$nin": NOT_READY_ROOM_STATUSES}},
        {"$set": {"status": "available", "current_booking_id": None}},
        **options,
    )
    if released.matched_count:
        return True
    unlinked = await database.rooms.update_one(held, {"$set": {"current_booking_id": None}}, **options)
    return bool(unlinked.matched_count)


async def vacate_room(
    database: Any, tenant_id: str, room_id: str, booking_id: str, updates: dict[str, Any] | None = None, session: Any = None
) -> Any:
    """Free the room a guest leaves, unless another guest is still in it.

    Returns the update result so callers can check that the room exists.
    """
    staying_id = await _staying_booking_id(database, tenant_id, room_id, booking_id, session)
    if staying_id:
        changes = {"status": "occupied", "current_booking_id": staying_id}
    else:
        changes = {"status": "dirty", "current_booking_id": None, **(updates or {})}
    options = {"session": session} if session is not None else {}
    return await database.rooms.update_one({"id": room_id, "tenant_id": tenant_id}, {"$set": changes}, **options)


async def set_cleaning_status(
    database: Any, tenant_id: str, room_id: str, status: str, extra: dict[str, Any] | None = None
) -> bool:
    """Record cleaning progress; return whether the sellable status changed too.

    Cleaning an occupied room must never make it look vacant.
    """
    cleaning = "clean" if status in {"available", "inspected", "clean"} else status
    updates = {"housekeeping_status": cleaning, "hk_status": cleaning, **(extra or {})}
    vacant = not await guest_in_room(database, tenant_id, room_id)
    if vacant:
        updates["status"] = status
    await database.rooms.update_one({"id": room_id, "tenant_id": tenant_id}, {"$set": updates})
    return vacant


def _positive(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def enforce_room_capacity(room: dict[str, Any], adults: Any, children: Any = 0, rule: dict[str, Any] | None = None) -> None:
    """Reject a party the room cannot hold.

    ``max_occupancy`` (room or pricing rule) counts everyone, extra beds
    included. With only the standard ``capacity`` known, children are not
    counted because they commonly use a cot or an extra bed.
    """
    if room.get("is_virtual"):
        return
    adults, children = int(adults or 0), int(children or 0)
    label = room.get("room_number") or ""
    max_adults = _positive(room.get("max_adults"))
    if max_adults and adults > max_adults:
        raise HTTPException(422, f"Oda {label} en fazla {max_adults} yetişkin alır; {adults} yetişkin girildi.")
    total = _positive(room.get("max_occupancy")) or _positive((rule or {}).get("max_occupancy"))
    if total:
        if adults + children > total:
            raise HTTPException(422, f"Oda {label} en fazla {total} kişi alır; {adults + children} kişi girildi.")
        return
    capacity = _positive(room.get("capacity"))
    if capacity and adults > capacity:
        raise HTTPException(
            422,
            f"Oda {label} {capacity} kişilik; {adults} yetişkin girildi. "
            "Ek yatak kullanılıyorsa oda kapasitesini veya fiyat kuralındaki en fazla kişi sayısını güncelleyin.",
        )
