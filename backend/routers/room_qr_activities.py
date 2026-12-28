"""In-house guests ask for a SPA treatment or a tee time from the room QR page.

The guest sends a request with a preferred time; SPA or golf staff confirm it
by booking the real appointment (therapist, room or tee slot) and linking it,
or decline it. Nothing is charged from the guest page.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from core.entitlements.enforcement import _module_enabled
from core.security import get_current_user
from core.spa_mice_authz import require_spa_ops
from core.tenant_db import get_system_db
from models.schemas import User
from routers.room_qr_requests import _client_ip, _rl_check, _verify_guest_session

router = APIRouter(tags=["Room QR Activities"])

MAX_OPEN_PER_STAY = 5
_KIND_MODULE = {"spa": "spa", "golf": "golf"}


class ActivityRequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["spa", "golf"]
    item_id: str = Field(min_length=1, max_length=128)
    preferred_start: AwareDatetime
    party_size: int = Field(default=1, ge=1, le=8)
    notes: str | None = Field(default=None, max_length=500)


class ResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    status: Literal["confirmed", "declined"]
    linked_id: str | None = Field(default=None, max_length=128)
    message: str | None = Field(default=None, max_length=300)


async def _enabled_kinds(tenant_id: str) -> set[str]:
    out = set()
    for kind, module in _KIND_MODULE.items():
        try:
            if await _module_enabled(tenant_id, module):
                out.add(kind)
        except Exception:  # noqa: BLE001
            continue
    return out


def _guest_view(row: dict) -> dict:
    return {k: row.get(k) for k in ("id", "kind", "item_name", "preferred_start", "party_size", "status",
                                    "staff_message", "created_at")}


@router.get("/api/public/room-qr/{tenant_id}/{room_id}/activities")
async def public_activities(tenant_id: str, room_id: str, x_guest_session: str = Header(None)) -> dict:
    await _verify_guest_session(tenant_id, room_id, x_guest_session)
    db = get_system_db()
    kinds = await _enabled_kinds(tenant_id)
    spa, golf = [], []
    if "spa" in kinds:
        spa = [{"id": s["id"], "name": s["name"], "category": s.get("category"), "duration_minutes": s.get("duration_minutes"),
                "price": s.get("price"), "currency": s.get("currency")}
               async for s in db.spa_services.find({"tenant_id": tenant_id, "active": {"$ne": False}}, {"_id": 0}).limit(200)]
    if "golf" in kinds:
        golf = [{"id": c["id"], "name": c["name"], "holes": c.get("holes"), "open_time": c.get("open_time"),
                 "close_time": c.get("close_time"), "green_fee": c.get("green_fee"), "currency": c.get("currency")}
                async for c in db.golf_courses.find({"tenant_id": tenant_id, "active": {"$ne": False}}, {"_id": 0}).limit(50)]
    return {"spa_services": spa, "golf_courses": golf}


@router.get("/api/public/room-qr/{tenant_id}/{room_id}/activity-requests")
async def public_list_requests(tenant_id: str, room_id: str, x_guest_session: str = Header(None)) -> dict:
    booking, _session = await _verify_guest_session(tenant_id, room_id, x_guest_session)
    db = get_system_db()
    rows = await db.activity_requests.find({"tenant_id": tenant_id, "booking_id": booking["id"]}, {"_id": 0}).sort(
        "created_at", -1).to_list(50)
    return {"requests": [_guest_view(row) for row in rows]}


@router.post("/api/public/room-qr/{tenant_id}/{room_id}/activity-requests", status_code=201)
async def public_create_request(tenant_id: str, room_id: str, body: ActivityRequestIn, request: Request,
                                x_guest_session: str = Header(None)) -> dict:
    booking, guest_session = await _verify_guest_session(tenant_id, room_id, x_guest_session)
    if not _rl_check(f"activity:{tenant_id}:{room_id}:{_client_ip(request)}", fail_closed=True):
        raise HTTPException(429, "Çok fazla talep gönderildi; biraz sonra tekrar deneyin")
    if body.kind not in await _enabled_kinds(tenant_id):
        raise HTTPException(404, "Bu hizmet tesiste kullanılmıyor")
    now = datetime.now(UTC)
    start = body.preferred_start.astimezone(UTC)
    if start < now + timedelta(minutes=30) or start > now + timedelta(days=60):
        raise HTTPException(422, "En erken 30 dakika sonrası, en geç 60 gün içi bir saat seçin")
    db = get_system_db()
    if body.kind == "spa":
        item = await db.spa_services.find_one({"tenant_id": tenant_id, "id": body.item_id, "active": {"$ne": False}}, {"_id": 0})
    else:
        item = await db.golf_courses.find_one({"tenant_id": tenant_id, "id": body.item_id, "active": {"$ne": False}}, {"_id": 0})
    if not item:
        raise HTTPException(404, "Hizmet bulunamadı")
    open_count = await db.activity_requests.count_documents({"tenant_id": tenant_id, "booking_id": booking["id"],
                                                             "status": "requested"})
    if open_count >= MAX_OPEN_PER_STAY:
        raise HTTPException(409, "Yanıt bekleyen talepleriniz var; ekip dönünce yenisini gönderebilirsiniz")
    row = {"id": str(uuid.uuid4()), "tenant_id": tenant_id, "kind": body.kind, "item_id": body.item_id,
           "item_name": item["name"], "preferred_start": start.isoformat(), "party_size": body.party_size,
           "notes": body.notes, "booking_id": booking["id"], "guest_id": booking.get("guest_id"),
           "guest_name": booking.get("guest_name"), "room_id": room_id, "room_number": booking.get("room_number"),
           "property_id": booking.get("property_id"), "qr_guest_id": guest_session.get("qr_guest_id"),
           "status": "requested", "created_at": now.isoformat()}
    await db.activity_requests.insert_one(dict(row))
    return _guest_view(row)


@router.get("/api/activity-requests")
async def staff_list(kind: Literal["spa", "golf"] | None = None, status: str | None = "requested",
                     current_user: User = Depends(get_current_user)) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    kinds = await _enabled_kinds(current_user.tenant_id)
    if kind:
        kinds &= {kind}
    query = {"tenant_id": current_user.tenant_id, "kind": {"$in": sorted(kinds)}, **({"status": status} if status else {})}
    rows = await db.activity_requests.find(query, {"_id": 0}).sort("preferred_start", 1).to_list(300)
    return {"requests": rows}


@router.post("/api/activity-requests/{request_id}/resolve")
async def staff_resolve(request_id: str, body: ResolveIn, current_user: User = Depends(get_current_user)) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    tid = current_user.tenant_id
    row = await db.activity_requests.find_one({"tenant_id": tid, "id": request_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Talep bulunamadı")
    if row["kind"] not in await _enabled_kinds(tid):
        raise HTTPException(403, "Bu modül tesiste açık değil")
    update = {"status": body.status, "staff_message": body.message, "resolved_at": datetime.now(UTC).isoformat(),
              "resolved_by": current_user.username}
    if body.status == "confirmed":
        if not body.linked_id:
            raise HTTPException(422, "Onay için oluşturduğunuz randevuyu veya tee rezervasyonunu seçin")
        collection = db.spa_appointments if row["kind"] == "spa" else db.golf_tee_bookings
        linked = await collection.find_one({"tenant_id": tid, "id": body.linked_id}, {"_id": 0, "status": 1})
        if not linked or linked.get("status") in ("cancelled", "no_show"):
            raise HTTPException(409, "Bağlanacak kayıt bulunamadı veya iptal edilmiş")
        update["linked_id"] = body.linked_id
    res = await db.activity_requests.update_one({"tenant_id": tid, "id": request_id, "status": "requested"}, {"$set": update})
    if not res.modified_count:
        raise HTTPException(409, "Talep zaten yanıtlanmış")
    return {"ok": True, "status": body.status}
