"""Price and validate the individual room accounts on a shared tee booking."""

from fastapi import HTTPException
from pydantic import BaseModel, Field

from core.department_folio import money
from modules.pms_core.folio_selection import select_booking_folio


class PlayerAccount(BaseModel):
    player_id: str = Field(min_length=1, max_length=128)
    reservation_id: str = Field(min_length=1, max_length=128)
    folio_id: str = Field(min_length=1, max_length=128)
    cart_count: int = Field(default=0, ge=0, le=4)


def player_green_fee(course, player):
    member_fee = course.get("member_green_fee")
    if player.get("member_tier") == "member" and member_fee is not None:
        return money(member_fee)
    return money(course.get("green_fee", 0))


async def open_guest_accounts(db, tenant_id, stay_query, session=None):
    """Open guest folios of the matching stays, in the currency of the stay."""
    stays = {row["id"]: row async for row in db.bookings.find(
        {"tenant_id": tenant_id, **stay_query},
        {"_id": 0, "id": 1, "room_id": 1, "room_number": 1, "booking_number": 1, "guest_id": 1, "currency": 1},
        session=session,
    )}
    rooms = {r["id"]: r.get("room_number") async for r in db.rooms.find(
        {"tenant_id": tenant_id, "id": {"$in": [s["room_id"] for s in stays.values() if s.get("room_id")]}},
        {"_id": 0, "id": 1, "room_number": 1}, session=session,
    )}
    accounts = []
    async for folio in db.folios.find({"tenant_id": tenant_id, "booking_id": {"$in": list(stays)}, "status": "open"},
                                      {"_id": 0, "id": 1, "booking_id": 1, "folio_number": 1, "currency": 1, "folio_type": 1},
                                      session=session):
        stay = stays[folio["booking_id"]]
        if folio.get("folio_type") not in (None, "guest") or folio.get("currency") != stay.get("currency"):
            continue
        accounts.append({"folio_id": folio["id"], "reservation_id": stay["id"], "guest_id": stay.get("guest_id"),
                         "room_number": stay.get("room_number") or rooms.get(stay.get("room_id")),
                         "booking_number": stay.get("booking_number"), "folio_number": folio.get("folio_number"),
                         "currency": folio.get("currency")})
    accounts.sort(key=lambda a: (str(a["room_number"] or ""), str(a["folio_number"] or a["folio_id"])))
    return accounts


async def tee_booking_accounts(db, tenant_id, tee_booking, session=None):
    """Room accounts that may pay for extras on this tee booking.

    Only stays already linked to the tee booking count. The stay statuses match
    what ``post_source_charge`` accepts, so a listed account can also be posted.
    """
    payers = tee_booking.get("payer_accounts") or []
    stay_ids = sorted({p["reservation_id"] for p in payers if p.get("reservation_id")}) or (
        [tee_booking["reservation_id"]] if tee_booking.get("reservation_id") else [])
    if not stay_ids:
        return []
    names = {p["folio_id"]: p.get("player_name") for p in payers if p.get("folio_id")}
    accounts = await open_guest_accounts(db, tenant_id, {
        "id": {"$in": stay_ids}, "folio_merged_to": None,
        "status": {"$in": ["checked_in", "in_house", "confirmed", "guaranteed"]}}, session)
    return [{**a, "player_name": names.get(a["folio_id"])} for a in accounts if a["currency"] == tee_booking.get("currency")]


async def price_player_accounts(db, tenant_id, course, accounts, session):
    if len({a.player_id for a in accounts}) != len(accounts):
        raise HTTPException(422, "Her oyuncu yalnızca bir kez seçilebilir")
    if len({a.folio_id for a in accounts}) != len(accounts):
        raise HTTPException(422, "Her oyuncu için ayrı bir açık folyo seçin")
    cart_fee = money(course.get("cart_fee", 0))
    rows = []
    for account in accounts:
        player = await db.golf_players.find_one({"tenant_id": tenant_id, "id": account.player_id}, session=session)
        stay = await db.bookings.find_one({"tenant_id": tenant_id, "id": account.reservation_id, "status": {"$in": ["checked_in", "in_house"]}}, session=session)
        if not player or not stay:
            raise HTTPException(409, "Oyuncu veya açık konaklama bulunamadı")
        if player.get("guest_id") and player["guest_id"] != stay.get("guest_id"):
            raise HTTPException(409, "Oyuncunun misafir kaydı seçilen konaklama ile eşleşmiyor")
        folio = await select_booking_folio(db, tenant_id, stay["id"], account.folio_id, session=session)
        if not folio or folio.get("folio_type") not in (None, "guest") or course["currency"] != stay.get("currency") or course["currency"] != folio.get("currency"):
            raise HTTPException(409, "Saha, konaklama ve açık folyo aynı para biriminde olmalıdır")
        green_fee = player_green_fee(course, player)
        rows.append(
            {
                **account.model_dump(),
                "player_name": player["name"],
                "guest_id": stay.get("guest_id"),
                "folio_number": folio.get("folio_number"),
                "room_number": stay.get("room_number"),
                "green_fee": float(green_fee),
                "cart_fee": float(cart_fee),
                "amount": float(green_fee + account.cart_count * cart_fee),
            }
        )
    return rows
