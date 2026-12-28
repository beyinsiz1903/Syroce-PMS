"""Rules that protect a room while a guest is staying in it."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

IN_HOUSE_STATUSES = ["checked_in", "in_house"]


async def guest_in_room(database: Any, tenant_id: str, room_id: str) -> bool:
    """The reservation, not the room document, decides whether a guest is in."""
    booking = await database.bookings.find_one(
        {"tenant_id": tenant_id, "room_id": room_id, "status": {"$in": IN_HOUSE_STATUSES}},
        {"_id": 0, "id": 1},
    )
    return bool(booking)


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
