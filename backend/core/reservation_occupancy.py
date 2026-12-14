"""Individual departures during a reservation that stays in house."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException


def primary_guest_checkout_date(booking: dict, guest_id: str | None) -> str | None:
    departure = booking.get("primary_guest_checkout") or {}
    if guest_id and guest_id in (departure.get("guest_id"), booking.get("guest_id")):
        return departure.get("checkout_date")
    return None


def individual_guest_departure(booking: dict, guest_id: str, link: dict | None = None) -> tuple[str | None, str | None]:
    """Return the person's actual departure and its PMS reporting day."""
    primary_date = primary_guest_checkout_date(booking, guest_id)
    if primary_date:
        departure = booking["primary_guest_checkout"]
        return primary_date, departure.get("business_date")
    return (link or {}).get("checkout_date"), (link or {}).get("checkout_business_date")


async def record_individual_departure(db, tenant_id: str, booking_id: str, guest_id: str) -> str:
    booking_scope = {"tenant_id": tenant_id, "id": booking_id}
    link_scope = {"tenant_id": tenant_id, "booking_id": booking_id}
    now = datetime.now(UTC)
    checkout_date = now.isoformat()

    async def record(session):
        booking = await db.bookings.find_one(
            booking_scope, {"_id": 0, "guest_id": 1, "status": 1, "primary_guest_checkout": 1}, session=session,
        )
        if not booking:
            raise HTTPException(404, "Rezervasyon bulunamadı")
        if booking.get("status") not in ("checked_in", "in_house"):
            raise HTTPException(409, "Tekil çıkış yalnızca devam eden konaklamalarda yapılabilir.")

        primary_id = booking.get("guest_id")
        links = await db.booking_guests.find(
            link_scope, {"guest_id": 1, "id": 1, "checkout_date": 1}, session=session,
        ).to_list(None)
        occupant_ids = {link.get("guest_id") or link.get("id") for link in links} | {primary_id}
        occupant_ids.discard(None)
        occupant_ids.discard("")
        departed = {link.get("guest_id") or link.get("id") for link in links if link.get("checkout_date")}
        saved_departure = booking.get("primary_guest_checkout") or {}
        if saved_departure.get("checkout_date"):
            departed.update((saved_departure.get("guest_id"), primary_id))

        if guest_id not in occupant_ids:
            raise HTTPException(404, "Misafir bu rezervasyona bağlı değil")
        if guest_id in departed:
            raise HTTPException(400, "Misafir zaten çıkış yapmış.")
        if not occupant_ids - departed - {guest_id}:
            raise HTTPException(409, "Son misafir için rezervasyonun çıkış işlemini kullanın.")

        settings = await db.tenant_settings.find_one(
            {"tenant_id": tenant_id}, {"_id": 0, "business_date": 1}, session=session,
        )
        business_date = (settings or {}).get("business_date") or now.astimezone(ZoneInfo("Europe/Istanbul")).date().isoformat()
        updates = {"last_guest_checkout_at": checkout_date}
        if guest_id == primary_id:
            updates["primary_guest_checkout"] = {
                "guest_id": guest_id, "checkout_date": checkout_date, "business_date": business_date,
            }
        # All individual departures write the booking, so parallel departures
        # retry against the latest roster before deciding whether anyone stays.
        await db.bookings.update_one(booking_scope, {"$set": updates}, session=session)
        if guest_id != primary_id:
            guest_links = [link["_id"] for link in links if (link.get("guest_id") or link.get("id")) == guest_id]
            await db.booking_guests.update_many(
                {**link_scope, "_id": {"$in": guest_links}},
                {"$set": {"checkout_date": checkout_date, "checkout_business_date": business_date}},
                session=session,
            )
        return checkout_date

    async with await db.client.start_session() as session:
        return await session.with_transaction(record)
