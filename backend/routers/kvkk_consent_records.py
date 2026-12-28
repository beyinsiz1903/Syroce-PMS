"""KVKK consent records by purpose, with the text version the guest saw.

KVKK md.3 asks consent to be about a specific subject and informed, and md.5
and md.6 make it one legal basis among several. So a single yes/no on the
guest card is not enough: each record here names one purpose, the exact text
version shown, how it was given and by whom. A new answer for the same purpose
supersedes the earlier one, so the history stays.

The hotel writes its own texts; this module stores and versions them and never
supplies legal wording itself. Records are written to ``kvkk_consents`` so the
existing list, revoke and export screens keep working.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.database import db
from core.security import get_current_user
from models.schemas import User
from modules.pms_core.role_permission_service import require_any_module, require_op

router = APIRouter(prefix="/api/kvkk", tags=["KVKK"])

PURPOSES: dict[str, dict[str, str]] = {
    "aydinlatma": {"label": "Aydınlatma metni okundu", "kind": "notice"},
    "ticari_ileti": {"label": "Kampanya ve tanıtım iletileri", "kind": "explicit_consent"},
    "yurt_disi_aktarim": {"label": "Yurt dışındaki hizmet sağlayıcıya aktarım", "kind": "explicit_consent"},
    "ozel_nitelikli": {"label": "Özel nitelikli veri (sağlık, biyometrik)", "kind": "explicit_consent"},
    "kisisellestirme": {"label": "Tercihlere göre kişiselleştirme", "kind": "explicit_consent"},
}
PurposeKey = Literal["aydinlatma", "ticari_ileti", "yurt_disi_aktarim", "ozel_nitelikli", "kisisellestirme"]


class ConsentTextIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=40, max_length=20000)


class ConsentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: PurposeKey
    granted: bool
    text_version: int = Field(ge=1)
    channel: Literal["in_person", "online", "kiosk", "phone", "email"]
    signed_name: str | None = Field(default=None, max_length=120)
    note: str | None = Field(default=None, max_length=300)


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def current_text(tenant_id: str, purpose: str) -> dict | None:
    return await db.kvkk_consent_texts.find_one({"tenant_id": tenant_id, "purpose": purpose}, {"_id": 0})


def consent_state(records: list[dict]) -> dict[str, dict]:
    """Latest non-superseded answer per purpose."""
    state: dict[str, dict] = {}
    for row in sorted(records, key=lambda r: str(r.get("date") or "")):
        purpose = row.get("purpose")
        if purpose and row.get("status") != "superseded":
            state[purpose] = {"granted": bool(row.get("granted")) and row.get("status") == "active",
                              "status": row.get("status"), "text_version": row.get("text_version"),
                              "date": row.get("date"), "id": row.get("id")}
    return state


async def has_active_consent(tenant_id: str, guest_id: str, purpose: str) -> bool:
    row = await db.kvkk_consents.find_one({"tenant_id": tenant_id, "guest_id": guest_id, "purpose": purpose,
                                           "status": "active", "granted": True})
    return bool(row)


@router.get("/consent-purposes")
async def list_purposes(current_user: User = Depends(get_current_user)) -> dict:
    texts = await db.kvkk_consent_texts.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).to_list(50)
    by_purpose = {row["purpose"]: row for row in texts}
    return {"purposes": [
        {"key": key, **meta, "text_version": by_purpose.get(key, {}).get("version"),
         "text": by_purpose.get(key, {}).get("text"), "updated_at": by_purpose.get(key, {}).get("updated_at")}
        for key, meta in PURPOSES.items()
    ]}


@router.put("/consent-texts/{purpose}")
async def save_text(purpose: PurposeKey, body: ConsentTextIn, current_user: User = Depends(get_current_user),
                    _perm=Depends(require_op("view_system_diagnostics"))) -> dict:
    tid = current_user.tenant_id
    now = datetime.now(UTC).isoformat()
    existing = await current_text(tid, purpose)
    if existing and existing.get("hash") == text_hash(body.text):
        return existing
    version = int(existing.get("version", 0)) + 1 if existing else 1
    row = {"tenant_id": tid, "purpose": purpose, "version": version, "text": body.text, "hash": text_hash(body.text),
           "updated_at": now, "updated_by": current_user.email}
    await db.kvkk_consent_text_versions.insert_one({**row, "id": str(uuid.uuid4())})
    result = await db.kvkk_consent_texts.update_one(
        {"tenant_id": tid, "purpose": purpose, "version": existing.get("version") if existing else None},
        {"$set": row}, upsert=not existing)
    if existing and result.matched_count == 0:
        raise HTTPException(409, "Metin başka biri tarafından değiştirildi; sayfayı yenileyin")
    return row


@router.get("/guests/{guest_id}/consents")
async def guest_consents(guest_id: str, current_user: User = Depends(get_current_user),
                         _perm=Depends(require_any_module("frontdesk"))) -> dict:
    rows = await db.kvkk_consents.find({"tenant_id": current_user.tenant_id, "guest_id": guest_id},
                                       {"_id": 0}).sort("date", -1).to_list(200)
    return {"state": consent_state(rows), "history": rows}


@router.post("/guests/{guest_id}/consents", status_code=201)
async def record_consent(guest_id: str, body: ConsentIn, current_user: User = Depends(get_current_user),
                         _perm=Depends(require_any_module("frontdesk"))) -> dict:
    tid = current_user.tenant_id
    guest = await db.guests.find_one({"tenant_id": tid, "id": guest_id}, {"_id": 0, "id": 1, "name": 1})
    if not guest:
        raise HTTPException(404, "Misafir bulunamadı")
    text = await current_text(tid, body.purpose)
    if not text:
        raise HTTPException(409, "Bu amaç için otelin metni girilmemiş; önce KVKK ayarlarından metni kaydedin")
    if int(text["version"]) != body.text_version:
        raise HTTPException(409, f"Misafire gösterilen metin güncel değil (güncel sürüm {text['version']})")
    meta = PURPOSES[body.purpose]
    if meta["kind"] == "notice" and not body.granted:
        raise HTTPException(422, "Aydınlatma bir onay değil, bildirimdir; yalnız okundu olarak kaydedilir")
    now = datetime.now(UTC).isoformat()
    record_id = str(uuid.uuid4())
    row = {"_id": record_id, "id": record_id, "tenant_id": tid, "guest_id": guest_id, "guest_name": guest.get("name"),
           "purpose": body.purpose, "purpose_label": meta["label"], "kind": meta["kind"], "granted": body.granted,
           "status": "active" if body.granted else "declined", "text_version": text["version"], "text_hash": text["hash"],
           "channel": body.channel, "signed_name": body.signed_name, "note": body.note,
           "recorded_by": current_user.email, "date": now}
    await db.kvkk_consents.update_many(
        {"tenant_id": tid, "guest_id": guest_id, "purpose": body.purpose, "status": {"$in": ["active", "declined"]}},
        {"$set": {"status": "superseded", "superseded_at": now, "superseded_by": record_id}})
    await db.kvkk_consents.insert_one(dict(row))
    if body.purpose == "aydinlatma":
        await db.guests.update_one({"tenant_id": tid, "id": guest_id}, {"$set": {"kvkk_consent": True}})
    await db.kvkk_audit_log.insert_one({
        "_id": str(uuid.uuid4()), "tenant_id": tid, "guest_id": guest_id, "action": "consent_recorded",
        "consent_id": record_id, "purpose": body.purpose, "granted": body.granted,
        "text_version": text["version"], "actor": current_user.email, "timestamp": now})
    row.pop("_id", None)
    return row
