"""Which stays belong to a guest account, and which hotel it is looking at.

A self-registered guest belongs to no hotel: ``tenant_id`` stays empty so the
account never appears among a hotel's staff. Ownership is the e-mail address,
so nothing here applies until that address has been proven. The hotel the guest
is looking at is kept apart in ``portal_hotel_id`` and applied per request.
"""

from datetime import UTC, datetime

from core.security import invalidate_user_doc_cache
from core.tenant_db import get_system_db, set_tenant_context
from security.encrypted_lookup import build_guest_pii_query

GUEST_ROLES = frozenset({"guest", "guest_app"})
HIDDEN_STATUSES = ("deleted", "draft", "quote")
_ACCOUNT_PATHS = ("/api/auth", "/api/2fa")


def is_guest(user) -> bool:
    return getattr(user.role, "value", user.role) in GUEST_ROLES


def is_portal_guest(user) -> bool:
    """A self-registered guest whose e-mail address has been proven."""
    return is_guest(user) and bool(getattr(user, "email_verified", False)) and bool(getattr(user, "email", None))


def scope_to_portal_hotel(user, user_doc: dict, path: str) -> None:
    """Apply the chosen hotel to this request; the stored account is unchanged."""
    hotel = user_doc.get("portal_hotel_id")
    if user.tenant_id or not hotel or not is_portal_guest(user):
        return
    if any(path == prefix or path.startswith(f"{prefix}/") for prefix in _ACCOUNT_PATHS):
        return
    user.tenant_id = hotel
    set_tenant_context(hotel)


async def owned_guest_ids(email: str, tenant_id: str | None = None) -> dict[str, list[str]]:
    """Guest record ids carrying this address, per hotel."""
    query = {"archived": {"$ne": True}, "status": {"$ne": "deleted"}, **build_guest_pii_query("email", email)}
    if tenant_id:
        query["tenant_id"] = tenant_id
    found: dict[str, list[str]] = {}
    async for row in get_system_db().guests.find(query, {"_id": 0, "id": 1, "tenant_id": 1}).limit(500):
        if row.get("id") and row.get("tenant_id"):
            found.setdefault(row["tenant_id"], []).append(row["id"])
    return found


async def stays(email: str) -> list[dict]:
    """Every stay booked under a proven address, newest first, all hotels."""
    records = await owned_guest_ids(email)
    if not records:
        return []
    db = get_system_db()
    open_hotels = {
        row["id"]
        async for row in db.tenants.find(
            {"id": {"$in": list(records)}, "is_active": {"$ne": False}, "status": {"$nin": ["deleted", "archived"]}},
            {"_id": 0, "id": 1},
        )
    }
    owners = [{"tenant_id": hotel, "guest_id": {"$in": ids}} for hotel, ids in records.items() if hotel in open_hotels]
    if not owners:
        return []
    return await db.bookings.find(
        {"$or": owners, "status": {"$nin": list(HIDDEN_STATUSES)}}, {"_id": 0},
    ).sort("check_in", -1).to_list(500)


def preferred_hotel(bookings: list[dict], today: str | None = None) -> str | None:
    """In house first, then the nearest arrival, then the latest stay."""
    today = today or datetime.now(UTC).date().isoformat()

    def day(booking, key):
        return str(booking.get(key) or "")[:10]

    in_house = [b for b in bookings if b.get("status") == "checked_in"]
    if in_house:
        return in_house[0]["tenant_id"]
    upcoming = [b for b in bookings if b.get("status") in ("confirmed", "guaranteed") and day(b, "check_out") >= today]
    if upcoming:
        return min(upcoming, key=lambda b: day(b, "check_in"))["tenant_id"]
    return max(bookings, key=lambda b: day(b, "check_in"))["tenant_id"] if bookings else None


async def open_hotel(user, tenant_id: str) -> None:
    await get_system_db().users.update_one(
        {"id": user.id, "role": "guest", "tenant_id": None}, {"$set": {"portal_hotel_id": tenant_id}},
    )
    invalidate_user_doc_cache(user.id)
    user.tenant_id = tenant_id
    set_tenant_context(tenant_id)
