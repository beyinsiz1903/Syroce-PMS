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
