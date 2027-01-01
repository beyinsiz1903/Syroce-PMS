"""Department supply requests ("malzeme talebi").

Any hotel department asks for what it needs here and follows its own
requests. They land in the same purchase-request list that management and
procurement approve and convert to orders (routers.procurement); prices,
suppliers and other departments' requests are not shown.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.audit import log_audit_event
from core.security import get_current_user
from core.tenant_db import get_system_db
from models.enums import UserRole
from models.schemas import User

router = APIRouter(prefix="/api/supply-requests", tags=["supply-requests"])

_OUTSIDE_ROLES = {UserRole.GUEST.value, UserRole.AGENCY_ADMIN.value, UserRole.AGENCY_AGENT.value}
_VISIBLE = {"_id": 0, "id": 1, "pr_no": 1, "department": 1, "status": 1, "status_reason": 1, "needed_by": 1, "notes": 1,
            "created_at": 1, "lines.item_name": 1, "lines.quantity": 1, "lines.unit": 1, "lines.notes": 1}


async def hotel_staff(current_user: User = Depends(get_current_user)) -> User:
    role = str(getattr(current_user.role, "value", current_user.role))
    if not current_user.tenant_id or role in _OUTSIDE_ROLES:
        raise HTTPException(403, "Malzeme talebi yalnız otel personeline açıktır")
    return current_user


class SupplyLine(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    item_name: str = Field(min_length=1, max_length=200)
    quantity: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)
    unit: str = Field(default="adet", min_length=1, max_length=20)
    notes: str | None = Field(default=None, max_length=300)


class SupplyRequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    department: str = Field(min_length=2, max_length=80)
    needed_by: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[SupplyLine] = Field(min_length=1, max_length=100)


@router.post("")
async def create_supply_request(body: SupplyRequestIn, current_user: User = Depends(hotel_staff)) -> dict:
    from routers.procurement import _ensure_indexes, _next_no

    await _ensure_indexes()
    db = get_system_db()
    tenant_id = current_user.tenant_id
    actor = current_user.username or current_user.name or current_user.id
    now = datetime.now(UTC).isoformat()
    payload = body.model_dump(mode="json")
    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "pr_no": await _next_no(tenant_id, "pr", "PR"),
        # Already handed over: waits for approval, not for a second step.
        "status": "submitted",
        "requester": current_user.name or actor,
        "department": payload["department"],
        "needed_by": payload["needed_by"],
        "notes": payload["notes"],
        "lines": [{**line, "sku": None, "inventory_item_id": None, "est_unit_cost": 0} for line in payload["lines"]],
        "lines_total": 0.0,
        "created_at": now,
        "created_by": actor,
        "created_by_id": current_user.id,
        "status_changed_at": now,
        "status_changed_by": actor,
    }
    await db.proc_purchase_requests.insert_one(dict(doc))
    await log_audit_event(
        tenant_id=tenant_id, user_id=actor, action="create", entity_type="proc_pr", entity_id=doc["id"],
        details=f"Malzeme talebi {doc['pr_no']} ({doc['department']})", before_value=None, after_value=doc, db=db,
    )
    return await db.proc_purchase_requests.find_one({"id": doc["id"], "tenant_id": tenant_id}, _VISIBLE)


@router.get("")
async def my_supply_requests(current_user: User = Depends(hotel_staff)) -> dict:
    items = await get_system_db().proc_purchase_requests.find(
        {"tenant_id": current_user.tenant_id, "created_by_id": current_user.id}, _VISIBLE,
    ).sort("created_at", -1).limit(200).to_list(200)
    return {"items": items, "count": len(items)}


@router.post("/{request_id}/cancel")
async def cancel_supply_request(request_id: str, current_user: User = Depends(hotel_staff)) -> dict:
    """The requester withdraws a request nobody has decided on yet."""
    db = get_system_db()
    actor = current_user.username or current_user.name or current_user.id
    owned = {"id": request_id, "tenant_id": current_user.tenant_id, "created_by_id": current_user.id}
    result = await db.proc_purchase_requests.update_one(
        {**owned, "status": "submitted"},
        {"$set": {"status": "cancelled", "status_reason": "Talep eden vazgeçti",
                  "status_changed_at": datetime.now(UTC).isoformat(), "status_changed_by": actor}},
    )
    after = await db.proc_purchase_requests.find_one(owned, _VISIBLE)
    if not after:
        raise HTTPException(404, "Talep bulunamadı")
    if not result.modified_count:
        raise HTTPException(409, "Bu talep artık geri çekilemez")
    await log_audit_event(
        tenant_id=current_user.tenant_id, user_id=actor, action="status:cancelled", entity_type="proc_pr",
        entity_id=request_id, details=f"Malzeme talebi {after['pr_no']} geri çekildi",
        before_value={"status": "submitted"}, after_value=after, db=db,
    )
    return after
