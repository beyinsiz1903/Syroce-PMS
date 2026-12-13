import re
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from core.guest_property import guest_property_context

SETTINGS = "room_qr_guest_settings"
LEGACY_SEED_PROPERTY_ID = "prop-001"
LANGUAGES = {"tr", "en", "de", "ru", "ar"}
LanguageText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class GuestGuide(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wifi: dict[str, LanguageText] = Field(default_factory=dict, max_length=5)
    breakfast: dict[str, LanguageText] = Field(default_factory=dict, max_length=5)
    map_url: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
    checkout_time: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")] | None = None
    phone: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\+?[0-9]{7,15}$")] | None = None
    response_minutes: int | None = Field(default=None, ge=1, le=1440)

    @field_validator("wifi", "breakfast")
    @classmethod
    def validate_languages(cls, value):
        if value.keys() - LANGUAGES:
            raise ValueError("Unsupported guide language")
        return {language: text for language, text in value.items() if text}

    @field_validator("map_url")
    @classmethod
    def validate_map_url(cls, value):
        if value:
            url = urlsplit(value)
            if url.scheme != "https" or not url.hostname or url.username or url.password or re.search(r"\s|\\", value):
                raise ValueError("The map must be an HTTPS address")
        return value


async def guide_property_context(db, tenant_id: str, property_id: str) -> dict | None:
    """Resolve the guide for older seed rooms in a single-property tenant."""
    property_doc = await guest_property_context(db, tenant_id, property_id)
    if property_doc or property_id != LEGACY_SEED_PROPERTY_ID or property_id == tenant_id:
        return property_doc

    # The original room seed used prop-001 before there was a properties
    # record. A real property or an explicit property configuration takes
    # precedence, so an unknown reference cannot borrow another hotel's guide.
    if await db["properties"].find_one(
        {"tenant_id": tenant_id, "id": {"$ne": tenant_id}}, {"_id": 1},
    ):
        return None
    if not await db["rooms"].find_one(
        {"tenant_id": tenant_id, "property_id": property_id, "is_active": {"$ne": False}}, {"_id": 1},
    ):
        return None
    return await guest_property_context(db, tenant_id, tenant_id)


def settings_key(tenant_id: str, property_id: str) -> dict:
    return {"_id": f"{len(tenant_id)}:{tenant_id}{property_id}", "tenant_id": tenant_id, "property_id": property_id}


async def read_guide(db, tenant_id: str, property_id: str) -> GuestGuide:
    fields = GuestGuide.model_fields.keys()
    doc = await db[SETTINGS].find_one(settings_key(tenant_id, property_id), dict.fromkeys(fields, 1)) or {}
    return GuestGuide.model_validate({key: doc[key] for key in fields if key in doc})


def guest_checkout_time(property_doc: dict) -> str:
    value = property_doc.get("checkout_time")
    return value if isinstance(value, str) and re.fullmatch(r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]", value) else "12:00"


async def add_qr_response_deadlines(db, tenant_id: str, tasks: list[dict]) -> None:
    pending = [
        task for task in tasks
        if task.get("source") == "guest_qr" and task.get("status") in {"pending", "in_progress"}
        and not task.get("guest_response_at")
    ]
    if not pending:
        return
    unknown_rooms = {task["room_id"] for task in pending if not task.get("property_id") and task.get("room_id")}
    room_properties = {}
    if unknown_rooms:
        async for room in db["rooms"].find(
            {"tenant_id": tenant_id, "id": {"$in": list(unknown_rooms)}}, {"id": 1, "property_id": 1},
        ):
            room_properties[room["id"]] = room.get("property_id") or tenant_id

    def room_property(task):
        return task.get("property_id") or room_properties.get(task.get("room_id"))

    properties = {value for task in pending if (value := room_property(task))}
    legacy_guide_id = None
    if LEGACY_SEED_PROPERTY_ID in properties:
        legacy_guide = await guide_property_context(db, tenant_id, LEGACY_SEED_PROPERTY_ID)
        legacy_guide_id = (legacy_guide or {}).get("id")
        properties.remove(LEGACY_SEED_PROPERTY_ID)
        if legacy_guide_id:
            properties.add(legacy_guide_id)

    targets = {}
    async for row in db[SETTINGS].find(
        {"tenant_id": tenant_id, "property_id": {"$in": list(properties)}, "response_minutes": {"$gte": 1, "$lte": 1440}},
        {"property_id": 1, "response_minutes": 1},
    ):
        targets[row["property_id"]] = row["response_minutes"]
    for task in pending:
        property_id = room_property(task)
        minutes = targets.get(legacy_guide_id if property_id == LEGACY_SEED_PROPERTY_ID else property_id)
        if not minutes:
            continue
        start = task.get("guest_follow_up_at") or task.get("created_at")
        if isinstance(start, str):
            try:
                start = datetime.fromisoformat(start)
            except ValueError:
                continue
        if isinstance(start, datetime):
            start = start.replace(tzinfo=UTC) if start.tzinfo is None else start.astimezone(UTC)
            task["qr_response_due_at"] = (start + timedelta(minutes=minutes)).isoformat()
