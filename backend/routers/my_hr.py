"""What every employee may do about their own leave and advances.

The HR module itself stays with the HR team; this address resolves the
signed-in person's own staff record and never takes a staff id from the client.
Requests land in the HR lists and follow the same approval there.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.entitlements.enforcement import require_module
from core.security import get_current_user
from domains.hr import router as hr
from models.enums import UserRole
from models.schemas import User

router = APIRouter(prefix="/api/my-hr", tags=["my-hr"], dependencies=[Depends(require_module("hr"))])

_OUTSIDE_ROLES = {UserRole.GUEST.value, UserRole.AGENCY_ADMIN.value, UserRole.AGENCY_AGENT.value}
_ACTIVE = {"active": {"$ne": False}}


async def own_staff(current_user: User = Depends(get_current_user)) -> dict:
    role = str(getattr(current_user.role, "value", current_user.role))
    if not current_user.tenant_id or role in _OUTSIDE_ROLES:
        raise HTTPException(403, "Bu sayfa yalnız otel personeline açıktır")
    tenant = {"tenant_id": current_user.tenant_id}
    record = await hr.db.staff_members.find_one(
        {**tenant, **_ACTIVE, "$or": [{"id": current_user.id}, {"user_id": current_user.id}]}, {"_id": 0}
    )
    email = (current_user.email or "").strip().lower()
    if not record and email:
        matches = await hr.db.staff_members.find({**tenant, **_ACTIVE, "email": email}, {"_id": 0}).to_list(2)
        # Two records with one address: HR has to say which is theirs.
        record = matches[0] if len(matches) == 1 else None
    record = record or await hr._verify_staff_in_tenant(current_user.id, current_user.tenant_id)
    if not record:
        raise HTTPException(404, "Personel kaydınız bulunamadı. İnsan kaynaklarına bildirin.")
    return record


class MyLeaveIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    leave_type: Literal["annual", "sick", "maternity", "paternity", "unpaid", "bereavement", "excused"] = "annual"
    start_date: date
    end_date: date
    reason: str | None = Field(default=None, max_length=500)


class MyAdvanceIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    amount: float = Field(gt=0, le=10_000_000, allow_inf_nan=False)
    reason: str = Field(min_length=3, max_length=500)
    request_month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


@router.get("")
async def my_hr(current_user: User = Depends(get_current_user), staff: dict = Depends(own_staff)) -> dict:
    from core.tenant_currency import get_tenant_currency

    mine = {"tenant_id": current_user.tenant_id, "staff_id": staff["id"]}
    leaves = await hr.db.leave_requests.find(
        mine, {"_id": 0, "id": 1, "leave_type": 1, "start_date": 1, "end_date": 1, "total_days": 1, "chargeable_days": 1, "status": 1,
               "created_at": 1, "decision_note": 1},
    ).sort("created_at", -1).to_list(50)
    advances = await hr.db.hr_advances.find(
        mine, {"_id": 0, "id": 1, "amount": 1, "currency": 1, "reason": 1, "request_month": 1, "status": 1, "decision_note": 1, "created_at": 1},
    ).sort("created_at", -1).to_list(50)
    today = hr._today_local()
    shifts = await hr.db.shift_schedules.find(
        {**mine, "shift_date": {"$gte": today.isoformat()}, "status": {"$ne": "cancelled"}},
        {"_id": 0, "id": 1, "shift_date": 1, "start_time": 1, "end_time": 1, "status": 1},
    ).sort("shift_date", 1).to_list(14)
    currency, _symbol = await get_tenant_currency(current_user.tenant_id)
    return {
        "name": staff.get("name"), "department": staff.get("department"), "currency": currency,
        "balance": (await hr._leave_balance_view(current_user.tenant_id, staff, today.year))["annual"],
        "leaves": leaves, "advances": advances, "shifts": shifts,
    }


@router.post("/leave")
async def request_leave(body: MyLeaveIn, current_user: User = Depends(get_current_user), staff: dict = Depends(own_staff)) -> dict:
    return await hr.create_leave_request(
        hr.LeaveRequestPayload(staff_id=staff["id"], staff_name=staff.get("name"), leave_type=body.leave_type,
                               start_date=body.start_date.isoformat(), end_date=body.end_date.isoformat(), reason=body.reason),
        current_user,
    )


@router.post("/leave/{leave_id}/cancel")
async def withdraw_leave(leave_id: str, current_user: User = Depends(get_current_user), staff: dict = Depends(own_staff)) -> dict:
    """Only while nobody has decided; an approved leave is changed by HR."""
    mine = {"id": leave_id, "tenant_id": current_user.tenant_id, "staff_id": staff["id"]}
    result = await hr.db.leave_requests.update_one(
        {**mine, "status": "pending"},
        {"$set": {"status": "cancelled", "cancelled_at": datetime.now(UTC).isoformat(), "cancelled_by": current_user.id}},
    )
    if not result.modified_count:
        if not await hr.db.leave_requests.find_one(mine, {"_id": 1}):
            raise HTTPException(404, "İzin talebi bulunamadı")
        raise HTTPException(409, "Bu talep yanıtlanmış; değişiklik için insan kaynaklarına başvurun")
    return {"success": True}


@router.post("/advance")
async def request_advance(body: MyAdvanceIn, current_user: User = Depends(get_current_user), staff: dict = Depends(own_staff)) -> dict:
    from core.tenant_currency import get_tenant_currency

    currency, _symbol = await get_tenant_currency(current_user.tenant_id)
    return await hr.create_advance_request(
        hr.AdvanceRequestPayload(staff_id=staff["id"], amount=body.amount, currency=currency, reason=body.reason, request_month=body.request_month),
        current_user,
    )
