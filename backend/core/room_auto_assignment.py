"""Safe room auto-assignment for inbound OTA reservations.

The provider sells room-type inventory, while the PMS calendar needs a
physical room.  This module finds eligible physical rooms and lets the atomic
booking core make the final (race-safe) claim.  It never writes back to a
provider.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from core.atomic_booking import (
    BookingConflictError,
    assert_pending_assignment,
    assign_room_atomic,
    release_booking_room_nights,
)

UNSELLABLE_ROOM_STATUSES = {
    "maintenance",
    "out_of_order",
    "out_of_service",
    "blocked",
    "inactive",
}
TERMINAL_BOOKING_STATUSES = ("cancelled", "no_show", "checked_out")


def normalize_room_type(value: Any) -> str:
    """Normalize provider/PMS labels without changing the stored display name."""
    text = str(value or "").strip().replace("ı", "i").replace("İ", "I")
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_like = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(ascii_like.casefold().split())


def _natural_room_key(room: dict[str, Any]) -> tuple[Any, ...]:
    number = str(room.get("room_number") or room.get("name") or room.get("id") or "")
    return tuple(int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", number))


def _room_matches_property(room: dict[str, Any], property_id: str | None) -> bool:
    """Keep legacy rooms (without property_id) while isolating explicit properties."""
    room_property = room.get("property_id")
    return not property_id or not room_property or str(room_property) == str(property_id)


async def find_auto_assignment_candidates(
    *,
    database: Any,
    tenant_id: str,
    property_id: str | None,
    room_type: str | None,
    check_in: str,
    check_out: str,
    session=None,
    align_to_nights: bool = False,
) -> list[dict[str, Any]]:
    """Return naturally ordered rooms that are sellable for the full stay.

    Bookings, explicit room blocks, and room-night locks are all consulted.
    The atomic creator still performs the final claim to close concurrency
    races between this read and the booking insert.
    """
    normalized_type = normalize_room_type(room_type)
    if (room_type is not None and not normalized_type) or not check_in or not check_out:
        return []

    kwargs = {"session": session} if session is not None else {}
    rooms = await database.rooms.find(
        {"tenant_id": tenant_id, "is_active": {"$ne": False}},
        {
            "_id": 0,
            "id": 1,
            "room_number": 1,
            "name": 1,
            "room_type": 1,
            "property_id": 1,
            "status": 1,
            "housekeeping_status": 1,
            "is_active": 1,
            "floor": 1,
            "view": 1,
            "bed_type": 1,
            "amenities": 1,
            "capacity": 1,
            "max_occupancy": 1,
            "base_price": 1,
            "is_virtual": 1,
        },
        **kwargs,
    ).to_list(2000)

    eligible = [
        room
        for room in rooms
        if room.get("id")
        and _room_matches_property(room, property_id)
        and room.get("is_virtual") is not True
        and (room_type is None or normalize_room_type(room.get("room_type")) == normalized_type)
        and str(room.get("status") or "available").strip().casefold() not in UNSELLABLE_ROOM_STATUSES
    ]
    if not eligible:
        return []

    room_ids = [room["id"] for room in eligible]
    arrival_filter = {"$lt": check_out}
    departure_filter = {"$gt": check_in}
    stay_filter = {"check_in": arrival_filter, "check_out": departure_filter}
    if align_to_nights:
        first_following_day = (datetime.fromisoformat(check_in).date() + timedelta(days=1)).isoformat()
        departure_filter = {"$gte": first_following_day}
        stay_filter = {"$and": [
            {"$or": [{"check_in": arrival_filter}, {"check_in": {"$in": [None, ""]}, "check_in_date": arrival_filter}]},
            {"$or": [{"check_out": departure_filter}, {"check_out": {"$in": [None, ""]}, "check_out_date": departure_filter}]},
        ]}
    bookings = await database.bookings.find(
        {
            "tenant_id": tenant_id,
            "room_id": {"$in": room_ids},
            "status": {"$nin": list(TERMINAL_BOOKING_STATUSES)},
            **stay_filter,
        },
        {"_id": 0, "room_id": 1},
        **kwargs,
    ).to_list(5000)
    unavailable_ids = {booking.get("room_id") for booking in bookings}

    blocks = await database.room_blocks.find(
        {
            "tenant_id": tenant_id,
            "room_id": {"$in": room_ids},
            "status": "active",
            "start_date": {"$lt": check_out},
            "$or": [{"end_date": {"$gt": check_in}}, {"end_date": None}],
        },
        {"_id": 0, "room_id": 1, "allow_sell": 1},
        **kwargs,
    ).to_list(5000)
    unavailable_ids.update(block.get("room_id") for block in blocks if not block.get("allow_sell", False))

    # The lock table is the authoritative oversell barrier and also contains
    # OOO/OOS/maintenance locks. Date-only comparison matches its schema.
    lock_start = str(check_in)[:10]
    lock_end = str(check_out)[:10]
    locks = await database.room_night_locks.find(
        {
            "tenant_id": tenant_id,
            "room_id": {"$in": room_ids},
            "night_date": {"$gte": lock_start, "$lt": lock_end},
        },
        {"_id": 0, "room_id": 1},
        **kwargs,
    ).to_list(10000)
    unavailable_ids.update(lock.get("room_id") for lock in locks)

    return sorted(
        [room for room in eligible if room["id"] not in unavailable_ids],
        key=_natural_room_key,
    )


async def create_booking_with_auto_assignment(
    *,
    database: Any,
    tenant_id: str,
    booking_doc: dict[str, Any],
    create_booking: Callable[..., Awaitable[dict[str, Any]]],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Atomically create an OTA booking in the first available physical room.

    Concurrent conflicts try the next candidate. If no physical room remains,
    the reservation is retained as pending assignment so front desk can place
    or move it manually without losing the provider reservation.
    """
    candidates = await find_auto_assignment_candidates(
        database=database,
        tenant_id=tenant_id,
        property_id=booking_doc.get("property_id"),
        room_type=booking_doc.get("room_type") or booking_doc.get("room_type_id") or "",
        check_in=booking_doc.get("check_in") or booking_doc.get("check_in_date") or "",
        check_out=booking_doc.get("check_out") or booking_doc.get("check_out_date") or "",
    )

    # A physical room received from HotelRunner is only a preference. The
    # candidate query above has already proved tenant/property, room type,
    # sellability and full-stay availability. Reordering that validated list
    # preserves the provider's manual room choice without weakening safety.
    preferred_room_number = str(booking_doc.get("preferred_room_number") or "").strip()
    if preferred_room_number:
        candidates.sort(
            key=lambda room: (
                str(room.get("room_number") or room.get("name") or "").strip() != preferred_room_number,
                _natural_room_key(room),
            )
        )

    conflict_count = 0
    for room in candidates:
        assigned = dict(booking_doc)
        assigned["room_id"] = room["id"]
        assigned["room_number"] = room.get("room_number") or room.get("name") or ""
        assigned["allocation_source"] = "ota_auto_assignment"
        assigned.pop("preferred_room_number", None)
        assigned["auto_assigned_at"] = datetime.now(UTC).isoformat()
        try:
            created = await create_booking(tenant_id=tenant_id, booking_doc=assigned)
            return created, room
        except BookingConflictError:
            # A second import may have claimed this room after the availability
            # read. The atomic creator compensated its partial locks; continue.
            conflict_count += 1

    pending = dict(booking_doc)
    pending.pop("preferred_room_number", None)
    pending["room_id"] = None
    pending.pop("room_number", None)
    pending["allocation_source"] = "pending_assignment"
    pending["auto_assignment_reason"] = "concurrent_room_conflict" if conflict_count else "no_available_room"
    assert_pending_assignment(pending)
    created = await create_booking(tenant_id=tenant_id, booking_doc=pending)
    return created, None


async def assign_pending_booking_with_auto_assignment(
    *,
    database: Any,
    tenant_id: str,
    booking_doc: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Assign an already-persisted pending booking after a stale hold is freed.

    Legacy unmatched holds could occupy the provider's preferred physical room
    until *after* the durable import was created.  The first allocation pass
    therefore correctly produced a pending booking.  Once that legacy hold is
    removed, perform a second race-safe allocation instead of leaving a false
    "no available room" duplicate on the calendar.
    """
    booking_id = str(booking_doc.get("id") or "").strip()
    if not booking_id or booking_doc.get("room_id"):
        return booking_doc, None

    # Own the promotion before claiming any room-night locks.  Without this
    # compare-and-set, two delivery workers can both claim a room for the same
    # pending booking; the loser then removes the winner's locks while rolling
    # back.  A short stale timeout makes a crashed worker recoverable.
    claim_id = str(uuid.uuid4())
    claim_time = datetime.now(UTC)
    stale_before = (claim_time - timedelta(minutes=5)).isoformat()
    claim_result = await database.bookings.update_one(
        {
            "tenant_id": tenant_id,
            "id": booking_id,
            "room_id": None,
            "$or": [
                {"auto_assignment_claim_id": {"$exists": False}},
                {"auto_assignment_claim_id": None},
                {"auto_assignment_claimed_at": {"$lt": stale_before}},
            ],
        },
        {
            "$set": {
                "auto_assignment_claim_id": claim_id,
                "auto_assignment_claimed_at": claim_time.isoformat(),
            }
        },
    )
    if not getattr(claim_result, "matched_count", 0):
        return booking_doc, None

    async def release_claim() -> None:
        await database.bookings.update_one(
            {"tenant_id": tenant_id, "id": booking_id, "auto_assignment_claim_id": claim_id},
            {"$unset": {"auto_assignment_claim_id": "", "auto_assignment_claimed_at": ""}},
        )

    async def booking_already_owns_room(room_id: str) -> dict[str, Any] | None:
        """Detect an idempotent/concurrent success before compensating locks."""
        current = await database.bookings.find_one(
            {"tenant_id": tenant_id, "id": booking_id},
            {"_id": 0},
        )
        if current and str(current.get("room_id") or "") == str(room_id):
            return current
        return None

    try:
        candidates = await find_auto_assignment_candidates(
            database=database,
            tenant_id=tenant_id,
            property_id=booking_doc.get("property_id"),
            room_type=booking_doc.get("room_type") or booking_doc.get("room_type_id") or "",
            check_in=booking_doc.get("check_in") or booking_doc.get("check_in_date") or "",
            check_out=booking_doc.get("check_out") or booking_doc.get("check_out_date") or "",
        )
    except Exception:
        await release_claim()
        raise
    preferred_room_number = str(booking_doc.get("preferred_room_number") or "").strip()
    if preferred_room_number:
        candidates.sort(
            key=lambda room: (
                str(room.get("room_number") or room.get("name") or "").strip() != preferred_room_number,
                _natural_room_key(room),
            )
        )

    for room in candidates:
        check_in = booking_doc.get("check_in") or booking_doc.get("check_in_date") or ""
        check_out = booking_doc.get("check_out") or booking_doc.get("check_out_date") or ""
        try:
            await assign_room_atomic(
                tenant_id=tenant_id,
                booking_id=booking_id,
                room_id=room["id"],
                check_in=check_in,
                check_out=check_out,
                correlation_id=f"ota-hold-promotion:{booking_id}",
            )
        except BookingConflictError:
            continue

        now = datetime.now(UTC).isoformat()
        try:
            result = await database.bookings.update_one(
                {
                    "tenant_id": tenant_id,
                    "id": booking_id,
                    "room_id": None,
                    "auto_assignment_claim_id": claim_id,
                },
                {
                    "$set": {
                        "room_id": room["id"],
                        "room_number": room.get("room_number") or room.get("name") or "",
                        "allocation_source": "ota_auto_assignment_after_hold_release",
                        "auto_assigned_at": now,
                        "updated_at": now,
                    },
                    "$unset": {
                        "auto_assignment_reason": "",
                        "auto_assignment_claim_id": "",
                        "auto_assignment_claimed_at": "",
                    },
                },
            )
        except Exception:
            # The database result may have become ambiguous after a network
            # error. Never delete locks if the durable booking already owns
            # this room; a retry can safely observe that success.
            if not await booking_already_owns_room(room["id"]):
                await release_booking_room_nights(
                    tenant_id,
                    booking_id,
                    room["id"],
                    check_in,
                    check_out,
                    reason="pending_booking_assignment_error",
                )
            await release_claim()
            raise
        if not getattr(result, "matched_count", 1):
            current = await booking_already_owns_room(room["id"])
            if current:
                current.pop("auto_assignment_claim_id", None)
                current.pop("auto_assignment_claimed_at", None)
                return current, room
            await release_booking_room_nights(
                tenant_id,
                booking_id,
                room["id"],
                check_in,
                check_out,
                reason="pending_booking_assignment_lost",
            )
            await release_claim()
            return booking_doc, None

        assigned = dict(booking_doc)
        assigned.update(
            {
                "room_id": room["id"],
                "room_number": room.get("room_number") or room.get("name") or "",
                "allocation_source": "ota_auto_assignment_after_hold_release",
                "auto_assigned_at": now,
                "updated_at": now,
            }
        )
        assigned.pop("auto_assignment_reason", None)
        assigned.pop("preferred_room_number", None)
        return assigned, room

    await release_claim()
    return booking_doc, None
