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


@pytest.mark.asyncio
async def test_individual_operations_and_tournament_standings(db, monkeypatch):  # noqa: F811
    from domains.golf import scoring

    user = actor()
    for module in (golf, scoring):
        monkeypatch.setattr(module, "get_system_db", lambda: db)
    await db.golf_tournaments.insert_one({"tenant_id": "t", "id": "cup"})
    await db.golf_courses.insert_many([
        {"tenant_id": "t", "id": "east", "name": "East", "holes": 18, "par": 72},
        {"tenant_id": "t", "id": "west", "name": "West", "holes": 18, "par": 70},
        {"tenant_id": "t", "id": "short", "name": "Short", "holes": 9, "par": 36},
    ])
    await db.golf_players.insert_many([{"tenant_id": "t", "id": pid, "name": pid} for pid in ("Ada", "Can", "Ece", "Nil")])
    defaults = {"tenant_id": "t", "tee_time": "2026-12-09T07:00:00+00:00", "status": "confirmed"}
    await db.golf_tee_bookings.insert_many([
        {**defaults, "id": "single"},
        {**defaults, "id": "group", "payer_accounts": [{"payer_type": "external"}]},
        {**defaults, "id": "other-tenant", "tenant_id": "other"},
        {**defaults, "tournament_id": "cup", "id": "east-group", "course_id": "east", "player_ids": ["Ada", "Can"]},
        {**defaults, "tournament_id": "cup", "id": "west-one", "course_id": "west", "player_ids": ["Ece"]},
        {**defaults, "tournament_id": "cup", "id": "short-one", "course_id": "short", "player_ids": ["Nil"]},
        {**defaults, "tournament_id": "cup", "id": "ada-extra", "course_id": "west", "player_ids": ["Ada"]},
    ])
    rows = await golf.list_bookings(None, None, None, None, user, individual=True)
    assert [row["id"] for row in rows["bookings"]] == ["single"]
    await golf.change_booking_status("single", golf.GolfStatusUpdate(status="checked_in"), user)
    await golf.change_booking_status("single", golf.GolfStatusUpdate(status="completed"), user)
    assert (await golf.list_bookings(None, None, None, "completed", user, individual=True))["bookings"][0]["id"] == "single"

    async def save(booking_id, player_id, strokes):
        return await scoring.save_tournament_score("cup", scoring.TournamentScoreIn(
            booking_id=booking_id, player_id=player_id, strokes=strokes,
        ), user)

    with pytest.raises(HTTPException, match="girişini"):
        await save("east-group", "Ada", 73)
    for booking_id in ("east-group", "west-one", "short-one", "ada-extra"):
        await golf.change_booking_status(booking_id, golf.GolfStatusUpdate(status="checked_in"), user)
    await golf.change_booking_status("east-group", golf.GolfStatusUpdate(status="completed"), user)
    with pytest.raises(HTTPException, match="bulunamadı"):
        await save("east-group", "Ece", 70)
    with pytest.raises(HTTPException, match="delik sayısından az"):
        await save("short-one", "Nil", 8)
    await save("east-group", "Ada", 73)
    with pytest.raises(HTTPException, match="başka bir rezervasyonda"):
        await save("ada-extra", "Ada", 71)
    await save("east-group", "Can", 75)
    await save("west-one", "Ece", 71)
    await save("short-one", "Nil", 36)
    nine, eighteen = (await scoring.tournament_standings("cup", user))["standings"]
    assert (nine["holes"], nine["rows"][0]["player_id"]) == (9, "Nil")
    assert [(r["player_id"], r["rank"], r["to_par"]) for r in eighteen["rows"]] == [
        ("Ada", 1, 1), ("Ece", 1, 1), ("Can", 3, 3),
    ]
    await save("west-one", "Ece", 69)
    assert (await scoring.tournament_standings("cup", user))["standings"][1]["rows"][0]["player_id"] == "Ece"
    outsider = actor()
    outsider.tenant_id = "other"
    with pytest.raises(HTTPException, match="Turnuva bulunamadı"):
        await scoring.tournament_standings("cup", outsider)


@pytest.mark.asyncio
async def test_net_and_stableford_rankings_use_registered_players_and_frozen_scorecard(db, monkeypatch):  # noqa: F811
    from uuid import uuid4

    from domains.golf import scoring

    user = actor()
    for module in (golf, scoring):
        monkeypatch.setattr(module, "get_system_db", lambda: db)
    pars = [4] * 9
    indexes = list(range(1, 10))
    await db.golf_courses.insert_one({"tenant_id": "t", "id": "short", "name": "Short", "holes": 9, "par": 36,
                                     "scorecard": {"pars": pars, "stroke_indexes": indexes}})
    players = ["Ada", "Can", "Ece"]
    await db.golf_players.insert_many([{"tenant_id": "t", "id": player, "name": player} for player in players])

    async def tournament(mode):
        request = golf.TournamentIn(name=mode, day="2026-12-09", course_ids=["short"],
                                     request_id=uuid4(), scoring_mode=mode)
        result = await golf.create_tournament(request, user)
        await db.golf_tee_bookings.insert_one({"tenant_id": "t", "id": mode, "course_id": "short", "status": "checked_in",
                                                "tournament_id": result["id"], "player_ids": players})
        return request, result

    _, net = await tournament("net")
    request, stableford = await tournament("stableford")
    await db.golf_courses.update_one({"id": "short"}, {"$set": {"scorecard.stroke_indexes": indexes[::-1]}})
    assert await golf.create_tournament(request, user) == stableford

    async def save(event, player, **score):
        mode = event["scoring_mode"]
        await scoring.save_tournament_score(event["id"], scoring.TournamentScoreIn(
            booking_id=mode, player_id=player, **score,
        ), user)

    await save(net, "Ada", strokes=40, playing_handicap=5)
    await save(net, "Can", strokes=38, playing_handicap=1)
    net_rows = (await scoring.tournament_standings(net["id"], user))["standings"][0]["rows"]
    assert [(row["player_id"], row["rank"], row["net_strokes"]) for row in net_rows] == [("Ada", 1, 35), ("Can", 2, 37)]
    await save(stableford, "Ada", hole_scores=[4] * 9, playing_handicap=0)
    await save(stableford, "Can", hole_scores=[5] + [4] * 8, playing_handicap=1)
    await save(stableford, "Ece", hole_scores=[None] + [4] * 8, playing_handicap=0)
    ranking = await scoring.tournament_standings(stableford["id"], user)
    assert ranking["scorecards"]["short"]["stroke_indexes"] == indexes
    rows = ranking["standings"][0]["rows"]
    assert [(row["player_id"], row["rank"], row["points"]) for row in rows] == [("Ada", 1, 18), ("Can", 1, 18), ("Ece", 3, 16)]
    assert rows[2]["strokes"] is None
