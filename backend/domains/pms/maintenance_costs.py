"""Trace work-order costs and physical spare-part usage together."""
import hashlib
import json
import re
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator

from core.business_date_service import stamp_open_business_date
from shared_kernel.atomic_workflow import run_atomic
from shared_kernel.audit_helper import audit_log


class PartUsage(BaseModel):
    part_id: str = Field(..., min_length=1, max_length=128)
    quantity: int = Field(..., ge=1, le=10000)
    expected_unit_price: Decimal = Field(..., ge=0, le=1_000_000, decimal_places=2)


class WorkOrderCostIn(BaseModel):
    request_id: UUID
    currency: str = Field(..., pattern=r"^[A-Z]{3}$")
    reason: str = Field(..., min_length=5, max_length=500)
    parts: list[PartUsage] = Field(default_factory=list, max_length=20)
    labor_minutes: int = Field(0, ge=0, le=14400)
    hourly_rate: Decimal = Field(Decimal(0), ge=0, le=1_000_000, decimal_places=2)

    @model_validator(mode="after")
    def validate_cost(self):
        self.reason = self.reason.strip()
        if len(self.reason) < 5 or (not self.parts and not self.labor_minutes):
            raise ValueError("Parça veya işçilik miktarı ile işlem gerekçesini girin.")
        if bool(self.labor_minutes) != bool(self.hourly_rate):
            raise ValueError("İşçilik süresi ve saatlik maliyeti birlikte girin.")
        if len({line.part_id for line in self.parts}) != len(self.parts):
            raise ValueError("Her parçayı yalnız bir satırda girin.")
        return self


def _price(value):
    try:
        price = Decimal(str(value))
        if price.is_finite() and price >= 0 and price == price.quantize(Decimal(".01")):
            return price
    except (InvalidOperation, ValueError):
        pass
    raise HTTPException(409, {"code": "part_price", "message": "Parça fiyatı doğrulanamadı."})


async def _order(database, tenant_id, work_order_id):
    order = await database.maintenance_work_orders.find_one(
        {"tenant_id": tenant_id, "id": work_order_id}, {"_id": 0},
    )
    if not order:
        raise HTTPException(404, {"code": "missing_order", "message": "İş emri bulunamadı."})
    return order


async def _currency(database, tenant_id):
    settings = await database.hotel_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "currency": 1})
    code = str((settings or {}).get("currency") or "TRY").upper()
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise HTTPException(409, {"code": "currency", "message": "Tesisin para birimi doğrulanamadı."})
    return code


def _part_currency(part, base):
    return str(part.get("currency") or base).upper()


async def work_order_cost_details(database, tenant_id, work_order_id):
    order = await _order(database, tenant_id, work_order_id)
    scope = {"tenant_id": tenant_id}
    base = await _currency(database, tenant_id)
    parts = []
    async for part in database.maintenance_parts.find(
        {**scope, "stock": {"$gte": 1}, "active": {"$ne": False}},
        {"_id": 0, "id": 1, "name": 1, "stock": 1, "unit_price": 1, "currency": 1, "unit": 1},
    ).sort("name", 1):
        currency = _part_currency(part, base)
        if not re.fullmatch(r"[A-Z]{3}", currency):
            continue
        try:
            price = _price(part.get("unit_price"))
        except HTTPException:
            continue
        parts.append({**part, "unit_price": float(price), "currency": currency})
    entries = await database.maintenance_work_order_costs.find(
        {**scope, "work_order_id": work_order_id}, {"_id": 0, "request_hash": 0},
    ).sort("created_at", -1).to_list(100)
    return {"parts": parts, "base_currency": base, "entries": entries,
        "total_minor_by_currency": order.get("cost_total_minor_by_currency", {}),
        "can_record": order.get("status") in {"open", "in_progress", "completed"}}


async def record_work_order_cost(database, tenant_id, work_order_id, actor, payload):
    request_id = str(payload.request_id)
    fingerprint = hashlib.sha256(json.dumps(payload.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
    scope = {"tenant_id": tenant_id}
    await database.maintenance_work_order_costs.create_index(
        [("tenant_id", 1), ("work_order_id", 1), ("created_at", -1)], name="ix_maintenance_work_order_costs",
    )
    key = {"_id": f"maintenance-cost:{tenant_id}:{work_order_id}:{request_id}", **scope}

    async def commit(db):
        existing = await db.maintenance_work_order_costs.find_one(key, {"_id": 0})
        if existing:
            if existing.pop("request_hash") != fingerprint:
                raise HTTPException(409, {"code": "request_conflict", "message": "İşlem anahtarı farklı bir maliyet kaydı için kullanılmış."})
            return {"entry": existing, "replayed": True}
        order = await _order(db, tenant_id, work_order_id)
        if order.get("status") not in {"open", "in_progress", "completed"}:
            raise HTTPException(409, {"code": "order_status", "message": "Bu iş emrinin durumunda maliyet kaydedilemez."})
        base = await _currency(db, tenant_id)
        now = datetime.now(UTC).isoformat()
        entries, parts_minor = [], 0
        for item in sorted(payload.parts, key=lambda line: line.part_id):
            query = {**scope, "id": item.part_id, "active": {"$ne": False}}
            part = await db.maintenance_parts.find_one(query)
            if not part or not isinstance(part.get("stock"), int) or part["stock"] < item.quantity:
                raise HTTPException(409, {"code": "part_stock", "message": "Seçili parça veya stok miktarı artık uygun değil."})
            price = _price(part.get("unit_price"))
            if _part_currency(part, base) != payload.currency or price != item.expected_unit_price:
                raise HTTPException(409, {"code": "part_changed", "message": "Parça fiyatı veya para birimi değişti. Maliyet ekranını yenileyin."})
            before = part["stock"]
            updated = await db.maintenance_parts.update_one({**query, "stock": before},
                {"$inc": {"stock": -item.quantity}, "$set": {"updated_at": now}})
            if not updated.matched_count:
                raise HTTPException(409, {"code": "part_stock", "message": "Stok değişti. Maliyet ekranını yenileyin."})
            line_minor = int(price * item.quantity * 100)
            parts_minor += line_minor
            entries.append({"part_id": part["id"], "name": part.get("name"), "unit": part.get("unit") or "adet",
                "quantity": item.quantity, "unit_cost_minor": int(price * 100), "total_minor": line_minor,
                "stock_before": before, "stock_after": before - item.quantity})
        labor_minor = int((payload.hourly_rate * payload.labor_minutes * 100 / 60).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        entry = {**scope, "id": request_id, "work_order_id": work_order_id, "asset_id": order.get("asset_id"),
            "currency": payload.currency, "parts": entries, "parts_minor": parts_minor, "labor_minor": labor_minor,
            "labor_minutes": payload.labor_minutes, "hourly_rate_minor": int(payload.hourly_rate * 100),
            "total_minor": parts_minor + labor_minor, "reason": payload.reason, "recorded_by": actor, "created_at": now}
        await stamp_open_business_date(db, tenant_id, entry)
        result = await db.maintenance_work_orders.update_one(
            {**scope, "id": work_order_id, "status": order["status"]},
            {"$inc": {f"cost_total_minor_by_currency.{payload.currency}": entry["total_minor"]}},
        )
        if not result.matched_count:
            raise HTTPException(409, {"code": "order_status", "message": "İş emrinin durumu değişti."})
        await db.maintenance_work_order_costs.insert_one({**key, **entry, "request_hash": fingerprint})
        await audit_log(actor_id=actor, tenant_id=tenant_id, entity_type="maintenance_work_order", entity_id=work_order_id,
            action="maintenance_cost_recorded", metadata=entry, session=db.session, require_chain=True)
        return {"entry": entry, "replayed": False}

    return await run_atomic(database, database.client, tenant_id, ["maintenance_cost", work_order_id], commit)
