"""Gross, net and Stableford tournament results."""

import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Annotated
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
    strokes: int | None = Field(default=None, strict=True, ge=1, le=999)
    playing_handicap: int | None = Field(default=None, strict=True, ge=-18, le=108)
    hole_scores: list[Annotated[int, Field(strict=True, ge=1, le=30)] | None] | None = Field(default=None, max_length=36)


def stableford_points(scores, pars, stroke_indexes, handicap):
    if not scores or len(scores) != len(pars) or len(pars) != len(stroke_indexes):
        raise HTTPException(422, "Skor kartında her delik için vuruş veya pas kaydı gerekli")
    base, extra = divmod(handicap, len(pars))
    return sum(0 if strokes is None else max(0, 2 + par - strokes + base + int(index <= extra))
               for strokes, par, index in zip(scores, pars, stroke_indexes, strict=True))


async def _tournament(db, tenant_id, tournament_id):
    event = await db.golf_tournaments.find_one({"tenant_id": tenant_id, "id": tournament_id}, {"_id": 0})
    if not event:
        raise HTTPException(404, "Turnuva bulunamadı")
    return event


@router.get("/tournaments/{tournament_id}/standings")
async def tournament_standings(tournament_id: str, current_user: User = Depends(get_current_user)) -> dict:
    db = get_system_db()
    event = await _tournament(db, current_user.tenant_id, tournament_id)
    score_mode = event.get("scoring_mode", "gross")
    scope = {"tenant_id": current_user.tenant_id, "tournament_id": tournament_id}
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
        row["to_par"] = score["strokes"] - score["par"] if score["strokes"] is not None else None
        if score_mode == "net":
            row.update(playing_handicap=score["playing_handicap"], comparison=score["net_strokes"] - score["par"],
                       net_strokes=score["net_strokes"])
        elif score_mode == "stableford":
            row.update(playing_handicap=score["playing_handicap"], comparison=-score["points"],
                       hole_scores=score["hole_scores"], points=score["points"])
        else:
            row["comparison"] = row["to_par"]
        by_holes[score["holes"]].append(row)

    standings = []
    for holes, rows in sorted(by_holes.items()):
        rows.sort(key=lambda row: (row["comparison"], row["player_name"].casefold(), row["player_id"]))
        previous_score = None
        rank = 0
        for position, row in enumerate(rows, start=1):
            comparison = row.pop("comparison")
            if comparison != previous_score:
                rank = position
                previous_score = comparison
            row["rank"] = rank
        standings.append({"holes": holes, "rows": rows})
    return {"standings": standings, "scoring_mode": score_mode, "scorecards": event.get("scorecards", {})}


@router.put("/tournaments/{tournament_id}/scores")
async def save_tournament_score(
    tournament_id: str, body: TournamentScoreIn, current_user: User = Depends(get_current_user),
) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    event = await _tournament(db, current_user.tenant_id, tournament_id)
    score_mode = event.get("scoring_mode", "gross")
    scope = {"tenant_id": current_user.tenant_id, "tournament_id": tournament_id}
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
    score_fields = {"strokes": body.strokes}
    if score_mode == "stableford":
        card = event.get("scorecards", {}).get(booking["course_id"])
        if not card or body.playing_handicap is None:
            raise HTTPException(422, "Stableford için saha kartı ve oyun handikapı gerekli")
        scores = body.hole_scores
        points = stableford_points(scores, card["pars"], card["stroke_indexes"], body.playing_handicap)
        gross = None if None in scores else sum(scores)
        round_info.update(holes=len(card["pars"]), par=sum(card["pars"]))
        score_fields.update(strokes=gross, playing_handicap=body.playing_handicap, points=points, hole_scores=scores)
    else:
        if body.strokes is None or body.strokes < round_info["holes"]:
            raise HTTPException(422, "Toplam vuruş, sahanın delik sayısından az olamaz")
        if score_mode == "net":
            if body.playing_handicap is None or body.strokes <= body.playing_handicap:
                raise HTTPException(422, "Geçerli oyun handikapı ve net skor gerekli")
            score_fields.update(playing_handicap=body.playing_handicap, net_strokes=body.strokes - body.playing_handicap)
    if previous and previous["booking_id"] == body.booking_id and all(previous.get(key) == value for key, value in score_fields.items()):
        return {"ok": True}

    update = {**round_info, "booking_id": body.booking_id, **score_fields,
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
