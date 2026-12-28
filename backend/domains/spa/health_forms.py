"""SPA health declaration before a treatment.

Health answers are special category personal data (KVKK md. 6), so they
are kept only with the guest's explicit consent, encrypted at rest, and
every read is written to the audit log. The hotel can require a form before
a treatment starts.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.security import get_current_user
from core.spa_mice_authz import require_catalog, require_spa_ops
from core.tenant_db import get_system_db
from models.schemas import User
from shared_kernel.audit_helper import audit_log

router = APIRouter()

DEFAULT_CONSENT_VERSION = "spa-saglik-v1"
DEFAULT_CONSENT_TEXT = (
    "Uygulanacak SPA hizmetinin güvenli yapılabilmesi için verdiğim sağlık bilgilerinin yalnız bu amaçla, "
    "SPA ekibi tarafından işlenmesine ve tesisin saklama süresi boyunca saklanmasına açık rıza veriyorum."
)
RISK_FIELDS = ("pregnant", "heart_condition", "high_blood_pressure", "diabetes", "recent_surgery",
               "skin_condition", "epilepsy", "varicose_veins")


class HealthAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    pregnant: bool = False
    heart_condition: bool = False
    high_blood_pressure: bool = False
    diabetes: bool = False
    recent_surgery: bool = False
    skin_condition: bool = False
    epilepsy: bool = False
    varicose_veins: bool = False
    allergies: str | None = Field(default=None, max_length=500)
    medications: str | None = Field(default=None, max_length=500)
    other: str | None = Field(default=None, max_length=1000)


class HealthFormIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    appointment_id: str | None = Field(default=None, max_length=128)
    guest_id: str | None = Field(default=None, max_length=128)
    guest_name: str = Field(min_length=2, max_length=120)
    answers: HealthAnswers
    consent_accepted: bool
    consent_version: str = Field(min_length=1, max_length=60)
    signed_name: str = Field(min_length=2, max_length=120)


class HealthSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    require_health_form: bool = False
    consent_text: str = Field(default=DEFAULT_CONSENT_TEXT, min_length=20, max_length=3000)
    consent_version: str = Field(default=DEFAULT_CONSENT_VERSION, min_length=1, max_length=60)


def has_warnings(answers: dict) -> bool:
    return any(answers.get(field) for field in RISK_FIELDS) or any(
        (answers.get(field) or "").strip() for field in ("allergies", "medications", "other"))


def _cipher():
    from security.field_encryption import get_field_encryption_service

    try:
        return get_field_encryption_service()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, "Sağlık formu için alan şifreleme hizmeti çalışmıyor") from exc


def seal(answers: dict) -> str:
    return _cipher().encrypt_value(json.dumps(answers, ensure_ascii=False, sort_keys=True))


def unseal(token: str) -> dict:
    return json.loads(_cipher().decrypt_value(token))


async def health_settings(db, tenant_id: str, session=None) -> dict:
    settings = getattr(db, "spa_settings", None)
    row = (await settings.find_one({"tenant_id": tenant_id}, {"_id": 0}, session=session) if settings is not None else None) or {}
    return {"require_health_form": bool(row.get("require_health_form")),
            "consent_text": row.get("consent_text") or DEFAULT_CONSENT_TEXT,
            "consent_version": row.get("consent_version") or DEFAULT_CONSENT_VERSION}


async def ensure_form_for_start(db, tenant_id: str, appt: dict, session=None) -> None:
    """Block starting a treatment without a form when the hotel requires one."""
    settings = await health_settings(db, tenant_id, session)
    if not settings["require_health_form"]:
        return
    form = await db.spa_health_forms.find_one({"tenant_id": tenant_id, "appointment_id": appt["id"], "deleted_at": None},
                                              {"_id": 1}, session=session)
    if not form:
        raise HTTPException(409, "Bu hizmete başlamadan önce misafirin sağlık beyan formunu alın")


@router.get("/health-forms/settings")
async def get_settings(current_user: User = Depends(get_current_user)) -> dict:
    require_spa_ops(current_user)
    return await health_settings(get_system_db(), current_user.tenant_id)


@router.put("/health-forms/settings")
async def put_settings(body: HealthSettingsIn, current_user: User = Depends(get_current_user)) -> dict:
    require_catalog(current_user)
    db = get_system_db()
    await db.spa_settings.update_one({"tenant_id": current_user.tenant_id},
                                     {"$set": {**body.model_dump(), "updated_at": datetime.now(UTC).isoformat(),
                                               "updated_by": current_user.username}}, upsert=True)
    return body.model_dump()


@router.post("/health-forms", status_code=201)
async def submit_form(body: HealthFormIn, current_user: User = Depends(get_current_user)) -> dict:
    require_spa_ops(current_user)
    db = get_system_db()
    tid = current_user.tenant_id
    if not body.consent_accepted:
        raise HTTPException(422, "Sağlık bilgisi misafirin açık rızası olmadan kaydedilmez")
    settings = await health_settings(db, tid)
    if body.consent_version != settings["consent_version"]:
        raise HTTPException(409, "Onay metni değişti; formu güncel metinle yeniden doldurun")
    if not body.appointment_id and not body.guest_id:
        raise HTTPException(422, "Formu bir randevuya veya misafire bağlayın")
    if body.appointment_id and not await db.spa_appointments.find_one({"tenant_id": tid, "id": body.appointment_id}, {"_id": 1}):
        raise HTTPException(404, "Randevu bulunamadı")
    answers = body.answers.model_dump()
    now = datetime.now(UTC).isoformat()
    row = {"id": str(uuid.uuid4()), "tenant_id": tid, "appointment_id": body.appointment_id, "guest_id": body.guest_id,
           "guest_name": body.guest_name, "answers_enc": seal(answers), "has_warnings": has_warnings(answers),
           "consent": {"accepted": True, "version": settings["consent_version"], "text": settings["consent_text"], "at": now},
           "signed_name": body.signed_name, "created_at": now, "created_by": current_user.username, "deleted_at": None}
    await db.spa_health_forms.insert_one(dict(row))
    await audit_log(actor_id=current_user.id, tenant_id=tid, entity_type="spa_health_form", entity_id=row["id"],
                    action="spa_health_form_created", metadata={"appointment_id": body.appointment_id,
                                                                "consent_version": settings["consent_version"]})
    return {"id": row["id"], "has_warnings": row["has_warnings"], "created_at": now}


@router.get("/health-forms")
async def list_forms(appointment_id: str | None = None, guest_id: str | None = None,
                     current_user: User = Depends(get_current_user)) -> dict:
    require_spa_ops(current_user)
    if not appointment_id and not guest_id:
        raise HTTPException(422, "Randevu veya misafir seçin")
    db = get_system_db()
    tid = current_user.tenant_id
    query = {"tenant_id": tid, "deleted_at": None, **({"appointment_id": appointment_id} if appointment_id else {}),
             **({"guest_id": guest_id} if guest_id else {})}
    rows = await db.spa_health_forms.find(query, {"_id": 0}).sort("created_at", -1).to_list(50)
    out = []
    for row in rows:
        out.append({**{k: v for k, v in row.items() if k != "answers_enc"}, "answers": unseal(row["answers_enc"])})
        await audit_log(actor_id=current_user.id, tenant_id=tid, entity_type="spa_health_form", entity_id=row["id"],
                        action="spa_health_form_viewed", metadata={"appointment_id": row.get("appointment_id")})
    return {"forms": out}


@router.delete("/health-forms/{form_id}")
async def erase_form(form_id: str, current_user: User = Depends(get_current_user)) -> dict:
    """Erase the health answers (consent withdrawn or retention ended); keep a stub for the audit trail."""
    require_catalog(current_user)
    db = get_system_db()
    tid = current_user.tenant_id
    res = await db.spa_health_forms.update_one({"tenant_id": tid, "id": form_id, "deleted_at": None},
        {"$set": {"deleted_at": datetime.now(UTC).isoformat(), "deleted_by": current_user.username},
         "$unset": {"answers_enc": "", "has_warnings": ""}})
    if not res.modified_count:
        raise HTTPException(404, "Form bulunamadı")
    await audit_log(actor_id=current_user.id, tenant_id=tid, entity_type="spa_health_form", entity_id=form_id,
                    action="spa_health_form_erased", metadata={})
    return {"ok": True}
