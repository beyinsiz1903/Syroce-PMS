"""Guest-linked SPA and fitness terms, freezes and auditable session use."""
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.booking_atomicity import with_resource_locks
from core.business_date_service import ensure_business_date_initialized
from core.guest_name_utils import canonical_guest_name
from core.security import get_current_user
from core.spa_mice_authz import require_catalog, require_spa_ops
from core.tenant_db import get_system_db
from models.schemas import User
from security.encrypted_lookup import decrypt_guest_doc, guest_pii_regex_or_conditions

router = APIRouter(prefix="/memberships")


class MembershipIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    guest_id: str = Field(min_length=1, max_length=128)
    activity: Literal["spa", "fitness"]
    start_date: date
    end_date: date
    price: Decimal = Field(ge=0, le=100000000, decimal_places=2)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    visit_limit: int | None = Field(default=None, ge=1, le=1000)
    renewed_from: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def duration(self):
        if not 0 <= (self.end_date - self.start_date).days <= 1827:
            raise ValueError("Üyelik dönemi bir gün ile beş yıl arasında olmalı")
        return self


class FreezeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    from_date: date
    to_date: date
    reason: str = Field(min_length=3, max_length=300)


class VisitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


def membership_view(row, day):
    start, end = date.fromisoformat(row["start_date"]), date.fromisoformat(row["end_date"])
    freezes = row.get("freezes") or []
    effective = end + timedelta(days=sum((date.fromisoformat(period["to"]) - date.fromisoformat(period["from"])).days + 1
                                         for period in freezes))
    if row.get("status") in {"cancelled", "inactive"}:
        status = "cancelled"
    elif day < start.isoformat():
        status = "scheduled"
    elif day > effective.isoformat():
        status = "expired"
    elif any(period["from"] <= day <= period["to"] for period in freezes):
        status = "frozen"
    else:
        status = "active"
    used = row.get("used_visits", 0)
    return {**row, "effective_end_date": effective.isoformat(), "operational_status": status,
            "remaining_visits": max(0, row["visit_limit"] - used) if row.get("visit_limit") is not None else None}


async def find_member(db, tenant, member_id, session=None):
    member = await db.pos_spa_memberships.find_one({"tenant_id": tenant, "id": member_id, "guest_id": {"$type": "string"}},
                                                  {"_id": 0}, session=session)
    if not member:
        raise HTTPException(404, "Misafir kartına bağlı üyelik bulunamadı")
    return member


@router.get("/guests")
async def lookup_guests(q: str = "", user: User = Depends(get_current_user)):
    require_spa_ops(user)
    text = q.strip()[:100]
    if len(text) < 2:
        return {"guests": []}
    names = ("name", "full_name", "first_name", "last_name")
    db = get_system_db()
    rows = await db.guests.find(
        {"tenant_id": user.tenant_id, "archived": {"$ne": True}, "status": {"$ne": "deleted"},
         "$or": [condition for field in names for condition in guest_pii_regex_or_conditions(field, text)]},
        {"_id": 0, "id": 1, **dict.fromkeys(names, 1)},
    ).limit(25).to_list(None)
    return {"guests": [{"id": row["id"], "name": canonical_guest_name(decrypt_guest_doc(row))}
                       for row in rows if row.get("id")]}


@router.get("")
async def list_memberships(user: User = Depends(get_current_user)):
    require_spa_ops(user)
    db = get_system_db()
    day = (await ensure_business_date_initialized(db, user.tenant_id))["business_date"]
    rows = await db.pos_spa_memberships.find({"tenant_id": user.tenant_id}, {"_id": 0}).sort("created_at", -1).limit(200).to_list(None)
    return {"business_date": day, "memberships": [
        membership_view(row, day) if row.get("guest_id") and row.get("activity") else {
            **row, "operational_status": "unlinked", "remaining_visits": None,
        } for row in rows
    ]}


@router.post("", status_code=201)
async def create_membership(body: MembershipIn, user: User = Depends(get_current_user)):
    require_catalog(user)
    db = get_system_db()
    tenant = user.tenant_id
    guest = await db.guests.find_one(
        {"tenant_id": tenant, "id": body.guest_id, "archived": {"$ne": True}, "status": {"$ne": "deleted"}},
        {"_id": 0, "name": 1, "full_name": 1, "first_name": 1, "last_name": 1},
    )
    if not guest:
        raise HTTPException(404, "Misafir kartı bulunamadı")
    name = canonical_guest_name(decrypt_guest_doc(guest))
    if not name:
        raise HTTPException(409, "Misafir kartındaki ad doğrulanamadı")
    now = datetime.now(UTC).isoformat()
    doc = {**body.model_dump(mode="json"), "price": float(body.price), "id": str(uuid4()), "tenant_id": tenant,
           "guest_name": name, "membership_type": body.activity, "status": "active", "used_visits": 0,
           "freezes": [], "created_at": now, "created_by": user.id}

    async def commit(session):
        if body.renewed_from:
            previous = await find_member(db, tenant, body.renewed_from, session)
            if previous["guest_id"] != body.guest_id or previous["activity"] != body.activity:
                raise HTTPException(409, "Yenileme aynı misafire ve üyelik türüne ait olmalı")
            view = membership_view(previous, doc["start_date"])
            if view["operational_status"] == "cancelled" or view["effective_end_date"] >= doc["start_date"]:
                raise HTTPException(409, "Yeni dönem önceki etkin dönemin bitişinden sonra başlamalı")
            if await db.pos_spa_memberships.find_one(
                {"tenant_id": tenant, "renewed_from": previous["id"], "status": {"$nin": ["cancelled", "inactive"]}},
                {"_id": 1}, session=session,
            ):
                raise HTTPException(409, "Bu üyelik dönemi zaten yenilendi")
        async for existing in db.pos_spa_memberships.find({
            "tenant_id": tenant, "guest_id": body.guest_id, "activity": body.activity,
            "status": {"$nin": ["cancelled", "inactive"]}, "start_date": {"$lte": doc["end_date"]},
        }, session=session):
            if membership_view(existing, doc["start_date"])["effective_end_date"] >= doc["start_date"]:
                raise HTTPException(409, "Bu misafirin aynı hizmet için çakışan üyelik dönemi var")
        await db.pos_spa_memberships.insert_one(dict(doc), session=session)
        return doc

    return await with_resource_locks(client=db.client, db=db, tenant_id=tenant, locks_collection="spa_locks",
                                     resources=[("member", body.guest_id)], callback=commit)


@router.post("/{member_id}/freeze")
async def freeze_membership(member_id: str, body: FreezeIn, user: User = Depends(get_current_user)):
    require_catalog(user)
    db = get_system_db()
    tenant = user.tenant_id
    day = (await ensure_business_date_initialized(db, tenant))["business_date"]
    if not 0 <= (body.to_date - body.from_date).days < 90 or body.from_date.isoformat() < day:
        raise HTTPException(422, "Dondurma etkin iş gününden başlamalı veya sonra olmalı ve en fazla 90 gün sürmeli")
    member = await find_member(db, tenant, member_id)

    async def commit(session):
        current = await find_member(db, tenant, member_id, session)
        view = membership_view(current, day)
        start, end = body.from_date.isoformat(), body.to_date.isoformat()
        if view["operational_status"] in {"expired", "cancelled"} or not current["start_date"] <= start <= view["effective_end_date"]:
            raise HTTPException(409, "Dondurma başlangıcı üyeliğin geçerli döneminde olmalı")
        freezes = current.get("freezes") or []
        if len(freezes) >= 24 or any(start <= row["to"] and end >= row["from"] for row in freezes):
            raise HTTPException(409, "Dondurma tarihleri çakışıyor veya dönem sınırı doldu")
        period = {"from": start, "to": end, "reason": body.reason, "actor": user.id}
        changed = membership_view({**current, "freezes": [*freezes, period]}, day)
        if await db.pos_spa_memberships.find_one({
            "tenant_id": tenant, "id": {"$ne": member_id}, "guest_id": current["guest_id"], "activity": current["activity"],
            "status": {"$nin": ["cancelled", "inactive"]}, "start_date": {"$gt": current["start_date"], "$lte": changed["effective_end_date"]},
        }, session=session):
            raise HTTPException(409, "Dondurma sonrası bitiş tarihi sonraki üyelikle çakışıyor")
        await db.pos_spa_memberships.update_one({"tenant_id": tenant, "id": member_id},
                                               {"$push": {"freezes": period}}, session=session)
        return changed

    return await with_resource_locks(client=db.client, db=db, tenant_id=tenant, locks_collection="spa_locks",
                                     resources=[("member", member["guest_id"])], callback=commit)


@router.get("/{member_id}/visits")
async def membership_visits(member_id: str, user: User = Depends(get_current_user)):
    require_spa_ops(user)
    db = get_system_db()
    await find_member(db, user.tenant_id, member_id)
    visits = await db.spa_membership_visits.find(
        {"tenant_id": user.tenant_id, "membership_id": member_id},
        {"_id": 0, "business_date": 1, "recorded_at": 1},
    ).sort("recorded_at", -1).limit(30).to_list(None)
    return {"visits": visits}


@router.post("/{member_id}/visit")
async def use_membership_visit(member_id: str, body: VisitIn, user: User = Depends(get_current_user)):
    require_spa_ops(user)
    db = get_system_db()
    tenant = user.tenant_id
    await ensure_business_date_initialized(db, tenant)
    member = await find_member(db, tenant, member_id)

    async def commit(session):
        key = f"{tenant}:{member_id}:{body.request_id}"
        prior = await db.spa_membership_visits.find_one({"tenant_id": tenant, "_id": key}, {"_id": 0}, session=session)
        if prior:
            return {**prior, "replayed": True}
        day = (await db.tenant_settings.find_one({"tenant_id": tenant}, {"business_date": 1}, session=session))["business_date"]
        await db.tenant_settings.update_one({"tenant_id": tenant, "business_date": day},
                                           {"$inc": {"membership_visit_revision": 1}}, session=session)
        current = await find_member(db, tenant, member_id, session)
        view = membership_view(current, day)
        if view["operational_status"] != "active" or view["remaining_visits"] == 0:
            raise HTTPException(409, "Üyelik bu iş gününde kullanılamaz veya seans hakkı doldu")
        visit = {"tenant_id": tenant, "membership_id": member_id, "guest_id": current["guest_id"],
                 "business_date": day, "activity": current["activity"], "recorded_by": user.id,
                 "recorded_at": datetime.now(UTC).isoformat()}
        await db.spa_membership_visits.insert_one({"_id": key, **visit}, session=session)
        await db.pos_spa_memberships.update_one({"tenant_id": tenant, "id": member_id},
                                               {"$inc": {"used_visits": 1}}, session=session)
        return {**visit, "replayed": False}

    return await with_resource_locks(client=db.client, db=db, tenant_id=tenant, locks_collection="spa_locks",
                                     resources=[("member", member["guest_id"])], callback=commit)
