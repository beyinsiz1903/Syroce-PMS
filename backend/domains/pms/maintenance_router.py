"""
PMS / Maintenance Domain Router
Extracted from legacy_routes.py — Phase B Domain Separation
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pymongo.errors import DuplicateKeyError

from core.database import db
from core.security import (
    get_current_user,
)
from domains.pms.maintenance_costs import WorkOrderCostIn, record_work_order_cost, work_order_cost_details
from models.schemas import MaintenanceAsset, MaintenanceWorkOrder, PreventiveMaintenancePlan, SensorAlert, User
from modules.pms_core.role_permission_service import (  # v99 DW
    require_any_module,
    require_module_role,
    require_op,  # v98 DW
)

logger = logging.getLogger(__name__)

try:
    from cache_manager import cached
except ImportError:

    def cached(ttl=300, key_prefix=""):
        def decorator(func):
            return func

        return decorator


router = APIRouter(prefix="/api", tags=["PMS / Maintenance"])


@router.get("/iot/room-devices/{room_id}")
async def get_room_devices(
    room_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),
):
    """Odadaki akıllı cihazlar"""
    # Bug DZ — tenant scoping (cross-tenant IDOR fix)
    devices = await db.smart_room_devices.find({"room_id": room_id, "tenant_id": current_user.tenant_id}, {"_id": 0}).to_list(100)
    return {"room_id": room_id, "devices": devices, "total": len(devices)}


@router.post("/iot/control-device")
async def control_smart_device(
    control_data: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v101 DW
):
    """Akıllı cihaz kontrol"""
    device_id = control_data.get("device_id")
    command_name = control_data.get("command")
    if not device_id or not command_name:
        raise HTTPException(status_code=400, detail="device_id and command are required")

    device = await db.smart_room_devices.find_one(
        {"id": device_id, "tenant_id": current_user.tenant_id},
        {"_id": 0, "id": 1},
    )
    if not device:
        raise HTTPException(status_code=404, detail="Smart device not found")

    command = {
        "device_id": device_id,
        "tenant_id": current_user.tenant_id,
        "command": command_name,
        "value": control_data.get("value"),
        "executed_at": datetime.now(UTC).isoformat(),
        "executed_by": current_user.id,
    }
    await db.iot_commands.insert_one(command)
    return {"success": True, "message": "Cihaz komutu gönderildi (MOCK)"}


@router.get("/iot/energy-consumption")
async def get_energy_consumption(
    days: int = 30,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),
):
    """Enerji tüketim raporu"""
    from datetime import timedelta

    start = (datetime.now(UTC) - timedelta(days=days)).isoformat()

    consumption = await db.energy_consumption.find({"tenant_id": current_user.tenant_id, "timestamp": {"$gte": start}}, {"_id": 0}).to_list(1000)

    total_kwh = sum([c.get("consumption_kwh", 0) for c in consumption])
    total_cost = sum([c.get("cost", 0) for c in consumption])

    return {"period_days": days, "total_kwh": round(total_kwh, 2), "total_cost": round(total_cost, 2), "daily_avg_kwh": round(total_kwh / days, 2) if days > 0 else 0, "records": len(consumption)}


# ============= HR & STAFF MANAGEMENT =============


@router.post("/maintenance/work-orders")
async def create_maintenance_work_order(
    data: MaintenanceWorkOrder,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_module("housekeeping", "frontdesk", "maintenance_field")),
):
    """Create a new maintenance work order (from HK, Front Desk, GM, etc.)"""
    payload = data.model_dump()
    payload.update(
        {
            "id": str(uuid.uuid4()),
            "tenant_id": current_user.tenant_id,
            "reported_by_user_id": data.reported_by_user_id or current_user.id,
            "reported_by_role": data.reported_by_role or current_user.role,
            "created_at": datetime.now(UTC).isoformat(),
            "status": data.status or "open",
        }
    )
    await db.maintenance_work_orders.insert_one(payload)
    payload.pop("_id", None)
    return payload


def _can_manage_work_orders(user: User) -> bool:
    """İş emrini başlatma/kapatma/atama: teknik servis modülü + yetkili rol.

    Resepsiyon ve kat hizmetleri arıza bildirir ve listeyi görür; iş emrini
    yöneten kişi teknik servis yetkisi olan kullanıcıdır.
    """
    from core.security import _is_super_admin
    from modules.pms_core.module_scope_service import has_module_scope
    from modules.pms_core.role_permission_service import MODULE_ROLES

    if _is_super_admin(user):
        return True
    role = getattr(user.role, "value", user.role)
    allowed = {getattr(r, "value", r) for key in ("housekeeping", "maintenance_field") for r in MODULE_ROLES.get(key, set())}
    return has_module_scope(user, "maintenance") and role in allowed


def _require_work_order_manager(current_user: User = Depends(get_current_user)) -> User:
    if not _can_manage_work_orders(current_user):
        raise HTTPException(403, "İş emrini yalnız teknik servis yetkisi olan kullanıcılar değiştirebilir.")
    return current_user


@router.get("/maintenance/work-orders")
async def get_maintenance_work_orders(
    status: str | None = None,
    room_id: str | None = None,
    priority: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_module("housekeeping", "frontdesk", "maintenance_field")),
):
    """List maintenance work orders with basic filters.

    Resepsiyon ve kat hizmetleri bildirdikleri arızanın durumunu görebilir;
    ``can_manage`` ekranın durum/atama düğmelerini gösterip göstermeyeceğini söyler.
    """
    query = {"tenant_id": current_user.tenant_id}
    if status:
        query["status"] = status
    if room_id:
        query["room_id"] = room_id
    if priority:
        query["priority"] = priority

    can_manage = _can_manage_work_orders(current_user)
    # Maliyet bilgisi teknik servis yöneticisine kalır; bildirimi takip eden
    # resepsiyon ve kat hizmetleri yalnız iş emrinin durumunu görür.
    projection = {"_id": 0} if can_manage else {"_id": 0, "cost_total_minor_by_currency": 0, "cost": 0, "costs": 0}
    items = await db.maintenance_work_orders.find(query, projection).sort("created_at", -1).to_list(500)
    return {"items": items, "count": len(items), "can_manage": can_manage}


@router.get("/maintenance/assignees")
async def list_work_order_assignees(current_user: User = Depends(_require_work_order_manager)):
    """İş emrinin atanabileceği aktif personel (teknik servis ve kat hizmetleri)."""
    from modules.pms_core.module_scope_service import has_module_scope

    users = await db.users.find(
        {"tenant_id": current_user.tenant_id, "is_active": {"$ne": False}, "role": {"$nin": ["guest", "agency_admin", "agency_agent"]}},
        {"_id": 0, "id": 1, "name": 1, "role": 1, "module_scopes": 1},
    ).to_list(500)
    items = [
        {"id": u["id"], "name": u.get("name") or "-", "role": u.get("role")}
        for u in users
        if u.get("role") in {"housekeeping", "maintenance_technician"} or has_module_scope(u, "maintenance")
    ]
    items.sort(key=lambda u: (u["name"] or "").lower())
    return {"items": items}


@router.patch("/maintenance/work-orders/{work_order_id}")
async def update_maintenance_work_order(
    work_order_id: str,
    status: str | None = None,
    priority: str | None = None,
    expected_status: Literal["open", "in_progress"] | None = None,
    assigned_to_user_id: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_module("housekeeping", "maintenance_field")),  # v99 DW
    _manager=Depends(_require_work_order_manager),
):
    """Update status/priority/assignee of a maintenance work order.

    İş emri kapanınca (tamamlandı/iptal) bağlı mobil arıza kaydı da kapanır ve
    odada başka açık arıza yoksa oda satışa geri döner.
    """
    scope = {"tenant_id": current_user.tenant_id, "id": work_order_id}
    if expected_status:
        allowed = {"open": {"in_progress", "completed", "cancelled"}, "in_progress": {"completed", "cancelled"}}
        if status not in allowed[expected_status]:
            raise HTTPException(409, "Bu iş emri için durum geçişi geçersiz.")
        scope["status"] = expected_status
    elif status and status not in {"open", "in_progress", "completed", "cancelled"}:
        raise HTTPException(400, "Geçersiz iş emri durumu.")

    updates: dict = {}
    if status:
        updates["status"] = status
        if status == "completed":
            updates["completed_at"] = datetime.now(UTC)
        if status in ("completed", "cancelled"):
            updates["closed_by_user_id"] = current_user.id
    if priority:
        updates["priority"] = priority
    if assigned_to_user_id is not None:
        if assigned_to_user_id == "":
            updates.update({"assigned_to_user_id": None, "assigned_to_name": None})
        else:
            assignee = await db.users.find_one(
                {"tenant_id": current_user.tenant_id, "id": assigned_to_user_id, "is_active": {"$ne": False}},
                {"_id": 0, "id": 1, "name": 1},
            )
            if not assignee:
                raise HTTPException(404, "Atanacak personel bulunamadı.")
            updates.update({
                "assigned_to_user_id": assignee["id"],
                "assigned_to_name": assignee.get("name"),
                "assigned_at": datetime.now(UTC).isoformat(),
                "assigned_by_user_id": current_user.id,
            })
    if not updates:
        return {"updated": False}

    result = await db.maintenance_work_orders.update_one(scope, {"$set": updates})
    if expected_status and not result.matched_count:
        raise HTTPException(409, "İş emri değişti. Listeyi yenileyin.")
    if not result.matched_count:
        raise HTTPException(404, "İş emri bulunamadı.")

    room_released = False
    if status in ("completed", "cancelled"):
        from domains.pms.maintenance_room_release import close_linked_fault_records, release_room_after_maintenance

        order = await db.maintenance_work_orders.find_one({"tenant_id": current_user.tenant_id, "id": work_order_id}, {"_id": 0})
        if order:
            await close_linked_fault_records(current_user.tenant_id, order, status, current_user.id)
            room_released = await release_room_after_maintenance(current_user.tenant_id, order.get("room_id"), current_user.id)
    return {"updated": result.modified_count == 1, "room_released": room_released}


@router.get("/maintenance/work-orders/{work_order_id}/costs")
async def get_work_order_costs(work_order_id: str, current_user: User = Depends(get_current_user),
                               _perm=Depends(require_any_module("housekeeping", "maintenance_field"))):
    return await work_order_cost_details(db, current_user.tenant_id, work_order_id)


@router.post("/maintenance/work-orders/{work_order_id}/costs")
async def add_work_order_cost(work_order_id: str, payload: WorkOrderCostIn,
                              current_user: User = Depends(get_current_user),
                              _perm=Depends(require_any_module("housekeeping", "maintenance_field"))):
    return await record_work_order_cost(db, current_user.tenant_id, work_order_id, current_user.id, payload)


_WORK_ORDER_MEDIA_MAX_BYTES = 8 * 1024 * 1024
_WORK_ORDER_MEDIA_PROJECTION = {
    "_id": 0, "id": 1, "media_type": 1, "content_type": 1, "metadata": 1, "created_at": 1,
}


async def _require_work_order_media_scope(tenant_id: str, work_order_id: str) -> dict:
    if not await db.maintenance_work_orders.find_one({"tenant_id": tenant_id, "id": work_order_id}, {"_id": 1}):
        raise HTTPException(404, "İş emri bulunamadı.")
    return {"tenant_id": tenant_id, "entity_id": work_order_id}


@router.get("/maintenance/work-orders/{work_order_id}/media")
async def list_work_order_media(
    work_order_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_module("housekeeping", "maintenance_field")),
):
    scope = await _require_work_order_media_scope(current_user.tenant_id, work_order_id)
    items = await db.maintenance_work_order_media.find(scope, _WORK_ORDER_MEDIA_PROJECTION).sort("created_at", -1).to_list(100)
    legacy = await db.media_files.find(
        {"module": "maintenance", **scope}, {**_WORK_ORDER_MEDIA_PROJECTION, "storage_url": 1},
    ).sort("created_at", -1).to_list(100)
    return {"items": sorted([*items, *legacy], key=lambda item: str(item.get("created_at") or ""), reverse=True)[:100]}


@router.post("/maintenance/work-orders/{work_order_id}/media", status_code=201)
async def add_work_order_media(
    work_order_id: str,
    file: UploadFile = File(...),
    media_type: Literal["photo", "video"] = Form("photo"),
    photo_type: Literal["before", "after", "general"] = Form("general"),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_module("housekeeping", "maintenance_field")),
):
    from security.upload_validator import validate_image_bytes

    try:
        scope = await _require_work_order_media_scope(current_user.tenant_id, work_order_id)
        content = await file.read(_WORK_ORDER_MEDIA_MAX_BYTES + 1)
    finally:
        await file.close()

    if len(content) > _WORK_ORDER_MEDIA_MAX_BYTES:
        raise HTTPException(413, "Dosya en fazla 8 MB olabilir.")
    if media_type == "photo":
        content_type, _ = validate_image_bytes(content, max_bytes=_WORK_ORDER_MEDIA_MAX_BYTES, field_label="Fotoğraf")
    else:
        if file.content_type != "video/mp4" or len(content) < 24 or content[4:8] != b"ftyp":
            raise HTTPException(415, "MP4 biçiminde bir video seçin.")
        content_type = "video/mp4"

    item = {
        "id": str(uuid.uuid4()),
        "media_type": media_type,
        "content_type": content_type,
        "metadata": {"photo_type": photo_type},
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.maintenance_work_order_media.insert_one({**scope, **item, "content": content, "uploaded_by": current_user.id})
    return item


@router.get("/maintenance/work-orders/{work_order_id}/media/{media_id}")
async def get_work_order_media(
    work_order_id: str,
    media_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_module("housekeeping", "maintenance_field")),
):
    scope = await _require_work_order_media_scope(current_user.tenant_id, work_order_id)
    item = await db.maintenance_work_order_media.find_one({**scope, "id": media_id}, {"_id": 0, "content": 1, "content_type": 1})
    if not item:
        raise HTTPException(404, "Dosya bulunamadı.")
    return Response(
        content=item["content"],
        media_type=item["content_type"],
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"},
    )


@router.post("/engineering/sensor-alerts")
async def ingest_sensor_alert(
    alert: SensorAlert,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v101 DW
):
    """Receive IoT sensor alert and optionally create maintenance work order

    Bu endpoint, BMS/IoT sistemlerinden gelen uyarıları alır ve
    belirlenen metrik ve eşiklere göre otomatik bakım iş emri üretebilir.
    """
    tenant_id = current_user.tenant_id

    payload = alert.model_dump()
    payload.update(
        {
            "id": str(uuid.uuid4()),
            "tenant_id": tenant_id,
            "created_at": datetime.now(UTC).isoformat(),
        }
    )

    await db.sensor_alerts.insert_one(payload)

    # Basit kural motoru: belirli metrik ve severity için otomatik ticket
    auto_created_work_order = None

    metric = alert.metric
    severity = alert.severity
    threshold_breached = alert.threshold_breached

    should_create = False
    issue_type = "other"
    priority = "normal"

    if metric in ["water_leak", "flood"] and (threshold_breached or severity in ["high", "critical"]):
        should_create = True
        issue_type = "plumbing"
        priority = "urgent"
    elif metric == "temperature" and alert.value > 28 and severity in ["warning", "high", "critical"]:
        should_create = True
        issue_type = "hvac"
        priority = "high"
    elif metric == "humidity" and alert.value > 80 and severity in ["warning", "high", "critical"]:
        should_create = True
        issue_type = "hvac"
        priority = "high"

    if should_create:
        wo_data = MaintenanceWorkOrder(
            room_id=alert.room_id,
            room_number=alert.room_number,
            issue_type=issue_type,
            priority=priority,
            source="sensor",
            description=alert.message or f"Sensor alert from {alert.sensor_id} ({metric}={alert.value})",
        )
        wo_payload = wo_data.model_dump()
        wo_payload.update(
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tenant_id,
                "reported_by_user_id": current_user.id,
                "reported_by_role": current_user.role,
                "created_at": datetime.now(UTC).isoformat(),
                "status": "open",
            }
        )
        await db.maintenance_work_orders.insert_one(wo_payload)
        wo_payload.pop("_id", None)
        auto_created_work_order = wo_payload

    return {
        "ingested": True,
        "sensor_alert_id": payload["id"],
        "auto_created_work_order": auto_created_work_order,
    }


@router.post("/maintenance/mobile/technician-task")
async def technician_submit_task(
    task_id: str,
    status: str,  # started, completed, needs_parts
    notes: str | None = None,
    time_spent_minutes: int | None = None,
    parts_used: list[dict] | None = None,
    photo_urls: list[str] | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_module("housekeeping", "maintenance_field")),  # v101 DW
):
    """Mobile technician app - submit task update"""
    task = await db.maintenance_tasks.find_one({"id": task_id, "tenant_id": current_user.tenant_id})

    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    updates = {"status": status, "updated_at": datetime.now(UTC).isoformat()}

    if status == "completed":
        updates["completed_at"] = datetime.now(UTC).isoformat()
        updates["completed_by"] = current_user.name

    if time_spent_minutes:
        updates["time_spent_minutes"] = time_spent_minutes

    if notes:
        updates["technician_notes"] = notes

    if parts_used:
        updates["parts_used"] = parts_used

    if photo_urls:
        updates["photo_urls"] = photo_urls

    await db.maintenance_tasks.update_one({"id": task_id}, {"$set": updates})

    return {"success": True, "task_id": task_id, "message": f"Task {status}", "updates": updates}


@router.get("/maintenance/repeat-issues")
async def get_repeat_issues(
    days: int = 90,
    min_occurrences: int = 3,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_module("housekeeping", "maintenance_field")),
):
    """
    Detect repeat issues
    - Same room, same issue type multiple times
    - Preventive maintenance needed
    """
    end_dt = datetime.now(UTC)
    start_dt = end_dt - timedelta(days=days)

    # Get all maintenance tasks in period
    tasks = []
    async for task in db.maintenance_tasks.find({"tenant_id": current_user.tenant_id, "created_at": {"$gte": start_dt.isoformat(), "$lte": end_dt.isoformat()}}):
        tasks.append(task)

    # Group by room + issue type
    issue_groups = {}
    for task in tasks:
        room_id = task.get("room_id")
        issue_type = task.get("issue_type", "general")
        key = f"{room_id}_{issue_type}"

        if key not in issue_groups:
            issue_groups[key] = {"room_id": room_id, "issue_type": issue_type, "occurrences": [], "total_cost": 0}

        issue_groups[key]["occurrences"].append({"date": task.get("created_at"), "description": task.get("description")})
        issue_groups[key]["total_cost"] += task.get("cost", 0)

    # Filter repeat issues
    repeat_issues = []
    for key, data in issue_groups.items():
        if len(data["occurrences"]) >= min_occurrences:
            # Get room details
            room = await db.rooms.find_one({"id": data["room_id"]})

            repeat_issues.append(
                {
                    "room_number": room.get("room_number") if room else "Unknown",
                    "room_id": data["room_id"],
                    "issue_type": data["issue_type"],
                    "occurrence_count": len(data["occurrences"]),
                    "total_cost": round(data["total_cost"], 2),
                    "avg_cost_per_occurrence": round(data["total_cost"] / len(data["occurrences"]), 2),
                    "first_occurrence": data["occurrences"][0]["date"],
                    "last_occurrence": data["occurrences"][-1]["date"],
                    "recommendation": "Schedule preventive maintenance or consider equipment replacement",
                }
            )

    # Sort by occurrence count
    repeat_issues.sort(key=lambda x: x["occurrence_count"], reverse=True)

    return {
        "period_days": days,
        "min_occurrences": min_occurrences,
        "total_repeat_issues": len(repeat_issues),
        "repeat_issues": repeat_issues,
        "total_cost_all_repeats": round(sum(r["total_cost"] for r in repeat_issues), 2),
    }


@router.get("/maintenance/sla-metrics")
async def get_maintenance_sla(
    days: int = 30,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_module("housekeeping", "maintenance_field")),
):
    """
    SLA measurement for maintenance
    - Average completion time
    - SLA compliance rate
    - By priority level
    """
    end_dt = datetime.now(UTC)
    start_dt = end_dt - timedelta(days=days)

    # SLA targets (in hours)
    sla_targets = {"urgent": 2, "high": 4, "normal": 24, "low": 72}

    # Get completed tasks
    tasks = []
    async for task in db.maintenance_tasks.find({"tenant_id": current_user.tenant_id, "status": "completed", "completed_at": {"$gte": start_dt.isoformat(), "$lte": end_dt.isoformat()}}):
        tasks.append(task)

    # Calculate SLA metrics by priority
    sla_by_priority = {}
    for priority in ["urgent", "high", "normal", "low"]:
        priority_tasks = [t for t in tasks if t.get("priority") == priority]

        if not priority_tasks:
            continue

        completion_times = []
        sla_met_count = 0

        for task in priority_tasks:
            created = datetime.fromisoformat(task.get("created_at"))
            completed = datetime.fromisoformat(task.get("completed_at"))
            hours = (completed - created).total_seconds() / 3600
            completion_times.append(hours)

            if hours <= sla_targets[priority]:
                sla_met_count += 1

        avg_completion = sum(completion_times) / len(completion_times) if completion_times else 0
        sla_compliance = (sla_met_count / len(priority_tasks) * 100) if priority_tasks else 0

        sla_by_priority[priority] = {
            "priority": priority,
            "sla_target_hours": sla_targets[priority],
            "total_tasks": len(priority_tasks),
            "avg_completion_hours": round(avg_completion, 1),
            "sla_met_count": sla_met_count,
            "sla_compliance_pct": round(sla_compliance, 1),
            "status": "✅ Good" if sla_compliance >= 90 else "⚠️ Needs Improvement" if sla_compliance >= 70 else "❌ Poor",
        }

    # Overall metrics
    total_tasks = len(tasks)
    total_sla_met = sum(m["sla_met_count"] for m in sla_by_priority.values())
    overall_compliance = (total_sla_met / total_tasks * 100) if total_tasks > 0 else 0

    return {
        "period_days": days,
        "start_date": start_dt.date().isoformat(),
        "end_date": end_dt.date().isoformat(),
        "overall_metrics": {"total_tasks": total_tasks, "sla_met": total_sla_met, "sla_compliance_pct": round(overall_compliance, 1)},
        "by_priority": list(sla_by_priority.values()),
    }


@router.get("/maintenance/parts-inventory")
async def get_maintenance_parts_inventory(
    category: str | None = None,
    low_stock_only: bool = False,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    """List spare parts inventory for the maintenance team."""
    query: dict = {"tenant_id": current_user.tenant_id}
    if category:
        query["category"] = category
    parts = await db.maintenance_parts.find(query, {"_id": 0}).sort("name", 1).to_list(2000)
    if low_stock_only:
        parts = [p for p in parts if (p.get("stock") or 0) < (p.get("min_stock") or 0)]
    return {"parts": parts, "count": len(parts)}


@router.post("/maintenance/parts-inventory")
async def create_or_update_part(
    payload: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v101 DW
):
    """Create or upsert a maintenance spare part."""
    if not payload.get("name"):
        raise HTTPException(status_code=400, detail="name is required")
    part = {
        "id": payload.get("id") or str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "name": payload.get("name"),
        "category": payload.get("category") or "Genel",
        "stock": int(payload.get("stock") or 0),
        "min_stock": int(payload.get("min_stock") or 0),
        "unit_price": float(payload.get("unit_price") or 0),
        "unit": payload.get("unit") or "adet",
        "location": payload.get("location") or "",
        "updated_at": datetime.now(UTC).isoformat(),
    }
    await db.maintenance_parts.update_one(
        {"tenant_id": current_user.tenant_id, "id": part["id"]},
        {"$set": part, "$setOnInsert": {"created_at": part["updated_at"]}},
        upsert=True,
    )
    return part


# rbac-allow: cache-rbac — maintenance tasks operasyonel cross-role
@router.get("/maintenance/tasks")
@cached(ttl=3, key_prefix="maintenance_tasks")  # shared by a burst of screens; desk staff must see the last sale
async def get_maintenance_tasks(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_module("housekeeping", "maintenance_field")),
):
    """Get all maintenance tasks"""
    try:
        tasks = await db.maintenance_tasks.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).to_list(1000)
        return tasks
    except Exception as e:
        logger.info(f"Maintenance tasks error: {str(e)}")


@router.post("/maintenance/assets")
async def create_maintenance_asset(
    data: MaintenanceAsset,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v98 DW
):
    asset = data.model_copy(
        update={
            "tenant_id": current_user.tenant_id,
            "id": str(uuid.uuid4()),
        }
    )
    await db.maintenance_assets.insert_one(asset.model_dump())
    return asset


@router.get("/maintenance/assets")
async def list_maintenance_assets(
    asset_type: str | None = None,
    room_id: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("maintenance_field")),
):
    query = {"tenant_id": current_user.tenant_id}
    if asset_type:
        query["asset_type"] = asset_type
    if room_id:
        query["room_id"] = room_id

    items = await db.maintenance_assets.find(query, {"_id": 0}).to_list(1000)
    return {"items": items, "count": len(items)}


@router.post("/maintenance/plans")
async def create_preventive_plan(
    data: PreventiveMaintenancePlan,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v101 DW
):
    if data.frequency_type not in {"days", "weeks", "months"} or data.frequency_value < 1:
        raise HTTPException(status_code=422, detail="MAINTENANCE_INVALID_FREQUENCY")
    if data.asset_id:
        asset = await db.maintenance_assets.find_one(
            {"tenant_id": current_user.tenant_id, "id": data.asset_id},
            {"_id": 0, "id": 1},
        )
        if not asset:
            raise HTTPException(status_code=400, detail="MAINTENANCE_ASSET_NOT_FOUND")

    plan = data.model_copy(
        update={
            "tenant_id": current_user.tenant_id,
            "id": str(uuid.uuid4()),
        }
    )
    await db.maintenance_plans.insert_one(plan.model_dump())
    return plan


@router.get("/maintenance/plans")
async def list_preventive_plans(
    asset_id: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("maintenance_field")),
):
    query = {"tenant_id": current_user.tenant_id}
    if asset_id:
        query["asset_id"] = asset_id

    items = await db.maintenance_plans.find(query, {"_id": 0}).to_list(1000)
    return {"items": items, "count": len(items)}


@router.post("/maintenance/plans/run-scheduler")
async def run_preventive_maintenance_scheduler(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v101 DW
):
    """Trigger preventive maintenance scheduler

    - Finds plans where next_due_date <= today and is_active
    - Creates maintenance work orders for due plans
    - Updates last_completed_date and next_due_date
    """
    tenant_id = current_user.tenant_id
    now = datetime.now(UTC)
    # New plans store BSON datetimes. Older scheduler runs wrote ISO strings.
    due_plans_cursor = db.maintenance_plans.find(
        {"tenant_id": tenant_id, "is_active": True, "$or": [
            {"next_due_date": {"$lte": now}},
            {"next_due_date": {"$lte": now.isoformat()}},
        ]},
        {"_id": 0},
    )

    created_orders = []
    skipped_count = 0

    async for plan in due_plans_cursor:
        asset = None
        if plan.get("asset_id"):
            asset = await db.maintenance_assets.find_one({"tenant_id": tenant_id, "id": plan["asset_id"]}, {"_id": 0})
            if not asset:
                skipped_count += 1
                continue

        due_date = plan["next_due_date"]
        try:
            due_datetime = datetime.fromisoformat(due_date) if isinstance(due_date, str) else due_date
            due_utc = due_datetime.replace(tzinfo=due_datetime.tzinfo or UTC).astimezone(UTC)
            frequency_days = {"days": 1, "weeks": 7, "months": 30}[plan["frequency_type"]]
            frequency_value = plan["frequency_value"]
            if due_utc > now:
                continue
            if frequency_value < 1:
                skipped_count += 1
                continue
            next_due = now + timedelta(days=frequency_days * frequency_value)
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
            skipped_count += 1
            continue

        order_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"maintenance:{tenant_id}:{plan['id']}:{due_utc.isoformat()}"))
        room_id = asset.get("room_id") if asset else None
        room_number = asset.get("room_number") if asset else None

        wo_data = MaintenanceWorkOrder(
            asset_id=plan.get("asset_id"),
            plan_id=plan.get("id"),
            room_id=room_id,
            room_number=room_number,
            issue_type=plan.get("default_issue_type", "other"),
            priority=plan.get("default_priority", "normal"),
            source="preventive_plan",
            description=plan.get("description") or f"Preventive maintenance for plan {plan.get('id')}",
        )
        wo_payload = wo_data.model_dump()
        wo_payload.update(
            {
                "id": order_id,
                "tenant_id": tenant_id,
                "reported_by_user_id": current_user.id,
                "reported_by_role": current_user.role,
                "created_at": now.isoformat(),
                "status": "open",
            }
        )

        # The same occurrence may be picked up by two requests or retried after
        # an interrupted schedule update. Use the occurrence as the Mongo key.
        order_scope = {"_id": order_id, "tenant_id": tenant_id}
        try:
            result = await db.maintenance_work_orders.update_one(
                order_scope, {"$setOnInsert": wo_payload}, upsert=True,
            )
        except DuplicateKeyError:
            if not await db.maintenance_work_orders.find_one(order_scope, {"_id": 1}):
                raise
        else:
            if result.upserted_id is not None:
                created_orders.append(wo_payload)

        await db.maintenance_plans.update_one(
            {"tenant_id": tenant_id, "id": plan["id"], "next_due_date": due_date},
            {
                "$set": {
                    "last_completed_date": now.isoformat(),
                    "next_due_date": next_due,
                }
            },
        )

    return {
        "created_count": len(created_orders),
        "skipped_count": skipped_count,
        "orders": created_orders,
    }


# 3. GET /api/corporate/rates - Contract rates
