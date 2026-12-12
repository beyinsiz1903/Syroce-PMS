"""Post ingredient waste and batch production into the hotel stock ledger."""

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.department_folio import open_posting_day
from domains.pms.pos_fnb.checkout_benefits import fingerprint
from shared_kernel.atomic_workflow import run_atomic

Quantity = Annotated[Decimal, Field(gt=0, le=1000000, decimal_places=4)]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]
COST = Decimal(".0001")
UNIT_COST = Decimal(".000001")
UNIT_MAP = {
    "kg": ("mass", 1000), "g": ("mass", 1), "gr": ("mass", 1),
    "l": ("volume", 1000), "lt": ("volume", 1000), "liter": ("volume", 1000), "ml": ("volume", 1),
    "adet": ("piece", 1), "porsiyon": ("piece", 1), "portion": ("piece", 1), "each": ("piece", 1),
    "piece": ("piece", 1), "pcs": ("piece", 1), "unit": ("piece", 1),
}


class StockIntent(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["waste", "production"]
    outlet_id: Identifier
    reason: str = Field(min_length=3, max_length=400)
    item_id: Identifier  # wasted item or finished stock item
    quantity: Quantity   # wasted units or usable finished portions
    recipe_id: Identifier | None = None
    batches: int | None = Field(default=None, ge=1, le=100)
    actual_inputs: dict[Identifier, Quantity] | None = Field(default=None, max_length=200)


class StockCommit(StockIntent):
    request_id: UUID
    snapshot: str = Field(min_length=64, max_length=64)


def numeric(value):
    try:
        number = Decimal(str(value))
        if number.is_finite() and 0 <= number <= 1000000000:
            return number
    except (InvalidOperation, ValueError):
        pass
    raise HTTPException(409, "Stok miktarı veya birim maliyeti doğrulanamadı")


def rounded(value, precision=COST):
    return value.quantize(precision, rounding=ROUND_HALF_UP)


def unit_code(value):
    return str(value or "").strip().casefold().replace("ı", "i")


def in_stock_units(quantity, recipe_unit, stock_unit):
    stock_code = unit_code(stock_unit)
    recipe_code = unit_code(recipe_unit) or stock_code
    if stock_code and recipe_code == stock_code:
        return quantity
    source = UNIT_MAP.get(recipe_code)
    target = UNIT_MAP.get(stock_code)
    if not source or not target or source[0] != target[0]:
        raise HTTPException(422, "Reçete birimi stok birimine çevrilemiyor")
    return quantity * source[1] / target[1]


async def stock_item(database, tenant, item_id, outlet):
    row = await database.inventory_items.find_one({"tenant_id": tenant, "id": item_id}, {"_id": 0})
    if not row or row.get("is_active") is False:
        raise HTTPException(404, "Etkin stok kartı bulunamadı")
    if row.get("property_id") and row["property_id"] != outlet.get("property_id"):
        raise HTTPException(409, "Stok kartı seçili satış noktasının tesisine ait değil")
    if not row.get("unit"):
        raise HTTPException(409, "Stok kartında birim tanımlanmalıdır")
    row["quantity"] = numeric(row.get("quantity"))
    return row


def issue_line(row, quantity, expected):
    if quantity > row["quantity"]:
        raise HTTPException(409, f"{row.get('name') or row['id']} için stok yetersiz")
    unit_value = numeric(row.get("unit_cost"))
    return {"item_id": row["id"], "name": row.get("name") or row["id"], "unit": row["unit"],
            "quantity": float(quantity), "expected_quantity": float(expected), "before": float(row["quantity"]),
            "unit_cost": float(unit_value), "cost": float(rounded(quantity * unit_value)),
            "expected_cost": float(rounded(expected * unit_value))}


async def build_stock_plan(database, tenant, intent, day):
    outlet = await database.pos_outlets.find_one({"tenant_id": tenant, "id": intent.outlet_id,
                                                 "status": {"$nin": ["inactive", "deleted"]}})
    if not outlet:
        raise HTTPException(404, "Etkin satış noktası bulunamadı")
    settings = await database.hotel_settings.find_one({"tenant_id": tenant}, {"currency": 1}) or {}
    currency = settings.get("currency")
    if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha():
        raise HTTPException(409, "Stok maliyeti için tesis para birimi tanımlanmalıdır")
    item = await stock_item(database, tenant, intent.item_id, outlet)
    output = None
    if intent.kind == "waste":
        if intent.recipe_id or intent.batches or intent.actual_inputs is not None:
            raise HTTPException(422, "Fire kaydına üretim alanları girilemez")
        lines = [issue_line(item, intent.quantity, Decimal(0))]
    else:
        recipe = await database.fnb_recipes.find_one({"tenant_id": tenant, "id": intent.recipe_id}, {"_id": 0})
        if not recipe or not recipe.get("ingredients") or not intent.batches:
            raise HTTPException(422, "Etkin bir reçete ve üretim parti sayısı seçin")
        if UNIT_MAP.get(unit_code(item["unit"]), ("",))[0] != "piece" or intent.quantity % 1:
            raise HTTPException(422, "Üretim çıktısı adet veya porsiyon biriminde tam sayı olmalıdır")
        materials = {}
        expected = {}
        for input_row in recipe["ingredients"]:
            iid = input_row.get("inventory_item_id")
            if iid == item["id"]:
                raise HTTPException(422, "Üretim çıktısı kendi reçetesinde hammadde olamaz")
            if iid not in materials:
                materials[iid] = await stock_item(database, tenant, iid, outlet)
            quantity = in_stock_units(numeric(input_row.get("quantity")), input_row.get("unit"), materials[iid]["unit"])
            expected[iid] = expected.get(iid, Decimal(0)) + quantity * intent.batches
        if intent.actual_inputs is not None and intent.actual_inputs.keys() != expected.keys():
            raise HTTPException(422, "Fiilî miktarları reçetedeki bütün hammaddeler için girin")
        lines = []
        for iid, quantity in sorted(expected.items()):
            planned = rounded(quantity)
            actual = intent.actual_inputs[iid] if intent.actual_inputs is not None else planned
            if actual <= 0:
                raise HTTPException(422, "Reçetedeki hammadde miktarı stok hassasiyetinde sıfır olamaz")
            lines.append(issue_line(materials[iid], actual, planned))
        planned_yield = numeric(recipe.get("yield_portions")) * intent.batches
        if planned_yield <= 0:
            raise HTTPException(409, "Reçetenin standart porsiyon sayısı doğrulanamadı")
        total = sum(Decimal(str(row["cost"])) for row in lines)
        prior_value = numeric(item.get("unit_cost")) if item["quantity"] else Decimal(0)
        weighted = (item["quantity"] * prior_value + total) / (item["quantity"] + intent.quantity)
        output = {"item_id": item["id"], "name": item.get("name") or item["id"],
                  "unit": item["unit"], "quantity": float(intent.quantity), "before": float(item["quantity"]),
                  "planned_portions": int(planned_yield), "yield_difference": int(intent.quantity - planned_yield),
                  "unit_cost": float(rounded(total / intent.quantity, UNIT_COST)),
                  "previous_unit_cost": float(prior_value), "weighted_stock_cost": float(rounded(weighted, UNIT_COST))}
    plan = {"kind": intent.kind, "business_date": day, "outlet_id": intent.outlet_id, "currency": currency.upper(),
            "inputs": lines, "output": output, "cost": float(rounded(sum(Decimal(str(line["cost"])) for line in lines))),
            "expected_cost": float(rounded(sum(Decimal(str(line["expected_cost"])) for line in lines)))}
    plan["snapshot"] = fingerprint([intent.model_dump(mode="json", include=set(StockIntent.model_fields)), plan])
    return plan


async def commit_stock_plan(database, tenant, actor, intent):
    key = fingerprint([tenant, "fnb-kitchen-stock", str(intent.request_id)])
    intent_hash = fingerprint(intent.model_dump(mode="json"))

    async def commit(scoped):
        previous = await scoped.fnb_stock_operations.find_one({"tenant_id": tenant, "_id": key}, {"_id": 0})
        if previous:
            if previous["intent_hash"] != intent_hash:
                raise HTTPException(409, "İstek kimliği farklı bir stok işlemi için kullanılmış")
            return previous
        day = await open_posting_day(database, tenant, scoped.session)
        plan = await build_stock_plan(scoped, tenant, intent, day)
        if intent.snapshot != plan["snapshot"]:
            raise HTTPException(409, "İş günü, stok veya maliyet değişti. Önizlemeyi yenileyin")
        now = datetime.now(UTC).isoformat()
        movement = {"tenant_id": tenant, "outlet_id": intent.outlet_id, "business_date": day,
                    "currency": plan["currency"], "reference": key, "source_fnb_stock_id": key,
                    "notes": intent.reason, "created_at": now, "created_by": actor}
        for line in plan["inputs"]:
            changed = await scoped.inventory_items.update_one(
                {"tenant_id": tenant, "id": line["item_id"], "quantity": {"$gte": line["quantity"]}},
                {"$inc": {"quantity": -line["quantity"]}},
            )
            if changed.modified_count != 1:
                raise HTTPException(409, "Stok değişti. İşlem uygulanmadı")
            await scoped.stock_movements.insert_one({**movement, "id": f"{key}:{line['item_id']}",
                "item_id": line["item_id"], "movement_type": "out", "movement_source": intent.kind,
                "quantity": line["quantity"], "unit_cost": line["unit_cost"], "total_cost": line["cost"]})
        if output := plan["output"]:
            await scoped.inventory_items.update_one({"tenant_id": tenant, "id": output["item_id"]},
                {"$inc": {"quantity": output["quantity"]}, "$set": {"unit_cost": output["weighted_stock_cost"]}})
            await scoped.stock_movements.insert_one({**movement, "id": f"{key}:output", "item_id": output["item_id"],
                "movement_type": "in", "movement_source": "production", "quantity": output["quantity"],
                "unit_cost": output["unit_cost"], "total_cost": plan["cost"]})
        doc = {**plan, "id": key, "tenant_id": tenant, "intent_hash": intent_hash, "recipe_id": intent.recipe_id,
               "reason": intent.reason, "recorded_at": now, "recorded_by": actor}
        await scoped.fnb_stock_operations.insert_one({"_id": key, **doc})
        return doc

    return await run_atomic(database, database.client, tenant, f"fnb-stock:{key}", commit)
