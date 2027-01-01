"""SPA shop: retail products with stock, sold to a room or to a walk-in guest."""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.booking_atomicity import with_resource_locks
from core.department_folio import money, post_source_charge
from core.integrations.inclusive_vat import inclusive_line
from core.security import get_current_user
from core.spa_mice_authz import require_catalog, require_spa_charge
from core.tenant_db import get_system_db
from models.schemas import User

router = APIRouter(prefix="/retail")


class ProductIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    sku: str | None = Field(default=None, max_length=60)
    price: Decimal = Field(ge=0, le=1000000, decimal_places=2)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    vat_rate: Decimal = Field(ge=0, le=100, decimal_places=2)
    active: bool = True


class StockIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    delta: int = Field(ge=-10000, le=10000)
    reason: str = Field(min_length=3, max_length=200)


class SaleLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: str = Field(min_length=1, max_length=128)
    quantity: int = Field(ge=1, le=100)


class SaleIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    lines: list[SaleLine] = Field(min_length=1, max_length=50)
    reservation_id: str | None = Field(default=None, max_length=128)
    folio_id: str | None = Field(default=None, max_length=128)
    guest_name: str | None = Field(default=None, max_length=120)
    request_id: uuid.UUID


def merged_lines(lines: list[SaleLine]) -> list[tuple[str, int]]:
    merged: dict[str, int] = defaultdict(int)
    for line in lines:
        merged[line.product_id] += line.quantity
    return sorted(merged.items())


def price_lines(products: dict[str, dict], lines: list[SaleLine]) -> dict:
    """Gross, net and VAT per line from VAT-inclusive shop prices."""
    merged = dict(merged_lines(lines))
    currencies = {products[pid]["currency"] for pid in merged}
    if len(currencies) != 1:
        raise HTTPException(422, "Bir satıştaki ürünler aynı para biriminde olmalı")
    rows, gross, vat = [], Decimal(0), Decimal(0)
    for pid, qty in merged.items():
        product = products[pid]
        line_gross = money(Decimal(str(product["price"])) * qty)
        line = inclusive_line("spa_retail", line_gross, product["vat_rate"])
        rows.append({"product_id": pid, "name": product["name"], "sku": product.get("sku"), "quantity": qty,
                     "unit_price": str(product["price"]), "vat_rate": line["vat_rate"],
                     "gross": line["gross"], "net": line["net"], "vat": line["vat"]})
        gross += line_gross
        vat += Decimal(str(line["vat"]))
    return {"lines": rows, "gross": float(gross), "vat": float(vat), "net": float(gross - vat), "currency": currencies.pop()}


@router.get("/products")
async def list_products(current_user: User = Depends(get_current_user)) -> dict:
    db = get_system_db()
    rows = await db.spa_retail_products.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("name", 1).to_list(1000)
    return {"products": rows}


@router.post("/products", status_code=201)
async def create_product(body: ProductIn, current_user: User = Depends(get_current_user)) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    row = {"id": str(uuid.uuid4()), "tenant_id": current_user.tenant_id, **body.model_dump(mode="json"), "stock": 0,
           "created_at": datetime.now(UTC).isoformat(), "created_by": current_user.username}
    await db.spa_retail_products.insert_one(dict(row))
    row.pop("_id", None)
    return row


@router.put("/products/{product_id}")
async def update_product(product_id: str, body: ProductIn, current_user: User = Depends(get_current_user)) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    res = await db.spa_retail_products.update_one({"tenant_id": current_user.tenant_id, "id": product_id},
                                                  {"$set": {**body.model_dump(mode="json"), "updated_at": datetime.now(UTC).isoformat()}})
    if not res.matched_count:
        raise HTTPException(404, "Ürün bulunamadı")
    return {"ok": True}


@router.post("/products/{product_id}/stock")
async def adjust_stock(product_id: str, body: StockIn, current_user: User = Depends(get_current_user)) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    tid = current_user.tenant_id
    guard = {"tenant_id": tid, "id": product_id}
    if body.delta < 0:
        guard["stock"] = {"$gte": -body.delta}
    res = await db.spa_retail_products.update_one(guard, {"$inc": {"stock": body.delta}})
    if not res.modified_count:
        if await db.spa_retail_products.find_one({"tenant_id": tid, "id": product_id}, {"_id": 1}):
            raise HTTPException(409, "Stok eksiye düşemez")
        raise HTTPException(404, "Ürün bulunamadı")
    await db.spa_retail_stock_moves.insert_one({"id": str(uuid.uuid4()), "tenant_id": tid, "product_id": product_id,
        "delta": body.delta, "reason": body.reason, "at": datetime.now(UTC).isoformat(), "by": current_user.username})
    return {"ok": True}


@router.get("/sales")
async def list_sales(business_date: str | None = None, current_user: User = Depends(get_current_user)) -> dict:
    require_spa_charge(current_user)
    db = get_system_db()
    query = {"tenant_id": current_user.tenant_id, **({"business_date": business_date} if business_date else {})}
    rows = await db.spa_retail_sales.find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
    return {"sales": rows}


@router.post("/sales", status_code=201)
async def create_sale(body: SaleIn, current_user: User = Depends(get_current_user)) -> dict:
    require_spa_charge(current_user)
    if bool(body.reservation_id) != bool(body.folio_id):
        raise HTTPException(422, "Oda hesabı için rezervasyon ve folyo birlikte seçilmeli")
    db = get_system_db()
    tid = current_user.tenant_id
    request_key = str(body.request_id)
    product_ids = sorted({line.product_id for line in body.lines})
    resources = [("retail_request", request_key), *(("retail_product", pid) for pid in product_ids)]
    if body.reservation_id:
        resources.append(("booking", body.reservation_id))

    async def commit(session):
        prior = await db.spa_retail_sales.find_one({"tenant_id": tid, "request_id": request_key}, {"_id": 0}, session=session)
        if prior:
            if sorted((r["product_id"], r["quantity"]) for r in prior["lines"]) != merged_lines(body.lines):
                raise HTTPException(409, "Aynı işlem numarasıyla farklı satış gönderildi")
            return {**prior, "replayed": True}
        products = {row["id"]: row async for row in db.spa_retail_products.find(
            {"tenant_id": tid, "id": {"$in": product_ids}}, {"_id": 0}, session=session)}
        if len(products) != len(product_ids) or any(p.get("active") is False for p in products.values()):
            raise HTTPException(404, "Ürünlerden biri bulunamadı veya satışta değil")
        priced = price_lines(products, body.lines)
        for row in priced["lines"]:
            taken = await db.spa_retail_products.update_one(
                {"tenant_id": tid, "id": row["product_id"], "stock": {"$gte": row["quantity"]}},
                {"$inc": {"stock": -row["quantity"]}}, session=session)
            if taken.modified_count != 1:
                raise HTTPException(409, f"{row['name']} için stok yetersiz")
        sale_id = str(uuid.uuid4())
        description = "SPA ürün satışı: " + ", ".join(f"{r['name']} x{r['quantity']}" for r in priced["lines"])[:180]
        if body.reservation_id:
            posted = await post_source_charge(db, tid, {
                "kind": "spa_retail", "id": sale_id, "booking_id": body.reservation_id, "folio_id": body.folio_id,
                "description": description, "category": "spa", "gross": priced["gross"], "currency": priced["currency"],
                "tax": priced["vat"],
            }, current_user.id, session=session)
            charge_id, target, day = posted["charge"]["id"], "folio", posted["charge"].get("business_date")
        else:
            charge_id, day = await _walk_in(db, tid, sale_id, priced, description, body.guest_name, current_user.username, session)
            target = "walk_in"
        sale = {"id": sale_id, "tenant_id": tid, **priced, "reservation_id": body.reservation_id, "folio_id": body.folio_id,
                "guest_name": body.guest_name, "charge_id": charge_id, "posted_to": target, "business_date": day,
                "request_id": request_key, "created_at": datetime.now(UTC).isoformat(), "created_by": current_user.username}
        await db.spa_retail_sales.insert_one(dict(sale), session=session)
        sale.pop("_id", None)
        return {**sale, "replayed": False}

    result = await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection="spa_locks",
                                       resources=resources, callback=commit)
    if not result.get("replayed"):
        from core.report_cache import invalidate_financial_report_caches

        invalidate_financial_report_caches(tid)
    return result


async def _walk_in(db, tid, sale_id, priced, description, guest_name, actor, session):
    from core.business_date_service import stamp_open_business_date

    identity = f"spa-retail:{tid}:{sale_id}"
    charge_id = str(uuid5(NAMESPACE_URL, identity))
    now = datetime.now(UTC).isoformat()
    charge = {"_id": identity, "id": charge_id, "tenant_id": tid, "source": "spa_retail", "source_spa_retail_sale_id": sale_id,
              "charge_category": "spa", "charge_type": "spa_retail", "quantity": 1, "description": description,
              "guest_name": guest_name, "amount": priced["net"], "subtotal": priced["net"], "total": priced["gross"],
              "vat_amount": priced["vat"], "tax_amount": 0, "tax_breakdown": {"vat": priced["vat"]}, "discount_amount": 0,
              "currency": priced["currency"], "voided": False, "posted_by": actor, "date": now, "posted_at": now}
    day = await stamp_open_business_date(db, tid, charge)
    await db.extra_charges.insert_one(charge, session=session)
    return charge_id, day
