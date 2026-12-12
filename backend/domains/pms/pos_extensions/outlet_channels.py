"""Managed outlet catalog distribution and manually accepted channel orders."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from common.context import OperationContext
from core.database import db
from core.security import get_current_user
from domains.pms.pos_fnb.checkout_benefits import fingerprint
from domains.pms.pos_fnb.pos_fnb_service_v2 import pos_fnb_service_v2
from models.schemas import User
from modules.pms_core.role_permission_service import require_module_role, require_op
from shared_kernel.atomic_workflow import run_atomic

router = APIRouter(prefix="/api/pos/ext/outlet-operations", dependencies=[Depends(require_module_role("pos"))])
Key = Annotated[str, Field(min_length=1, max_length=100)]
Price = Annotated[Decimal, Field(ge=0, le=10000000, decimal_places=2)]
CATALOG_FIELDS = ("name", "item_name", "description", "category", "unit_price", "price", "tax_rate", "currency", "station", "status", "available")


class Destination(BaseModel):
    outlet_id: Key
    price: Price | None = None


class MenuPublish(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source_item_id: Key
    destinations: list[Destination] = Field(min_length=1, max_length=30)
    snapshot: str | None = Field(default=None, min_length=64, max_length=64)


class ChannelLine(BaseModel):
    item_id: Key
    quantity: int = Field(ge=1, le=100)


class ChannelOrder(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    outlet_id: Key
    channel: Literal["yemeksepeti", "getiryemek", "bisiparis", "other"]
    reference: str = Field(min_length=2, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._/#-]*$")
    order_type: Literal["delivery", "takeaway"]
    total: Price
    items: list[ChannelLine] = Field(min_length=1, max_length=50)


async def active_outlet(database, tenant, outlet_id):
    row = await database.pos_outlets.find_one(
        {"tenant_id": tenant, "id": outlet_id, "status": {"$nin": ["inactive", "deleted"]}}, {"_id": 0},
    )
    if not row:
        raise HTTPException(404, "Etkin satış noktası bulunamadı")
    return row


def catalog_digest(row):
    return fingerprint({field: row.get(field) for field in CATALOG_FIELDS})


async def menu_plan(database, tenant, body):
    source = await database.pos_menu_items.find_one({"tenant_id": tenant, "id": body.source_item_id}, {"_id": 0})
    if not source or source.get("status") in {"inactive", "archived", "deleted"} or source.get("is_active") is False or source.get("available") is False:
        raise HTTPException(404, "Satıştaki kaynak menü ürünü bulunamadı")
    await active_outlet(database, tenant, source["outlet_id"])
    if source.get("category") == "retail":
        raise HTTPException(422, "Perakende ürünleri hedef stok kartı üzerinden tanımlayın")
    name = str(source.get("item_name") or source.get("name") or "").strip()
    price = source.get("unit_price", source.get("price"))
    tax = source.get("tax_rate")
    if not name or not isinstance(price, int | float) or not 0 <= price <= 10000000 or not isinstance(tax, int | float) or not 0 <= tax <= 1:
        raise HTTPException(422, "Kaynak ürün adı, fiyatı veya KDV oranı doğrulanamadı")
    targets = [target.outlet_id for target in body.destinations]
    if source["outlet_id"] in targets or len(set(targets)) != len(targets):
        raise HTTPException(422, "Kaynak satış noktası dışında farklı hedefler seçin")
    rows = []
    writes = []
    origin = source.get("catalog_origin_id") or source["id"]
    for target in body.destinations:
        outlet = await active_outlet(database, tenant, target.outlet_id)
        key = fingerprint([tenant, "pos-menu-publication", origin, target.outlet_id])
        scope = {"tenant_id": tenant, "outlet_id": target.outlet_id, "id": key}
        previous = await database.pos_menu_items.find_one(scope, {"_id": 0})
        selected = {field: source.get(field) for field in CATALOG_FIELDS}
        target_price = target.price if target.price is not None else (previous or {}).get("catalog_price_override")
        selling_price = float(target_price) if target_price is not None else price
        selected.update(name=name, item_name=name, unit_price=selling_price, price=selling_price, available=True, status="active")
        digest = catalog_digest(selected)
        if previous:
            current = catalog_digest(previous)
            action = "local_override" if current != previous.get("catalog_digest") else "unchanged" if current == digest else "update"
        else:
            same_name = await database.pos_menu_items.find_one(
                {"tenant_id": tenant, "outlet_id": target.outlet_id, "status": {"$ne": "deleted"},
                 "$or": [{"name": name}, {"item_name": name}]}, collation={"locale": "tr", "strength": 2},
            )
            current = same_name.get("id") if same_name else None
            action = "conflict" if same_name else "create"
        rows.append({"outlet_id": target.outlet_id, "outlet": outlet.get("outlet_name") or outlet.get("name") or target.outlet_id,
                     "id": key, "price": selling_price, "action": action, "version": current, "digest": digest})
        if action in {"create", "update"}:
            writes.append((scope, {**selected, "catalog_origin_id": origin, "catalog_digest": digest,
                                   "catalog_price_override": float(target_price) if target_price is not None else None}))
    return {"item": name, "rows": rows, "snapshot": fingerprint([source["id"], rows])}, writes


async def publish_menu(database, tenant, actor, body):
    publication_id = fingerprint([tenant, body.model_dump(mode="json")])

    async def commit(scoped):
        existing = await scoped.pos_menu_publications.find_one({"tenant_id": tenant, "_id": publication_id}, {"result": 1})
        if existing:
            return existing["result"]
        plan, writes = await menu_plan(scoped, tenant, body)
        if body.snapshot != plan["snapshot"]:
            raise HTTPException(409, "Menüde veya hedef satış noktasında değişiklik var. Önizlemeyi yenileyin")
        now = datetime.now(UTC).isoformat()
        for scope, fields in writes:
            await scoped.pos_menu_items.update_one({"_id": scope["id"], "tenant_id": tenant},
                {"$set": {**fields, "updated_at": now, "updated_by": actor},
                 "$setOnInsert": {**scope, "created_at": now}}, upsert=True)
        result = {**plan, "published": len(writes)}
        await scoped.pos_menu_publications.insert_one({"_id": publication_id, "tenant_id": tenant,
            "source_item_id": body.source_item_id, "result": result, "recorded_at": now, "recorded_by": actor})
        return result

    return await run_atomic(database, database.client, tenant, "pos-menu-publication", commit)


@router.post("/menu/preview")
async def preview_publication(body: MenuPublish, user: User = Depends(get_current_user),
                              _perm=Depends(require_op("manage_sales"))):
    plan, _ = await menu_plan(db, user.tenant_id, body)
    return plan


@router.post("/menu/publish")
async def apply_publication(body: MenuPublish, user: User = Depends(get_current_user),
                            _perm=Depends(require_op("manage_sales"))):
    return await publish_menu(db, user.tenant_id, user.id, body)


@router.get("/channels/orders")
async def recent_channel_orders(outlet_id: Key, user: User = Depends(get_current_user)):
    rows = await db.pos_orders.find({"tenant_id": user.tenant_id, "outlet_id": outlet_id, "source": "restaurant_channel_manual"},
                                  {"_id": 0, "order_number": 1, "grand_total": 1, "status": 1, "channel_reference": 1, "currency": 1}
                                  ).sort("created_at", -1).limit(30).to_list(None)
    return {"orders": rows}


@router.post("/channels/orders", status_code=201)
async def accept_channel_order(body: ChannelOrder, user: User = Depends(get_current_user)):
    await active_outlet(db, user.tenant_id, body.outlet_id)
    channel_reference = {"channel": body.channel, "reference": body.reference}
    channel_reference["reference"] = body.reference.upper()
    key = fingerprint([user.tenant_id, body.outlet_id, body.channel, channel_reference["reference"]])
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.create_order(
        ctx, body.outlet_id, items=[item.model_dump() for item in body.items], order_type=body.order_type,
        idempotency_key=f"pos-channel:{key}", expected_total=float(body.total), source="restaurant_channel_manual",
        channel_reference=channel_reference,
    )
    if not result.ok:
        raise HTTPException(409 if result.code == "PRICE_CHANGED" else 422, result.error)
    return {"order_id": result.data["order_id"], "idempotent": bool(result.data.get("idempotent"))}
