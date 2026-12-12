"""Version-to-version changes and acknowledged, in-app document distribution."""
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query

from core.booking_atomicity import with_resource_locks
from core.entitlements.enforcement import require_feature
from core.mice_operations import can_manage_operations
from core.security import get_current_user
from core.spa_mice_authz import require_mice_ops
from core.tenant_db import get_system_db
from models.schemas import User
from modules.pms_core.role_permission_service import require_op

router = APIRouter(dependencies=[Depends(require_feature("mice", "banquet_operations"))])


def snapshot_changes(before, after, path=""):
    """Compare saved commercial content, ignoring generation-time metadata."""
    ignored = {"document", "updated_at", "created_at", "signature", "signature_request"}
    if isinstance(before, dict) and isinstance(after, dict):
        return [change for key in sorted(set(before) | set(after)) if key not in ignored
                for change in snapshot_changes(before.get(key), after.get(key), f"{path}.{key}".strip('.'))]
    if isinstance(before, list) and isinstance(after, list):
        return [change for index in range(max(len(before), len(after)))
                for change in snapshot_changes(before[index] if index < len(before) else None, after[index] if index < len(after) else None, f"{path}[{index + 1}]")]
    return [] if before == after else [{"field": path, "before": before, "after": after}]


def operational_snapshot(snapshot):
    event = snapshot.get("event", {})
    return {
        "name": event.get("name"), "start_date": event.get("start_date"), "end_date": event.get("end_date"),
        "pax": event.get("expected_pax"), "timezone": event.get("timezone"),
        "agenda": [{k: row.get(k) for k in ("starts_at", "ends_at", "title", "kind", "location", "owner", "notes")}
                   for row in snapshot.get("agenda", [])],
        "resources": [{k: row.get(k) for k in ("name", "quantity", "unit", "type", "space_id", "space_name", "notes", "menu_snapshot")}
                      for row in snapshot.get("resources", [])],
        "spaces": [{k: row.get(k) for k in ("space_id", "space_name", "starts_at", "ends_at", "setup_style", "expected_pax", "setup_minutes", "teardown_minutes")}
                   for row in snapshot.get("spaces", [])],
    }


def published_document(event):
    release = event.get("operations_publication") or {}
    return next((doc for doc in event.get("document_history") or [] if doc["id"] == release.get("document_id")), None)


def is_current_document(event, document_id):
    release = event.get("operations_publication") or {}
    return bool(event.get("status") != "cancelled" and (
        event.get("active_document_id") == document_id
        or (release.get("document_id") == document_id and not release.get("stale"))
    ))


async def prepare_document_deliveries(db, event, doc, user, session, *, coordinated=False):
    deliveries = list(event.get("document_deliveries") or [])
    targets = {(task["department"], task["owner_user_id"]) for task in event.get("operations_tasks") or []
               if task.get("owner_user_id") and task["status"] != "cancelled"}
    if coordinated:
        staff = {person["id"] async for person in db.users.find(
            {"tenant_id": user.tenant_id, "id": {"$in": list({owner for _, owner in targets})},
             "is_active": {"$ne": False}, "role": {"$nin": ["guest", "agency_admin", "agency_agent"]}},
            {"_id": 0, "id": 1}, session=session)}
        targets = {(department, owner) for department, owner in targets if owner in staff}
        required = {"banquet"} | ({"kitchen"} if any(line.get("type") == "fb" and (line.get("quantity") or 0) > 0 for line in doc["snapshot"]["resources"]) else set())
        if required - {department for department, _ in targets}:
            raise HTTPException(422, "Operasyon görevlerinden aktif servis ve yiyecek-içecek varsa mutfak sorumlusu atayın")
    if not targets:
        raise HTTPException(422, "Önce departman görevlerine sorumlu personel hesabı atayın")
    now = datetime.now(UTC).isoformat()
    completed = {(row["department"], row["user_id"]) for row in deliveries if row["document_id"] == doc["id"]}
    for department, owner in sorted(targets - completed):
        delivery = {"id": str(uuid.uuid4()), "document_id": doc["id"], "department": department,
                    "user_id": owner, "sent_at": now, "sent_by": user.username, "acknowledged_at": None}
        deliveries.append(delivery)
        notice_id = f"mice-document:{delivery['id']}"
        await db.notifications.insert_one({"_id": notice_id, "id": notice_id, "tenant_id": user.tenant_id,
            "type": "mice_document", "title": f"Banket BEO v{doc['number']}: yeni belge",
            "message": "Değişiklik dökümünü inceleyip teslim aldığınızı onaylayın.", "target_roles": [],
            "target_user_ids": [owner], "event_id": event["id"], "document_id": doc["id"],
            "read": False, "created_at": now, "action_url": f"/app/mice?event_id={event['id']}"}, session=session)
    return deliveries


@router.get("/document-deliveries/{notification_id}")
async def recipient_document(notification_id: str, current_user: User = Depends(get_current_user)):
    db = get_system_db()
    notice = await db.notifications.find_one({
        "id": notification_id, "tenant_id": current_user.tenant_id,
        "type": "mice_document", "target_user_ids": current_user.id,
    })
    if not notice:
        raise HTTPException(404, "Teslim kaydı bulunamadı")
    event = await db.mice_events.find_one(
        {"id": notice["event_id"], "tenant_id": current_user.tenant_id},
        {"active_document_id": 1, "document_deliveries": 1, "document_history": 1, "operations_publication": 1, "status": 1},
    ) or {}
    doc_id = notice["document_id"]
    delivery = next((item for item in event.get("document_deliveries", [])
                     if item["document_id"] == doc_id and item["user_id"] == current_user.id
                     and notification_id == f"mice-document:{item['id']}"), None)
    history = event.get("document_history", [])
    document = next((item for item in history if item["id"] == doc_id), None)
    if not delivery or not document:
        raise HTTPException(404, "Teslim kaydı bulunamadı")

    previous = next((item for item in history if item["number"] == document["number"] - 1), None)
    current = operational_snapshot(document["snapshot"])
    return {
        "event_id": notice["event_id"], "document_id": doc_id, "number": document["number"],
        "department": delivery["department"], "reason": document.get("reason"),
        "current": is_current_document(event, doc_id), "acknowledged_at": delivery.get("acknowledged_at"),
        "order": current, "changes": snapshot_changes(operational_snapshot(previous["snapshot"]), current) if previous else [],
    }


@router.get("/events/{event_id}/document-changes")
async def document_changes(event_id: str, to_id: str = Query(...), from_id: str | None = None, current_user: User = Depends(get_current_user)):
    event = await get_system_db().mice_events.find_one({"tenant_id": current_user.tenant_id, "id": event_id}, {"_id": 0})
    history = (event or {}).get("document_history") or []
    target = next((d for d in history if d["id"] == to_id), None)
    previous = next((d for d in history if d["id"] == from_id), None) if from_id else next((d for d in history if target and d["number"] == target["number"] - 1), None)
    if not target or (from_id and not previous):
        raise HTTPException(404, "Belge sürümü bulunamadı")
    return {"from_number": previous["number"] if previous else None, "to_number": target["number"],
            "changes": snapshot_changes(previous["snapshot"] if previous else {}, target["snapshot"]),
            "document_id": to_id, "can_acknowledge": is_current_document(event, to_id) and any(d["document_id"] == to_id and d["user_id"] == current_user.id and not d.get("acknowledged_at") for d in event.get("document_deliveries") or []),
            "deliveries": [d for d in (event.get("document_deliveries") or []) if d["document_id"] == to_id and (can_manage_operations(current_user) or d["user_id"] == current_user.id)]}


@router.post("/events/{event_id}/documents/{document_id}/distribute")
async def distribute_document(event_id: str, document_id: str, current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_sales"))):
    require_mice_ops(current_user)
    db, tid = get_system_db(), current_user.tenant_id
    async def distribute(session):
        event = await db.mice_events.find_one({"tenant_id": tid, "id": event_id}, session=session)
        doc = next((d for d in (event or {}).get("document_history") or [] if d["id"] == document_id), None)
        if not doc:
            raise HTTPException(404, "Belge bulunamadı")
        if event.get("active_document_id") != document_id:
            raise HTTPException(409, "Yalnız güncel belge departmanlara dağıtılabilir")
        existing = await prepare_document_deliveries(db, event, doc, current_user, session)
        await db.mice_events.update_one({"tenant_id": tid, "id": event_id}, {"$set": {"document_deliveries": existing}}, session=session)
        return {"deliveries": [d for d in existing if d["document_id"] == document_id], "notice": "Uygulama içi bildirim oluşturuldu; e-posta gönderilmedi."}
    return await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection="mice_locks", resources=[("event", event_id)], callback=distribute)


@router.post("/events/{event_id}/documents/{document_id}/acknowledge")
async def acknowledge_document(event_id: str, document_id: str, current_user: User = Depends(get_current_user)):
    db, tid = get_system_db(), current_user.tenant_id
    async def accept(session):
        event = await db.mice_events.find_one({"tenant_id": tid, "id": event_id}, session=session)
        if not event or not is_current_document(event, document_id):
            raise HTTPException(409, "Belge güncel değil; son sürümü inceleyin")
        deliveries = event.get("document_deliveries") or []
        own = [d for d in deliveries if d["document_id"] == document_id and d["user_id"] == current_user.id]
        if not own:
            raise HTTPException(403, "Bu belge size dağıtılmamış")
        for row in own:
            row["acknowledged_at"] = row.get("acknowledged_at") or datetime.now(UTC).isoformat()
        await db.mice_events.update_one({"tenant_id": tid, "id": event_id}, {"$set": {"document_deliveries": deliveries}}, session=session)
        return {"ok": True}
    return await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection="mice_locks", resources=[("event", event_id)], callback=accept)
