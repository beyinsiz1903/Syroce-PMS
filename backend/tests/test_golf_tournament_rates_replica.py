"""Property tournament registrations share the ordinary tee sheet and its capacity."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

from domains.golf import router as golf
from domains.golf.party import player_green_fee
from domains.golf.tax import charge_accounts, golf_breakdown
from tests.test_department_live_folio_acceptance import actor
from tests.test_pos_final_consistency_replica import db  # noqa: F401


@pytest.mark.asyncio
async def test_tournament_rates_across_courses(db, monkeypatch):  # noqa: F811
    user = actor()
    monkeypatch.setattr(golf, "get_system_db", lambda: db)
    course = {"tenant_id": "t", "green_fee": 1800, "cart_fee": 600, "currency": "TRY",
              "slot_capacity": 2, "tee_interval_minutes": 10}
    await db.golf_courses.insert_many([{**course, "id": "a", "name": "East", "member_green_fee": 1200},
                                       {**course, "id": "b", "name": "West"}])
    for pid, tier in [("m", "member"), ("g", "guest"), ("h", "guest")]:
        await db.golf_players.insert_one({"id": pid, "name": pid, "tenant_id": "t", "member_tier": tier})
    body = golf.TournamentIn(name="Cup", day="2026-12-09", course_ids=["a", "b"], request_id=uuid4())
    event = await golf.create_tournament(body, user)
    assert await golf.create_tournament(body, user) == event
    assert (await golf.list_tournaments(user))["tournaments"] == [event]
    with pytest.raises(HTTPException, match="başka bir turnuva"):
        await golf.create_tournament(body.model_copy(update={"name": "Changed"}), user)
    other = actor()
    other.tenant_id = "other"
    assert (await golf.list_tournaments(other))["tournaments"] == []
    with pytest.raises(HTTPException, match="etkin saha"):
        await golf.create_tournament(body, other)

    def entry(pid, course_id, price, when="2026-12-09T10:00:00+03:00"):
        return golf.TeeBookingIn(tournament_id=event["id"], request_id=uuid4(), tee_time=when, course_id=course_id,
                                 player_ids=[pid], lead_player=pid, expected_price=price)

    with pytest.raises(HTTPException, match="turnuvanın gününe"):
        await golf.create_booking(entry("g", "a", 1800, "2026-12-10T10:00:00+03:00"), user)
    with pytest.raises(HTTPException, match="tarifesi değişti"):
        await golf.create_booking(entry("m", "a", 1800), user)
    first = entry("m", "a", 1200)
    saved = await golf.create_booking(first, user)
    assert (await golf.create_booking(first, user))["id"] == saved["id"]
    with pytest.raises(HTTPException, match="Oyuncu çakışması"):
        await golf.create_booking(entry("m", "b", 1800), user)
    await golf.create_booking(entry("g", "a", 1800), user)
    with pytest.raises(HTTPException, match="slot dolu"):
        await golf.create_booking(entry("h", "a", 1800), user)
    await golf.create_booking(entry("h", "b", 1800), user)
    roster = await golf.list_bookings(None, None, None, None, user, event["id"])
    assert sorted((row["lead_player"], row["course_id"], row["price"]) for row in roster["bookings"]) == [
        ("g", "a", 1800), ("h", "b", 1800), ("m", "a", 1200)]

    mixed = entry("m", "a", 3600, "2026-12-09T10:10:00+03:00")
    mixed.party_size, mixed.player_ids, mixed.cart_count = 2, ["m", "g"], 1
    row = await golf.create_booking(mixed, user)
    assert row["green_total"] == 3000
    tariff = {"id": "tax", "reference": "demo", "currency": "TRY", "valid_from": "2026-01-01", "green_vat_rate": 20, "cart_vat_rate": 10}
    tax = golf_breakdown(charge_accounts(row)[0], tariff)
    assert [line["gross"] for line in tax["lines"]] == [3000, 600]
    assert player_green_fee({"member_green_fee": 0, **course}, {"member_tier": "member"}) == 0
    assert player_green_fee(course, {"member_tier": "member"}) == 1800
