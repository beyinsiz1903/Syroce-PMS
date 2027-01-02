"""Folio Routing Instructions — oda/ekstra ücretlerini farklı folio'ya
veya master/şirket hesabına yönlendirme kuralları (Opera "routing").
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.security import get_current_user
from core.tenant_db import get_system_db
from models.schemas import User
from modules.pms_core.role_permission_service import require_op

router = APIRouter(prefix="/api/folio-routing", tags=["PMS / Folio Routing"])


class RoutingInstructionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source_folio_id: str = Field(min_length=1, max_length=100)
    dest_folio_id: str = Field(min_length=1, max_length=100)
    charge_codes: list[str] = Field(default_factory=list, max_length=50)
    from_date: date | None = None
    to_date: date | None = None
    note: str | None = Field(default=None, max_length=500)
    apply_to_future: bool = False
    limit_amount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    limit_period: Literal["day", "stay"] | None = None

    @model_validator(mode="after")
    def valid_range(self):
        if self.source_folio_id == self.dest_folio_id or (self.from_date and self.to_date and self.from_date > self.to_date):
            raise ValueError("Kaynak/hedef veya tarih aralığı geçersiz")
        if (self.limit_amount is None) != (self.limit_period is None) or self.limit_amount is not None and not self.apply_to_future:
            raise ValueError("Limit tutarı ve dönemi yalnız otomatik yönlendirme için birlikte seçilebilir")
        self.charge_codes = sorted({code.upper() for code in self.charge_codes if code})
        return self


class RoutingInstruction(RoutingInstructionCreate):
    # Storage adds posting_revision after the first automatic charge. Internal
    # concurrency metadata is not an API field and must not break readback.
    # Keep the CREATE request strict; only the response ignores storage extras.
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: str
    tenant_id: str
    created_by: str
    created_at: str
    active: bool = True
    source_label: str | None = None
    dest_label: str | None = None


_INDEXES_INITIALIZED = False


async def _ensure_indexes() -> None:
    global _INDEXES_INITIALIZED
    if _INDEXES_INITIALIZED:
        return
    db = get_system_db()
    try:
        await db.folio_routing.create_index(
            [("tenant_id", 1), ("source_folio_id", 1), ("active", 1)],
            name="folio_routing_src",
        )
        await db.folio_routing.create_index([("tenant_id", 1), ("dest_folio_id", 1)], name="folio_routing_dest")
        _INDEXES_INITIALIZED = True
    except Exception:
        # Index oluşturulamazsa flag set edilmez → bir sonraki çağrıda yeniden denenir.
        pass


@router.get("", response_model=list[RoutingInstruction])
async def list_routing(
    folio_id: str | None = None,
    user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_folio")),
):
    await _ensure_indexes()
    db = get_system_db()
    q: dict[str, Any] = {"tenant_id": user.tenant_id, "active": True}
    if folio_id:
        q["$or"] = [{"source_folio_id": folio_id}, {"dest_folio_id": folio_id}]
    docs = await db.folio_routing.find(q).sort("created_at", -1).to_list(500)
    ids = {d[key] for d in docs for key in ("source_folio_id", "dest_folio_id")}
    numbers = {row["id"]: row.get("folio_number") async for row in db.folios.find(
        {"tenant_id": user.tenant_id, "id": {"$in": list(ids)}}, {"_id": 0, "id": 1, "folio_number": 1})} if ids else {}
    for d in docs:
        d.pop("_id", None)
        d.update(source_label=numbers.get(d["source_folio_id"]), dest_label=numbers.get(d["dest_folio_id"]))
    return docs


async def _find_folio(db, tenant_id: str, value: str) -> dict | None:
    """People know the printed folio number; other screens send the record id."""
    for key in ("_id", "id", "folio_number"):
        if folio := await db.folios.find_one({key: value, "tenant_id": tenant_id}):
            return folio
    return None


@router.post("", response_model=RoutingInstruction, status_code=201)
async def create_routing(body: RoutingInstructionCreate, user: User = Depends(get_current_user),
                         _perm=Depends(require_op("transfer_folio"))):
    await _ensure_indexes()
    db = get_system_db()
    src = await _find_folio(db, user.tenant_id, body.source_folio_id)
    dst = await _find_folio(db, user.tenant_id, body.dest_folio_id)
    if not src or not dst:
        raise HTTPException(404, f"{'Kaynak' if not src else 'Hedef'} folyo bulunamadı. Folyo numarasını kontrol edin.")
    body.source_folio_id, body.dest_folio_id = src.get("id") or body.source_folio_id, dst.get("id") or body.dest_folio_id
    if body.source_folio_id == body.dest_folio_id:
        raise HTTPException(400, "Kaynak ve hedef folyo aynı olamaz")
    if src.get("status") != "open" or dst.get("status") != "open":
        raise HTTPException(409, "Yalnız açık folyolar arasında kural oluşturulabilir")
    if not src.get("booking_id") or src.get("booking_id") != dst.get("booking_id"):
        raise HTTPException(409, "Bu akış yalnız aynı rezervasyonun folyoları içindir; grup/oda aktarımı ayrı işlem gerektirir")
    from modules.pms_core.enterprise_billing import currency

    booking = await db.bookings.find_one({"tenant_id": user.tenant_id, "id": src["booking_id"]}, {"currency": 1})
    if not booking or currency(src.get("currency") or booking.get("currency")) != currency(dst.get("currency") or booking.get("currency")):
        raise HTTPException(409, "Folyo para birimleri aynı olmalı")
    if body.limit_amount is not None and (not src.get("currency") or not dst.get("currency")):
        raise HTTPException(409, "Limit için iki folyonun da para birimi kayıtlı olmalı")
    if body.apply_to_future:
        existing = await db.folio_routing.find({"tenant_id": user.tenant_id,
            "source_folio_id": body.source_folio_id, "active": True, "apply_to_future": True}).to_list(501)
        start, end = body.from_date.isoformat() if body.from_date else "0001-01-01", body.to_date.isoformat() if body.to_date else "9999-12-31"
        for rule in existing:
            codes_overlap = not body.charge_codes or not rule.get("charge_codes") or bool(set(body.charge_codes).intersection(rule["charge_codes"]))
            if codes_overlap and start <= (rule.get("to_date") or "9999-12-31") and end >= (rule.get("from_date") or "0001-01-01"):
                raise HTTPException(409, "Aynı masraf ve iş gününde otomatik yönlendirme kuralı zaten var")
    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": user.tenant_id,
        "created_by": user.email,
        "created_at": datetime.now(UTC).isoformat(),
        "active": True,
        **body.model_dump(mode="json"),
    }
    await db.folio_routing.insert_one(doc)
    doc.pop("_id", None)
    return doc


async def _template_account(db, user, folio_id):
    from domains.pms.folio_window_router import PayorPatch, _validate_payor
    from modules.pms_core.report_money import currency_code

    target = await db.folios.find_one(
        {"tenant_id": user.tenant_id, "id": folio_id, "status": "open"}, {"_id": 0},
    )
    if not target or target.get("payor_type") not in {"company", "agency"} or not target.get("currency"):
        raise HTTPException(422, "Şablon için para birimi kayıtlı açık bir şirket veya acente folyosu seçin")
    payor = PayorPatch(payor_type=target["payor_type"], payor_id=target.get("payor_id"), cari_account_id=target.get("cari_account_id"))
    account = await _validate_payor(payor, user.tenant_id)
    key = json.dumps([user.tenant_id, payor.payor_type, account.get("cari_account_id") or payor.payor_id, currency_code(target["currency"])])
    return hashlib.sha256(key.encode()).hexdigest()


@router.get("/template/{folio_id}")
async def get_routing_template(
    folio_id: str,
    user: User = Depends(get_current_user),
    _perm=Depends(require_op("transfer_folio")),
):
    db = get_system_db()
    key = await _template_account(db, user, folio_id)
    return {"template": await db.folio_routing_templates.find_one(
        {"_id": key, "tenant_id": user.tenant_id},
        {"_id": 0, "charge_codes": 1, "limit_amount": 1, "limit_period": 1},
    )}


@router.put("/template/{folio_id}")
async def put_routing_template(
    folio_id: str,
    body: RoutingInstructionCreate,
    user: User = Depends(get_current_user),
    _perm=Depends(require_op("transfer_folio")),
):
    if body.dest_folio_id != folio_id or not body.apply_to_future:
        raise HTTPException(422, "Şablon için hedef folyo ve otomatik yönlendirme seçilmeli")
    db = get_system_db()
    source = await db.folios.find_one({"tenant_id": user.tenant_id, "id": body.source_folio_id, "status": "open"})
    target = await db.folios.find_one({"tenant_id": user.tenant_id, "id": folio_id, "status": "open"})
    from modules.pms_core.report_money import currency_code

    if not source or not target or not source.get("booking_id") or source["booking_id"] != target.get("booking_id"):
        raise HTTPException(409, "Şablon için aynı rezervasyonun açık folyolarını seçin")
    if not source.get("currency") or currency_code(source["currency"]) != currency_code(target.get("currency")):
        raise HTTPException(409, "Şablon için folyo para birimleri aynı olmalı")
    key = await _template_account(db, user, folio_id)
    template = body.model_dump(mode="json", include={"charge_codes", "limit_amount", "limit_period"})
    await db.folio_routing_templates.update_one(
        {"_id": key, "tenant_id": user.tenant_id},
        {"$set": {**template, "updated_by": user.id, "updated_at": datetime.now(UTC).isoformat()}}, upsert=True,
    )
    return {"template": template}


@router.delete("/{routing_id}", status_code=204)
async def delete_routing(routing_id: str, user: User = Depends(get_current_user),
                         _perm=Depends(require_op("transfer_folio"))):
    db = get_system_db()
    res = await db.folio_routing.update_one(
        {"id": routing_id, "tenant_id": user.tenant_id},
        {"$set": {"active": False, "deleted_at": datetime.now(UTC).isoformat()}},
    )
    if res.matched_count == 0:
        raise HTTPException(404, "Routing kuralı bulunamadı")
    return None


async def _plan_posted_routing(db, tenant_id, folio_id, session=None):
    from modules.pms_core.report_money import money

    rules = await db.folio_routing.find({"tenant_id": tenant_id, "source_folio_id": folio_id, "active": True}, session=session).to_list(None)
    if not rules:
        return [], {}
    charges = await db.folio_charges.find({"tenant_id": tenant_id, "folio_id": folio_id, "voided": {"$ne": True}}, {"_id": 0}, session=session).to_list(None)
    groups = {}
    for charge in charges:
        if not charge.get("id") or money(charge.get("total", charge.get("amount", 0))) <= 0 or charge.get("charge_category") == "split_adjustment":
            continue
        codes = {str(charge.get(key) or "").upper() for key in ["charge_code", "charge_category", "category"]} - {""}
        candidates = [
            rule for rule in rules if rule.get("limit_amount") is None
            and (not rule.get("charge_codes") or codes.intersection(code.upper() for code in rule["charge_codes"]))
        ]
        if not candidates:
            continue
        day = str(charge.get("business_date") or charge.get("night_audit_date") or "")[:10]
        try:
            date.fromisoformat(day)
        except ValueError:
            raise HTTPException(409, "Masrafın muhasebe günü eksik; tarih tahminiyle yönlendirme yapılamaz") from None
        matched = [rule for rule in candidates if (not rule.get("from_date") or day >= rule["from_date"])
                   and (not rule.get("to_date") or day <= rule["to_date"])]
        if len(matched) > 1:
            raise HTTPException(409, "Aynı masraf birden fazla kurala uyuyor; çakışan kuralları düzeltin")
        if matched:
            groups.setdefault(matched[0]["id"], []).append(charge)
    return rules, groups


def _routing_plan_token(rules, groups):
    from modules.pms_core.report_money import money

    facts = [
        (rule["id"], rule["dest_folio_id"], sorted(
            (row["id"], str(money(row.get("total", row.get("amount", 0)))), row.get("currency"), str(row.get("business_date") or row.get("night_audit_date") or ""))
            for row in groups.get(rule["id"], [])
        ))
        for rule in rules
    ]
    return hashlib.sha256(json.dumps(sorted(facts), separators=(",", ":")).encode()).hexdigest()


@router.get("/preview/{folio_id}")
async def preview_posted_routing(folio_id: str, user: User = Depends(get_current_user),
                                 _perm=Depends(require_op("transfer_folio"))):
    from modules.pms_core.report_money import currency_code, money

    db = get_system_db()
    scope = {"tenant_id": user.tenant_id}
    source = await db.folios.find_one({**scope, "id": folio_id, "status": "open"}, {"_id": 0})
    if not source or not source.get("booking_id"):
        raise HTTPException(404, "Açık kaynak folyo bulunamadı")
    rules, groups = await _plan_posted_routing(db, user.tenant_id, folio_id)
    target_ids = {rule["dest_folio_id"] for rule in rules if groups.get(rule["id"])}
    targets = {row["id"]: row async for row in db.folios.find({**scope, "id": {"$in": list(target_ids)}}, {"_id": 0})}
    booking = await db.bookings.find_one({**scope, "id": source["booking_id"]}, {"currency": 1})
    if not booking:
        raise HTTPException(409, "Kaynak folyonun rezervasyonu bulunamadı")
    code = currency_code(source.get("currency") or booking.get("currency"))
    movements = []
    for rule in rules:
        selected = groups.get(rule["id"], [])
        if not selected:
            continue
        target = targets.get(rule["dest_folio_id"])
        if not target or target.get("status") != "open" or target.get("booking_id") != source["booking_id"]:
            raise HTTPException(409, "Yönlendirme hedefi değişti. Açık folyoya bağlı kuralları kontrol edin.")
        if len(selected) > 200:
            raise HTTPException(409, "Tek uygulamada en fazla 200 kalem taşınabilir. Kalemleri tarih aralıklarıyla ayırın.")
        if code != currency_code(target.get("currency") or booking.get("currency")) or any(
            currency_code(row.get("currency"), code) != code for row in selected
        ):
            raise HTTPException(409, "Masraf ve hedef folyonun para birimleri uyuşmuyor")
        movements.append({
            "rule_id": rule["id"], "dest_folio_id": target["id"], "folio_number": target.get("folio_number"),
            "payor_type": target.get("payor_type") or target.get("folio_type"),
            "currency": code, "count": len(selected),
            "amount": float(sum(money(row.get("total", row.get("amount", 0))) for row in selected)),
        })
    return {"movements": movements, "plan_token": _routing_plan_token(rules, groups)}


@router.post("/apply/{folio_id}")
async def apply_routing(folio_id: str, user: User = Depends(get_current_user),
                        _perm=Depends(require_op("transfer_folio")), expected_plan: str | None = None):
    """Actually move posted original items; never report a marker as a move.

    This legacy endpoint remains MANUAL. Automatic future-night/POS routing is
    not claimed by storing a rule. Overlaps or closed destinations fail closed.
    """
    from core.booking_atomicity import is_replica_set_unavailable, with_resource_locks
    from core.database import client
    from modules.pms_core.folio_allocation import FolioAllocationRequest, allocate_posted_debt
    from modules.pms_core.report_money import money

    db = get_system_db()
    source = await db.folios.find_one({"tenant_id": user.tenant_id, "id": folio_id})
    if not source or not source.get("booking_id"):
        raise HTTPException(404, "Kaynak folyo bulunamadı")

    async def commit(session):
        rules, groups = await _plan_posted_routing(db, user.tenant_id, folio_id, session)
        if expected_plan is not None and _routing_plan_token(rules, groups) != expected_plan:
            raise HTTPException(409, "Önizlemeden sonra masraflar veya kurallar değişti. Planı yeniden önizleyin.")
        moved = 0
        for rule in rules:
            selected = groups.get(rule["id"], [])
            if not selected:
                continue
            if len(selected) > 200:
                raise HTTPException(409, "Tek uygulamada en fazla 200 kalem taşınabilir; kalemleri tarih aralıklarıyla ayırın")
            ids = sorted(row["id"] for row in selected)
            total = sum(money(row.get("total", row.get("amount", 0))) for row in selected)
            key = uuid.uuid5(uuid.NAMESPACE_URL, f"routing:{user.tenant_id}:{rule['id']}:{','.join(ids)}:{total}")
            body = FolioAllocationRequest(request_id=key, booking_id=source["booking_id"], source_folio_id=folio_id,
                target_folio_id=rule["dest_folio_id"], mode="items", charge_ids=ids, expected_amount=total,
                reason=f"Yönlendirme kuralı {rule['id']}")
            await allocate_posted_debt(db, user.tenant_id, user.id, body, session=session)
            moved += len(ids)
        return {"moved": moved, "rules": len(rules), "execution": "manual_posted_items"}

    try:
        result = await with_resource_locks(client=client, db=db, tenant_id=user.tenant_id,
            locks_collection="reservation_financial_locks", resources=[("booking", source["booking_id"])], callback=commit)
    except Exception as exc:
        if is_replica_set_unavailable(exc):
            raise HTTPException(503, "Yönlendirme için transaction desteği gerekli") from exc
        raise
    from core.report_cache import invalidate_financial_report_caches

    invalidate_financial_report_caches(user.tenant_id)
    return result
