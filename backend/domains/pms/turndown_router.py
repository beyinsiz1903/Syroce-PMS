"""
PMS / Turndown (Akşam Servisi) Otomatik Planlama
================================================
Plan evening service for checked-in stays, keeping one task per stay and day.
The original room-day index also protects against double dispatch to a room.

Değişmezler:
  * Tenant-scoped; housekeeping RBAC.
  * Idempotent: (tenant_id, room_id, task_type='turndown', turndown_date) partial
    unique → aynı gün/oda için ikinci üretim DuplicateKeyError → atlanır
    (sessiz çift-görev YOK; fail-closed index).
  * Yalnızca giriş yapılmış rezervasyonlar; VIP durumu misafir kartından okunur.
  * Görev gövdesi mevcut housekeeping_tasks şemasıyla uyumlu (task_type='turndown'
    zaten geçerli tip).
"""

import logging
import uuid
from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from core.business_date_service import ensure_business_date_initialized
from core.database import db
from core.security import get_current_user
from models.schemas import User
from shared_kernel.pos_idem import ensure_compound_unique

logger = logging.getLogger("domains.pms.turndown")

router = APIRouter(prefix="/api/turndown", tags=["PMS / Turndown"])

_HK_ROLES = {"super_admin", "admin", "manager", "housekeeping", "supervisor"}
_RESERVATION_SCHEDULER_ROLES = _HK_ROLES | {"front_desk"}
_PRE_SERVICE = {"pending", "new", "assigned"}

# VIP odalara akşam servisi yüksek öncelik, normal odalara normal.
_DEFAULT_CHECKLIST = [
    "Yatak açma",
    "Perde kapatma",
    "Işık ayarı / gece lambası",
    "Havlu/amenity yenileme",
    "Çikolata/su bırakma",
    "Zemin/çöp kontrolü",
]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _tenant_of(user: User) -> str:
    tid = getattr(user, "tenant_id", None)
    if not tid:
        raise HTTPException(status_code=400, detail="Tenant bulunamadı")
    return tid


def _role_of(user: User) -> str:
    role = getattr(user, "role", None)
    return getattr(role, "value", role) or ""


def _require_role(user: User, allowed: set[str]) -> None:
    if getattr(user, "is_super_admin", False):
        return
    if _role_of(user) not in allowed:
        raise HTTPException(status_code=403, detail="Bu işlem için yetkiniz yok")


def _actor_id(user: User) -> str:
    return getattr(user, "id", None) or getattr(user, "user_id", None) or "system"


async def _ensure_turndown_index() -> None:
    await ensure_compound_unique(
        db.housekeeping_tasks,
        [("tenant_id", 1), ("room_id", 1), ("task_type", 1), ("turndown_date", 1)],
        partial_filter={"turndown_date": {"$type": "string"}},
        name="ux_hk_turndown_day_room",
    )


class ScheduleIn(BaseModel):
    service_date: str | None = Field(None, description="YYYY-MM-DD; verilmezse açık PMS iş günü.")
    vip_only: bool = False
    booking_id: str | None = Field(None, min_length=1, max_length=128)


async def _resolve_date(service_date: str | None, tenant_id: str) -> str:
    if not service_date:
        # Operational work must follow the PMS accounting day, which may differ
        # from the server calendar while night audit is pending.
        state = await ensure_business_date_initialized(db, tenant_id)
        return str(state["business_date"])[:10]
    try:
        return date.fromisoformat(service_date).isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Geçersiz hizmet tarihi (YYYY-MM-DD)") from exc


async def _resolve_room_numbers(tenant_id: str, records: list[dict], *, current=False) -> None:
    missing = [row for row in records if row.get("room_id") and (current or not row.get("room_number"))]
    if not missing:
        return
    room_ids = {row["room_id"] for row in missing}
    rooms = await db.rooms.find(
        {"tenant_id": tenant_id, "id": {"$in": list(room_ids)}},
        {"_id": 0, "id": 1, "room_number": 1},
    ).to_list(len(room_ids))
    numbers = {room["id"]: room.get("room_number") for room in rooms}
    for row in missing:
        row["room_number"] = numbers.get(row["room_id"]) or row.get("room_number")


async def _relocate_task(task, stay, tenant_id, actor, *, restart=False):
    now = _now_iso()
    updates = {"room_id": stay["room_id"], "room_number": stay.get("room_number"), "updated_at": now}
    if restart:
        updates.update(status="assigned" if task.get("assigned_to_user_id") or task.get("assigned_to") else "pending",
                       started_at=None)
    try:
        result = await db.housekeeping_tasks.update_one(
            {"tenant_id": tenant_id, "task_type": "turndown", "id": task["id"], "status": task["status"],
             "room_id": task.get("room_id"), "handoff": None},
            {"$set": updates, "$push": {"turndown_room_history": {"previous_room_id": task.get("room_id"),
                "room_id": stay["room_id"], "previous_status": task["status"], "previous_started_at": task.get("started_at"),
                "changed_at": now, "changed_by": actor}}, "$inc": {"assignment_revision": 1}},
        )
    except DuplicateKeyError:
        return False
    return bool(result.modified_count)


@router.post("/schedule")
async def schedule_turndown(payload: ScheduleIn, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _RESERVATION_SCHEDULER_ROLES if payload.booking_id else _HK_ROLES)
    tenant_id = _tenant_of(current_user)
    svc_date = await _resolve_date(payload.service_date, tenant_id)
    await _ensure_turndown_index()

    res_query: dict = {"tenant_id": tenant_id, "status": "checked_in"}
    if payload.booking_id:
        res_query["id"] = payload.booking_id

    # PMS'in kanonik konaklama kaynağı `bookings`tir. Eski `reservations`
    # koleksiyonu burada kullanıldığında planlayıcı sağlıklı otellerde dahi
    # sıfır görev üretebiliyordu.
    reservations = await db.bookings.find(
        res_query,
        {"_id": 0, "room_id": 1, "room_number": 1, "guest_id": 1, "vip_status": 1, "id": 1, "check_in": 1, "check_out": 1},
    ).to_list(2000)

    guest_ids = {reservation["guest_id"] for reservation in reservations if reservation.get("guest_id")}
    vip_by_guest = {}
    if guest_ids:
        guests = await db.guests.find(
            {"tenant_id": tenant_id, "id": {"$in": list(guest_ids)}},
            {"_id": 0, "id": 1, "vip_status": 1},
        ).to_list(len(guest_ids))
        vip_by_guest = {guest["id"]: guest["vip_status"] for guest in guests if "vip_status" in guest}

    rooms = {}
    for reservation in reservations:
        room_id = reservation.get("room_id")
        arrival = str(reservation.get("check_in") or "")[:10]
        departure = str(reservation.get("check_out") or "")[:10]
        # The reservation detail writes VIP changes to the guest profile.
        # Keep the legacy booking flag when the profile has no VIP field.
        is_vip = bool(vip_by_guest.get(reservation.get("guest_id"), reservation.get("vip_status")))
        if (
            not room_id
            or (arrival and svc_date < arrival)
            or (departure and svc_date >= departure)
            or (payload.vip_only and not is_vip)
        ):
            continue
        if room_id not in rooms or (is_vip and not rooms[room_id][1]):
            rooms[room_id] = (reservation, is_vip)

    await _resolve_room_numbers(tenant_id, [reservation for reservation, _ in rooms.values()], current=True)
    created = skipped = relocated = unresolved = declined = 0
    for room_id, (reservation, is_vip) in rooms.items():
        now = _now_iso()
        stay_scope = {"tenant_id": tenant_id, "task_type": "turndown", "turndown_date": svc_date,
                      "reservation_id": reservation["id"]}
        existing = await db.housekeeping_tasks.find(stay_scope, {"_id": 0}).to_list(2)
        if len(existing) > 1:
            unresolved += 1
            continue
        if existing:
            task = existing[0]
            status = task.get("status")
            if task.get("turndown_declined_at"):
                declined += 1
                continue
            if task.get("room_id") == room_id or status in {"completed", "cancelled"}:
                skipped += 1
                continue
            if status not in _PRE_SERVICE or task.get("handoff"):
                unresolved += 1
                continue
            if await _relocate_task(task, reservation, tenant_id, _actor_id(current_user)):
                relocated += 1
            else:
                unresolved += 1
            continue
        task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"turndown:{tenant_id}:{reservation['id']}:{svc_date}"))
        task = {
            "_id": task_id,
            "id": task_id,
            "tenant_id": tenant_id,
            "room_id": room_id,
            "room_number": reservation.get("room_number"),
            "task_type": "turndown",
            "turndown_date": svc_date,
            "status": "pending",
            "priority": "high" if is_vip else "normal",
            "vip": is_vip,
            "checklist": list(_DEFAULT_CHECKLIST),
            "reservation_id": reservation.get("id"),
            "auto_assigned": True,
            "created_by": _actor_id(current_user),
            "created_at": now,
        }
        try:
            await db.housekeeping_tasks.insert_one(task)
            created += 1
        except DuplicateKeyError:
            prior = await db.housekeeping_tasks.find(stay_scope, {"_id": 0, "id": 1}).to_list(1)
            if prior:
                skipped += 1
            else:
                unresolved += 1

    if payload.booking_id and not rooms:
        raise HTTPException(status_code=409, detail="Seçili tarihte akşam hazırlığı için uygun, giriş yapılmış oda bulunamadı.")

    return {
        "service_date": svc_date,
        "vip_only": payload.vip_only,
        "rooms_considered": len(rooms),
        "created": created,
        "skipped_existing": skipped,
        "relocated": relocated,
        "unresolved": unresolved,
        "declined": declined,
    }


class TurndownDeclineIn(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)


@router.post("/tasks/{task_id}/decline")
async def decline_turndown(task_id: str, payload: TurndownDeclineIn, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _HK_ROLES)
    reason = payload.reason.strip()
    if len(reason) < 5:
        raise HTTPException(422, "Servis reddi için en az 5 karakterlik gerekçe girin.")
    scope = {"tenant_id": _tenant_of(current_user), "id": task_id, "task_type": "turndown"}
    rows = await db.housekeeping_tasks.find(scope, {"_id": 0}).to_list(1)
    if not rows:
        raise HTTPException(404, "Akşam hazırlığı görevi bulunamadı.")
    task = rows[0]
    if task.get("turndown_declined_at"):
        return {"status": "declined", "replayed": True}
    if task.get("status") not in _PRE_SERVICE | {"in_progress"} or task.get("handoff"):
        raise HTTPException(409, "Görev durumu değişti veya devir bekliyor. Listeyi yenileyin.")
    now = _now_iso()
    changed = await db.housekeeping_tasks.update_one({**scope, "status": task["status"], "handoff": None},
        {"$set": {"status": "cancelled", "updated_at": now, "turndown_declined_at": now,
                  "turndown_decline_reason": reason, "turndown_declined_by": _actor_id(current_user)},
         "$inc": {"assignment_revision": 1}})
    if not changed.modified_count:
        rows = await db.housekeeping_tasks.find(scope, {"_id": 0, "turndown_declined_at": 1}).to_list(1)
        if rows and rows[0].get("turndown_declined_at"):
            return {"status": "declined", "replayed": True}
        raise HTTPException(409, "Görev durumu değişti. Listeyi yenileyin.")
    return {"status": "declined", "replayed": False}


@router.post("/tasks/{task_id}/move-to-current-room")
async def move_turndown_task(task_id: str, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _HK_ROLES)
    tenant_id = _tenant_of(current_user)
    scope = {"tenant_id": tenant_id, "id": task_id, "task_type": "turndown"}
    rows = await db.housekeeping_tasks.find(scope, {"_id": 0}).to_list(1)
    if not rows:
        raise HTTPException(404, "Akşam hazırlığı görevi bulunamadı.")
    task = rows[0]
    if task.get("status") not in _PRE_SERVICE | {"in_progress"} or task.get("handoff"):
        raise HTTPException(409, "Görev taşınamıyor. Durumunu ve bekleyen devirleri kontrol edin.")
    stays = await db.bookings.find({"tenant_id": tenant_id, "id": task.get("reservation_id"),
        "status": "checked_in"}, {"_id": 0, "id": 1, "room_id": 1, "room_number": 1}).to_list(1)
    if not stays or not stays[0].get("room_id"):
        raise HTTPException(409, "Giriş yapılmış konaklamanın güncel odası bulunamadı.")
    stay = stays[0]
    if stay["room_id"] == task.get("room_id"):
        return {"updated": False}
    await _resolve_room_numbers(tenant_id, stays, current=True)
    if not await _relocate_task(task, stay, tenant_id, _actor_id(current_user), restart=task["status"] == "in_progress"):
        raise HTTPException(409, "Görev değişti veya hedef odada bu tarih için görev var.")
    return {"updated": True}


@router.get("/tasks")
async def list_turndown_tasks(
    service_date: str | None = None,
    current_user: User = Depends(get_current_user),
):
    _require_role(current_user, _HK_ROLES)
    tenant_id = _tenant_of(current_user)
    q: dict = {"tenant_id": tenant_id, "task_type": "turndown"}
    if service_date:
        q["turndown_date"] = await _resolve_date(service_date, tenant_id)
    items = await db.housekeeping_tasks.find(q, {"_id": 0}).sort("created_at", -1).to_list(1000)
    await _resolve_room_numbers(tenant_id, items)
    pending = [task for task in items if task.get("status") in _PRE_SERVICE | {"in_progress"}
               and task.get("reservation_id")]
    if pending:
        stays = await db.bookings.find({"tenant_id": tenant_id, "id": {"$in": list({task["reservation_id"] for task in pending})},
            "status": "checked_in"}, {"_id": 0, "id": 1, "room_id": 1, "room_number": 1}).to_list(len(pending))
        await _resolve_room_numbers(tenant_id, stays, current=True)
        current = {stay["id"]: stay for stay in stays}
        for task in pending:
            stay = current.get(task["reservation_id"])
            if stay and stay.get("room_id") != task.get("room_id"):
                task.update(room_changed=True, current_room_number=stay.get("room_number"))
    return {"items": items, "count": len(items)}
