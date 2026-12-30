"""Her şey dahil (all-inclusive) POS kuralları.

Pansiyon tipine (meal_plan / board_type / rate_plan kodu) göre hangi
noktada, hangi saatlerde, hangi ürün ve kategorilerin misafire ücretsiz
olduğunu tanımlar. Kural yalnız oda hesabına aktarılan adisyonda uygulanır:
dahil olan satırlar folyoya 0 TL ve "her şey dahil" işaretiyle yazılır,
dahil olmayanlar normal fiyatla aktarılır. İsteğe bağlı bileklik kodu
zorunlu tutulabilir.

Fiyat hesabı checkout_benefits.quote_checkout içinde sunucu tarafında
yapılır; bu modül kuralları ve bileklik eşlemesini yönetir.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.database import db
from core.security import get_current_user
from models.schemas import User
from modules.pms_core.role_permission_service import require_op

router = APIRouter(prefix="/api/pos/ext/all-inclusive", tags=["pos-ext-all-inclusive"])

_HHMM = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
_CODE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


class AllInclusiveRule(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=120)
    plan_codes: list[str] = Field(min_length=1, max_length=20)
    outlet_ids: list[str] = Field(default_factory=list, max_length=50)
    categories: list[str] = Field(default_factory=list, max_length=50)
    item_ids: list[str] = Field(default_factory=list, max_length=500)
    excluded_item_ids: list[str] = Field(default_factory=list, max_length=500)
    start_time: str = "00:00"
    end_time: str = "23:59"
    require_wristband: bool = False
    active: bool = True

    @field_validator("plan_codes")
    @classmethod
    def _codes(cls, value: list[str]) -> list[str]:
        codes = sorted({str(code).strip().upper() for code in value if str(code).strip()})
        if not codes or any(not _CODE.match(code) for code in codes):
            raise ValueError("Pansiyon kodu harf, rakam, - veya _ içermeli (ör. AI, UAI).")
        return codes

    @field_validator("start_time", "end_time")
    @classmethod
    def _time(cls, value: str) -> str:
        if not _HHMM.match(value or ""):
            raise ValueError("Saat SS:DD biçiminde olmalı.")
        return value

    @field_validator("categories")
    @classmethod
    def _categories(cls, value: list[str]) -> list[str]:
        return sorted({str(item).strip().lower() for item in value if str(item).strip()})


class WristbandRequest(BaseModel):
    booking_id: str = Field(min_length=1, max_length=100)
    code: str | None = Field(default=None, max_length=64)


def booking_plan_codes(booking: dict[str, Any]) -> set[str]:
    return {
        str(booking.get(field)).strip().upper()
        for field in ("meal_plan", "board_type", "board_code", "rate_plan")
        if booking.get(field)
    }


def _hhmm(value: str) -> time:
    hour, minute = value.split(":")
    return time(int(hour), int(minute))


def within_hours(local_now: datetime, start: str, end: str) -> bool:
    current = local_now.time().replace(second=0, microsecond=0)
    begin, finish = _hhmm(start), _hhmm(end)
    if begin <= finish:
        return begin <= current <= finish
    return current >= begin or current <= finish  # gece yarısını geçen pencere


def applicable_rules(rules: list[dict[str, Any]], booking: dict[str, Any], outlet_id: str | None, local_now: datetime) -> list[dict[str, Any]]:
    """Every active rule for this board plan, outlet and time, ordered by name.

    Food and drinks are often entered as separate rules, so all of them count.
    """
    plans = booking_plan_codes(booking)
    found = []
    for rule in sorted(rules, key=lambda row: (row.get("name") or "", row.get("id") or "")):
        if not rule.get("active", True) or not plans.intersection(rule.get("plan_codes") or []):
            continue
        outlets = rule.get("outlet_ids") or []
        if outlets and outlet_id not in outlets:
            continue
        if not within_hours(local_now, rule.get("start_time") or "00:00", rule.get("end_time") or "23:59"):
            continue
        found.append(rule)
    return found


def covering_rule(rules: list[dict[str, Any]], line: dict[str, Any]) -> dict[str, Any] | None:
    """The rule that makes this line free, or None when the guest pays.

    An item excluded by any rule is not freed by another rule's category; only
    a rule that names the item itself can include it.
    """
    item_id = line.get("item_id")
    if item_id:
        for rule in rules:
            if item_id in (rule.get("item_ids") or []) and item_id not in (rule.get("excluded_item_ids") or []):
                return rule
        if any(item_id in (rule.get("excluded_item_ids") or []) for rule in rules):
            return None
    category = str(line.get("category") or "").strip().lower()
    return next((rule for rule in rules if category and category in (rule.get("categories") or [])), None)


def split_lines(rules: list[dict[str, Any]], lines: list[dict[str, Any]]):
    """Return (included lines, chargeable lines, rules that covered something)."""
    included, chargeable, used = [], [], []
    for line in lines:
        rule = covering_rule(rules, line)
        if rule is None:
            chargeable.append(line)
            continue
        included.append(line)
        if rule not in used:
            used.append(rule)
    return included, chargeable, used


def wristband_matches(booking: dict[str, Any], code: str | None) -> bool:
    expected = str(booking.get("all_inclusive_wristband") or "").strip().upper()
    return bool(expected) and expected == str(code or "").strip().upper()


async def menu_categories(tenant_id: str) -> list[str]:
    """Menüde gerçekten kullanılan kategoriler, adisyon satırının karşılaştırıldığı biçimde.

    Satır kategorisi menü ürününden gelir; kategorisi boş ürün satıra "other"
    olarak düşer, bu yüzden o da listede yer alır.
    """
    raw = await db.pos_menu_items.distinct("category", {"tenant_id": tenant_id})
    names = {str(value).strip().lower() for value in raw if value is not None and str(value).strip()}
    if any(value is None or not str(value).strip() for value in raw):
        names.add("other")
    return sorted(names)


async def _check_categories(tenant_id: str, categories: list[str], allowed_extra: set[str] | None = None) -> None:
    if not categories:
        return
    known = set(await menu_categories(tenant_id)) | (allowed_extra or set())
    unknown = [name for name in categories if name not in known]
    if unknown:
        raise HTTPException(
            422,
            "Menüde olmayan kategori: " + ", ".join(unknown) + ". Kategorileri menüdeki listeden seçin.",
        )


@router.get("/categories")
async def list_categories(current_user: User = Depends(get_current_user)):
    return {"categories": await menu_categories(current_user.tenant_id)}


@router.get("/rules")
async def list_rules(current_user: User = Depends(get_current_user)):
    rows = await db.pos_all_inclusive_rules.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("name", 1).to_list(200)
    return {"rules": rows}


@router.post("/rules")
async def create_rule(body: AllInclusiveRule, current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_sales"))):
    if not (body.categories or body.item_ids):
        raise HTTPException(422, "Dahil olan en az bir kategori veya ürün seçin.")
    await _check_categories(current_user.tenant_id, body.categories)
    now = datetime.now(UTC).isoformat()
    doc = {**body.model_dump(), "id": str(uuid.uuid4()), "tenant_id": current_user.tenant_id,
           "created_at": now, "updated_at": now, "updated_by": current_user.id}
    await db.pos_all_inclusive_rules.insert_one(dict(doc))
    doc.pop("_id", None)
    return doc


@router.put("/rules/{rule_id}")
async def update_rule(rule_id: str, body: AllInclusiveRule, current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_sales"))):
    if not (body.categories or body.item_ids):
        raise HTTPException(422, "Dahil olan en az bir kategori veya ürün seçin.")
    existing = await db.pos_all_inclusive_rules.find_one(
        {"tenant_id": current_user.tenant_id, "id": rule_id}, {"_id": 0, "categories": 1}
    )
    if existing is None:
        raise HTTPException(404, "Kural bulunamadı.")
    # Kuralda zaten kayıtlı eski kategoriler, menüden kalkmış olsa da düzenlemeyi engellemez.
    await _check_categories(current_user.tenant_id, body.categories, set(existing.get("categories") or []))
    result = await db.pos_all_inclusive_rules.update_one(
        {"tenant_id": current_user.tenant_id, "id": rule_id},
        {"$set": {**body.model_dump(), "updated_at": datetime.now(UTC).isoformat(), "updated_by": current_user.id}},
    )
    if result.matched_count != 1:
        raise HTTPException(404, "Kural bulunamadı.")
    return await db.pos_all_inclusive_rules.find_one({"tenant_id": current_user.tenant_id, "id": rule_id}, {"_id": 0})


@router.delete("/rules/{rule_id}")
async def delete_rule(rule_id: str, current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_sales"))):
    result = await db.pos_all_inclusive_rules.delete_one({"tenant_id": current_user.tenant_id, "id": rule_id})
    if result.deleted_count != 1:
        raise HTTPException(404, "Kural bulunamadı.")
    return {"deleted": True}


@router.post("/wristbands")
async def assign_wristband(body: WristbandRequest, current_user: User = Depends(get_current_user), _perm=Depends(require_op("post_charge"))):
    """Bilekliği konaklayan misafire bağlar; code boşsa bilekliği kaldırır."""
    code = str(body.code or "").strip().upper() or None
    if code and not _CODE.match(code):
        raise HTTPException(422, "Bileklik kodu harf, rakam, - veya _ içermeli.")
    if code:
        taken = await db.bookings.find_one(
            {"tenant_id": current_user.tenant_id, "all_inclusive_wristband": code,
             "status": {"$in": ["checked_in", "in_house"]}, "id": {"$ne": body.booking_id}},
            {"_id": 0, "id": 1},
        )
        if taken:
            raise HTTPException(409, "Bu bileklik başka bir konaklayan misafirde kayıtlı.")
    result = await db.bookings.update_one(
        {"tenant_id": current_user.tenant_id, "id": body.booking_id, "status": {"$in": ["checked_in", "in_house"]}},
        {"$set": {"all_inclusive_wristband": code, "all_inclusive_wristband_updated_at": datetime.now(UTC).isoformat()}},
    )
    if result.matched_count != 1:
        raise HTTPException(409, "Bileklik yalnız giriş yapmış misafire verilebilir.")
    return {"booking_id": body.booking_id, "code": code}
