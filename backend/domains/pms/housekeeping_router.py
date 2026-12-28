"""
PMS / Housekeeping Domain Router
Extracted from legacy_routes.py — Phase B Domain Separation
"""

import base64
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from core.database import client, db
from core.helpers import (
    create_audit_log,
    require_module,
)
from core.security import (
    get_current_user,
    security,
)
from models.schemas import ReportIssueRequest, UploadPhotoRequest, User
from modules.pms_core.housekeeping_work_plan import owned_task_filter, transition_owned_task
from modules.pms_core.role_permission_service import (
    require_module_role,  # v99 DW
    require_op,  # v99 DW
)

logger = logging.getLogger(__name__)


class LinenInventoryItem(BaseModel):
    model_config = {"extra": "ignore"}
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    tenant_id: str
    item_type: str
    size: str | None = None
    quantity_in_stock: int = 0
    quantity_in_use: int = 0
    quantity_in_laundry: int = 0
    quantity_damaged: int = 0
    reorder_level: int = 50
    unit_cost: float = 0.0
    last_restocked: datetime | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


try:
    from cache_manager import cached
except ImportError:

    def cached(ttl=300, key_prefix=""):
        def decorator(func):
            return func

        return decorator


router = APIRouter(prefix="/api", tags=["PMS / Housekeeping"])


# ── Inline Models ──


class CleaningRequestStatusUpdate(BaseModel):
    status: str  # in_progress, completed, cancelled
    assigned_to: str | None = None
    completed_by: str | None = None
    notes: str | None = None


@router.get("/housekeeping/ai/predict-time")
async def predict_cleaning_time(schedule_data: dict, current_user: User = Depends(get_current_user)):
    """Configure automatic flash report delivery"""
    from modules.analytics_export.report_automation import get_report_automation
    from modules.messaging.email_service import email_service

    automation = get_report_automation(db, email_service)
    schedule = automation.schedule_daily_report(current_user.tenant_id, schedule_data["recipients"], schedule_data.get("send_time", "07:00"))

    return {"success": True, "message": "Flash report auto-delivery configured", "send_time": schedule["send_time"], "recipients": schedule["recipients"]}


# ============= HOUSEKEEPING AI =============


@router.post("/housekeeping/ai-assignment")
async def get_ai_room_assignment(
    staff_data: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v99 DW
):
    """AI-powered room assignment optimization"""
    from domains.pms.housekeeping_ai import get_housekeeping_ai

    ai = get_housekeeping_ai(db)
    assignments = await ai.optimize_room_assignment(current_user.tenant_id, staff_data["staff_list"])

    estimates = [a["estimated_minutes"] for a in assignments if a.get("estimated_minutes") is not None]
    return {
        "success": True,
        "assignments": assignments,
        "total_rooms": len(assignments),
        "total_estimated_time": sum(estimates),
        "estimate_data_available": len(estimates) > 0,
    }


@router.get("/housekeeping/predict-time")
async def predict_cleaning_time_simple(room_type: str, staff_id: str, current_user: User = Depends(get_current_user)):
    """Predict cleaning time"""
    from domains.pms.housekeeping_ai import get_housekeeping_ai

    ai = get_housekeeping_ai(db)
    prediction = await ai.predict_cleaning_time(current_user.tenant_id, room_type, staff_id)

    return prediction


@router.post("/housekeeping/upload-photo")
async def upload_room_photo(
    photo: UploadFile = File(...),
    room_id: str = Form(...),
    photo_type: str | None = Form(None),
    legacy_type: str | None = Form(None, alias="type"),
    room_number: str | None = Form(None),
    quality_score: int | None = Form(None),
    notes: str | None = Form(None),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("housekeeping")),  # v99 DW
):
    """
    Upload a housekeeping photo (before/after/issue) with optional quality metadata.
    Stores a base64 inline preview so mobile/desktop apps can show the image instantly.

    Hardening (v39 / Bug AY+BA+BB):
      - Real image format verified via Pillow (rejects SVG, PDF, EXE, polyglots).
      - 5 MB hard cap (prevents trivial DoS via 50MB+ uploads).
      - room_id must belong to caller's tenant (prevents cross-tenant pollution).
      - Stored content_type/file_name are sanitized (never attacker-controlled).
    """
    from security.upload_validator import (
        MAX_IMAGE_BYTES,
        validate_image_bytes,
    )

    # 1) Tenant ownership: room must exist within caller's tenant *and* be active.
    #    Soft-deleted/archived rooms are treated as not-found (architect feedback C).
    room_doc = await db.rooms.find_one(
        {"id": room_id, "tenant_id": current_user.tenant_id},
        {"_id": 0, "id": 1, "room_number": 1, "status": 1, "deleted_at": 1, "archived": 1},
    )
    if not room_doc:
        raise HTTPException(status_code=404, detail="Oda bulunamadi.")
    _status = (room_doc.get("status") or "").lower()
    if _status in {"archived", "deleted", "removed", "inactive"} or room_doc.get("deleted_at") or room_doc.get("archived"):
        raise HTTPException(status_code=404, detail="Oda artik aktif degil.")
    # Always trust the canonical room_number from the DB, never the form input.
    canonical_room_number = room_doc.get("room_number") or room_number

    # 2) Read with cap, then magic-bytes verify. read() returns at most what was
    #    sent; we still cap defensively in case uvicorn body limits change.
    file_bytes = await photo.read(MAX_IMAGE_BYTES + 1)
    file_size = len(file_bytes)
    safe_ct, safe_ext = validate_image_bytes(file_bytes, max_bytes=MAX_IMAGE_BYTES, field_label="Fotograf")

    # 3) Inline preview only with sanitized content-type (never user-controlled).
    inline_preview = f"data:{safe_ct};base64,{base64.b64encode(file_bytes).decode('utf-8')}"

    # 4) Sanitize stored filename — strip user-controlled parts, keep canonical ext.
    safe_file_name = f"{uuid.uuid4().hex}{safe_ext}"

    # Determine final inspection type
    normalized_type = (photo_type or legacy_type or "inspection").lower()

    # Safe quality score parsing
    parsed_quality = None
    if quality_score is not None:
        try:
            parsed_quality = max(1, min(10, int(quality_score)))
        except (TypeError, ValueError):
            parsed_quality = None

    photo_record = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "room_id": room_id,
        "room_number": canonical_room_number,
        "photo_type": normalized_type,  # before, after, inspection, issue
        "quality_score": parsed_quality,
        "notes": notes,
        "uploaded_by": current_user.id,
        "uploaded_by_name": current_user.name,
        "uploaded_at": datetime.now(UTC).isoformat(),
        "file_name": safe_file_name,
        "content_type": safe_ct,
        "size_kb": round(file_size / 1024, 2),
        "qa_status": "qa_pending" if normalized_type != "before" else None,
        "storage": "inline",
        "inline_preview": inline_preview,
        # Placeholder URL until external storage (S3/R2) is configured
        "url": f"/photos/{uuid.uuid4().hex}{safe_ext}",
    }

    await db.room_photos.insert_one(photo_record)
    return {"success": True, "photo_id": photo_record["id"], "inline_preview": photo_record["inline_preview"], "quality_score": photo_record["quality_score"]}


class PhotoReview(BaseModel):
    action: Literal["approve", "reject"]
    score: int | None = Field(None, ge=1, le=10)


@router.post("/housekeeping/photos/{photo_id}/review")
async def review_housekeeping_photo(
    photo_id: str,
    review: PhotoReview,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("housekeeping")),
):
    """Record the quality decision for an uploaded room photo."""
    update = {
        "qa_status": "approved" if review.action == "approve" else "rejected",
        "reviewed_by": current_user.id,
        "reviewed_by_name": current_user.name,
        "reviewed_at": datetime.now(UTC).isoformat(),
    }
    if review.score is not None:
        update["quality_score"] = review.score
    result = await db.room_photos.update_one({"id": photo_id, "tenant_id": current_user.tenant_id}, {"$set": update})
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Fotoğraf bulunamadı")
    return {"success": True, "photo_id": photo_id, "qa_status": update["qa_status"]}


@router.get("/housekeeping/photos/feed")
async def get_housekeeping_photo_feed(limit: int = 12, room_id: str | None = None, photo_type: str | None = None, current_user: User = Depends(get_current_user)):
    """Return the most recent housekeeping photos for quick quality control."""
    query = {"tenant_id": current_user.tenant_id}
    if room_id:
        query["room_id"] = room_id
    if photo_type:
        query["photo_type"] = photo_type

    limit = max(1, min(limit, 50))
    photos = await db.room_photos.find(query, {"_id": 0}).sort("uploaded_at", -1).to_list(limit)
    return {"photos": photos, "count": len(photos)}


# Helper functions for push notification delivery


# rbac-allow: cache-rbac — kullanıcı kendi tasks (require_module + staff-scoped)
@router.get("/housekeeping/mobile/my-tasks")
async def get_my_housekeeping_tasks(
    status: str = None,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("mobile_housekeeping")),
):
    """Get tasks assigned to current user"""
    query = {"tenant_id": current_user.tenant_id, **await owned_task_filter(db, current_user.tenant_id, current_user)}
    if status:
        query["status"] = status

    tasks = await db.housekeeping_tasks.find(query, {"_id": 0}).sort("priority", -1).to_list(100)

    # Enrich with room details
    for task in tasks:
        if task.get("room_id"):
            room = await db.rooms.find_one({"id": task["room_id"], "tenant_id": current_user.tenant_id}, {"_id": 0})
            if room:
                task["room_number"] = room["room_number"]
                task["room_type"] = room["room_type"]

    return {"tasks": tasks, "count": len(tasks)}


@router.post("/housekeeping/mobile/start-task/{task_id}")
async def start_housekeeping_task(
    task_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("housekeeping")),  # v99 DW
):
    result = await transition_owned_task(db, client, current_user.tenant_id, task_id, current_user, "in_progress")
    await _publish_hk_task_status(current_user.tenant_id, result)
    return {"message": "Temizlik görevi başlatıldı"}


@router.post("/housekeeping/mobile/complete-task/{task_id}")
async def complete_housekeeping_task(
    task_id: str,
    notes: str | None = None,
    photos: list = [],
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("housekeeping")),
):
    result = await transition_owned_task(db, client, current_user.tenant_id, task_id, current_user, "completed", notes, photos)
    from core.entitlements.quota import release_quota

    await release_quota(current_user.tenant_id, "housekeeping", "active_tasks", task_id)
    await _publish_hk_task_status(current_user.tenant_id, result)
    return {"message": "Görev tamamlandı"}


async def _publish_hk_task_status(tenant_id, result):
    if not result["changed"]:
        return
    from routers.housekeeping import _invalidate_hk_caches

    _invalidate_hk_caches(tenant_id)
    if "room_status" not in result:
        return
    try:
        from websocket_server import broadcast_room_status_update

        await broadcast_room_status_update(result["task"]["room_id"], result["room_status"], tenant_id=tenant_id)
    except Exception as exc:
        logger.warning("[HK-WS] Oda durumu yayımlanamadı: %s", exc)


@router.delete("/housekeeping/tasks/{task_id}")
async def delete_housekeeping_task(
    task_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("housekeeping")),  # v99 DW
):
    task = await db.housekeeping_tasks.find_one({"id": task_id, "tenant_id": current_user.tenant_id})
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.get("status") == "in_progress":
        raise HTTPException(status_code=400, detail="Cannot delete an in-progress task")
    if task.get("task_type") == "turndown" and task.get("turndown_declined_at"):
        raise HTTPException(409, "Misafirin servis reddi kaydı bu iş günü için korunur.")
    await db.housekeeping_tasks.delete_one({"id": task_id, "tenant_id": current_user.tenant_id})
    return {"success": True, "message": "Housekeeping task deleted"}


@router.post("/housekeeping/mobile/report-issue")
async def report_housekeeping_issue(
    request: ReportIssueRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("housekeeping")),  # v99 DW
):
    """Report maintenance or cleaning issue"""
    issue = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "room_id": request.room_id,
        "issue_type": request.issue_type,
        "description": request.description,
        "priority": request.priority,
        "photos": request.photos,
        "status": "open",
        "reported_by": current_user.name,
        "reported_at": datetime.now(UTC).isoformat(),
    }

    issue_copy = issue.copy()
    await db.housekeeping_issues.insert_one(issue_copy)

    # If maintenance issue, create maintenance task
    if request.issue_type == "maintenance":
        maintenance_task = {
            "id": str(uuid.uuid4()),
            "tenant_id": current_user.tenant_id,
            "room_id": request.room_id,
            "task_type": "maintenance",
            "description": request.description,
            "priority": request.priority,
            "status": "pending",
            "assigned_to": "Engineering",
            "created_at": datetime.now(UTC).isoformat(),
        }
        await db.housekeeping_tasks.insert_one(maintenance_task)

        # Teknik servis ekranı (iş emirleri) bu bildirimi de görsün.
        from domains.pms.maintenance_room_release import mirror_fault_to_work_order

        room = await db.rooms.find_one({"tenant_id": current_user.tenant_id, "id": request.room_id}, {"_id": 0, "room_number": 1})
        await mirror_fault_to_work_order(
            current_user.tenant_id, room, room_id=request.room_id, issue_type="housekeeping_damage",
            priority=request.priority, description=request.description, source="housekeeping",
            reported_by_user_id=current_user.id, reported_by_role=getattr(current_user.role, "value", current_user.role),
            link={"housekeeping_task_id": maintenance_task["id"], "housekeeping_issue_id": issue["id"]},
        )

    # V3 — Syroce mobil: dispatch a real Expo push to the engineering /
    # housekeeping audience so the on-call team sees the damage report
    # immediately. Best-effort: errors are swallowed inside the helper so
    # the HTTP response is never blocked on Expo's API.
    try:
        from services.expo_push import fire_and_forget_expo_push

        # V3 task contract: damage_report → GM + housekeeping audience.
        # We also include `maintenance` (the engineering on-call rota that
        # actually fixes the issue) and `supervisor` for high-priority
        # incidents — both are additive and never replace the GM/HK
        # baseline that the task spec mandates.
        target_departments = ["gm", "housekeeping", "maintenance"]
        if request.priority == "high":
            target_departments.append("supervisor")
        fire_and_forget_expo_push(
            current_user.tenant_id,
            title=f"Hasar bildirimi · Oda {request.room_id}",
            body=(request.description or "Yeni hasar / bakım talebi")[:140],
            data={
                "type": "damage_report",
                "room_id": request.room_id,
                "damage_report_id": issue["id"],
                "priority": request.priority,
                "issue_type": request.issue_type,
            },
            departments=target_departments,
            priority="high" if request.priority == "high" else "default",
        )
    except Exception:
        logger.exception("[damage_report] push dispatch failed")

    return {"message": "Issue reported successfully", "issue_id": issue["id"]}


@router.post("/housekeeping/mobile/upload-photo")
async def upload_housekeeping_photo(
    request: UploadPhotoRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("housekeeping")),  # v99 DW
):
    """Upload photo for housekeeping task"""
    photo_record = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "task_id": request.task_id,
        "photo_data": request.photo_base64[:100] + "...",  # Store truncated for demo
        "uploaded_by": current_user.name,
        "uploaded_at": datetime.now(UTC).isoformat(),
    }

    photo_copy = photo_record.copy()
    await db.housekeeping_photos.insert_one(photo_copy)

    return {"message": "Photo uploaded successfully", "photo_id": photo_record["id"]}


@router.get("/housekeeping/mobile/room-status/{room_id}")
async def get_mobile_room_status(room_id: str, current_user: User = Depends(get_current_user)):
    """Get detailed room status for mobile app"""
    room = await db.rooms.find_one({"id": room_id, "tenant_id": current_user.tenant_id}, {"_id": 0})

    if not room:
        raise HTTPException(status_code=404, detail="Room not found")

    # Get current booking
    booking = None
    if room.get("current_booking_id"):
        booking = await db.bookings.find_one({"id": room["current_booking_id"], "tenant_id": current_user.tenant_id}, {"_id": 0})

    # Get pending tasks for this room
    tasks = await db.housekeeping_tasks.find({"tenant_id": current_user.tenant_id, "room_id": room_id, "status": {"$in": ["pending", "in_progress"]}}, {"_id": 0}).to_list(10)

    return {"room": room, "current_booking": booking, "pending_tasks": tasks}


@router.get("/housekeeping/task-timing")
async def get_task_timing_analysis(start_date: str | None = None, end_date: str | None = None, staff_member: str | None = None, current_user: User = Depends(get_current_user)):
    """
    Get housekeeping task timing and duration analysis
    - Cleaning duration per room
    - Staff performance comparison
    - Time trends
    """
    # Default to last 30 days
    if not end_date:
        end_dt = datetime.now(UTC)
    else:
        end_dt = datetime.fromisoformat(end_date).replace(tzinfo=UTC)

    if not start_date:
        start_dt = end_dt - timedelta(days=30)
    else:
        start_dt = datetime.fromisoformat(start_date).replace(tzinfo=UTC)

    # Get completed tasks with timing
    match_criteria = {"tenant_id": current_user.tenant_id, "status": "completed", "completed_at": {"$gte": start_dt.isoformat(), "$lte": end_dt.isoformat()}}

    if staff_member:
        match_criteria["assigned_to"] = staff_member

    tasks = []
    async for task in db.housekeeping_tasks.find(match_criteria):
        # Calculate duration
        if task.get("started_at") and task.get("completed_at"):
            try:
                started = datetime.fromisoformat(task["started_at"])
                completed = datetime.fromisoformat(task["completed_at"])
                duration_minutes = (completed - started).total_seconds() / 60
            except Exception:
                duration_minutes = None
        else:
            duration_minutes = None

        task["duration_minutes"] = duration_minutes
        tasks.append(task)

    # Calculate statistics
    total_tasks = len(tasks)
    tasks_with_timing = [t for t in tasks if t.get("duration_minutes")]

    if tasks_with_timing:
        avg_duration = sum(t["duration_minutes"] for t in tasks_with_timing) / len(tasks_with_timing)
        min_duration = min(t["duration_minutes"] for t in tasks_with_timing)
        max_duration = max(t["duration_minutes"] for t in tasks_with_timing)
        median_duration = sorted(t["duration_minutes"] for t in tasks_with_timing)[len(tasks_with_timing) // 2]
    else:
        avg_duration = min_duration = max_duration = median_duration = 0

    # By staff member
    staff_performance = {}
    for task in tasks_with_timing:
        staff = task.get("assigned_to", "Unassigned")
        if staff not in staff_performance:
            staff_performance[staff] = {"staff_name": staff, "total_tasks": 0, "durations": []}
        staff_performance[staff]["total_tasks"] += 1
        staff_performance[staff]["durations"].append(task["duration_minutes"])

    # Calculate staff averages
    staff_stats = []
    for staff, data in staff_performance.items():
        if data["durations"]:
            staff_avg = sum(data["durations"]) / len(data["durations"])
            staff_stats.append(
                {
                    "staff_name": staff,
                    "total_tasks": data["total_tasks"],
                    "avg_duration_minutes": round(staff_avg, 1),
                    "min_duration_minutes": round(min(data["durations"]), 1),
                    "max_duration_minutes": round(max(data["durations"]), 1),
                    "efficiency_rating": "Fast" if staff_avg < 20 else "Average" if staff_avg < 30 else "Slow",
                }
            )

    # Sort by avg duration (fastest first)
    staff_stats.sort(key=lambda x: x["avg_duration_minutes"])

    # By task type
    task_type_stats = {}
    for task in tasks_with_timing:
        task_type = task.get("task_type", "cleaning")
        if task_type not in task_type_stats:
            task_type_stats[task_type] = []
        task_type_stats[task_type].append(task["duration_minutes"])

    task_type_analysis = []
    for task_type, durations in task_type_stats.items():
        task_type_analysis.append(
            {
                "task_type": task_type,
                "count": len(durations),
                "avg_duration_minutes": round(sum(durations) / len(durations), 1),
                "min_duration_minutes": round(min(durations), 1),
                "max_duration_minutes": round(max(durations), 1),
            }
        )

    return {
        "start_date": start_dt.date().isoformat(),
        "end_date": end_dt.date().isoformat(),
        "staff_filter": staff_member,
        "summary": {
            "total_tasks": total_tasks,
            "tasks_with_timing": len(tasks_with_timing),
            "avg_duration_minutes": round(avg_duration, 1),
            "median_duration_minutes": round(median_duration, 1),
            "min_duration_minutes": round(min_duration, 1),
            "max_duration_minutes": round(max_duration, 1),
            "target_duration_minutes": 25,  # Industry standard
        },
        "staff_performance": staff_stats,
        "task_type_analysis": task_type_analysis,
        "performance_insights": [
            f"✅ Average cleaning time: {round(avg_duration, 1)} minutes" if avg_duration < 30 else f"⚠️ Average cleaning time is {round(avg_duration, 1)} minutes (target: 25 min)",
            f"⭐ Top performer: {staff_stats[0]['staff_name']} ({staff_stats[0]['avg_duration_minutes']} min avg)" if staff_stats else None,
            f"📊 {len(staff_stats)} staff members tracked",
        ],
    }


HOUSEKEEPING_STAFF_ROLES = ("housekeeping", "supervisor")
OPEN_HOUSEKEEPING_TASK_STATUSES = ["pending", "assigned", "in_progress", "open", "new"]


@router.get("/housekeeping/staff")
async def get_housekeeping_staff(period_days: int = 30, current_user: User = Depends(get_current_user)):
    """Kat hizmetleri personel paneli: gerçek kullanıcılar ve gerçek görevler.

    Personel ataması ekranı bu uca bakıyordu ama uç yoktu (404), panel hep boş
    kalıyordu. Burada uydurma veri yok: verimlilik, dönemde personele düşen
    görevlerin tamamlanma oranıdır; görev yoksa ``None`` döner.
    """
    from security.encrypted_lookup import decrypt_user_doc

    tenant_id = current_user.tenant_id
    period_days = max(1, min(int(period_days or 30), 365))
    since = (datetime.now(UTC) - timedelta(days=period_days)).isoformat()
    users = await db.users.find(
        {"tenant_id": tenant_id, "role": {"$in": list(HOUSEKEEPING_STAFF_ROLES)}, "is_active": {"$ne": False}},
        {"_id": 0, "id": 1, "name": 1, "username": 1, "email": 1, "role": 1, "shift": 1},
    ).to_list(500)
    users = [decrypt_user_doc(user) for user in users]

    staff = []
    total_open = 0
    efficiencies = []
    for user in users:
        names = [value for value in (user.get("name"), user.get("username")) if value]
        owner = {"$or": [{"assigned_to_user_id": user.get("id")}, {"assigned_to_user_id": {"$in": [None, ""]}, "assigned_to": {"$in": names}}]}
        open_rooms = await db.housekeeping_tasks.distinct(
            "room_id", {"tenant_id": tenant_id, "status": {"$in": OPEN_HOUSEKEEPING_TASK_STATUSES}, **owner}
        )
        period_filter = {"tenant_id": tenant_id, "created_at": {"$gte": since}, **owner}
        period_total = await db.housekeeping_tasks.count_documents(period_filter)
        period_done = await db.housekeeping_tasks.count_documents({**period_filter, "status": "completed"})
        efficiency = round(period_done * 100 / period_total) if period_total else None
        if efficiency is not None:
            efficiencies.append(efficiency)
        assigned_rooms = len([room for room in open_rooms if room])
        total_open += assigned_rooms
        role = user.get("role") or ""
        staff.append(
            {
                "id": user.get("id"),
                "name": user.get("name") or user.get("username") or user.get("email"),
                "email": user.get("email"),
                "role": "Supervisor" if role == "supervisor" else "Housekeeping",
                "shift": user.get("shift"),
                "assigned_rooms": assigned_rooms,
                "tasks_completed": period_done,
                "efficiency": efficiency,
                "active": True,
            }
        )
    staff.sort(key=lambda row: (row["role"] != "Supervisor", str(row["name"] or "").casefold()))
    return {
        "staff": staff,
        "total": len(staff),
        "total_rooms_assigned": total_open,
        "avg_efficiency": round(sum(efficiencies) / len(efficiencies)) if efficiencies else None,
        "period_days": period_days,
    }


@router.get("/housekeeping/staff-performance-table")
async def get_staff_performance_table(period_days: int = 30, current_user: User = Depends(get_current_user)):
    """
    Get housekeeping staff performance table
    - Tasks completed
    - Average duration
    - Quality score (based on inspections)
    - Attendance/punctuality
    """
    end_dt = datetime.now(UTC)
    start_dt = end_dt - timedelta(days=period_days)

    # Get all completed tasks
    tasks = []
    async for task in db.housekeeping_tasks.find({"tenant_id": current_user.tenant_id, "status": "completed", "completed_at": {"$gte": start_dt.isoformat(), "$lte": end_dt.isoformat()}}):
        tasks.append(task)

    # Group by staff
    staff_data = {}
    for task in tasks:
        staff = task.get("assigned_to", "Unassigned")
        if staff not in staff_data:
            staff_data[staff] = {"tasks_completed": 0, "durations": [], "room_ids": set()}

        staff_data[staff]["tasks_completed"] += 1
        staff_data[staff]["room_ids"].add(task.get("room_id"))

        # Calculate duration
        if task.get("started_at") and task.get("completed_at"):
            try:
                started = datetime.fromisoformat(task["started_at"])
                completed = datetime.fromisoformat(task["completed_at"])
                duration = (completed - started).total_seconds() / 60
                staff_data[staff]["durations"].append(duration)
            except Exception as e:
                import logging

                logging.getLogger(__name__).warning("HK duration calc failed for task %s: %s", task.get("id"), e)

    # Get inspection results for quality score
    inspection_scores = {}
    async for task in db.housekeeping_tasks.find({"tenant_id": current_user.tenant_id, "task_type": "inspection", "completed_at": {"$gte": start_dt.isoformat(), "$lte": end_dt.isoformat()}}):
        # In real system, inspection would have a pass/fail or score
        # For now, assume 95% pass rate
        staff = task.get("assigned_to")
        if staff:
            if staff not in inspection_scores:
                inspection_scores[staff] = {"passed": 0, "total": 0}
            inspection_scores[staff]["total"] += 1
            inspection_scores[staff]["passed"] += 1  # Simulated

    # Build performance table
    performance_table = []
    for staff, data in staff_data.items():
        avg_duration = sum(data["durations"]) / len(data["durations"]) if data["durations"] else 0

        # Quality score from inspections
        if staff in inspection_scores:
            quality_score = (inspection_scores[staff]["passed"] / inspection_scores[staff]["total"]) * 100
        else:
            quality_score = None

        # Calculate performance score (weighted)
        # Speed: 40%, Quality: 40%, Quantity: 20%
        speed_score = max(0, 100 - ((avg_duration - 25) * 2)) if avg_duration > 0 else 0
        quantity_score = min(100, (data["tasks_completed"] / period_days) * 10)
        if quality_score is not None:
            overall_score = (speed_score * 0.4) + (quality_score * 0.4) + (quantity_score * 0.2)
        else:
            overall_score = (speed_score * 0.6) + (quantity_score * 0.4)

        performance_table.append(
            {
                "staff_name": staff,
                "tasks_completed": data["tasks_completed"],
                "rooms_cleaned": len(data["room_ids"]),
                "avg_duration_minutes": round(avg_duration, 1),
                "quality_score": round(quality_score, 1) if quality_score is not None else None,
                "overall_performance_score": round(overall_score, 1),
                "has_inspection_data": quality_score is not None,
                "rating": "⭐⭐⭐⭐⭐" if overall_score >= 90 else "⭐⭐⭐⭐" if overall_score >= 80 else "⭐⭐⭐" if overall_score >= 70 else "⭐⭐",
                "tasks_per_day": round(data["tasks_completed"] / period_days, 1),
            }
        )

    # Sort by overall score
    performance_table.sort(key=lambda x: x["overall_performance_score"], reverse=True)

    return {
        "period_days": period_days,
        "start_date": start_dt.date().isoformat(),
        "end_date": end_dt.date().isoformat(),
        "total_staff": len(performance_table),
        "staff_performance": performance_table,
        "summary": {
            "total_tasks_completed": sum(s["tasks_completed"] for s in performance_table),
            "avg_quality_score": (
                round(sum(s["quality_score"] for s in performance_table if s["quality_score"] is not None) / max(1, sum(1 for s in performance_table if s["quality_score"] is not None)), 1)
                if any(s["quality_score"] is not None for s in performance_table)
                else 0
            ),
            "top_performer": performance_table[0]["staff_name"] if performance_table else None,
            "needs_training": [s["staff_name"] for s in performance_table if s["overall_performance_score"] < 70],
        },
    }


@router.get("/housekeeping/linen-inventory")
async def get_linen_inventory(low_stock_only: bool = False, current_user: User = Depends(get_current_user)):
    """
    Get linen inventory status
    - Current stock levels
    - Items in use
    - Items in laundry
    - Low stock alerts
    """
    linen_items = []
    async for item in db.linen_inventory.find({"tenant_id": current_user.tenant_id}):
        total_available = item.get("quantity_in_stock", 0)
        in_use = item.get("quantity_in_use", 0)
        in_laundry = item.get("quantity_in_laundry", 0)
        damaged = item.get("quantity_damaged", 0)
        reorder_level = item.get("reorder_level", 50)

        # Calculate status
        is_low_stock = total_available < reorder_level
        stock_percentage = (total_available / reorder_level * 100) if reorder_level > 0 else 100

        item_data = {
            "id": item.get("id"),
            "item_type": item.get("item_type"),
            "size": item.get("size"),
            "quantity_in_stock": total_available,
            "quantity_in_use": in_use,
            "quantity_in_laundry": in_laundry,
            "quantity_damaged": damaged,
            "total_quantity": total_available + in_use + in_laundry + damaged,
            "reorder_level": reorder_level,
            "stock_status": "critical" if stock_percentage < 30 else "low" if stock_percentage < 50 else "adequate" if stock_percentage < 80 else "good",
            "stock_percentage": round(stock_percentage, 1),
            "needs_reorder": is_low_stock,
            "unit_cost": item.get("unit_cost", 0.0),
            "estimated_reorder_cost": item.get("unit_cost", 0.0) * (reorder_level - total_available) if is_low_stock else 0,
            "last_restocked": item.get("last_restocked"),
        }

        if not low_stock_only or is_low_stock:
            linen_items.append(item_data)

    # If no items exist, create default inventory
    seed_persist_failed = 0  # Tur 3: Atlas write fallback counter
    if not linen_items:
        default_items = [
            {"item_type": "bed_sheet", "size": "single", "reorder_level": 100},
            {"item_type": "bed_sheet", "size": "double", "reorder_level": 150},
            {"item_type": "bed_sheet", "size": "king", "reorder_level": 80},
            {"item_type": "pillowcase", "size": "standard", "reorder_level": 200},
            {"item_type": "duvet_cover", "size": "double", "reorder_level": 100},
            {"item_type": "bath_towel", "size": "large", "reorder_level": 150},
            {"item_type": "hand_towel", "size": "standard", "reorder_level": 200},
            {"item_type": "bathrobe", "size": "l", "reorder_level": 50},
        ]

        for default in default_items:
            new_item = LinenInventoryItem(
                tenant_id=current_user.tenant_id,
                item_type=default["item_type"],
                size=default["size"],
                quantity_in_stock=120,  # Starting stock
                quantity_in_use=30,
                quantity_in_laundry=15,
                reorder_level=default["reorder_level"],
                unit_cost=10.0,
            )

            item_dict = new_item.model_dump()
            item_dict["created_at"] = item_dict["created_at"].isoformat()
            try:
                await db.linen_inventory.insert_one(item_dict)
            except Exception as e:
                # Atlas 500-collection cap or write error: still return the seed payload
                import logging

                logging.getLogger(__name__).warning("linen_inventory insert skipped (%s): %s", type(e).__name__, str(e)[:200])
                seed_persist_failed += 1

            linen_items.append(
                {
                    "id": new_item.id,
                    "item_type": new_item.item_type,
                    "size": new_item.size,
                    "quantity_in_stock": new_item.quantity_in_stock,
                    "quantity_in_use": new_item.quantity_in_use,
                    "quantity_in_laundry": new_item.quantity_in_laundry,
                    "quantity_damaged": new_item.quantity_damaged,
                    "total_quantity": 165,
                    "reorder_level": new_item.reorder_level,
                    "stock_status": "good",
                    "stock_percentage": 100.0,
                    "needs_reorder": False,
                    "unit_cost": new_item.unit_cost,
                    "estimated_reorder_cost": 0,
                    "last_restocked": None,
                }
            )

    # Sort by stock percentage (critical items first)
    linen_items.sort(key=lambda x: x["stock_percentage"])

    # Calculate summary
    total_items = len(linen_items)
    low_stock_count = sum(1 for item in linen_items if item["needs_reorder"])
    critical_count = sum(1 for item in linen_items if item["stock_status"] == "critical")
    total_reorder_cost = sum(item["estimated_reorder_cost"] for item in linen_items)

    return {
        "total_item_types": total_items,
        "low_stock_items": low_stock_count,
        "critical_items": critical_count,
        "total_reorder_cost": round(total_reorder_cost, 2),
        "inventory": linen_items,
        "degraded": seed_persist_failed > 0,  # Tur 3: Atlas write fell back to in-memory seed
        "seed_persist_failed_count": seed_persist_failed,
        "alerts": [
            f"🚨 {critical_count} items at critical stock level" if critical_count > 0 else None,
            f"⚠️ {low_stock_count} items need reordering" if low_stock_count > 0 else "✅ All items adequately stocked",
            f"💰 Estimated reorder cost: ${round(total_reorder_cost, 2)}" if total_reorder_cost > 0 else None,
        ],
    }


@router.post("/housekeeping/linen-inventory/adjust")
async def adjust_linen_inventory(
    item_id: str,
    adjustment_type: str,  # restock, use, return_from_use, send_to_laundry, return_from_laundry, mark_damaged
    quantity: int,
    notes: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v99 DW
):
    """
    Adjust linen inventory
    - Restock: Add to stock
    - Use: Move from stock to in-use
    - Return from use: Move from in-use to laundry
    - Return from laundry: Move from laundry to stock
    - Mark damaged: Move to damaged
    """
    item = await db.linen_inventory.find_one({"id": item_id, "tenant_id": current_user.tenant_id})

    if not item:
        raise HTTPException(status_code=404, detail="Linen item not found")

    updates = {}

    if adjustment_type == "restock":
        updates["quantity_in_stock"] = item.get("quantity_in_stock", 0) + quantity
        updates["last_restocked"] = datetime.now(UTC).isoformat()

    elif adjustment_type == "use":
        if item.get("quantity_in_stock", 0) < quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")
        updates["quantity_in_stock"] = item.get("quantity_in_stock", 0) - quantity
        updates["quantity_in_use"] = item.get("quantity_in_use", 0) + quantity

    elif adjustment_type == "return_from_use":
        if item.get("quantity_in_use", 0) < quantity:
            raise HTTPException(status_code=400, detail="Insufficient items in use")
        updates["quantity_in_use"] = item.get("quantity_in_use", 0) - quantity
        updates["quantity_in_laundry"] = item.get("quantity_in_laundry", 0) + quantity

    elif adjustment_type == "return_from_laundry":
        if item.get("quantity_in_laundry", 0) < quantity:
            raise HTTPException(status_code=400, detail="Insufficient items in laundry")
        updates["quantity_in_laundry"] = item.get("quantity_in_laundry", 0) - quantity
        updates["quantity_in_stock"] = item.get("quantity_in_stock", 0) + quantity

    elif adjustment_type == "mark_damaged":
        # Can come from any category
        updates["quantity_damaged"] = item.get("quantity_damaged", 0) + quantity

    else:
        raise HTTPException(status_code=400, detail="Invalid adjustment type")

    # Update database
    await db.linen_inventory.update_one({"id": item_id}, {"$set": updates})

    # Create audit log
    await create_audit_log(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action="LINEN_ADJUSTMENT",
        entity_type="linen_inventory",
        entity_id=item_id,
        changes={"adjustment_type": adjustment_type, "quantity": quantity, "notes": notes, **updates},
    )

    return {"success": True, "message": f"Linen inventory adjusted: {adjustment_type}", "item_id": item_id, "updates": updates}


# ============= ROOM DETAILS ENHANCEMENTS =============

# ============= GUEST PROFILE ENHANCEMENTS =============


@router.get("/housekeeping/mobile/room-assignments")
async def get_room_assignments(staff_name: str | None = None, credentials: HTTPAuthorizationCredentials = Depends(security)):
    """Get room assignments showing who is cleaning which room"""
    current_user = await get_current_user(credentials)

    # Build query
    query = {"tenant_id": current_user.tenant_id, "status": {"$in": ["pending", "in_progress"]}}

    if staff_name:
        query["assigned_to"] = staff_name

    # Get all active housekeeping tasks
    assignments = []
    async for task in db.housekeeping_tasks.find(query):
        # Get room info
        room = await db.rooms.find_one({"id": task["room_id"], "tenant_id": current_user.tenant_id})

        # Calculate duration if in progress
        duration_minutes = None
        if task.get("started_at") and task["status"] == "in_progress":
            started_at = task["started_at"]
            # Parse string to datetime if needed
            if isinstance(started_at, str):
                started_at = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
            # Ensure started_at is timezone-aware
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=UTC)
            duration_minutes = (datetime.now(UTC) - started_at).total_seconds() / 60

        assignments.append(
            {
                "task_id": task["id"],
                "room_number": room.get("room_number") if room else "N/A",
                "room_type": room.get("room_type") if room else "N/A",
                "assigned_to": task.get("assigned_to", "Unassigned"),
                "task_type": task.get("task_type"),
                "status": task["status"],
                "priority": task.get("priority", "normal"),
                "started_at": task.get("started_at"),
                "duration_minutes": round(duration_minutes, 1) if duration_minutes else None,
            }
        )

    return {"assignments": assignments, "total_count": len(assignments)}


@router.get("/housekeeping/cleaning-time-statistics")
async def get_cleaning_time_statistics(start_date: str | None = None, end_date: str | None = None, credentials: HTTPAuthorizationCredentials = Depends(security)):
    """Get room cleaning time statistics by staff member"""
    current_user = await get_current_user(credentials)

    # Date range
    if start_date and end_date:
        start = datetime.fromisoformat(start_date)
        end = datetime.fromisoformat(end_date)
    else:
        # Default to last 30 days
        end = datetime.now(UTC)
        start = end - timedelta(days=30)

    # Get completed tasks
    completed_tasks = []
    async for task in db.housekeeping_tasks.find({"tenant_id": current_user.tenant_id, "status": "completed", "completed_at": {"$gte": start, "$lte": end}, "started_at": {"$exists": True}}):
        if task.get("started_at") and task.get("completed_at"):
            duration_minutes = (task["completed_at"] - task["started_at"]).total_seconds() / 60
            completed_tasks.append({"assigned_to": task.get("assigned_to", "Unknown"), "task_type": task.get("task_type"), "duration_minutes": duration_minutes})

    # Group by staff member
    staff_stats = {}
    for task in completed_tasks:
        staff_name = task["assigned_to"]
        if staff_name not in staff_stats:
            staff_stats[staff_name] = {"total_tasks": 0, "total_duration": 0, "by_task_type": {}}

        staff_stats[staff_name]["total_tasks"] += 1
        staff_stats[staff_name]["total_duration"] += task["duration_minutes"]

        task_type = task["task_type"]
        if task_type not in staff_stats[staff_name]["by_task_type"]:
            staff_stats[staff_name]["by_task_type"][task_type] = {"count": 0, "total_duration": 0}

        staff_stats[staff_name]["by_task_type"][task_type]["count"] += 1
        staff_stats[staff_name]["by_task_type"][task_type]["total_duration"] += task["duration_minutes"]

    # Calculate averages
    statistics = []
    for staff_name, stats in staff_stats.items():
        avg_duration = stats["total_duration"] / stats["total_tasks"] if stats["total_tasks"] > 0 else 0

        task_type_avg = {}
        for task_type, type_stats in stats["by_task_type"].items():
            task_type_avg[task_type] = {"count": type_stats["count"], "avg_duration": round(type_stats["total_duration"] / type_stats["count"], 1) if type_stats["count"] > 0 else 0}

        statistics.append({"staff_name": staff_name, "total_tasks_completed": stats["total_tasks"], "avg_cleaning_time_minutes": round(avg_duration, 1), "by_task_type": task_type_avg})

    # Sort by total tasks
    statistics.sort(key=lambda x: x["total_tasks_completed"], reverse=True)

    return {"period": {"start_date": start.isoformat(), "end_date": end.isoformat()}, "statistics": statistics, "total_staff_members": len(statistics)}


# ===== 3. GUEST PROFILE ENHANCEMENTS =====


@router.get("/housekeeping/cleaning-requests")
async def get_cleaning_requests(
    status: str | None = None,  # pending, in_progress, completed
    priority: str | None = None,  # normal, urgent
    current_user: User = Depends(get_current_user),
):
    """
    Get all cleaning requests for housekeeping staff
    """
    try:
        filter_dict = {"tenant_id": current_user.tenant_id}

        if status:
            filter_dict["status"] = status

        if priority:
            filter_dict["priority"] = priority

        # Get cleaning requests
        requests = await db.cleaning_requests.find(filter_dict, {"_id": 0}).sort("requested_at", -1).to_list(100)

        # Categorize by status
        pending = [r for r in requests if r["status"] == "pending"]
        in_progress = [r for r in requests if r["status"] == "in_progress"]
        completed_today = [r for r in requests if r["status"] == "completed" and r.get("completed_at", "").startswith(datetime.now(UTC).date().isoformat())]

        return {
            "requests": requests,
            "count": len(requests),
            "pending_count": len(pending),
            "in_progress_count": len(in_progress),
            "completed_today_count": len(completed_today),
            "urgent_count": len([r for r in pending if r.get("priority") == "urgent"]),
            "categories": {"pending": pending, "in_progress": in_progress, "completed_today": completed_today},
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to retrieve cleaning requests: {str(e)}")


# 3. UPDATE CLEANING REQUEST STATUS


@router.put("/housekeeping/cleaning-request/{request_id}/status")
async def update_cleaning_request_status(
    request_id: str,
    update_data: CleaningRequestStatusUpdate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("housekeeping")),  # v99 DW
):
    """
    Update cleaning request status
    """
    try:
        request = await db.cleaning_requests.find_one({"id": request_id, "tenant_id": current_user.tenant_id}, {"_id": 0})

        if not request:
            raise HTTPException(status_code=404, detail="Cleaning request not found")

        update_fields = {"status": update_data.status, "updated_at": datetime.now(UTC).isoformat()}

        if update_data.status == "in_progress":
            update_fields["assigned_to"] = update_data.assigned_to or current_user.name
            update_fields["started_at"] = datetime.now(UTC).isoformat()

        if update_data.status == "completed":
            update_fields["completed_at"] = datetime.now(UTC).isoformat()
            update_fields["completed_by"] = update_data.completed_by or current_user.name

            # Notify guest
            await db.notifications.insert_one(
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": current_user.tenant_id,
                    "user_id": request["guest_id"],
                    "title": "Room Cleaning Completed",
                    "message": f"Room {request['room_number']} cleaning completed",
                    "type": "cleaning_completed",
                    "priority": "normal",
                    "related_id": request_id,
                    "read": False,
                    "created_at": datetime.now(UTC).isoformat(),
                }
            )

        await db.cleaning_requests.update_one({"id": request_id}, {"$set": update_fields})

        return {"message": f"Cleaning request updated to {update_data.status}", "request_id": request_id, "status": update_data.status, "room_number": request["room_number"]}

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to update cleaning request: {str(e)}")


# 4. GET GUEST'S CLEANING REQUESTS
