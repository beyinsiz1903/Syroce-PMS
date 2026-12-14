"""Build a current KBS payload from canonical booking, room and guest data."""

from __future__ import annotations

from core.reservation_occupancy import primary_guest_checkout_date


async def resolve_booking_room_number(database, tenant_id: str, booking: dict) -> str:
    """Resolve the room currently assigned to a booking.

    Older/imported bookings can have an empty or stale ``room_number`` while
    ``room_id`` points at the actual room. The room record is authoritative
    whenever that relationship exists.
    """
    room_number = str(booking.get("room_number") or "").strip()
    room_id = booking.get("room_id")
    if not room_id:
        return room_number

    room = await database.rooms.find_one(
        {"tenant_id": tenant_id, "id": room_id},
        {"_id": 0, "room_number": 1},
    )
    return str((room or {}).get("room_number") or room_number).strip()


async def build_kbs_payload_snapshot(database, tenant_id: str, booking_id: str, target_guest_id: str | None = None) -> tuple[dict, dict, dict]:
    """Return ``(booking, guest, payload)`` using current canonical records."""
    booking = await database.bookings.find_one(
        {"tenant_id": tenant_id, "id": booking_id},
        {
            "_id": 0,
            "id": 1,
            "guest_id": 1,
            "guest_name": 1,
            "guest_email": 1,
            "guest_phone": 1,
            "room_id": 1,
            "room_number": 1,
            "check_in": 1,
            "check_out": 1,
            "checked_in_at": 1,
            "checked_out_at": 1,
            "primary_guest_checkout": 1,
            "adults": 1,
            "children": 1,
            "status": 1,
            "confirmation_code": 1,
            "guest_nationality": 1,
        },
    )
    if not booking:
        return {}, {}, {}

    room_number = await resolve_booking_room_number(database, tenant_id, booking)
    guest: dict = {}

    actual_guest_id = target_guest_id or booking.get("guest_id")
    guest_check_out = booking.get("checked_out_at") or booking.get("check_out", "")
    guest_check_in = booking.get('checked_in_at') or booking.get('check_in', '')

    if target_guest_id and target_guest_id != booking.get("guest_id"):
        bg_link = await database.booking_guests.find_one({"tenant_id": tenant_id, "booking_id": booking_id, "guest_id": target_guest_id}, {"_id": 0, "checkout_date": 1, 'checkin_date': 1})
        if bg_link and bg_link.get("checkout_date"):
            guest_check_out = bg_link["checkout_date"]
        if bg_link and bg_link.get('checkin_date'):
            guest_check_in = bg_link['checkin_date']
    guest_check_out = primary_guest_checkout_date(booking, actual_guest_id) or guest_check_out

    if actual_guest_id:
        from security.encrypted_lookup import decrypt_guest_doc

        guest = (
            decrypt_guest_doc(
                await database.guests.find_one(
                    {"tenant_id": tenant_id, "id": actual_guest_id},
                    {
                        "_id": 0,
                        "id": 1,
                        "name": 1,
                        "full_name": 1,
                        "first_name": 1,
                        "last_name": 1,
                        "nationality": 1,
                        "id_type": 1,
                        "id_number": 1,
                        "passport_number": 1,
                        "birth_date": 1,
                        "date_of_birth": 1,
                        "gender": 1,
                        "address": 1,
                        "father_name": 1,
                        "mother_name": 1,
                        "birth_place": 1,
                        "phone": 1,
                    },
                )
            )
            or {}
        )

    # ``bookings.guest_name`` is a legacy display snapshot for the PRIMARY guest.
    guest_name = ""
    if not target_guest_id or target_guest_id == booking.get("guest_id"):
        guest_name = str(booking.get("guest_name") or "").strip()

    if not guest_name:
        guest_name = str(guest.get("name") or guest.get("full_name") or "").strip()
    if not guest_name:
        guest_name = " ".join(part.strip() for part in (str(guest.get("first_name") or ""), str(guest.get("last_name") or "")) if part.strip())

    phone = str(guest.get("phone") or "").strip()
    if not phone and (not target_guest_id or target_guest_id == booking.get("guest_id")):
        phone = booking.get("guest_phone", "")

    snapshot = {
        "guest_name": guest_name,
        "phone": phone,
        "room_number": room_number,
        "check_in": guest_check_in,
        "check_out": guest_check_out,
        "nationality": guest.get("nationality") or (booking.get("guest_nationality") if (not target_guest_id or target_guest_id == booking.get("guest_id")) else "TC") or "TC",
        "id_type": guest.get("id_type", ""),
        "id_number": guest.get("id_number", ""),
        "passport_number": guest.get("passport_number") or (guest.get("id_number", "") if guest.get("id_type") == "passport" else ""),
        "birth_date": guest.get("birth_date") or guest.get("date_of_birth", ""),
        "gender": guest.get("gender", ""),
        "father_name": guest.get("father_name", ""),
        "mother_name": guest.get("mother_name", ""),
        "birth_place": guest.get("birth_place", ""),
        "address": guest.get("address", ""),
    }
    return booking, guest, snapshot
