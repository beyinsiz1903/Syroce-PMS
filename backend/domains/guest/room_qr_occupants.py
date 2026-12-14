import hmac
import re
from datetime import date, datetime

from core.reservation_occupancy import primary_guest_checkout_date
from security.encrypted_lookup import decrypt_guest_doc

_PERSON_FIELDS = ("id", "name", "first_name", "last_name", "full_name", "birth_date", "date_of_birth", "id_number", "passport_number", "id_type")


def birthday(value) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ].*", text):
            text = text[:10]
        for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                return datetime.strptime(text, pattern).date().isoformat()
            except ValueError:
                continue
    return ""


def document_suffix(value) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"[\s-]+", "", value.upper())
    if not re.fullmatch(r"[0-9A-Z]{4,80}", text):
        return ""
    return text[-4:]


async def active_occupant(db, tenant_id: str, booking: dict, occupant_id: str) -> bool:
    if not occupant_id or primary_guest_checkout_date(booking, occupant_id):
        return False
    if booking.get("guest_id") == occupant_id:
        return True
    link = await db["booking_guests"].find_one(
        {"tenant_id": tenant_id, "booking_id": booking["id"], "checkout_date": {"$in": [None, ""]},
         "$or": [{"guest_id": occupant_id}, {"guest_id": {"$in": [None, ""]}, "id": occupant_id}]},
        {"_id": 1},
    )
    return bool(link)


async def identify_occupant(db, tenant_id: str, booking: dict, birth_date: str, suffix: str) -> dict | None:
    links = await db["booking_guests"].find(
        {"tenant_id": tenant_id, "booking_id": booking["id"], "checkout_date": {"$in": [None, ""]}},
        {**dict.fromkeys(_PERSON_FIELDS, 1), "guest_id": 1},
    ).limit(100).to_list(100)
    ids = {link["guest_id"] for link in links if link.get("guest_id")}
    if booking.get("guest_id"):
        ids.add(booking["guest_id"])
    candidates = {link["id"]: link for link in links if link.get("id") and not link.get("guest_id")}
    if ids:
        async for guest in db["guests"].find(
            {"tenant_id": tenant_id, "id": {"$in": list(ids)}}, dict.fromkeys(_PERSON_FIELDS, 1),
        ):
            candidates[guest["id"]] = guest

    matches = []
    for candidate in candidates.values():
        if primary_guest_checkout_date(booking, candidate["id"]):
            continue
        guest = decrypt_guest_doc(candidate)
        stored_birth_date = birthday(guest.get("birth_date") or guest.get("date_of_birth"))
        document = (
            guest.get("passport_number") or guest.get("id_number")
            if guest.get("id_type") == "passport"
            else guest.get("id_number") or guest.get("passport_number")
        )
        if hmac.compare_digest(stored_birth_date, birth_date) and hmac.compare_digest(document_suffix(document), suffix):
            matches.append(guest)
    return matches[0] if len(matches) == 1 else None
