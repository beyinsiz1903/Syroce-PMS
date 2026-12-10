"""Gross stroke results for players registered in a golf tournament."""

import json
from collections import defaultdict
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from core.security import get_current_user
from core.spa_mice_authz import require_spa_ops
from core.tenant_db import get_system_db
from models.schemas import User

router = APIRouter()

# Unplayed and cancelled registrations do not contribute to the standings.
_SCORABLE_STATUSES = ("checked_in", "completed")


class TournamentScoreIn(BaseModel):
    booking_id: str = Field(min_length=1, max_length=128)
    player_id: str = Field(min_length=1, max_length=128)
    strokes: int = Field(strict=True, ge=1, le=999)


async def _tournament_scope(db, tenant_id: str, tournament_id: str) -> dict:
    if not await db.golf_tournaments.find_one({"tenant_id": tenant_id, "id": tournament_id}, {"_id": 1}):
        raise HTTPException(404, "Turnuva bulunamadı")
    return {"tenant_id": tenant_id, "tournament_id": tournament_id}


@router.get("/tournaments/{tournament_id}/standings")
async def tournament_standings(tournament_id: str, current_user: User = Depends(get_current_user)) -> dict:
    db = get_system_db()
    scope = await _tournament_scope(db, current_user.tenant_id, tournament_id)
    registrations = {
        row["id"]: row.get("player_ids", [])
        async for row in db.golf_tee_bookings.find(
            {**scope, "status": {"$in": list(_SCORABLE_STATUSES)}}, {"_id": 0, "id": 1, "player_ids": 1},
        )
    }
    by_holes = defaultdict(list)
    async for score in db.golf_tournament_scores.find(scope, {"_id": 0}):
        if score["player_id"] not in (registrations.get(score["booking_id"]) or []):
            continue
        row = {key: score[key] for key in ("booking_id", "player_id", "player_name", "course_name", "par", "strokes")}
        row["to_par"] = score["strokes"] - score["par"]
        by_holes[score["holes"]].append(row)

    standings = []
    for holes, rows in sorted(by_holes.items()):
        rows.sort(key=lambda row: (row["to_par"], row["player_name"].casefold(), row["player_id"]))
        previous_score = None
        rank = 0
        for position, row in enumerate(rows, start=1):
            if row["to_par"] != previous_score:
                rank = position
                previous_score = row["to_par"]
            row["rank"] = rank
        standings.append({"holes": holes, "rows": rows})
    return {"standings": standings}


@router.put("/tournaments/{tournament_id}/scores")
async def save_tournament_score(
    tournament_id: str, body: TournamentScoreIn, current_user: User = Depends(get_current_user),
) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    scope = await _tournament_scope(db, current_user.tenant_id, tournament_id)
    booking = await db.golf_tee_bookings.find_one({**scope, "id": body.booking_id})
    if not booking or body.player_id not in (booking.get("player_ids") or []):
        raise HTTPException(404, "Oyuncu bu turnuva rezervasyonunda bulunamadı")
    if booking.get("status") not in _SCORABLE_STATUSES:
        raise HTTPException(409, "Skor girmek için oyuncunun girişini kaydedin")

    key = str(uuid5(NAMESPACE_URL, "golf-tournament-score:" + json.dumps(
        [current_user.tenant_id, tournament_id, body.player_id],
    )))
    collection = db.golf_tournament_scores
    previous = await collection.find_one({"_id": key, **scope})
    if previous and previous["booking_id"] != body.booking_id:
        active = await db.golf_tee_bookings.find_one({
            **scope, "id": previous["booking_id"], "player_ids": body.player_id,
            "status": {"$in": list(_SCORABLE_STATUSES)},
        }, {"_id": 1})
        if active:
            raise HTTPException(409, "Bu oyuncunun başka bir rezervasyonda turnuva skoru var")

    if previous and previous["booking_id"] == body.booking_id:
        round_info = {field: previous[field] for field in ("player_name", "course_name", "holes", "par")}
    else:
        course = await db.golf_courses.find_one({"tenant_id": current_user.tenant_id, "id": booking["course_id"]}) or {}
        holes, par = course.get("holes"), course.get("par")
        if type(holes) is not int or type(par) is not int or not 9 <= holes <= 36 or not 27 <= par <= 144:
            raise HTTPException(409, "Skor girmek için sahanın delik sayısını ve par değerini tamamlayın")
        player = await db.golf_players.find_one({"tenant_id": current_user.tenant_id, "id": body.player_id}, {"name": 1})
        if not player or not player.get("name"):
            raise HTTPException(409, "Oyuncunun adı doğrulanamadı")
        round_info = {"player_name": player["name"], "course_name": booking.get("course_name") or course.get("name") or "Saha",
                      "holes": holes, "par": par}
    if body.strokes < round_info["holes"]:
        raise HTTPException(422, "Toplam vuruş, sahanın delik sayısından az olamaz")
    if previous and previous["booking_id"] == body.booking_id and previous["strokes"] == body.strokes:
        return {"ok": True}

    update = {**round_info, "booking_id": body.booking_id, "strokes": body.strokes,
              "updated_by": current_user.id, "updated_at": datetime.now(UTC).isoformat()}
    conflict = "Skor eşzamanlı değişti. Sıralamayı yenileyip tekrar deneyin."
    if previous:
        result = await collection.update_one(
            {"_id": key, "updated_at": previous["updated_at"]}, {"$set": update},
        )
        if result.matched_count != 1:
            raise HTTPException(409, conflict)
    else:
        try:
            await collection.insert_one({"_id": key, **scope, "player_id": body.player_id, **update})
        except DuplicateKeyError as error:
            raise HTTPException(409, conflict) from error
    return {"ok": True}
