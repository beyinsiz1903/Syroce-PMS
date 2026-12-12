"""
PMS / F&B Cost Controller — Reçete-bazlı maliyet + yield varyansı
=================================================================
Menü maddelerini (pos_menu_items) hammaddeye (inventory_items) bağlayan reçeteler;
reçeteden gerçek porsiyon maliyeti hesabı (menu engineering'in %35 fallback'i
yerine) ve teorik (reçeteye göre olması gereken) vs fiili (inventory_movements
"out") tüketim varyans raporu.

Tasarım:
  1. Tüm uçlar tenant-scoped; reçete mutasyonları yönetici seviyesi RBAC.
  2. Maliyet SUNUCUDA inventory_items.unit_cost'tan hesaplanır (client'a güvenilmez).
  3. Varyans = fiili - teorik (miktar ve tutar); pozitif = beklenenden fazla
     tüketim (fire/kayıp), negatif = beklenenden az.
  4. PII/secret loglanmaz.
"""

import logging
import math
import re
import uuid
from datetime import UTC, datetime, time

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core.database import db
from core.security import get_current_user
from domains.pms.pos_fnb.day_write_guard import posting_day
from domains.pms.production_costing import StockCommit, StockIntent, build_stock_plan, commit_stock_plan
from models.schemas import User
from modules.pms_core.reporting_financials import report_payment_period_match
from shared_kernel.atomic_workflow import run_atomic
from shared_kernel.gl_posting import GLPostingError, ensure_gl_idem_index, post_journal_entry

logger = logging.getLogger("domains.pms.fnb_cost")

router = APIRouter(prefix="/api/fnb-cost", tags=["PMS / F&B Cost"])

_RECIPE_ROLES = {"super_admin", "admin", "supervisor"}
_READ_ROLES = {
    "super_admin",
    "admin",
    "supervisor",
    "front_desk",
    "staff",
    "accountant",
    "finance",
}
_POST_ROLES = {"super_admin", "admin", "finance"}

# inventory_movements'ta tüketim/çıkış sayılan tipler (sunucu otoritedir).
_CONSUMPTION_TYPES = {"out", "consumption", "usage", "sale", "waste", "depletion"}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _tenant_of(user: User) -> str:
    tid = getattr(user, "tenant_id", None)
    if not tid:
        raise HTTPException(status_code=400, detail="Tenant bulunamadı")
    return tid


def _role_of(user: User) -> str:
    role = getattr(user, "role", None)
    return getattr(role, "value", role) or ""


def _require_role(user: User, allowed: set[str]) -> None:
    if getattr(user, "is_super_admin", False):
        return
    if _role_of(user) not in allowed:
        raise HTTPException(status_code=403, detail="Bu işlem için yetkiniz yok")


def _actor_id(user: User) -> str:
    return getattr(user, "id", None) or getattr(user, "user_id", None) or "system"


def _serialize(doc: dict | None) -> dict | None:
    if not doc:
        return doc
    d = dict(doc)
    d.pop("_id", None)
    return d


@router.get("/kitchen-stock")
async def list_kitchen_stock(user: User = Depends(get_current_user)):
    _require_role(user, _RECIPE_ROLES | _POST_ROLES)
    scope = {"tenant_id": _tenant_of(user)}
    items = await db.inventory_items.find(
        {**scope, "is_active": {"$ne": False}},
        {"_id": 0, "id": 1, "name": 1, "unit": 1, "quantity": 1},
    ).sort("name", 1).limit(1000).to_list(None)
    records = await db.fnb_stock_operations.find(scope, {"_id": 0, "intent_hash": 0}).sort("recorded_at", -1).limit(30).to_list(None)
    return {"items": items, "records": records}


@router.post("/kitchen-stock/preview")
async def preview_kitchen_stock(body: StockIntent, user: User = Depends(get_current_user)):
    _require_role(user, _RECIPE_ROLES | _POST_ROLES)
    tenant = _tenant_of(user)
    return await build_stock_plan(db, tenant, body, await posting_day(db, tenant))


@router.post("/kitchen-stock", status_code=201)
async def save_kitchen_stock(body: StockCommit, user: User = Depends(get_current_user)):
    _require_role(user, _RECIPE_ROLES | _POST_ROLES)
    return await commit_stock_plan(db, _tenant_of(user), _actor_id(user), body)


# ─────────────────────────────────────────────────────────────────────
# Şemalar
# ─────────────────────────────────────────────────────────────────────
class Ingredient(BaseModel):
    inventory_item_id: str = Field(..., min_length=1, max_length=64)
    name: str | None = Field(None, max_length=200)
    quantity: float = Field(..., gt=0)
    unit: str | None = Field(None, max_length=20)


class RecipeIn(BaseModel):
    menu_item_name: str | None = Field(None, max_length=200)
    yield_portions: int = Field(1, ge=1, le=10000)
    ingredients: list[Ingredient] = Field(..., min_length=1, max_length=200)


async def _unit_cost_map(tenant_id: str, item_ids: list[str]) -> dict[str, dict]:
    """inventory_item_id -> {unit_cost, name, unit}. Tenant-scoped."""
    if not item_ids:
        return {}
    rows = await db.inventory_items.find({"tenant_id": tenant_id, "id": {"$in": item_ids}}, {"_id": 0}).to_list(1000)
    out: dict[str, dict] = {}
    for r in rows:
        try:
            unit_cost = float(str(r.get("unit_cost")))
        except (ValueError, TypeError):
            continue
        if not math.isfinite(unit_cost) or unit_cost < 0:
            continue
        out[r["id"]] = {
            "unit_cost": unit_cost,
            "name": r.get("name") or r.get("product_name") or "",
            "unit": r.get("unit") or r.get("unit_of_measure") or "",
        }
    return out


def _compute_recipe_cost(recipe: dict, cost_map: dict[str, dict]) -> dict:
    """Reçete porsiyon maliyetini ve satır kırılımını döner."""
    breakdown = []
    raw_total = 0.0
    for ing in recipe.get("ingredients", []):
        iid = ing.get("inventory_item_id")
        info = cost_map.get(iid, {})
        unit_cost = float(info.get("unit_cost", 0) or 0)
        qty = float(ing.get("quantity", 0) or 0)
        line_cost = round(unit_cost * qty, 4)
        raw_total += line_cost
        breakdown.append(
            {
                "inventory_item_id": iid,
                "name": ing.get("name") or info.get("name") or iid,
                "quantity": qty,
                "unit": ing.get("unit") or info.get("unit") or "",
                "unit_cost": round(unit_cost, 4),
                "line_cost": line_cost,
                "cost_known": iid in cost_map,
            }
        )
    portions = max(int(recipe.get("yield_portions", 1) or 1), 1)
    per_portion = round(raw_total / portions, 4)
    return {
        "batch_cost": round(raw_total, 4),
        "yield_portions": portions,
        "cost_per_portion": per_portion,
        "ingredients": breakdown,
        "missing_costs": any(not b["cost_known"] for b in breakdown),
    }


# ─────────────────────────────────────────────────────────────────────
# Reçete CRUD
# ─────────────────────────────────────────────────────────────────────
@router.get("/recipes")
async def list_recipes(
    limit: int = Query(500, ge=1, le=1000),
    current_user: User = Depends(get_current_user),
):
    tenant_id = _tenant_of(current_user)
    rows = await db.fnb_recipes.find({"tenant_id": tenant_id}, {"_id": 0}).sort("menu_item_name", 1).to_list(limit)
    return {"recipes": rows}


@router.get("/recipes/{menu_item_id}")
async def get_recipe(menu_item_id: str, current_user: User = Depends(get_current_user)):
    tenant_id = _tenant_of(current_user)
    doc = await db.fnb_recipes.find_one({"tenant_id": tenant_id, "menu_item_id": menu_item_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Reçete bulunamadı")
    return {"recipe": doc}


@router.put("/recipes/{menu_item_id}")
async def upsert_recipe(
    menu_item_id: str,
    payload: RecipeIn,
    current_user: User = Depends(get_current_user),
):
    _require_role(current_user, _RECIPE_ROLES)
    tenant_id = _tenant_of(current_user)

    menu_item = await db.pos_menu_items.find_one({"tenant_id": tenant_id, "id": menu_item_id}, {"_id": 0})
    menu_name = payload.menu_item_name or (menu_item.get("name") if menu_item else None) or (menu_item.get("item_name") if menu_item else None) or menu_item_id

    now = _now_iso()
    ingredients = [
        {
            "inventory_item_id": ing.inventory_item_id.strip(),
            "name": (ing.name or "").strip() or None,
            "quantity": round(float(ing.quantity), 4),
            "unit": (ing.unit or "").strip() or None,
        }
        for ing in payload.ingredients
    ]
    doc_set = {
        "tenant_id": tenant_id,
        "menu_item_id": menu_item_id,
        "menu_item_name": menu_name,
        "yield_portions": payload.yield_portions,
        "ingredients": ingredients,
        "updated_at": now,
        "updated_by": _actor_id(current_user),
    }
    await db.fnb_recipes.update_one(
        {"tenant_id": tenant_id, "menu_item_id": menu_item_id},
        {"$set": doc_set, "$setOnInsert": {"id": str(uuid.uuid4()), "created_at": now}},
        upsert=True,
    )
    doc = await db.fnb_recipes.find_one({"tenant_id": tenant_id, "menu_item_id": menu_item_id}, {"_id": 0})
    return {"recipe": doc}


@router.delete("/recipes/{menu_item_id}")
async def delete_recipe(menu_item_id: str, current_user: User = Depends(get_current_user)):
    _require_role(current_user, _RECIPE_ROLES)
    tenant_id = _tenant_of(current_user)
    res = await db.fnb_recipes.delete_one({"tenant_id": tenant_id, "menu_item_id": menu_item_id})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Reçete bulunamadı")
    return {"ok": True, "menu_item_id": menu_item_id}


@router.get("/recipes/{menu_item_id}/cost")
async def recipe_cost(menu_item_id: str, current_user: User = Depends(get_current_user)):
    tenant_id = _tenant_of(current_user)
    recipe = await db.fnb_recipes.find_one({"tenant_id": tenant_id, "menu_item_id": menu_item_id}, {"_id": 0})
    if not recipe:
        raise HTTPException(status_code=404, detail="Reçete bulunamadı")

    item_ids = [i["inventory_item_id"] for i in recipe.get("ingredients", [])]
    cost_map = await _unit_cost_map(tenant_id, item_ids)
    cost = _compute_recipe_cost(recipe, cost_map)

    menu_item = await db.pos_menu_items.find_one({"tenant_id": tenant_id, "id": menu_item_id}, {"_id": 0})
    menu_item = menu_item or {}
    menu_price = float(menu_item.get("unit_price", menu_item.get("price", 0)) or 0)
    food_cost_pct = round(cost["cost_per_portion"] / menu_price * 100, 2) if menu_price > 0 and not cost["missing_costs"] else None
    return {
        "menu_item_id": menu_item_id,
        "menu_item_name": recipe.get("menu_item_name"),
        "menu_price": menu_price,
        "food_cost_pct": food_cost_pct,
        **cost,
    }


# ─────────────────────────────────────────────────────────────────────
# Teorik vs fiili varyans
# ─────────────────────────────────────────────────────────────────────
def _period_query(start, end, field):
    if len(start) == len(end) == 10:
        try:
            if start > end:
                raise HTTPException(422, "Başlangıç tarihi bitişten sonra olamaz")
            return report_payment_period_match(start, end, date_fields=(field,))
        except ValueError:
            raise HTTPException(422, "Geçerli bir tarih aralığı girin") from None
    return {field: {"$gte": start, "$lte": end}}


@router.get("/variance")
async def yield_variance(
    start: str = Query(..., description="ISO başlangıç (gte)"),
    end: str = Query(..., description="ISO bitiş (lte)"),
    outlet_id: str | None = Query(None),
    current_user: User = Depends(get_current_user),
):
    _require_role(current_user, _READ_ROLES)
    tenant_id = _tenant_of(current_user)

    recipes = await db.fnb_recipes.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(2000)
    by_id = {r["menu_item_id"]: r for r in recipes}
    by_name = {(r.get("menu_item_name") or "").strip().lower(): r for r in recipes if r.get("menu_item_name")}

    order_filter: dict = {
        "tenant_id": tenant_id,
        **_period_query(start, end, "created_at"),
    }
    if outlet_id:
        order_filter["outlet_id"] = outlet_id
    projection = {"_id": 0, "id": 1, "items": 1, "order_items": 1, "status": 1, "payment_status": 1}
    orders = await db.pos_orders.find(order_filter, projection).to_list(None)

    # Teorik tüketim: satılan menü × reçete bileşeni.
    theoretical: dict[str, float] = {}
    matched_lines = 0
    unmatched_lines = 0
    unmatched_names: set[str] = set()
    for order in orders:
        if order.get("payment_status") == "unpaid" or order.get("status") in {"void", "voided", "cancelled", "canceled"}:
            continue
        lines = order["order_items"] if isinstance(order.get("order_items"), list) else order.get("items")
        for line in lines or []:
            if line.get("category") == "retail" or line.get("status") in {"void", "voided", "cancelled", "canceled"}:
                continue
            qty = float(line["quantity"] if line.get("quantity") is not None else 1)
            mid = line.get("menu_item_id") or line.get("item_id")
            name = (line.get("item_name") or line.get("name") or "").strip().lower()
            recipe = by_id.get(mid) if mid else None
            if not mid and name:
                recipe = by_name.get(name)
            if recipe is None:
                unmatched_lines += 1
                if name:
                    unmatched_names.add(name)
                continue
            matched_lines += 1
            batches = qty / max(int(recipe.get("yield_portions") or 1), 1)
            for ing in recipe.get("ingredients", []):
                iid = ing.get("inventory_item_id")
                theoretical[iid] = theoretical.get(iid, 0.0) + batches * float(ing.get("quantity", 0) or 0)

    # Fiili tüketim: inventory_movements çıkış hareketleri (product_id/item_id).
    mv_filter: dict = {
        "tenant_id": tenant_id,
        "movement_type": {"$in": list(_CONSUMPTION_TYPES)},
        **_period_query(start, end, "timestamp"),
    }
    if outlet_id:
        mv_filter["outlet_id"] = outlet_id
    movements = await db.inventory_movements.find(mv_filter, {"_id": 0}).to_list(None)
    actual: dict[str, float] = {}
    for mv in movements:
        iid = mv.get("product_id") or mv.get("item_id")
        if not iid:
            continue
        actual[iid] = actual.get(iid, 0.0) + abs(float(mv.get("quantity", 0) or 0))

    # Hotel Inventory issues can reference a POS order. Its business date and
    # outlet identify the sale even when the issue is entered after midnight.
    order_ids = sorted({order["id"] for order in orders if order.get("id")})
    issued_qty: dict[str, float] = {}
    issued_cost: dict[str, float] = {}
    unvalued_issues = set()
    for offset in range(0, len(order_ids), 500):
        issues = await db.stock_movements.find({
            "tenant_id": tenant_id, "movement_type": "out",
            "reference": {"$in": order_ids[offset:offset + 500]},
        }, {"_id": 0, "item_id": 1, "quantity": 1, "unit_cost": 1}).to_list(None)
        for issue in issues:
            iid = issue.get("item_id")
            try:
                quantity = float(issue["quantity"])
            except (KeyError, TypeError, ValueError):
                quantity = 0
            if not iid or not math.isfinite(quantity) or quantity <= 0:
                raise HTTPException(409, "Adisyona bağlı stok çıkışının ürün ve miktar bilgisi doğrulanamadı")
            issued_qty[iid] = issued_qty.get(iid, 0.0) + quantity
            try:
                price = float(issue["unit_cost"])
                if not math.isfinite(price) or price < 0:
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                unvalued_issues.add(iid)
                continue
            issued_cost[iid] = issued_cost.get(iid, 0.0) + quantity * price

    all_ids = sorted(set(theoretical) | set(actual) | set(issued_qty))
    cost_map = await _unit_cost_map(tenant_id, all_ids)

    rows = []
    tot_theo_cost = tot_act_cost = 0.0
    for iid in all_ids:
        info = cost_map.get(iid, {})
        unit_cost = float(info.get("unit_cost", 0) or 0)
        theo_qty = round(theoretical.get(iid, 0.0), 4)
        legacy_qty = actual.get(iid, 0.0)
        act_qty = round(legacy_qty + issued_qty.get(iid, 0.0), 4)
        var_qty = round(act_qty - theo_qty, 4)
        theo_cost = round(theo_qty * unit_cost, 2)
        act_cost = round(legacy_qty * unit_cost + issued_cost.get(iid, 0.0), 2)
        tot_theo_cost += theo_cost
        tot_act_cost += act_cost
        rows.append(
            {
                "inventory_item_id": iid,
                "name": info.get("name") or iid,
                "unit": info.get("unit") or "",
                "unit_cost": round(unit_cost, 4),
                "theoretical_qty": theo_qty,
                "actual_qty": act_qty,
                "variance_qty": var_qty,
                "theoretical_cost": theo_cost,
                "actual_cost": act_cost,
                "variance_cost": round(act_cost - theo_cost, 2),
                "cost_known": iid not in unvalued_issues and (iid in cost_map or not (theo_qty or legacy_qty)),
            }
        )

    rows.sort(key=lambda r: abs(r["variance_cost"]), reverse=True)
    return {
        "period": {"start": start, "end": end},
        "outlet_id": outlet_id,
        "rows": rows,
        "totals": {
            "theoretical_cost": round(tot_theo_cost, 2),
            "actual_cost": round(tot_act_cost, 2),
            "variance_cost": round(tot_act_cost - tot_theo_cost, 2),
            "matched_order_lines": matched_lines,
            "unmatched_order_lines": unmatched_lines,
            "unmatched_item_names": sorted(unmatched_names)[:50],
        },
    }


# ─────────────────────────────────────────────────────────────────────
# Maliyet Yansıtma (Cost to GL)
# ─────────────────────────────────────────────────────────────────────
def _interval_bound(value, *, end=False):
    bound = datetime.fromisoformat(value)
    if len(value) == 10 and end:
        bound = datetime.combine(bound.date(), time.max)
    return bound.astimezone(UTC) if bound.tzinfo else bound.replace(tzinfo=UTC)


async def _guard_posted_period(database, tenant_id, start, end, outlet, source_ref):
    left, right = _interval_bound(start), _interval_bound(end, end=True)
    query = {"tenant_id": tenant_id, "source": "fnb_cost", "status": "posted", "source_ref": {"$ne": source_ref}}
    async for entry in database.gl_journal_entries.find(query, {"source_ref": 1, "entry_no": 1}):
        # Prior releases stored ISO dates or full ISO timestamps in source_ref.
        try:
            period, other_outlet = entry["source_ref"].rsplit(":", 1)
            other_start, other_end = re.split(r":(?=\d{4}-\d{2}-\d{2})", period, maxsplit=1)
            overlaps = _interval_bound(other_start) <= right and left <= _interval_bound(other_end, end=True)
        except (AttributeError, KeyError, ValueError):
            raise HTTPException(409, "Önceki F&B maliyet fişinin dönemi doğrulanamadı") from None
        if overlaps and (outlet == "all" or other_outlet in {outlet, "all"}):
            raise HTTPException(409, f"Bu dönem ve satış noktası için çakışan maliyet fişi var: {entry.get('entry_no', '')}")


@router.post("/post-to-gl")
async def post_fnb_cost_to_gl(
    start: str = Query(..., description="ISO başlangıç (gte)"),
    end: str = Query(..., description="ISO bitiş (lte)"),
    outlet_id: str | None = Query(None),
    current_user: User = Depends(get_current_user),
    expected_cost: float | None = None,
):
    """
    Belirli bir tarih aralığındaki toplam 'Satılan Malın Maliyetini' (Teorik veya Fiili)
    hesaplayarak Genel Muhasebeye (740 Borç / 150 Alacak) Yevmiye Fişi (Mahsup) atar.
    """
    _require_role(current_user, _POST_ROLES)
    tenant_id = _tenant_of(current_user)
    # Re-use the variance logic to get total cost
    v = await yield_variance(start, end, outlet_id, current_user)
    if any(not row["cost_known"] for row in v["rows"]):
        raise HTTPException(409, "Maliyeti eksik malzemeler için stok birim maliyetini tamamlayın")
    has_actual = any(row["actual_qty"] > 0 for row in v["rows"])
    if not has_actual and v["totals"]["unmatched_order_lines"]:
        raise HTTPException(409, "Teorik maliyet aktarımı için satılan ürünlerin reçetelerini tamamlayın")
    total_cost = v["totals"]["actual_cost"] if has_actual else v["totals"]["theoretical_cost"]

    if total_cost <= 0:
        raise HTTPException(status_code=400, detail="Yansıtılacak bir maliyet bulunamadı")
    if expected_cost is not None and expected_cost != total_cost:
        raise HTTPException(409, "Maliyet önizlemeden sonra değişti. Analizi yenileyin.")
    try:
        if _interval_bound(start) > _interval_bound(end, end=True):
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Geçerli bir maliyet dönemi girin") from None
    outlet = outlet_id or "all"
    source_ref = f"{start}:{end}:{outlet}"

    async def post(scoped):
        await _guard_posted_period(scoped, tenant_id, start, end, outlet, source_ref)
        entry = await post_journal_entry(
            scoped,
            tenant_id,
            date=end[:10],
            memo=f"F&B maliyet yansıtma ({start[:10]} - {end[:10]})",
            lines=[
                {"account_code": "740", "debit": total_cost, "memo": "F&B üretim maliyeti"},
                {"account_code": "150", "credit": total_cost, "memo": "Malzeme çıkışı"},
            ],
            source="fnb_cost",
            source_ref=source_ref,
            actor=_actor_id(current_user),
            idempotency_key=f"fnb-cost:{source_ref}",
        )
        return {"status": "success", "journal_entry_id": entry["id"]}

    try:
        await ensure_gl_idem_index(db)
        return await run_atomic(db, db.client, tenant_id, "fnb_cost_posting", post)
    except GLPostingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
