"""Room preferences and same-day turnover for the arrival planner."""

from datetime import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from core.room_auto_assignment import normalize_room_type


class GuestRoomPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    floor_preference: Literal["low_floor", "middle_floor", "high_floor"] | None = None
    room_view: Literal["sea", "city", "garden", "mountain"] | None = None
    bed_type: Literal["king", "queen", "twin"] | None = None
    pillow_type: Literal["soft", "firm", "hypoallergenic", "feather"] | None = None


class RoomPlanningPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    preferred_floor: int | None = Field(default=None, ge=-20, le=300)
    room_view: str | None = Field(default=None, max_length=60)
    bed_type: str | None = Field(default=None, max_length=60)
    required_amenities: list[Annotated[str, Field(min_length=1, max_length=70)]] = Field(default_factory=list, max_length=10)
    estimated_arrival_time: time | None = None


def _label(value):
    normalized = normalize_room_type(value).replace("_", " ")
    return "" if normalized == "no preference" else normalized


def preference_policy(booking, profile=None, online=None):
    profile = profile if isinstance(profile, dict) else {}
    online = online or {}
    explicit = booking.get("room_planning_preferences") or {}
    floor_band = _label(online.get("floor_preference")) or _label(profile.get("floor_preference"))
    if floor_band in {"low", "middle", "high"}:
        floor_band += " floor"
    return {
        "preferred_floor": explicit.get("preferred_floor"),
        "floor_band": floor_band,
        "room_view": (_label(explicit.get("room_view")) or _label(online.get("room_view")) or _label(profile.get("room_view"))).removesuffix(" view"),
        "bed_type": _label(explicit.get("bed_type")) or _label(online.get("bed_type")) or _label(profile.get("bed_type")),
        "pillow_type": _label(online.get("pillow_type")) or _label(profile.get("pillow_type")),
        "required_amenities": tuple(sorted({_label(value) for value in explicit.get("required_amenities", [])} - {""})),
        "arrival_time": _clock_minutes(explicit.get("estimated_arrival_time") or booking.get("estimated_arrival_time") or online.get("estimated_arrival_time")),
    }


def _clock_minutes(value):
    if not isinstance(value, str):
        return None
    try:
        clock = time.fromisoformat(value)
    except ValueError:
        return None
    return None if clock.tzinfo else clock.hour * 60 + clock.minute


def turnover_is_safe(booking, policy, arrival_day, buffer_minutes):
    date = booking.get("check_out") or booking.get("check_out_date")
    if str(date or "")[:10] != arrival_day:
        return False
    departure_time = _clock_minutes(booking.get("estimated_departure_time") or booking.get("check_out_time"))
    arrival_time = policy["arrival_time"]
    return departure_time is not None and arrival_time is not None and departure_time + buffer_minutes <= arrival_time


def room_preference_matches(room, policy):
    floor = room.get("floor")
    room_view = _label(room.get("view")).removesuffix(" view")
    required = set(policy["required_amenities"])
    amenities = {_label(value) for value in room.get("amenities") or []}
    if not required.issubset(amenities):
        return None

    matches = ["requiredAmenities"] if required else []
    if isinstance(floor, int):
        band = "low floor" if floor <= 3 else "middle floor" if floor <= 7 else "high floor"
        if floor == policy["preferred_floor"] or (policy["preferred_floor"] is None and band == policy["floor_band"]):
            matches.append("matchedFloor")
    if room_view and room_view == policy["room_view"]:
        matches.append("matchedView")
    if _label(room.get("bed_type")) and _label(room.get("bed_type")) == policy["bed_type"]:
        matches.append("matchedBed")
    return matches


async def load_preference_inputs(database, tenant_id, bookings, session=None):
    guest_ids = list({row["guest_id"] for row in bookings if row.get("guest_id")})
    booking_ids = [row["id"] for row in bookings]
    kwargs = {"session": session} if session is not None else {}

    profiles = {}
    if guest_ids:
        async for row in database.guests.find(
            {"tenant_id": tenant_id, "id": {"$in": guest_ids}},
            {"_id": 0, "id": 1, "preferences": 1, "room_preparation_preferences": 1}, **kwargs,
        ):
            legacy = row.get("preferences")
            profiles[row["id"]] = {
                **(legacy if isinstance(legacy, dict) else {}),
                **(row.get("room_preparation_preferences") or {}),
            }
        async for row in database.guest_preferences.find(
            {"tenant_id": tenant_id, "guest_id": {"$in": guest_ids}},
            {"_id": 0, "guest_id": 1, "floor_preference": 1, "room_view": 1, "bed_type": 1, "pillow_type": 1}, **kwargs,
        ):
            profile = profiles.get(row["guest_id"])
            profiles[row["guest_id"]] = {**row, **(profile if isinstance(profile, dict) else {})}
    online = {}
    if booking_ids:
        async for row in database.online_checkins.find(
            {"tenant_id": tenant_id, "booking_id": {"$in": booking_ids}, "status": {"$nin": ["cancelled", "rejected"]}},
            {"_id": 0, "booking_id": 1, "floor_preference": 1, "room_view": 1, "bed_type": 1, "pillow_type": 1, "estimated_arrival_time": 1},
            **kwargs,
        ).sort("submitted_at", -1):
            online.setdefault(row["booking_id"], row)
    return profiles, online
