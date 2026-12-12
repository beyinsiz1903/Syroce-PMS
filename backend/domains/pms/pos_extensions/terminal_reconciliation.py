"""POS workstation registry and evidence-backed tender reconciliation."""

from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.database import db
from core.security import get_current_user
from domains.pms.pos_fnb.checkout_benefits import fingerprint
from domains.pms.pos_fnb.day_write_guard import prepare_day_lock, touch_day_lock
from models.schemas import User
from modules.pms_core.role_permission_service import require_module_role
from shared_kernel.atomic_workflow import run_atomic

router = APIRouter(prefix="/terminals", dependencies=[Depends(require_module_role("pos"))])
MANAGERS = {"admin", "super_admin", "supervisor", "fnb_manager", "finance"}


class TerminalIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    outlet_id: str = Field(min_length=1, max_length=128)
    label: str = Field(min_length=2, max_length=80)


class CountedTender(BaseModel):
    method: Literal["cash", "card"]
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    amount: Decimal = Field(ge=-100000000, le=100000000, decimal_places=2)
    opening_cash: Decimal = Field(default=Decimal(0), ge=0, le=100000000, decimal_places=2)


class ReconciliationIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    business_date: date
    snapshot: str = Field(min_length=64, max_length=64)
    statement_reference: str = Field(min_length=2, max_length=120)
    reason: str = Field(default="", max_length=400)
    counted: list[CountedTender] = Field(max_length=40)


def require_manager(user):
    if user.role not in MANAGERS:
        raise HTTPException(403, "Terminal mutabakatı için yönetici yetkisi gerekli")


async def terminal_for(database, tenant, terminal_id, outlet=None):
    where = {"tenant_id": tenant, "id": terminal_id, "active": {"$ne": False}}
    if outlet is not None:
        where["outlet_id"] = outlet
    terminal = await database.pos_terminals.find_one(where, {"_id": 0})
    if terminal is None:
        raise HTTPException(409, "Seçili satış noktasında etkin terminal bulunamadı")
    return terminal


@router.get("")
async def list_terminals(outlet_id: str, user: User = Depends(get_current_user)):
    rows = await db.pos_terminals.find(
        {"tenant_id": user.tenant_id, "outlet_id": outlet_id, "active": {"$ne": False}},
        {"_id": 0, "id": 1, "label": 1},
    ).sort("label", 1).limit(100).to_list(None)
    return {"terminals": rows}


@router.post("", status_code=201)
async def register_terminal(body: TerminalIn, user: User = Depends(get_current_user)):
    require_manager(user)
    outlet = await db.pos_outlets.find_one(
        {"tenant_id": user.tenant_id, "id": body.outlet_id, "status": {"$nin": ["inactive", "deleted"]}}, {"_id": 1},
    )
    if not outlet:
        raise HTTPException(404, "Satış noktası bulunamadı")
    key = fingerprint([user.tenant_id, body.outlet_id, body.label.casefold()])
    await db.pos_terminals.update_one({"_id": key, "tenant_id": user.tenant_id}, {"$setOnInsert": {
        "tenant_id": user.tenant_id, "id": str(uuid4()), **body.model_dump(),
        "active": True, "created_by": user.id, "created_at": datetime.now(UTC).isoformat(),
    }}, upsert=True)
    return await db.pos_terminals.find_one({"_id": key, "tenant_id": user.tenant_id}, {"_id": 0})


def as_money(value):
    amount = Decimal(str(value))
    if not amount.is_finite() or amount != amount.quantize(Decimal("0.01")):
        raise ValueError
    return amount


def transaction_tenders(row):
    """Use statement currency only when the checkout stored exact tender data."""
    method = row.get("payment_method")
    if method == "room_charge":
        return []
    base = row.get("currency")
    if not isinstance(base, str) or len(base) != 3 or row.get("terminal_tender_unverified"):
        return None
    parts = row.get("payment_breakdown") or [{"method": method, "amount": row.get("total_amount")}]
    quote = row.get("checkout_quote") or {}
    foreign = quote.get("currency_code")
    currency = base
    if foreign and foreign != base:
        if len(parts) != 1:
            return None
        currency = foreign
        parts = [{"method": parts[0]["method"], "amount": quote.get("amount_foreign")}]
    try:
        values = [(item["method"], currency, as_money(item["amount"])) for item in parts]
    except (KeyError, TypeError, AttributeError, InvalidOperation, ValueError):
        return None
    if any(kind not in {"cash", "card"} for kind, _, _ in values):
        return None
    return values


async def snapshot_for(database, tenant, terminal, business_date):
    scope = {"tenant_id": tenant, "outlet_id": terminal["outlet_id"], "transaction_date": business_date,
             "status": {"$in": ["completed", "closed", "refunded"]}}
    projection = {"_id": 0, "id": 1, "terminal_id": 1, "payment_method": 1, "payment_breakdown": 1,
                  "total_amount": 1, "currency": 1, "checkout_quote.currency_code": 1,
                  "checkout_quote.amount_foreign": 1, "terminal_tender_unverified": 1}
    expected = defaultdict(Decimal)
    evidence = []
    unassigned = 0
    unverified = 0
    async for row in database.pos_transactions.find(scope, projection).sort("id", 1):
        if not row.get("terminal_id") and row.get("payment_method") != "room_charge":
            unassigned += 1
        if row.get("terminal_id") != terminal["id"]:
            continue
        tenders = transaction_tenders(row)
        evidence.append(row)
        if tenders is None:
            unverified += 1
            continue
        for method, currency, amount in tenders:
            expected[(method, currency)] += amount
    return {"terminal": terminal["label"], "business_date": business_date,
            "expected": [{"method": kind, "currency": code, "amount": float(amount)}
                         for (kind, code), amount in sorted(expected.items())],
            "transaction_count": len(evidence), "unassigned_count": unassigned, "unverified_count": unverified,
            "snapshot": fingerprint([terminal["id"], business_date, evidence, unassigned])}


@router.get("/{terminal_id}/reconciliation")
async def get_reconciliation(terminal_id: str, business_date: date, user: User = Depends(get_current_user)):
    require_manager(user)
    terminal = await terminal_for(db, user.tenant_id, terminal_id)
    day = business_date.isoformat()
    preview = await snapshot_for(db, user.tenant_id, terminal, day)
    recent = await db.pos_terminal_reconciliations.find(
        {"tenant_id": user.tenant_id, "terminal_id": terminal_id, "business_date": day}, {"_id": 0},
    ).sort("recorded_at", -1).limit(10).to_list(None)
    return {**preview, "records": recent}


async def save_reconciliation(database, tenant, actor, terminal_id, body):
    day = body.business_date.isoformat()
    key = fingerprint([tenant, terminal_id, body.model_dump(mode="json")])

    await prepare_day_lock(database)

    async def record(scoped):
        previous = await scoped.pos_terminal_reconciliations.find_one({"tenant_id": tenant, "_id": key}, {"_id": 0})
        if previous:
            return previous
        await touch_day_lock(database, tenant, day, scoped.session)
        terminal = await terminal_for(scoped, tenant, terminal_id)
        current = await snapshot_for(scoped, tenant, terminal, day)
        if current["snapshot"] != body.snapshot:
            raise HTTPException(409, "Terminal hareketleri değişti. Önizlemeyi yenileyin")
        if current["unverified_count"]:
            raise HTTPException(409, "Para birimi veya ödeme bilgisi eksik terminal hareketlerini inceleyin")
        counted = {(row.method, row.currency): row.amount for row in body.counted}
        expected = {(row["method"], row["currency"]): as_money(row["amount"]) for row in current["expected"]}
        if not counted or len(counted) != len(body.counted) or not expected.keys() <= counted.keys():
            raise HTTPException(422, "Her beklenen ödeme türü ve para birimi için bir sayım girin")
        lines = []
        for row in body.counted:
            if row.method == "card" and row.opening_cash:
                raise HTTPException(422, "Başlangıç nakdi yalnızca nakit sayımına eklenebilir")
            expected_total = expected.get((row.method, row.currency), Decimal(0)) + row.opening_cash
            lines.append({"method": row.method, "currency": row.currency, "opening_cash": float(row.opening_cash),
                          "expected": float(expected_total), "counted": float(row.amount),
                          "difference": float(row.amount - expected_total)})
        lines.sort(key=lambda row: (row["method"], row["currency"]))
        if (any(row["difference"] for row in lines) or current["unassigned_count"]) and len(body.reason) < 3:
            raise HTTPException(422, "Fark veya terminali bilinmeyen işlemler için açıklama girin")
        doc = {**current, "id": key, "terminal_id": terminal_id, "tenant_id": tenant, "outlet_id": terminal["outlet_id"],
               "statement_reference": body.statement_reference, "reason": body.reason, "lines": lines,
               "recorded_by": actor, "recorded_at": datetime.now(UTC).isoformat()}
        await scoped.pos_terminal_reconciliations.insert_one({"_id": key, **doc})
        return doc

    return await run_atomic(database, database.client, tenant, f"terminal-reconciliation:{terminal_id}:{day}", record)


@router.post("/{terminal_id}/reconciliation", status_code=201)
async def record_reconciliation(terminal_id: str, body: ReconciliationIn, user: User = Depends(get_current_user)):
    require_manager(user)
    return await save_reconciliation(db, user.tenant_id, user.id, terminal_id, body)
