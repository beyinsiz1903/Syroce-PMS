"""Hand posted journal entries to the hotel's own accounting program.

Most Turkish hotels keep their legal books in Logo or Netsis, run by their
accountant. Both programs import journal vouchers from a spreadsheet, so this
module produces that file from posted entries only, with the hotel's own
detailed account codes in place of the PMS codes, and remembers what was
handed over so the same voucher is never sent twice.

The column set is neutral: the accountant maps it once in the program's own
spreadsheet import. A direct API transfer needs the program's licensed web
service and the hotel's credentials, which live in the existing connectors.
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import DuplicateKeyError

from core.database import db
from core.security import get_current_user
from core.utils import create_excel_workbook, excel_response
from domains.accounting.gl_router import _READ_ROLES, _actor_id, _require_role, _tenant_of
from models.schemas import User

router = APIRouter(prefix="/api/gl/erp-export", tags=["Accounting / ERP export"])

Target = Literal["logo", "netsis", "other"]
_WRITE_ROLES = {"super_admin", "admin", "finance"}
HEADERS = ["Fiş No", "Fiş Tarihi", "Satır", "Hesap Kodu", "PMS Hesap Kodu", "Hesap Adı", "Açıklama",
           "Borç", "Alacak", "Döviz", "Döviz Tutarı", "Kur", "Kaynak", "Belge No"]


class MappingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Target
    account_map: dict[str, str] = Field(default_factory=dict)

    @field_validator("account_map")
    @classmethod
    def _codes(cls, value):
        if len(value) > 2000:
            raise ValueError("En fazla 2000 hesap eşlemesi tanımlanabilir")
        clean = {}
        for src, dst in value.items():
            src, dst = str(src).strip(), str(dst).strip()
            if not src or not dst or len(src) > 40 or len(dst) > 40:
                raise ValueError("Hesap kodları boş olamaz ve en fazla 40 karakter olabilir")
            clean[src] = dst
        return clean


class BatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Target
    start: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


def map_code(account_map: dict[str, str], code: str) -> str | None:
    """Exact code first, then the longest mapped prefix (600 covers 600.01)."""
    if code in account_map:
        return account_map[code]
    prefixes = [key for key in account_map if code.startswith(key)]
    return account_map[max(prefixes, key=len)] if prefixes else None


def export_rows(entries: list[dict], account_map: dict[str, str]) -> tuple[list[list], list[str]]:
    rows, unmapped = [], set()
    for entry in entries:
        for line in entry.get("lines") or []:
            code = line.get("account_code") or ""
            target_code = map_code(account_map, code)
            if target_code is None:
                unmapped.add(code)
            rows.append([
                entry.get("entry_no") or entry.get("id"), entry.get("date"), int(line.get("line_no", 0)) + 1,
                target_code or code, code, line.get("account_name") or "",
                line.get("memo") or entry.get("memo") or "",
                Decimal(int(line.get("debit_minor") or 0)) / 100, Decimal(int(line.get("credit_minor") or 0)) / 100,
                line.get("currency") or "", line.get("foreign_amount") if line.get("currency") else "",
                line.get("exchange_rate") or "", entry.get("source") or "", entry.get("source_ref") or "",
            ])
    return rows, sorted(unmapped)


def to_csv(rows: list[list]) -> bytes:
    """Semicolon and decimal comma, the form Turkish Excel opens without a wizard."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(HEADERS)
    for row in rows:
        writer.writerow([f"{cell:.2f}".replace(".", ",") if isinstance(cell, Decimal) else cell for cell in row])
    return ("\ufeff" + out.getvalue()).encode("utf-8")


async def _mapping(tenant_id: str, target: str) -> dict:
    doc = await db.erp_export_mappings.find_one({"tenant_id": tenant_id, "target": target}, {"_id": 0})
    return doc or {"tenant_id": tenant_id, "target": target, "account_map": {}}


async def _candidates(tenant_id: str, target: str, start: str, end: str) -> list[dict]:
    if start > end:
        raise HTTPException(422, "Başlangıç tarihi bitişten sonra olamaz")
    done = {row["entry_id"] for row in await db.erp_export_items.find(
        {"tenant_id": tenant_id, "target": target}, {"_id": 0, "entry_id": 1}).to_list(None)}
    entries = await db.gl_journal_entries.find(
        {"tenant_id": tenant_id, "status": "posted", "date": {"$gte": start, "$lte": end}}, {"_id": 0},
    ).sort([("date", 1), ("posting_sequence", 1)]).to_list(20000)
    return [entry for entry in entries if entry["id"] not in done]


@router.get("/mapping")
async def get_mapping(target: Target = Query(...), current_user: User = Depends(get_current_user)) -> dict:
    _require_role(current_user, _READ_ROLES)
    return await _mapping(_tenant_of(current_user), target)


@router.put("/mapping")
async def save_mapping(body: MappingIn, current_user: User = Depends(get_current_user)) -> dict:
    _require_role(current_user, _WRITE_ROLES)
    tenant_id = _tenant_of(current_user)
    doc = {"tenant_id": tenant_id, "target": body.target, "account_map": body.account_map,
           "updated_at": datetime.now(UTC).isoformat(), "updated_by": _actor_id(current_user)}
    await db.erp_export_mappings.update_one({"tenant_id": tenant_id, "target": body.target}, {"$set": doc}, upsert=True)
    return doc


@router.get("/preview")
async def preview(target: Target = Query(...), start: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
                  end: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
                  current_user: User = Depends(get_current_user)) -> dict:
    _require_role(current_user, _READ_ROLES)
    tenant_id = _tenant_of(current_user)
    entries = await _candidates(tenant_id, target, start, end)
    rows, unmapped = export_rows(entries, (await _mapping(tenant_id, target))["account_map"])
    return {"entry_count": len(entries), "line_count": len(rows), "unmapped_codes": unmapped,
            "debit_total": str(sum((r[7] for r in rows), Decimal(0))),
            "credit_total": str(sum((r[8] for r in rows), Decimal(0)))}


@router.post("/batches", status_code=201)
async def create_batch(body: BatchIn, current_user: User = Depends(get_current_user)) -> dict:
    """Freeze the not-yet-exported posted entries of a date range into one hand-over."""
    _require_role(current_user, _WRITE_ROLES)
    tenant_id = _tenant_of(current_user)
    entries = await _candidates(tenant_id, body.target, body.start, body.end)
    if not entries:
        raise HTTPException(409, "Bu tarih aralığında aktarılmamış kesin fiş yok")
    mapping = await _mapping(tenant_id, body.target)
    _rows, unmapped = export_rows(entries, mapping["account_map"])
    if mapping["account_map"] and unmapped:
        # With no mapping at all the PMS codes go as they are; once the hotel
        # maps codes, a missing one would land on the wrong account, so stop.
        raise HTTPException(422, "Şu PMS hesap kodlarının karşılığı tanımlı değil: " + ", ".join(unmapped[:30]))
    batch_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()
    claimed = []
    for entry in entries:
        key = f"{tenant_id}:{body.target}:{entry['id']}"
        try:
            await db.erp_export_items.insert_one({"_id": key, "tenant_id": tenant_id, "target": body.target,
                                                  "entry_id": entry["id"], "batch_id": batch_id, "exported_at": now})
        except DuplicateKeyError:
            continue  # another hand-over took it meanwhile
        claimed.append(entry["id"])
    batch = {"id": batch_id, "tenant_id": tenant_id, "target": body.target, "start": body.start, "end": body.end,
             "entry_ids": claimed, "account_map": mapping["account_map"], "created_at": now,
             "created_by": _actor_id(current_user), "status": "ready"}
    await db.erp_export_batches.insert_one({**batch, "_id": batch_id})
    return {key: value for key, value in batch.items() if key != "account_map"}


@router.get("/batches")
async def list_batches(target: Target | None = None, current_user: User = Depends(get_current_user)) -> dict:
    _require_role(current_user, _READ_ROLES)
    query = {"tenant_id": _tenant_of(current_user), **({"target": target} if target else {})}
    rows = await db.erp_export_batches.find(query, {"_id": 0, "account_map": 0}).sort("created_at", -1).to_list(100)
    return {"batches": [{**row, "entry_count": len(row.pop("entry_ids", []))} for row in rows]}


@router.get("/batches/{batch_id}/file")
async def batch_file(batch_id: str, format: Literal["csv", "xlsx"] = "csv",
                     current_user: User = Depends(get_current_user)):
    _require_role(current_user, _READ_ROLES)
    tenant_id = _tenant_of(current_user)
    batch = await db.erp_export_batches.find_one({"tenant_id": tenant_id, "id": batch_id}, {"_id": 0})
    if not batch:
        raise HTTPException(404, "Aktarım bulunamadı")
    entries = await db.gl_journal_entries.find(
        {"tenant_id": tenant_id, "id": {"$in": batch["entry_ids"]}}, {"_id": 0}).sort([("date", 1), ("posting_sequence", 1)]).to_list(None)
    rows, _ = export_rows(entries, batch.get("account_map") or {})
    name = f"{batch['target']}-yevmiye-{batch['start']}-{batch['end']}"
    if format == "xlsx":
        return excel_response(create_excel_workbook("Yevmiye aktarımı", HEADERS, [[float(c) if isinstance(c, Decimal) else c for c in r] for r in rows], sheet_name="Yevmiye"), f"{name}.xlsx")
    return Response(to_csv(rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


@router.delete("/batches/{batch_id}")
async def cancel_batch(batch_id: str, current_user: User = Depends(get_current_user)) -> dict:
    """Release a hand-over the accountant could not import, so it can be redone."""
    _require_role(current_user, _WRITE_ROLES)
    tenant_id = _tenant_of(current_user)
    batch = await db.erp_export_batches.find_one({"tenant_id": tenant_id, "id": batch_id}, {"_id": 0, "id": 1})
    if not batch:
        raise HTTPException(404, "Aktarım bulunamadı")
    await db.erp_export_items.delete_many({"tenant_id": tenant_id, "batch_id": batch_id})
    await db.erp_export_batches.update_one({"tenant_id": tenant_id, "id": batch_id},
                                           {"$set": {"status": "cancelled", "cancelled_by": _actor_id(current_user),
                                                     "cancelled_at": datetime.now(UTC).isoformat()}})
    return {"id": batch_id, "status": "cancelled"}
