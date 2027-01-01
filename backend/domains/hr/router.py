"""
Domain Router: HR Operations

HR complete suite, F&B complete suite for department managers.

Türk İş Kanunu uyumlu defaultlar (2026):
  - Aylık standart saat: 195 (45 sa/hf × 4.33)
  - Saatlik brüt asgari taban: 140 TL (yaklaşık 2026 asgari ücret)
  - Fazla mesai zammı: %50 (overtime_rate = hourly_rate * 1.5)
  - Para birimi: TRY
"""

import base64
import io
import logging
import re
import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

from bson import ObjectId
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from motor.motor_asyncio import AsyncIOMotorGridFSBucket
from pydantic import BaseModel, Field, ValidationError, field_validator
from pymongo.errors import DuplicateKeyError

from common.json_safe import json_safe
from core.business_date_service import _local_calendar_date
from core.database import db, get_motor_database
from core.entitlements.enforcement import get_tenant_limit, require_feature
from core.entitlements.quota import QuotaExceededException, bootstrap_hr_active_employees, release_quota, reserve_quota
from core.security import _is_super_admin, get_current_user
from domains.hr import leave_rules
from domains.hr.salary import STATUTORY_MODE, SalaryAgreement, from_gross, json_values, money, params_for
from domains.hr.salary import calculate as calculate_salary
from security.encrypted_lookup import decrypt_user_doc
from security.upload_validator import validate_document_bytes
from shared_kernel.atomic_workflow import run_atomic
from shared_kernel.idempotency import begin_idempotency

logger = logging.getLogger(__name__)


# GridFS bucket — personel belgeleri için (5MB üstü destek + memory verimi).
# Eski kayıtlar `data_b64` alanı üzerinden okunmaya devam eder (geriye uyum).
def _get_hr_docs_bucket():
    return AsyncIOMotorGridFSBucket(get_motor_database(), bucket_name="staff_docs")


from core.audit import log_audit_event  # v2 HR Foundation (Task #262)
from models.schemas import User
from modules.pms_core.role_permission_service import (  # v96 DW
    RolePermissionService,
    require_op,
)

# ============= HR v2 Foundation helpers (Task #262) =============

_HR_RPS = RolePermissionService()


def _user_has_hr_op(user: User, op: str) -> bool:
    """True iff `user` `op` izinine sahip (super_admin/admin bypass dahil).

    PII maskeleme + dept scope kararlarında kullanılır; require_op dependency'sini
    Depends dışında, response serializer içinde sorgulamamızı sağlar.
    """
    from core.security import _is_super_admin

    try:
        if _is_super_admin(user):
            return True
    except Exception:
        pass
    role = getattr(user, "role", None)
    granted = getattr(user, "granted_permissions", None)
    try:
        return _HR_RPS.check_permission(role, op, granted_permissions=granted)
    except Exception:
        return False


def _user_assigned_department(user: User) -> str | None:
    """Department-Manager scope alanı. User şemasında opsiyonel; dict/attr both ok."""
    val = getattr(user, "assigned_department", None)
    if not val and hasattr(user, "model_dump"):
        try:
            val = user.model_dump().get("assigned_department")
        except Exception:
            val = None
    return (val or None) if isinstance(val, str) else None


_PII_PHONE_FIELDS = ("phone", "mobile", "emergency_phone")
_PII_ID_FIELDS = ("national_id", "identity_number", "tc_kimlik", "tc")
_PII_BANK_FIELDS = ("iban", "bank_iban", "bank_account")
_PII_SALARY_FIELDS = (
    "sgk_employer",
    "unemployment_employer",
    "employer_contributions",
    "employer_cost",
    "salary_agreement",
    "tax_calculation",
    "salary",
    "monthly_salary",
    "hourly_rate",
    "gross_salary",
    "net_salary",
    "base_salary",
)


def _is_encrypted_pii(v: object) -> bool:
    return isinstance(v, str) and v.startswith(("SYR1:", "aes256gcm:"))


def _mask_phone(v: str | None) -> str | None:
    if not v or not isinstance(v, str):
        return v
    if _is_encrypted_pii(v):
        return ""
    if len(v) <= 4:
        return "***"
    return f"***{v[-4:]}"


def _mask_id(v: str | None) -> str | None:
    if not v or not isinstance(v, str):
        return v
    if _is_encrypted_pii(v):
        return ""
    if len(v) <= 4:
        return "***"
    return f"***-**-{v[-4:]}"


def _mask_iban(v: str | None) -> str | None:
    if not v or not isinstance(v, str):
        return v
    if _is_encrypted_pii(v):
        return ""
    compact = v.replace(" ", "")
    if len(compact) <= 4:
        return "****"
    return f"****{compact[-4:]}"


def _mask_hr_pii(
    record: dict | None,
    current_user: User,
    *,
    self_id: str | None = None,
    self_email: str | None = None,
    allow_finance_unmask: bool = False,
) -> dict | None:
    """Rol-bazlı PII maskeleme — staff/profile/salary serializer'larda kullanılır.

    Tam görünürlük YALNIZCA `manage_hr` perm'iyle (HR Admin / HR Manager /
    super_admin). `view_hr` (Finance/Supervisor) yeterli DEĞİL — payroll
    raporları için ayrı `view_hr_payroll` perm'i var, ancak hassas PII
    (TC/IBAN/telefon) için ÖZEL olarak `manage_hr` gerekir (KVKK least-privilege).

    Diğer roller için:
      - phone/mobile/emergency_phone → son 4 hane
      - national_id/tc → `***-**-1234`
      - iban → son 4 hane
      - salary/hourly_rate → maskelenir (`None`)

    Self-service istisnası: kaydın id'i current_user.id ile eşleşir VEYA
    e-posta normalize edilmiş halde eşleşirse (users-derived staff ve
    user↔staff link table'sız ortamda determinist self-mapping) → unmask.
    """
    if not record or not isinstance(record, dict):
        return record
    # Tam görünürlük (Task #264 — strict allowlist, KVKK least-privilege):
    # yalnız HR Admin (manage_hr perm) + super_admin role + self-service.
    # view_hr_payroll TEK BAŞINA YETMEZ — payroll-view perm'i tutar görmek
    # içindir, IBAN/TC için ayrı entitlement gerekir.
    if _user_has_hr_op(current_user, "manage_hr"):
        return record
    role_lc = (getattr(current_user, "role", "") or "").lower()
    if role_lc == "super_admin":
        return record
    # Finance rolü bordro tüketicisidir: payroll/salary/leave serializer'larında
    # unmask görür (allow_finance_unmask=True, varsayılan). Genel personel
    # DİZİNİ (staff list) çağrısı allow_finance_unmask=False geçer → finance
    # orada TC/telefon/IBAN'ı MASKELI görür (KVKK least-privilege; operatör
    # kararı: finance cross-dept dizin PII'sine ihtiyaç duymaz, bordroya duyar).
    if role_lc == "finance" and allow_finance_unmask:
        return record
    # Self-service: id eşleşmesi.
    rec_id = record.get("id") or record.get("staff_id") or record.get("user_id")
    if self_id and rec_id and str(rec_id) == str(self_id):
        return record
    # Self-service: e-posta eşleşmesi (user↔staff link table yokken
    # deterministic mapping). Boş/None e-posta eşleşmesi YASAK.
    rec_email = (record.get("email") or "").strip().lower()
    me_email = (self_email or "").strip().lower()
    if rec_email and me_email and rec_email == me_email:
        return record
    rec = dict(record)
    for f in _PII_PHONE_FIELDS:
        if f in rec:
            rec[f] = _mask_phone(rec.get(f))
    for f in _PII_ID_FIELDS:
        if f in rec:
            rec[f] = _mask_id(rec.get(f))
    for f in _PII_BANK_FIELDS:
        if f in rec:
            rec[f] = _mask_iban(rec.get(f))
    for f in _PII_SALARY_FIELDS:
        if f in rec:
            rec[f] = None
    return rec


def _is_own_record(staff: dict, current_user: User) -> bool:
    """The staff record belongs to this login: same id, linked user or e-mail."""
    self_id = str(getattr(current_user, "id", "") or "")
    if self_id and self_id in (str(staff.get("id") or ""), str(staff.get("user_id") or "")):
        return True
    self_email = str(getattr(current_user, "email", "") or "").strip().lower()
    return bool(self_email) and self_email == str(staff.get("email") or "").strip().lower()


def _authorize_staff_access(
    staff: dict | None,
    current_user: User,
    *,
    require_manage: bool = False,
) -> None:
    """Per-record authorization gate for staff detail endpoints.

    Centralized RBAC + tenant + assigned_department + self-service kontrolü.
    Mevcut auth zinciri (Depends(get_current_user) + per-route require_op)
    üzerine eklenir; ID-known IDOR / cross-department leakage'ı engeller.

    Karar matrisi (sırayla):
      1. `staff` None ise → çağıran 404 yükseltsin (early-return).
      2. `manage_hr` perm'i varsa (HR Admin / SUPER_ADMIN / SUPERVISOR) → ALLOW.
      3. Self-service: kaydın id'i veya e-postası current_user ile eşleşir →
         ALLOW (require_manage olsa bile — kullanıcı kendi performansını/
         maaşını görebilir; profil endpoint'iyle tutarlı).
      4. `require_manage=True` ise (örn. performans notları, başka kullanıcı) → 403.
      5. `view_hr` perm'i + (assigned_department yok VEYA dept eşleşir) → ALLOW.
      6. Aksi → 403.
    """
    if not staff or not isinstance(staff, dict):
        return
    if _user_has_hr_op(current_user, "manage_hr"):
        return
    # Self-service (id veya e-posta eşleşmesi). `require_manage=True` olsa
    # bile kullanıcı KENDİ kaydına bakıyorsa erişim ALLOW — performans/maaş
    # gibi alanlarda da self bypass profil endpoint'iyle tutarlı.
    if _is_own_record(staff, current_user):
        return
    if require_manage:
        raise HTTPException(status_code=403, detail="Yetkiniz yok (manage_hr gerekir).")
    # Dept scope (Department-Manager).
    if not _user_has_hr_op(current_user, "view_hr"):
        raise HTTPException(status_code=403, detail="Yetkiniz yok (view_hr gerekir).")
    assigned = _user_assigned_department(current_user)
    if assigned:
        staff_dept = (staff.get("department") or "").strip()
        if staff_dept and staff_dept.lower() != assigned.strip().lower():
            raise HTTPException(
                status_code=403,
                detail="Departman dışı personel kaydına erişim engellendi.",
            )


async def _audit(
    user: User,
    action: str,
    entity_type: str,
    entity_id: str,
    details: str,
    *,
    before: dict | None = None,
    after: dict | None = None,
    severity: str = "info",
) -> None:
    """Best-effort audit logger — exception'lar HR mutation akışını bozmamalı."""
    try:
        await log_audit_event(
            tenant_id=getattr(user, "tenant_id", None) or "",
            user_id=str(getattr(user, "id", "") or ""),
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id else "",
            details=details,
            before_value=before,
            after_value=after,
            db=db,
            severity=severity,
        )
    except Exception:
        # Audit yazımı best-effort; mutation akışını bloklamaz.
        pass


router = APIRouter(prefix="/api", tags=["hr-operations"])

# ============= TR Labor Defaults =============
TR_DEFAULT_HOURLY_RATE = 140.0  # 2026 asgari ücret yaklaşık saatlik brüt
TR_DEFAULT_MONTHLY_HOURS = 195  # 45 sa/hafta × 4.33 hafta
TR_DEFAULT_OVERTIME_MULTIPLIER = 1.5  # %50 zam (İş K. m.41)
TR_CURRENCY = "TRY"

# ============= Bordro Kesinti/Vergi Oranları (yüzde) =============
# Basitleştirilmiş düz-oran TR kesinti modeli. Değerler YÜZDE cinsindendir
# (ör. 14.0 = %14). KHK ile değişebildiği için tenant bazında
# tenant_settings.payroll_tax_rates altında override edilebilir.
TR_PAYROLL_TAX_RATES_DEFAULT: dict[str, float] = {
    "sgk_employee": 14.0,  # SGK işçi payı
    "unemployment": 1.0,  # İşsizlik sigortası işçi payı
    "income_tax": 15.0,  # Gelir vergisi (SGK+işsizlik sonrası matrah)
    "stamp_tax": 0.759,  # Damga vergisi
}
_PAYROLL_TAX_RATE_KEYS = ("sgk_employee", "unemployment", "income_tax", "stamp_tax")


async def _get_payroll_tax_rates(tenant_id: str) -> dict[str, float]:
    """Tenant'a özel bordro kesinti oranlarını (YÜZDE) oku; yoksa varsayılan.

    Eksik/geçersiz tek tek anahtarlar için varsayılana düşülür (kısmi override
    güvenli). Dönen değerler yüzde cinsindendir (ör. 14.0 = %14)."""
    s = (
        await db.tenant_settings.find_one(
            {"tenant_id": tenant_id},
            {"_id": 0, "payroll_tax_rates": 1},
        )
        or {}
    )
    overrides = s.get("payroll_tax_rates") or {}
    rates = dict(TR_PAYROLL_TAX_RATES_DEFAULT)
    if isinstance(overrides, dict):
        for k in _PAYROLL_TAX_RATE_KEYS:
            v = overrides.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                rates[k] = float(v)
    return rates


# Türkiye saat dilimi (UTC+3, sabit — yaz saati uygulaması yok)
TR_TZ = timezone(timedelta(hours=3))


def _today_local() -> date:
    """Türkiye TZ'ne göre bugünün tarihi — UTC vs local skew'unu engeller."""
    return datetime.now(TR_TZ).date()


async def _attendance_date(tenant_id: str) -> date:
    """Devam kaydının yazılacağı gün: otelin saat dilimindeki takvim günü.

    PMS iş günü burada kullanılmaz. Gün sonu birkaç gün yapılmadığında iş günü
    geride kalır; giriş/çıkış o güne yazılırsa puantaj ve bordro personelin
    gerçekte çalışmadığı bir günü (ay başında önceki ayı) gösterir.
    """
    settings = await db.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "timezone": 1})
    return _local_calendar_date(str((settings or {}).get("timezone") or "Europe/Istanbul"))


# ============= HR COMPLETE SUITE =============


async def _get_staff_map(tenant_id: str):
    staff = await db.staff_members.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(2000)
    if len(staff) == 2000:
        logger.warning(
            "_get_staff_map: hit 2000-row cap for tenant_id=%s; payroll/attendance aggregations may be incomplete",
            tenant_id,
        )
    return {member["id"]: member for member in staff}


async def _verify_staff_in_tenant(staff_id: str, tenant_id: str) -> dict | None:
    """
    Bug DAK round-7: Cross-tenant clock-in açığı.
    staff_id'nin gerçekten bu tenant'a ait olduğunu doğrular.
    staff_members'da bulunamazsa users tablosundan (derived staff) kontrol eder.
    """
    if not staff_id:
        return None
    sm = await db.staff_members.find_one({"id": staff_id, "tenant_id": tenant_id}, {"_id": 0})
    if sm:
        return sm
    # users tablosundan türetilmiş staff (HRv2 — derived_from=users)
    user = await db.users.find_one({"id": staff_id, "tenant_id": tenant_id, "is_active": True}, {"_id": 0, "id": 1, "name": 1, "role": 1, "email": 1})
    if user:
        return {
            "id": user["id"],
            "user_id": user["id"],
            "tenant_id": tenant_id,
            "name": user.get("name") or "Personel",
            "department": user.get("role") or "staff",
            "active": True,
            "derived_from": "users",
        }
    return None


async def _ensure_can_close_login(current_user: User, login_user_id: str | None) -> None:
    """İşten ayrılış, bağlı giriş hesabını da kapatır. İK yetkisi (süpervizör)
    kendisiyle aynı ya da daha yüksek yetkideki bir hesabı kapatamaz; bunu otel
    yöneticisi yapar. Süperadmin hesabını otelden kimse kapatamaz."""
    if not login_user_id or _is_super_admin(current_user):
        return
    target = await db.users.find_one(
        {"tenant_id": current_user.tenant_id, "id": login_user_id, "is_active": {"$ne": False}},
        {"_id": 0, "role": 1, "roles": 1},
    )
    if not target:
        return
    target_roles = {target.get("role"), *(target.get("roles") or [])}
    if "super_admin" in target_roles:
        raise HTTPException(status_code=403, detail="Süperadmin hesabı İK işlemiyle kapatılamaz.")
    actor_role = getattr(current_user.role, "value", current_user.role)
    if actor_role != "admin" and target_roles & {"admin", "supervisor", actor_role}:
        raise HTTPException(
            status_code=403,
            detail="Bu personelin giriş hesabı sizinkiyle aynı ya da daha yüksek yetkide. İşten ayrılışını otel yöneticisi işlemeli.",
        )


# ============= Pydantic Models =============


class ClockInRequest(BaseModel):
    staff_id: str = Field(..., min_length=1, max_length=128)


class LeaveRequestPayload(BaseModel):
    staff_id: str = Field(..., min_length=1, max_length=128)
    staff_name: str | None = Field(None, max_length=200)
    leave_type: Literal["annual", "sick", "maternity", "paternity", "unpaid", "bereavement", "excused"] = "annual"
    start_date: str = Field(..., description="ISO date YYYY-MM-DD")
    end_date: str = Field(..., description="ISO date YYYY-MM-DD")
    reason: str | None = Field(None, max_length=500)
    total_days: int | None = Field(None, ge=1, le=365)

    @field_validator("start_date", "end_date")
    @classmethod
    def _valid_iso(cls, v: str) -> str:
        try:
            if date.fromisoformat(v).isoformat() != v:
                raise ValueError("Tarih YYYY-MM-DD olmalı")
        except Exception as exc:
            raise ValueError("Geçersiz tarih formatı (YYYY-MM-DD)") from exc
        return v


class LeaveDecision(BaseModel):
    # Task #263: 2-aşamalı onay state machine.
    #   pending → dept_approve → dept_approved → approve → approved
    #   pending / dept_approved → reject → rejected (note ZORUNLU)
    decision: Literal["dept_approve", "approve", "reject"]
    note: str | None = Field(None, max_length=500)


class PayrollFinalizePayload(BaseModel):
    month: str = Field(..., pattern=r"^\d{4}-\d{2}$")


# ============= Payroll v2 (Task #264) =============
# `payroll_runs` koleksiyonu: dry-run preview + draft + locked lifecycle.
# `payroll_revisions` koleksiyonu: locked sonrası düzeltme audit zinciri.

PAYROLL_EXTRA_KINDS = (
    "bonus",  # prim
    "meal",  # yemek
    "transport",  # yol
    "advance",  # avans (kesinti yönü)
    "deduction",  # diğer kesinti
)


class PayrollExtraLine(BaseModel):
    """Personel başına manuel ekleme/kesinti satırı.

    `kind`:
      - bonus    → brüte eklenir (prim)
      - meal     → brüte eklenir (yemek yardımı, vergi-dışı varsayım yok)
      - transport→ brüte eklenir (yol yardımı)
      - advance  → nete kesinti (avans mahsup)
      - deduction→ nete kesinti (diğer)
    `amount` her zaman pozitif TRY; yönü `kind` belirler.
    """

    staff_id: str = Field(..., min_length=1, max_length=128)
    kind: Literal["bonus", "meal", "transport", "advance", "deduction"]
    amount: float = Field(..., gt=0, le=1_000_000, allow_inf_nan=False)
    note: str | None = Field(None, max_length=200)


class PayrollSavePayload(BaseModel):
    """`POST /hr/payroll/{month}/save` — draft run upsert.

    Idempotent: aynı (tenant, period_month) için açık draft varsa üzerine yazar.
    `extras`: per-staff manuel kalemler (avans/prim/yemek/yol/kesinti).
    """

    extras: list[PayrollExtraLine] = Field(default_factory=list, max_length=2000)
    note: str | None = Field(None, max_length=500)


class PayrollRevisionPayload(BaseModel):
    """`POST /hr/payroll/{run_id}/revisions` — locked run düzeltmesi.

    Yeni bir draft run açar (parent_run_id link); locked run değişmez.
    `reason` zorunlu (KVKK + iş hukuku audit).
    """

    reason: str = Field(..., min_length=3, max_length=500)
    extras: list[PayrollExtraLine] = Field(default_factory=list, max_length=2000)


class PayrollExtrasUpdatePayload(PayrollSavePayload):
    expected_updated_at: str = Field(min_length=1, max_length=60)


class PerformanceReviewPayload(BaseModel):
    staff_id: str = Field(..., min_length=1, max_length=128)
    reviewer_name: str | None = Field(None, max_length=200)
    period: str | None = Field(None, max_length=64)
    overall_score: float = Field(..., ge=0, le=10)
    goals: str | None = Field(None, max_length=2000)
    strengths: str | None = Field(None, max_length=2000)
    improvement_areas: str | None = Field(None, max_length=2000)
    template_id: str | None = Field(None, max_length=128)
    competency_scores: dict[str, float] | None = None  # {"Müşteri ilişkileri": 8.5, ...}


class JobPostingPayload(BaseModel):
    """Personel ihtiyaç talebi / iş ilanı formu.

    Bu model iki amaca hizmet eder:
    - `request_type='internal_request'` (varsayılan): Departman müdürü
      personel ihtiyacı bildirir, HR yöneticisi onaylayınca aday alımına açılır.
    - `request_type='public_posting'`: Direkt kabul edilmiş açık pozisyon
      (legacy davranış; ileride dış kanal entegrasyonu eklenirse kullanılır).
    """

    title: str = Field(..., min_length=1, max_length=200)
    department: str = Field(..., max_length=100)
    description: str | None = Field(None, max_length=5000)
    employment_type: Literal["full_time", "part_time", "seasonal", "intern", "contract"] = "full_time"
    location: str | None = Field(None, max_length=200)
    salary_range: str | None = Field(None, max_length=100)
    # Personel talebi alanları
    request_type: Literal["internal_request", "public_posting"] = "internal_request"
    headcount_needed: int = Field(1, ge=1, le=50)
    urgency: Literal["low", "normal", "high", "critical"] = "normal"
    justification: str | None = Field(None, max_length=2000)
    needed_by: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")

    @field_validator("needed_by", mode="before")
    @classmethod
    def _empty_needed_by_is_unspecified(cls, value: Any) -> Any:
        """HTML date inputs submit an empty string when an optional date is blank."""
        if isinstance(value, str) and not value.strip():
            return None
        return value


class JobDecisionPayload(BaseModel):
    note: str | None = Field(None, max_length=500)


# ============= Attendance =============


@router.post("/hr/clock-in", dependencies=[Depends(require_feature("hr", "shift"))])
async def clock_in(payload: ClockInRequest, current_user: User = Depends(get_current_user)):
    """Personel giriş kaydı — tenant scoped, takvim günü, validated staff_id."""
    staff = await _verify_staff_in_tenant(payload.staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı veya bu tenant'a ait değil")

    work_date_iso = (await _attendance_date(current_user.tenant_id)).isoformat()
    # Açık giriş kaydını tarihten bağımsız engelle: gece yarısından
    # sonra aynı personel için ikinci açık vardiya oluşmamalı.
    existing = await db.attendance_records.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "staff_id": payload.staff_id,
            "clock_out": None,
        }
    )
    if existing:
        return {"success": False, "message": "Açık giriş kaydı mevcut", "time": existing.get("clock_in")}

    record = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": payload.staff_id,
        "staff_name": staff.get("name"),
        "date": work_date_iso,
        "clock_in": datetime.now(UTC).isoformat(),
        "clock_out": None,
        "status": "present",
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.attendance_records.insert_one(record)
    return {"success": True, "message": "Giriş kaydedildi", "time": record["clock_in"]}


@router.post("/hr/clock-out", dependencies=[Depends(require_feature("hr", "shift"))])
async def clock_out(payload: ClockInRequest, current_user: User = Depends(get_current_user)):
    # Tenant scoped; açık vardiya gün sonu sonrasında da kapatılabilsin.
    # Böylece eski takvim-tarihli kayıtlar da kilitli kalmaz.
    record = await db.attendance_records.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "staff_id": payload.staff_id,
            "clock_out": None,
        }
    )
    if record:
        clock_out_time = datetime.now(UTC)
        clock_in_time = datetime.fromisoformat(record["clock_in"].replace("Z", "+00:00"))
        hours = (clock_out_time - clock_in_time).total_seconds() / 3600
        await db.attendance_records.update_one({"id": record["id"], "tenant_id": current_user.tenant_id}, {"$set": {"clock_out": clock_out_time.isoformat(), "total_hours": round(hours, 2)}})
        return {"success": True, "hours_worked": round(hours, 2)}
    return {"success": False, "message": "Açık giriş kaydı bulunamadı"}


def _parse_date_range(start: str | None, end: str | None, days: int = 7, *, default_today: date | None = None):
    today = default_today or _today_local()
    start_date = datetime.fromisoformat(start).date() if start else today - timedelta(days=days)
    end_date = datetime.fromisoformat(end).date() if end else today
    if start_date > end_date:
        start_date, end_date = end_date, start_date
    return start_date, end_date


@router.get("/hr/attendance/records", dependencies=[Depends(require_feature("hr", "shift"))])
async def get_attendance_records(start_date: str | None = None, end_date: str | None = None, staff_id: str | None = None, limit: int = 500, current_user: User = Depends(get_current_user)):
    start_dt, end_dt = _parse_date_range(
        start_date,
        end_date,
        days=7,
        default_today=await _attendance_date(current_user.tenant_id),
    )
    query: dict[str, Any] = {"tenant_id": current_user.tenant_id, "date": {"$gte": start_dt.isoformat(), "$lte": end_dt.isoformat()}}
    if staff_id:
        query["staff_id"] = staff_id
    records = await db.attendance_records.find(query, {"_id": 0}).sort("clock_in", -1).limit(limit).to_list(limit)
    staff_map = await _get_staff_map(current_user.tenant_id)
    for record in records:
        staff = staff_map.get(record["staff_id"])
        if staff:
            record["staff_name"] = staff.get("name") or record.get("staff_name")
            record["department"] = staff.get("department")
            record["position"] = staff.get("position")
    return {"records": records, "total": len(records), "range": {"start": start_dt.isoformat(), "end": end_dt.isoformat()}}


@router.get("/hr/attendance/summary", dependencies=[Depends(require_feature("hr", "shift"))])
async def get_attendance_summary(start_date: str | None = None, end_date: str | None = None, current_user: User = Depends(get_current_user)):
    start_dt, end_dt = _parse_date_range(
        start_date,
        end_date,
        days=30,
        default_today=await _attendance_date(current_user.tenant_id),
    )
    query = {"tenant_id": current_user.tenant_id, "date": {"$gte": start_dt.isoformat(), "$lte": end_dt.isoformat()}}
    # Totals over every record in the range, grouped in the database: a
    # list size never cuts the report (70 staff x 30 days = 2100 records).
    pipeline = [
        {"$match": {**query, "staff_id": {"$nin": [None, ""]}}},
        {"$group": {"_id": "$staff_id", "total_hours": {"$sum": {"$ifNull": ["$total_hours", 0]}}, "days_present": {"$sum": 1}}},
    ]
    staff_map = await _get_staff_map(current_user.tenant_id)

    summary: dict[str, Any] = {}
    async for row in db.attendance_records.aggregate(pipeline):
        staff_id = row["_id"]
        summary[staff_id] = {"staff_id": staff_id, "total_hours": round(float(row.get("total_hours") or 0), 2),
                             "days_present": int(row.get("days_present") or 0), "overtime_hours": 0, "late_count": 0}

    for staff_id, data in summary.items():
        staff = staff_map.get(staff_id, {})
        data["staff_name"] = staff.get("name", staff_id)
        data["department"] = staff.get("department", "unknown")
        data["position"] = staff.get("position", "Staff")
        overtime_threshold = staff.get("monthly_hours", TR_DEFAULT_MONTHLY_HOURS)
        if data["total_hours"] > overtime_threshold:
            data["overtime_hours"] = round(data["total_hours"] - overtime_threshold, 2)
        data["average_daily_hours"] = round(data["total_hours"] / data["days_present"], 2) if data["days_present"] else 0

    summary_list = sorted(summary.values(), key=lambda x: x["staff_name"])
    total_hours = round(sum(item["total_hours"] for item in summary_list), 2)

    # Aktif personel sayısı: hem staff_members'da olanlar hem users
    # tablosundan türeyenler (HRv2 derived staff). `_get_staff_map` yalnızca
    # staff_members'ı döndürdüğü için users tarafını ayrıca sayıyoruz.
    explicit_count = await db.staff_members.count_documents({"tenant_id": current_user.tenant_id, "active": True})
    derived_roles = ["housekeeping", "front_desk", "supervisor", "finance", "sales", "admin"]
    derived_count = await db.users.count_documents(
        {
            "tenant_id": current_user.tenant_id,
            "is_active": True,
            "role": {"$in": derived_roles},
        }
    )
    total_active_staff = explicit_count + derived_count

    # Devam kayıtlı personel başına ortalamayı koru, bilgi amaçlı
    # genel ortalamayı (gerçek headcount'a göre) ayrı alanla sunalım.
    avg_hours = round(total_hours / len(summary_list), 2) if summary_list else 0
    avg_hours_per_active_staff = round(total_hours / total_active_staff, 2) if total_active_staff else 0

    return {
        "summary": summary_list,
        "range": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
        "metrics": {
            "staff_count": len(summary_list),
            "total_active_staff": total_active_staff,
            "total_hours": total_hours,
            "avg_hours_per_staff": avg_hours,
            "avg_hours_per_active_staff": avg_hours_per_active_staff,
        },
    }


# ============= Leave =============

LEAVE_TYPE_LABELS = {
    "annual": "Yıllık izin",
    "sick": "Hastalık izni",
    "maternity": "Doğum izni",
    "paternity": "Babalık izni",
    "unpaid": "Ücretsiz izin",
    "bereavement": "Vefat izni",
    "excused": "Mazeret izni",
}
LEAVE_STATUS_LABELS = {
    "pending": "Onay bekliyor",
    "dept_approved": "Departman onayladı",
    "approved": "Onaylandı",
    "hr_approved": "Onaylandı",
    "rejected": "Reddedildi",
    "cancelled": "İptal edildi",
}


def _leave_day_counts(leave: dict, staff: dict | None) -> tuple[int, float]:
    """(takvim günü, izinden düşülen gün).

    Yıllık izinde hafta tatili ve resmi tatiller düşülmez (İş K. m.56); diğer
    izin türlerinde ikisi aynıdır. Kayıtta alan olmasa da hesaplanır.
    """
    try:
        start = date.fromisoformat(str(leave.get("start_date"))[:10])
        end = date.fromisoformat(str(leave.get("end_date"))[:10])
    except ValueError:  # bozuk eski kayıt listeyi düşürmesin
        stored = int(leave.get("total_days") or 0)
        return stored, stored
    total = max(0, (end - start).days + 1)
    if leave.get("leave_type") != "annual":
        return total, total
    return total, leave_rules.chargeable_leave_days(start, end, rest_days=leave_rules.weekly_rest_days(staff))


async def _leave_staff(tenant_id: str, leaves: list[dict]) -> dict[str, dict]:
    """İzin satırlarındaki personelin hafta tatili bilgisi."""
    ids = list({leave.get("staff_id") for leave in leaves if leave.get("staff_id")})
    if not ids:
        return {}
    rows = await db.staff_members.find(
        {"tenant_id": tenant_id, "id": {"$in": ids}}, {"_id": 0, "id": 1, "weekly_off_days": 1}
    ).to_list(None)
    return {row["id"]: row for row in rows}


def _leave_days_text(total: int, chargeable: float) -> str:
    if chargeable == total:
        return f"{total} gün"
    return f"izinden {chargeable:g} gün düşülür, {total} takvim günü".replace(".", ",")


@router.post("/hr/leave-request", dependencies=[Depends(require_feature("hr", "leave"))])
async def create_leave_request(
    payload: LeaveRequestPayload,
    current_user: User = Depends(get_current_user),
):
    """
    İzin talebi oluştur. Bug DAK round-7: Önceden permission gate yoktu ve
    Pydantic doğrulaması yapılmıyordu — kullanıcı başkası adına talep yaratabiliyordu.
    Şimdi: staff_id mutlaka aynı tenant'ta olmalı; HR yönetici yetkisi yoksa
    kullanıcı SADECE kendi user.id'sine eşleşen staff_id ile talep oluşturabilir.
    """
    staff = await _verify_staff_in_tenant(payload.staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı veya bu tenant'a ait değil")

    # Self-leave kontrolü: HR yönetici izni olmayan kullanıcı sadece kendi adına talep edebilir
    is_self = payload.staff_id == getattr(current_user, "id", None) or _is_own_record(staff, current_user)
    if not is_self:
        # HR yönetici yetkisi gereken roller: admin/supervisor/finance
        manager_roles = {"admin", "supervisor", "finance"}
        if (getattr(current_user, "role", None) or "").lower() not in manager_roles and not _user_has_hr_op(current_user, "manage_hr"):
            raise HTTPException(status_code=403, detail="Başka personel adına izin talebi oluşturma yetkiniz yok")

    start = datetime.fromisoformat(payload.start_date).date()
    end = datetime.fromisoformat(payload.end_date).date()
    if end < start:
        raise HTTPException(status_code=400, detail="Bitiş tarihi başlangıçtan önce olamaz")
    total_days = (end - start).days + 1
    if total_days > 365 or (payload.total_days is not None and payload.total_days != total_days):
        raise HTTPException(400, "İzin gün sayısı tarih aralığıyla uyuşmalı ve 365 günü aşmamalı")

    overlap = await db.leave_requests.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "staff_id": payload.staff_id,
            "status": {"$in": [*LEAVE_OPEN_STATUSES, *LEAVE_APPROVED_STATUSES]},
            "start_date": {"$lte": payload.end_date},
            "end_date": {"$gte": payload.start_date},
        },
        {"_id": 0, "start_date": 1, "end_date": 1, "status": 1},
    )
    if overlap:
        state = "onaylı" if overlap["status"] in LEAVE_APPROVED_STATUSES else "onay bekleyen"
        raise HTTPException(409, f"Bu personelin {overlap['start_date']} → {overlap['end_date']} tarihlerinde {state} izni var")

    _, chargeable_days = _leave_day_counts(
        {"start_date": payload.start_date, "end_date": payload.end_date, "leave_type": payload.leave_type},
        staff,
    )

    leave = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": payload.staff_id,
        "staff_name": payload.staff_name or staff.get("name") or "Personel",
        "leave_type": payload.leave_type,
        "start_date": payload.start_date,
        "end_date": payload.end_date,
        "total_days": total_days,
        "chargeable_days": chargeable_days,
        "reason": payload.reason,
        "status": "pending",
        "requested_by": getattr(current_user, "id", None),
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.leave_requests.insert_one(leave)

    # HR yöneticilerine bildirim — onay bekleyen talep
    await _notify_hr_managers(
        current_user.tenant_id,
        kind="leave_request",
        title="Yeni izin talebi",
        body=(f"{leave['staff_name']} • {LEAVE_TYPE_LABELS[payload.leave_type]} • {payload.start_date} → {payload.end_date} ({_leave_days_text(total_days, chargeable_days)})"),
        link=f"/hr?tab=leave&id={leave['id']}",
        ref_id=leave["id"],
    )

    return {"success": True, "leave_id": leave["id"], "total_days": total_days, "chargeable_days": chargeable_days, "status": "pending"}


@router.get("/hr/leave-requests", dependencies=[Depends(require_feature("hr", "leave"))])
async def list_leave_requests(
    status: str | None = None,
    staff_id: str | None = None,
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=500),
    current_user: User = Depends(get_current_user),
):
    query: dict[str, Any] = {"tenant_id": current_user.tenant_id}
    if status:
        query["status"] = status
    if staff_id:
        query["staff_id"] = staff_id
    # Get counts using aggregation
    pipeline = [{"$match": query}, {"$group": {"_id": "$status", "count": {"$sum": 1}}}]
    agg = await db.leave_requests.aggregate(pipeline).to_list(None)
    counts = {"pending": 0, "approved": 0, "rejected": 0}
    total = 0
    for doc in agg:
        status_val = doc.get("_id", "pending")
        if status_val:
            counts[status_val] = doc["count"]
            total += doc["count"]

    skip = (page - 1) * limit
    items = await db.leave_requests.find(query, {"_id": 0}).sort("created_at", -1).skip(skip).limit(limit).to_list(None)
    staff_by_id = await _leave_staff(current_user.tenant_id, items)
    for item in items:
        item["total_days"], item["chargeable_days"] = _leave_day_counts(item, staff_by_id.get(item.get("staff_id")))

    total_pages = (total + limit - 1) // limit if limit > 0 else 0
    return {"items": items, "total": total, "counts": counts, "page": page, "limit": limit, "total_pages": total_pages}


async def _apply_leave_to_shifts(
    tenant_id: str,
    leave: dict,
    *,
    database=None,
) -> int:
    """Final onaylı izin → izin gününe `shift_schedules` üzerinde
    status='on_leave' satırı upsert. Lock YARATMAZ (izin kapsayan gün
    çakışma kontratının dışındadır; overlap guard sadece aktif vardiya
    için anlamlıdır). Idempotent: aynı (staff,date,leave_id) için
    yeniden çağrılırsa duplicate açmaz."""
    database = database if database is not None else db
    start = date.fromisoformat(leave["start_date"])
    end = date.fromisoformat(leave["end_date"])
    cur = start
    written = 0
    leave_type = leave.get("leave_type")
    leave_label = LEAVE_TYPE_LABELS.get(leave_type, leave_type)
    rest_days = leave_rules.weekly_rest_days(
        await database.staff_members.find_one(
            {"tenant_id": tenant_id, "id": leave["staff_id"]}, {"_id": 0, "weekly_off_days": 1}
        )
    )
    # Hafta tatili ve resmi tatil de planda kapatılır (izindeki personele o gün
    # vardiya yazılmasın) ama yıllık izinden düşülmez; not bunu söyler.
    while cur <= end:
        d_iso = cur.isoformat()
        leave_notes = f"İzin: {leave_label}" if leave_label else "İzin"
        if leave_type == "annual" and leave_rules.chargeable_leave_days(cur, cur, rest_days=rest_days) == 0:
            leave_notes += " (tatil günü, izinden düşülmez)"
        # Task #263: Mevcut shift'i `on_leave` olarak işaretle (eski davranış
        # yeni satır eklerdi → planner çift kayıt görüyordu). Mevcut shift
        # varsa status='on_leave' + leave_id setle; lock konvansiyonel olarak
        # release edilmez çünkü on_leave kayıt çakışma kontratının dışında.
        existing = await database.shift_schedules.find_one(
            {
                "tenant_id": tenant_id,
                "staff_id": leave["staff_id"],
                "shift_date": d_iso,
                "status": {"$ne": "cancelled"},
            }
        )
        if existing is not None:
            await database.shift_schedules.update_one(
                {"id": existing["id"], "tenant_id": tenant_id},
                {
                    "$set": {
                        "status": "on_leave",
                        "leave_id": leave["id"],
                        "leave_type": leave_type,
                        "notes": leave_notes,
                        "on_leave_applied_at": datetime.now(UTC).isoformat(),
                        "on_leave_applied_via": "leave_approval",
                    }
                },
            )
            if existing.get("status") != "on_leave" or existing.get("leave_id") != leave["id"]:
                written += 1
        else:
            # Mevcut shift yoksa yeni on_leave kayıt aç (idempotent: aynı leave_id
            # için tekrar çağrılırsa update_one match eder, insert YOK).
            res = await database.shift_schedules.update_one(
                {
                    "tenant_id": tenant_id,
                    "staff_id": leave["staff_id"],
                    "shift_date": d_iso,
                    "status": "on_leave",
                    "leave_id": leave["id"],
                },
                {
                    "$setOnInsert": {
                        "id": str(uuid.uuid4()),
                        "tenant_id": tenant_id,
                        "staff_id": leave["staff_id"],
                        "staff_name": leave.get("staff_name"),
                        "shift_date": d_iso,
                        "shift_type": "off",
                        "start_time": "00:00",
                        "end_time": "23:59",
                        "crosses_midnight": False,
                        "end_date": d_iso,
                        "status": "on_leave",
                        "leave_id": leave["id"],
                        "leave_type": leave_type,
                        "notes": leave_notes,
                        "created_at": datetime.now(UTC).isoformat(),
                        "created_via": "leave_approval",
                    },
                },
                upsert=True,
            )
            if res.upserted_id is not None:
                written += 1
        cur += timedelta(days=1)
    return written


@router.post("/hr/leave-request/{leave_id}/decision", dependencies=[Depends(require_feature("hr", "leave"))])
async def decide_leave_request(
    leave_id: str,
    payload: LeaveDecision,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),  # HR yönetici yetkisi
):
    leave = await db.leave_requests.find_one({"tenant_id": current_user.tenant_id, "id": leave_id})
    if not leave:
        raise HTTPException(status_code=404, detail="İzin talebi bulunamadı")

    async def decide(database):
        return await _decide_leave_request(leave_id, payload, current_user, database)

    return await run_atomic(db, get_motor_database().client, current_user.tenant_id, f"hr-leave:{leave['staff_id']}", decide)


def _leave_days_in_year(leave: dict, year: int) -> int:
    start = max(date.fromisoformat(leave["start_date"][:10]), date(year, 1, 1))
    end = min(date.fromisoformat(leave["end_date"][:10]), date(year, 12, 31))
    return max(0, (end - start).days + 1)


def _annual_leave_days_in_year(leave: dict, year: int, rest_days: frozenset[int]) -> float:
    """Yıllık izinden düşülen gün: hafta tatili ve resmi tatiller sayılmaz (İş K. m.56)."""
    return leave_rules.chargeable_leave_days(leave["start_date"], leave["end_date"], year=year, rest_days=rest_days)


async def _validate_leave_approval(database, leave, tenant_id):
    overlap = await database.leave_requests.find_one(
        {
            "tenant_id": tenant_id,
            "staff_id": leave["staff_id"],
            "id": {"$ne": leave["id"]},
            "status": {"$in": ["approved", "hr_approved"]},
            "start_date": {"$lte": leave["end_date"]},
            "end_date": {"$gte": leave["start_date"]},
        }
    )
    if overlap:
        raise HTTPException(409, "Bu tarihlerde onaylı izin mevcut")
    if leave.get("leave_type") != "annual":
        return
    staff = await database.staff_members.find_one({"tenant_id": tenant_id, "id": leave["staff_id"]}, {"_id": 0})
    rest_days = leave_rules.weekly_rest_days(staff)
    for year in range(int(leave["start_date"][:4]), int(leave["end_date"][:4]) + 1):
        balance = await database.leave_balances.find_one({"tenant_id": tenant_id, "staff_id": leave["staff_id"], "year": year}) or {}
        used = 0
        async for prior in database.leave_requests.find(
            {
                "tenant_id": tenant_id,
                "staff_id": leave["staff_id"],
                "leave_type": "annual",
                "status": {"$in": ["approved", "hr_approved"]},
                "start_date": {"$lte": f"{year}-12-31"},
                "end_date": {"$gte": f"{year}-01-01"},
            }
        ):
            used += _annual_leave_days_in_year(prior, year, rest_days)
        entitlement = leave_rules.annual_entitlement(balance, staff, year)["days"]
        available = entitlement + balance.get("carry_over", 0) - used
        if _annual_leave_days_in_year(leave, year, rest_days) > available:
            raise HTTPException(409, f"{year} yılı yıllık izin bakiyesi yetersiz")


async def _decide_leave_request(leave_id, payload, current_user, database):
    leave = await database.leave_requests.find_one({"tenant_id": current_user.tenant_id, "id": leave_id})
    if not leave:
        raise HTTPException(status_code=404, detail="İzin talebi bulunamadı")

    staff = await database.staff_members.find_one({"tenant_id": current_user.tenant_id, "id": leave["staff_id"]}, {"_id": 0, "weekly_off_days": 1})
    total_days, chargeable_days = _leave_day_counts(leave, staff)
    day_counts = {"total_days": total_days, "chargeable_days": chargeable_days}

    current_status = leave.get("status", "pending")
    if current_status == "approved" and payload.decision == "approve":
        written = await _apply_leave_to_shifts(current_user.tenant_id, leave, database=database)
        return {"success": True, "status": "approved", "on_leave_shifts_created": written, **day_counts}
    if (current_status, payload.decision) in {("dept_approved", "dept_approve"), ("rejected", "reject")}:
        return {"success": True, "status": current_status, "on_leave_shifts_created": 0, **day_counts}
    # Task #263: 2-aşamalı state machine.
    if payload.decision == "reject":
        if current_status not in ("pending", "dept_approved"):
            raise HTTPException(
                status_code=400,
                detail=f"Bu talep zaten karara bağlanmış (status={current_status})",
            )
        if not (payload.note and payload.note.strip()):
            raise HTTPException(
                status_code=400,
                detail="Red için gerekçe (note) zorunludur",
            )
        new_status = "rejected"
    elif payload.decision == "dept_approve":
        if current_status != "pending":
            raise HTTPException(
                status_code=400,
                detail=(f"Departman onayı sadece pending durumdan verilebilir (mevcut: {current_status})"),
            )
        new_status = "dept_approved"
    else:  # 'approve' (final HR) — Task #263: strict chain enforcement
        if current_status != "dept_approved":
            raise HTTPException(
                status_code=400,
                detail=(f"Final onay sadece departman onayından sonra verilebilir (mevcut: {current_status}). Önce 'dept_approve' aşaması gerekli."),
            )
        await _validate_leave_approval(database, leave, current_user.tenant_id)
        new_status = "approved"

    update_set: dict[str, Any] = {
        "status": new_status,
        "decision_note": payload.note,
        "decided_at": datetime.now(UTC).isoformat(),
    }
    decision_history = leave.get("decision_history") or []
    decision_history.append(
        {
            "stage": payload.decision,
            "status": new_status,
            "by": getattr(current_user, "id", None),
            "at": datetime.now(UTC).isoformat(),
            "note": payload.note,
        }
    )
    update_set["decision_history"] = decision_history
    if new_status == "dept_approved":
        update_set["dept_approved_by"] = getattr(current_user, "id", None)
        update_set["dept_approved_at"] = datetime.now(UTC).isoformat()
    elif new_status == "approved":
        update_set["decided_by"] = getattr(current_user, "id", None)
        update_set["approved_by"] = getattr(current_user, "id", None)
        update_set["approved_at"] = datetime.now(UTC).isoformat()
    else:
        update_set["decided_by"] = getattr(current_user, "id", None)

    result = await database.leave_requests.update_one(
        {"tenant_id": current_user.tenant_id, "id": leave_id, "status": current_status},
        {"$set": update_set},
    )
    if result.matched_count != 1:
        raise HTTPException(409, "İzin durumu değişti; yenileyip tekrar deneyin")

    on_leave_written = 0
    if new_status == "approved":
        # Final onay: shift_schedules üstüne on_leave upsert.
        on_leave_written = await _apply_leave_to_shifts(
            current_user.tenant_id,
            {**leave, **update_set, "id": leave_id},
            database=database,
        )

    # Talep sahibine bildirim — kararı duyur
    requester_id = leave.get("requested_by") or leave.get("staff_id")
    if requester_id:
        notif_title = {
            "approved": "İzin talebiniz onaylandı",
            "dept_approved": "İzin talebiniz departman onayı aldı (HR onayı bekleniyor)",
            "rejected": "İzin talebiniz reddedildi",
        }[new_status]
        await _notify_user(
            current_user.tenant_id,
            user_id=requester_id,
            kind=f"leave_{new_status}",
            title=notif_title,
            body=(f"{leave.get('start_date')} → {leave.get('end_date')} • {_leave_days_text(total_days, chargeable_days)}" + (f" • Not: {payload.note}" if payload.note else "")),
            link="/app/izin-avans",
            ref_id=leave_id,
            database=database,
        )
    return {
        "success": True,
        "status": new_status,
        "on_leave_shifts_created": on_leave_written,
        **day_counts,
    }


@router.get("/hr/leave/calendar", dependencies=[Depends(require_feature("hr", "leave"))])
async def leave_calendar(
    month: str = Query(..., pattern=r"^\d{4}-\d{2}$"),
    department: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Ay görünümü: per-staff per-day matrix. Sadece status IN
    (dept_approved, approved) izinler döner. Frontend takvim renkler."""
    yyyy, mm = month.split("-")
    start = date(int(yyyy), int(mm), 1)
    next_month = start.replace(day=28) + timedelta(days=4)
    end = next_month - timedelta(days=next_month.day)

    query: dict[str, Any] = {
        "tenant_id": current_user.tenant_id,
        "status": {"$in": ["dept_approved", "approved"]},
        "start_date": {"$lte": end.isoformat()},
        "end_date": {"$gte": start.isoformat()},
    }
    leaves = await db.leave_requests.find(
        query,
        {"_id": 0, "id": 1, "staff_id": 1, "staff_name": 1, "leave_type": 1, "status": 1, "start_date": 1, "end_date": 1},
    ).to_list(2000)

    # Department filter (staff lookup)
    if department:
        staff_in_dept: set[str] = set()
        async for s in db.staff_members.find(
            {"tenant_id": current_user.tenant_id, "department": department},
            {"_id": 0, "id": 1},
        ):
            staff_in_dept.add(s["id"])
        leaves = [l for l in leaves if l["staff_id"] in staff_in_dept]

    # Per-day occupancy: {day_iso: [staff_id, ...]}
    by_day: dict[str, list[dict]] = {}
    cur = start
    while cur <= end:
        by_day[cur.isoformat()] = []
        cur += timedelta(days=1)
    for l in leaves:
        ls = max(date.fromisoformat(l["start_date"]), start)
        le = min(date.fromisoformat(l["end_date"]), end)
        c = ls
        while c <= le:
            by_day[c.isoformat()].append(
                {
                    "leave_id": l["id"],
                    "staff_id": l["staff_id"],
                    "staff_name": l.get("staff_name"),
                    "leave_type": l.get("leave_type"),
                    "status": l.get("status"),
                }
            )
            c += timedelta(days=1)
    return {
        "month": month,
        "range": {"start": start.isoformat(), "end": end.isoformat()},
        "days": by_day,
        "leaves": leaves,
        "total": len(leaves),
    }


# ============= Notification helpers (HR akışı için) =============


def _build_notification_doc(
    tenant_id: str,
    *,
    user_id: str | None,
    kind: str,
    title: str,
    body: str,
    link: str | None,
    ref_id: str | None,
) -> dict:
    """notifications koleksiyon şemasıyla uyumlu doc üretir.

    notification_router.list_notifications {type, title, message, action_url}
    alanlarını okur — bu helper bu adlandırmayı kullanır; ek olarak
    'kind' ve 'ref_id' metadata içine konur (debugging / future filtering için).
    """
    now_iso = datetime.now(UTC).isoformat()
    return {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "user_id": user_id,
        "type": kind,  # list endpoint 'type' okuyor
        "title": title,
        "message": body,  # list endpoint 'message' okuyor
        "body": body,  # backward-compat (bazı yerler 'body' kullanıyor)
        "priority": "normal",
        "action_url": link,  # list endpoint 'action_url' okuyor
        "metadata": {"kind": kind, "ref_id": ref_id} if ref_id else {"kind": kind},
        "read": False,
        "created_at": now_iso,
        "sent_at": now_iso,
    }


async def _notify_hr_managers(
    tenant_id: str,
    *,
    kind: str,
    title: str,
    body: str,
    link: str | None = None,
    ref_id: str | None = None,
):
    """HR yönetici rollerindeki tüm aktif kullanıcılara in-app bildirim gönder."""
    cursor = db.users.find(
        {
            "tenant_id": tenant_id,
            "is_active": True,
            "$or": [
                {"role": {"$in": ["super_admin", "admin", "supervisor", "finance", "hr_manager"]}},
                {"granted_permissions": "manage_hr"},
            ],
        },
        {"_id": 0, "id": 1},
    )
    user_ids = [u["id"] async for u in cursor if u.get("id")]
    if not user_ids:
        return
    docs = [
        _build_notification_doc(
            tenant_id,
            user_id=uid,
            kind=kind,
            title=title,
            body=body,
            link=link,
            ref_id=ref_id,
        )
        for uid in user_ids
    ]
    try:
        await db.notifications.insert_many(docs)
    except Exception as exc:  # pragma: no cover
        logger.warning("HR bildirimi yazılamadı: %s", exc)


async def _notify_user(
    tenant_id: str,
    *,
    user_id: str,
    kind: str,
    title: str,
    body: str,
    link: str | None = None,
    ref_id: str | None = None,
    database=None,
):
    """Tek kullanıcıya in-app bildirim gönder."""
    if database is not None:
        await database.notifications.insert_one(_build_notification_doc(tenant_id, user_id=user_id, kind=kind, title=title, body=body, link=link, ref_id=ref_id))
        return
    try:
        await db.notifications.insert_one(
            _build_notification_doc(
                tenant_id,
                user_id=user_id,
                kind=kind,
                title=title,
                body=body,
                link=link,
                ref_id=ref_id,
            )
        )
    except Exception as exc:  # pragma: no cover
        logger.warning("HR bildirimi yazılamadı: %s", exc)


# ============= Payroll =============

# NOTE: The dynamic `GET /hr/payroll/{month}` is intentionally declared
# AFTER the static export/finalize routes so FastAPI matches static first.


def _compute_payroll_for_month(
    records: list[dict],
    staff_map: dict[str, dict],
    month: str,
    rates: dict[str, float] | None = None,
) -> list[dict]:
    rates = rates or TR_PAYROLL_TAX_RATES_DEFAULT
    payroll_rows: dict[str, float] = {}
    for record in records:
        staff_id = record["staff_id"]
        payroll_rows.setdefault(staff_id, 0.0)
        payroll_rows[staff_id] += record.get("total_hours", 0)

    payroll: list[dict] = []
    for staff_id, total_hours in payroll_rows.items():
        staff = staff_map.get(staff_id, {})
        hourly_rate = float(staff.get("hourly_rate") or TR_DEFAULT_HOURLY_RATE)
        monthly_hours = float(staff.get("monthly_hours") or TR_DEFAULT_MONTHLY_HOURS)
        overtime_rate = float(staff.get("overtime_rate") or hourly_rate * TR_DEFAULT_OVERTIME_MULTIPLIER)
        overtime_hours = max(0.0, total_hours - monthly_hours)
        base_hours = total_hours - overtime_hours
        gross_pay = (base_hours * hourly_rate) + (overtime_hours * overtime_rate)

        # Basitleştirilmiş TR kesinti modeli (yaklaşık). Oranlar tenant'a özel
        # olabilir (yoksa varsayılan): SGK işçi payı, işsizlik, gelir vergisi
        # (matrah = brüt - SGK - işsizlik), damga vergisi.
        sgk_employee = round(gross_pay * rates["sgk_employee"] / 100, 2)
        unemployment = round(gross_pay * rates["unemployment"] / 100, 2)
        income_tax_base = max(0.0, gross_pay - sgk_employee - unemployment)
        income_tax = round(income_tax_base * rates["income_tax"] / 100, 2)
        stamp_tax = round(gross_pay * rates["stamp_tax"] / 100, 2)
        total_deductions = round(sgk_employee + unemployment + income_tax + stamp_tax, 2)
        net_pay = round(gross_pay - total_deductions, 2)

        payroll.append(
            {
                "staff_id": staff_id,
                "staff_name": staff.get("name", staff_id),
                "department": staff.get("department", "unknown"),
                "period_month": month,
                "total_hours": round(total_hours, 2),
                "overtime_hours": round(overtime_hours, 2),
                "hourly_rate": round(hourly_rate, 2),
                "overtime_rate": round(overtime_rate, 2),
                "gross_pay": round(gross_pay, 2),
                "sgk_employee": sgk_employee,
                "unemployment": unemployment,
                "income_tax": income_tax,
                "stamp_tax": stamp_tax,
                "total_deductions": total_deductions,
                "net_salary": net_pay,
                "currency": TR_CURRENCY,
            }
        )
    return payroll


async def _build_payroll(month: str | None, tenant_id: str):
    today = _today_local()
    if month:
        start_dt = datetime.fromisoformat(f"{month}-01").date()
    else:
        start_dt = date(today.year, today.month, 1)
    next_month = start_dt.replace(day=28) + timedelta(days=4)
    end_dt = next_month - timedelta(days=next_month.day)

    query = {"tenant_id": tenant_id, "date": {"$gte": start_dt.isoformat(), "$lte": end_dt.isoformat()}}
    records = await db.attendance_records.find(query, {"_id": 0}).to_list(None)  # report totals/exports: every record, no list cap
    staff_map = await _get_staff_map(tenant_id)
    rates = await _get_payroll_tax_rates(tenant_id)
    period_month = start_dt.strftime("%Y-%m")
    payroll = _compute_payroll_for_month(records, staff_map, period_month, rates)
    return period_month, payroll


@router.get("/hr/payroll/export", dependencies=[Depends(require_feature("hr", "payroll"))])
async def export_payroll(
    month: str | None = None,
    format: str = "json",
    current_user: User = Depends(get_current_user),
    # Bug DAK round-7: Maaş PII'sı için yetki gate'i (KVKK + iş hukuku).
    _perm=Depends(require_op("view_hr")),
):
    _payroll_lifecycle_gate(current_user, allow_hr_manager=True)
    period_month, payroll, _summary = await _build_payroll_v2(current_user.tenant_id, month)

    response: dict[str, Any] = {
        "month": period_month,
        "payroll": payroll,
        "staff_count": len(payroll),
        "total_gross_pay": round(sum(row["gross_pay"] for row in payroll), 2),
        "total_net_pay": round(sum(row["net_salary"] for row in payroll), 2),
        "currency": TR_CURRENCY,
    }
    await _audit(
        current_user,
        "payroll.export",
        "payroll",
        period_month,
        f"Bordro export (format={format}, staff={len(payroll)})",
        severity="info",
    )

    # NOT: format=csv için inline base64 desteği kaldırıldı. UI artık
    # /hr/payroll/export/csv (StreamingResponse) endpoint'ini kullanıyor —
    # data: URL'in 2MB tarayıcı limitini aşan büyük tenant'larda doğru çözüm.
    return response


@router.get("/hr/payroll/export/csv", dependencies=[Depends(require_feature("hr", "payroll"))])
async def export_payroll_csv_stream(
    month: str | None = Query(None),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Current preview as CSV; saved/locked snapshots use the run XLSX export."""
    _payroll_lifecycle_gate(current_user, allow_hr_manager=True)
    period_month, payroll, _summary = await _build_payroll_v2(current_user.tenant_id, month)

    import csv

    from core.csv_safe import safe_dict_writerow

    buf = io.StringIO()
    fields = [
        "staff_id",
        "staff_name",
        "department",
        "period_month",
        "total_hours",
        "overtime_hours",
        "hourly_rate",
        "overtime_rate",
        "gross_pay",
        "sgk_employee",
        "unemployment",
        "income_tax",
        "stamp_tax",
        "total_deductions",
        "net_salary",
        "currency",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for row in payroll:
        safe_dict_writerow(writer, {field: row.get(field) for field in fields})
    csv_text = buf.getvalue()

    await _audit(
        current_user,
        "payroll.export_csv",
        "payroll",
        period_month,
        f"Bordro CSV stream (satır={len(payroll)})",
        severity="info",
    )
    return StreamingResponse(iter([csv_text]), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="payroll_{period_month}.csv"'})


@router.post("/hr/payroll/finalize", deprecated=True, dependencies=[Depends(require_feature("hr", "payroll"))])
async def finalize_payroll(
    payload: PayrollFinalizePayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """**DEPRECATED (Task #264).** Geri uyumluluk için korunur.

    Eski client'lar yeni akışa (`/save` → `/finalize`) geçmelidir; bu
    endpoint hâlâ önceki sözleşmeyi (`payroll_records` overwrite) verir
    ama OpenAPI'da `deprecated=true` görünür. Yeni gelişimde
    `POST /hr/payroll/{month}/save` + `POST /hr/payroll/{run_id}/finalize`
    kullanılmalıdır (immutable lifecycle + audit + revision desteği).
    """
    period_month, payroll = await _build_payroll(payload.month, current_user.tenant_id)
    if not payroll:
        return {"success": False, "message": "Bu ay için attendance kaydı yok", "count": 0}

    await db.payroll_records.delete_many(
        {
            "tenant_id": current_user.tenant_id,
            "period_month": period_month,
        }
    )
    for row in payroll:
        row["id"] = str(uuid.uuid4())
        row["tenant_id"] = current_user.tenant_id
        row["finalized_by"] = getattr(current_user, "id", None)
        row["finalized_at"] = datetime.now(UTC).isoformat()
    await db.payroll_records.insert_many(payroll)
    await _audit(
        current_user,
        "payroll.legacy_finalize",
        "payroll_records",
        period_month,
        f"Legacy finalize (deprecated) — ay={period_month}, satır={len(payroll)}",
        severity="warning",
    )
    return {
        "success": True,
        "period_month": period_month,
        "count": len(payroll),
        "total_gross": round(sum(r["gross_pay"] for r in payroll), 2),
        "total_net": round(sum(r["net_salary"] for r in payroll), 2),
        "currency": TR_CURRENCY,
    }


# ---------- Payroll v2 helpers (Task #264) ----------


def _payroll_apply_extras_and_overtime(
    base_rows: list[dict],
    extras: list[dict],
    overtime_by_staff: dict[str, dict],
    leaves_by_staff: dict[str, dict] | None = None,
    advances_by_staff: dict[str, list[dict]] | None = None,
    rates: dict[str, float] | None = None,
) -> list[dict]:
    """Base payroll satırlarına (saat × ücret) ekstra kalemleri ve onaylı
    mesai (overtime_requests) saatlerini uygular; her satıra `line_items`
    listesi ve yeniden hesaplanmış brüt/net döner.

    Hesap doktrin:
      1. base satır brüt'ünü baz alır (saat × ücret + attendance-derived mesai)
      2. + onaylı mesai (overtime_requests) → ek brüt (hours × hourly × 1.5)
      3. + bonus / meal / transport → ek brüt
      4. = yeni brüt → standart TR kesinti modeli (SGK/işsizlik/vergi/damga)
      5. − advance / deduction → nete kesinti (post-tax)
    """
    rates = rates or TR_PAYROLL_TAX_RATES_DEFAULT
    extras_by_staff: dict[str, list[dict]] = {}
    for ex in extras:
        extras_by_staff.setdefault(ex["staff_id"], []).append(ex)

    out: list[dict] = []
    for row in base_rows:
        sid = row["staff_id"]
        hourly_rate = float(row.get("hourly_rate") or TR_DEFAULT_HOURLY_RATE)
        line_items: list[dict] = [
            {
                "kind": "base",
                "label": "Esas ücret (saat × tarife)",
                "hours": row.get("total_hours", 0) - row.get("overtime_hours", 0),
                "rate": hourly_rate,
                "amount": round(
                    (row.get("total_hours", 0) - row.get("overtime_hours", 0)) * hourly_rate,
                    2,
                ),
                "direction": "earning",
            },
        ]
        if row.get("overtime_hours", 0) > 0:
            line_items.append(
                {
                    "kind": "overtime_attendance",
                    "label": "Mesai (devam-türetilmiş, >195h)",
                    "hours": row["overtime_hours"],
                    "rate": row.get("overtime_rate", hourly_rate * TR_DEFAULT_OVERTIME_MULTIPLIER),
                    "amount": round(
                        row["overtime_hours"] * (row.get("overtime_rate") or hourly_rate * TR_DEFAULT_OVERTIME_MULTIPLIER),
                        2,
                    ),
                    "direction": "earning",
                }
            )

        ot = overtime_by_staff.get(sid)
        if ot and ot.get("hours", 0) > 0:
            ot_amount = round(
                ot["hours"] * hourly_rate * TR_DEFAULT_OVERTIME_MULTIPLIER,
                2,
            )
            line_items.append(
                {
                    "kind": "overtime_approved",
                    "label": f"Onaylı mesai ({ot['requests']} talep)",
                    "hours": round(ot["hours"], 2),
                    "rate": round(hourly_rate * TR_DEFAULT_OVERTIME_MULTIPLIER, 2),
                    "amount": ot_amount,
                    "direction": "earning",
                }
            )

        added_earnings = 0.0
        post_tax_deductions = 0.0
        for ex in extras_by_staff.get(sid, []):
            amt = round(float(ex["amount"]), 2)
            kind = ex["kind"]
            if kind in ("bonus", "meal", "transport"):
                added_earnings += amt
                line_items.append(
                    {
                        "kind": kind,
                        "label": {"bonus": "Prim", "meal": "Yemek", "transport": "Yol"}[kind],
                        "amount": amt,
                        "direction": "earning",
                        "note": ex.get("note"),
                    }
                )
            else:  # advance / deduction
                post_tax_deductions += amt
                line_items.append(
                    {
                        "kind": kind,
                        "label": {"advance": "Avans mahsubu", "deduction": "Kesinti"}[kind],
                        "amount": amt,
                        "direction": "deduction",
                        "note": ex.get("note"),
                    }
                )

        if advances_by_staff and sid in advances_by_staff:
            for adv in advances_by_staff[sid]:
                adv_amt = round(float(adv["amount"]), 2)
                post_tax_deductions += adv_amt
                line_items.append(
                    {
                        "kind": "advance",
                        "label": f"Avans ({adv.get('reason', '')})",
                        "amount": adv_amt,
                        "direction": "deduction",
                        "note": "Sistemden otomatik eklendi",
                    }
                )

        # İzin etkisi (Task #264 post-review): onaylı leave_requests'ten
        # ay'a düşen gün sayıları → ücretsiz izin günleri NET'ten 8h × hourly
        # düşülür (eksik gün), ücretli izin günleri SGK günü için raporlanır.
        lv = (leaves_by_staff or {}).get(sid) or {}
        paid_leave_days = int(lv.get("paid_days") or 0)
        unpaid_leave_days = int(lv.get("unpaid_days") or 0)
        if unpaid_leave_days > 0:
            unpaid_amount = round(unpaid_leave_days * 8 * hourly_rate, 2)
            post_tax_deductions += unpaid_amount
            line_items.append(
                {
                    "kind": "leave_unpaid_deduction",
                    "label": f"Ücretsiz izin kesintisi ({unpaid_leave_days} gün)",
                    "days": unpaid_leave_days,
                    "rate": hourly_rate,
                    "amount": unpaid_amount,
                    "direction": "deduction",
                }
            )
        if paid_leave_days > 0:
            line_items.append(
                {
                    "kind": "leave_paid_info",
                    "label": f"Ücretli izin (bilgi, {paid_leave_days} gün)",
                    "days": paid_leave_days,
                    "amount": 0.0,
                    "direction": "info",
                }
            )

        ot_added = sum(li["amount"] for li in line_items if li["kind"] == "overtime_approved")
        new_gross = round(
            row["gross_pay"] + ot_added + added_earnings,
            2,
        )

        sgk = round(new_gross * rates["sgk_employee"] / 100, 2)
        unemp = round(new_gross * rates["unemployment"] / 100, 2)
        income_tax = round(max(0.0, new_gross - sgk - unemp) * rates["income_tax"] / 100, 2)
        stamp = round(new_gross * rates["stamp_tax"] / 100, 2)
        tax_total = round(sgk + unemp + income_tax + stamp, 2)
        net = round(new_gross - tax_total - post_tax_deductions, 2)

        new_row = dict(row)
        # SGK günü: 30 - ücretsiz izin günleri (Türk iş hukuku doktrin —
        # ücretli izin SGK gününü etkilemez, ücretsiz izin düşer).
        sgk_days = max(0, 30 - unpaid_leave_days)
        eksik_gun = unpaid_leave_days
        new_row.update(
            {
                "attendance_hours": row.get("total_hours", 0),
                "attendance_overtime_hours": row.get("overtime_hours", 0),
                "approved_overtime_hours": round((ot or {}).get("hours", 0), 2),
                "total_hours": round(row.get("total_hours", 0) + (ot or {}).get("hours", 0), 2),
                "overtime_hours": round(row.get("overtime_hours", 0) + (ot or {}).get("hours", 0), 2),
                "gross_pay": new_gross,
                "sgk_employee": sgk,
                "unemployment": unemp,
                "income_tax": income_tax,
                "stamp_tax": stamp,
                "total_deductions": round(tax_total + post_tax_deductions, 2),
                "tax_deductions": tax_total,
                "extra_deductions": round(post_tax_deductions, 2),
                "extra_earnings": round(ot_added + added_earnings, 2),
                "leave_days_paid": paid_leave_days,
                "leave_days_unpaid": unpaid_leave_days,
                "sgk_days": sgk_days,
                "eksik_gun": eksik_gun,
                "net_salary": net,
                "line_items": line_items,
            }
        )
        out.append(new_row)
    return out


async def _payroll_collect_leaves(
    tenant_id: str,
    period_month: str,
) -> dict[str, dict]:
    """`leave_requests` status=approved + start/end overlap ile ay'a düşen
    gün sayılarını topla → per-staff {paid_days, unpaid_days}. SGK günü ve
    eksik gün hesabı için kullanılır. Read-only; finalize ASLA çağrılmaz.

    `leave_type` 'unpaid' / 'unpaid_leave' / 'ucretsiz' → unpaid; aksi paid.
    """
    yyyy, mm = period_month.split("-")
    start_iso = f"{yyyy}-{mm}-01"
    nm = date(int(yyyy), int(mm), 28) + timedelta(days=4)
    end_iso = (nm - timedelta(days=nm.day)).isoformat()
    p_start = date.fromisoformat(start_iso)
    p_end = date.fromisoformat(end_iso)
    by_staff: dict[str, dict] = {}
    cursor = db.leave_requests.find(
        {
            "tenant_id": tenant_id,
            "status": "approved",
            "start_date": {"$lte": end_iso},
            "end_date": {"$gte": start_iso},
        },
        {"_id": 0, "staff_id": 1, "start_date": 1, "end_date": 1, "leave_type": 1},
    )
    async for r in cursor:
        sid = r.get("staff_id")
        if not sid:
            continue
        try:
            s = date.fromisoformat(str(r.get("start_date") or "")[:10])
            e = date.fromisoformat(str(r.get("end_date") or "")[:10])
        except Exception:
            continue
        s = max(s, p_start)
        e = min(e, p_end)
        if e < s:
            continue
        days = (e - s).days + 1
        lt = (r.get("leave_type") or "").strip().lower()
        is_unpaid = lt in ("unpaid", "unpaid_leave", "ucretsiz", "ücretsiz")
        b = by_staff.setdefault(sid, {"paid_days": 0, "unpaid_days": 0, "requests": 0})
        if is_unpaid:
            b["unpaid_days"] += days
        else:
            b["paid_days"] += days
        b["requests"] += 1
    return by_staff


async def _payroll_collect_overtime(tenant_id: str, period_month: str) -> dict[str, dict]:
    """Bordro modülünün onaylı mesai tüketimi — **GET /hr/overtime/ready-for-payroll**
    kontratının iç-süreç eşdeğeri. Aynı sorgu/şema kullanılır
    (`overtime_requests` status=approved + work_date in [month_start..end])
    böylece HTTP endpoint ile parity sağlanır; HTTP self-call yapmaktan
    kaçınılır (timeout/circular-dep önlemi). Read-only; finalize ASLA
    çağrılmaz. Şema kontrat ile bağlı — değiştirilirse her iki yer birlikte
    güncellenmeli (parity test'i CI'da yakalar).
    """
    yyyy, mm = period_month.split("-")
    start_iso = f"{yyyy}-{mm}-01"
    nm = date(int(yyyy), int(mm), 28) + timedelta(days=4)
    end_iso = (nm - timedelta(days=nm.day)).isoformat()
    by_staff: dict[str, dict] = {}
    cursor = db.overtime_requests.find(
        {
            "tenant_id": tenant_id,
            "status": "approved",
            "work_date": {"$gte": start_iso, "$lte": end_iso},
        },
        {"_id": 0, "staff_id": 1, "hours": 1},
    )
    async for r in cursor:
        sid = r["staff_id"]
        b = by_staff.setdefault(sid, {"hours": 0.0, "requests": 0})
        b["hours"] += float(r.get("hours") or 0)
        b["requests"] += 1
    return by_staff


async def _payroll_collect_advances(tenant_id: str, period_month: str) -> dict[str, list[dict]]:
    """Onaylanmış (status=approved) avansları bordro ayı bazında toplar."""
    by_staff: dict[str, list[dict]] = {}
    cursor = db.hr_advances.find(
        {
            "tenant_id": tenant_id,
            "status": "approved",
            "request_month": period_month,
        },
        {"_id": 0, "staff_id": 1, "amount": 1, "reason": 1, "id": 1},
    )
    async for r in cursor:
        sid = r["staff_id"]
        if sid not in by_staff:
            by_staff[sid] = []
        by_staff[sid].append(r)
    return by_staff


_ROLL_FORWARD_SOURCE_NOTE = "Otomatik devir: {source}"


async def _roll_forward_agreement(tenant_id, staff, agreement, period_month, lv_map):
    """Carry a monthly agreement into ``period_month`` only when its statutory
    context is certain. Returns ``(agreement, None)`` or ``(None, reason)``.

    Certain means: monthly unit, agreement month earlier than the period, no
    approved leave in the period (SGK days = 30), not hired during/after the
    period, and opening tax bases known: zero in January (GVK cumulative base
    restarts each year), otherwise the closing base of this staff member's
    statutory row in the previous month's LOCKED payroll run.
    """
    if agreement.unit != "monthly":
        return None, "Saatlik ücret anlaşması her ay çalışılan saatle yeniden girilmeli"
    if agreement.period_month > period_month:
        return None, f"Ücret anlaşması {agreement.period_month} dönemi için kayıtlı; bu ay için ayrıca girin"
    if lv_map.get(staff["id"], {}).get("requests"):
        return None, "Bu ay onaylı izin var; SGK gününü ücret anlaşmasında bu ay için doğrulayın"
    hire_date = str(staff.get("hire_date") or "")[:7]
    if hire_date and hire_date >= period_month:
        return None, "Personel bu ay işe başlamış; SGK günü ve açılış matrahını bu ay için girin"
    try:
        params_for(period_month)
    except ValueError as exc:
        return None, str(exc)
    year, month = int(period_month[:4]), int(period_month[5:7])
    if month == 1:
        opening_tax = Decimal(0)
        opening_exemption = Decimal(0)
        source = f"{period_month} yeni vergi yılı, açılış matrahları sıfır"
    else:
        prev_month = f"{year}-{month - 1:02d}"
        prev_run = await db.payroll_runs.find_one(
            {"tenant_id": tenant_id, "period_month": prev_month, "status": "locked", "rows.staff_id": staff["id"]},
            {"_id": 0, "id": 1, "rows": 1},
            sort=[("locked_at", -1)],
        )
        prev_row = next((r for r in (prev_run or {}).get("rows") or [] if r.get("staff_id") == staff["id"]), None)
        calc = (prev_row or {}).get("tax_calculation") or {}
        if not prev_row or prev_row.get("calculation_mode") != STATUTORY_MODE or calc.get("closing_tax_base") is None:
            return None, f"{prev_month} kilitli gerçek bordrosu yok; bu ayın açılış matrahını ücret anlaşmasına girin"
        opening_tax = money(calc["closing_tax_base"])
        opening_exemption = money(calc.get("opening_exemption_base") or 0)
        if (prev_row.get("salary_agreement") or {}).get("minimum_wage_exemption"):
            opening_exemption += params_for(prev_month).min_base
        source = f"{prev_month} kilitli bordro kapanış matrahı"
    try:
        rolled = SalaryAgreement.model_validate(
            {
                **agreement.model_dump(),
                "period_month": period_month,
                "opening_tax_base": opening_tax,
                "opening_exemption_base": opening_exemption,
                "insurance_days": 30,
                "source_note": _ROLL_FORWARD_SOURCE_NOTE.format(source=source)[:300],
            }
        )
    except ValidationError:
        return None, "Ücret anlaşması bu aya otomatik taşınamadı; bu ay için yeniden girin"
    return rolled, None


async def _build_payroll_v2(
    tenant_id: str,
    month: str | None,
    extras: list[dict] | None = None,
) -> tuple[str, list[dict], dict[str, Any]]:
    """Dry-run v2 compute — base + approved overtime + extras → enriched rows
    with line_items. Pure function over DB reads; no writes."""
    period_month, base = await _build_payroll(month, tenant_id)
    base = list(base)
    agreements = {}
    agreement_issues: dict[str, str] = {}
    lv_map = await _payroll_collect_leaves(tenant_id, period_month)
    async for staff in db.staff_members.find({"tenant_id": tenant_id, "salary_agreement": {"$ne": None}}):
        raw_agreement = staff.get("salary_agreement")
        if not raw_agreement:
            continue
        # A malformed agreement for a different, explicitly identified month
        # must not block this period's preview. Validate the full statutory
        # payload only when it belongs to the requested period.
        other_month = isinstance(raw_agreement, dict) and raw_agreement.get("period_month") and raw_agreement["period_month"] != period_month
        if other_month:
            try:
                agreement = SalaryAgreement.model_validate(raw_agreement)
            except ValidationError:
                agreement = None
        else:
            try:
                agreement = SalaryAgreement.model_validate(raw_agreement)
            except ValidationError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"{staff.get('name') or staff['id']} ücret anlaşması geçersiz: {exc.errors()[0]['msg']}",
                ) from exc
        if agreement is not None and agreement.period_month != period_month:
            # Opening cumulative tax bases belong to one payroll month. A
            # monthly agreement is carried forward only when the next month's
            # statutory context is certain (see _roll_forward_agreement);
            # otherwise the staff member still appears, flagged and blocked
            # from finalization, instead of silently vanishing.
            rolled, reason = await _roll_forward_agreement(tenant_id, staff, agreement, period_month, lv_map)
            if rolled is None:
                agreement_issues[staff["id"]] = reason
            else:
                staff = {**staff, "salary_agreement": rolled.model_dump(), "_agreement_rolled_forward": True}
                agreement = rolled
        elif agreement is None:
            agreement_issues[staff["id"]] = "Ücret anlaşması başka bir dönem için kayıtlı ve geçerli değil; bu ay için yeniden girin"
        if agreement is not None and agreement.period_month == period_month:
            agreements[staff["id"]] = staff
        monthly_contract = (agreement is not None and agreement.unit == "monthly") or (
            isinstance(raw_agreement, dict) and raw_agreement.get("unit") == "monthly"
        )
        # Monthly contractual pay does not require an attendance clock-in.
        if staff.get("active", True) and monthly_contract and staff["id"] not in {r["staff_id"] for r in base}:
            if staff["id"] in agreements or staff["id"] in agreement_issues:
                base.extend(
                    _compute_payroll_for_month(
                        [{"staff_id": staff["id"], "total_hours": 0}],
                        {staff["id"]: staff},
                        period_month,
                    )
                )
    ot_map = await _payroll_collect_overtime(tenant_id, period_month)
    # Approved overtime is payable even without an attendance row that month.
    # Build zero-attendance bases using the same tariff calculation, without
    # inventing attendance records or modifying any saved/locked payroll run.
    base_staff_ids = {row["staff_id"] for row in base}
    for staff_id in sorted(set(ot_map) - base_staff_ids):
        if ot_map[staff_id].get("hours", 0) <= 0:
            continue
        staff = await _verify_staff_in_tenant(staff_id, tenant_id)
        if not staff:
            raise HTTPException(
                status_code=409,
                detail="Onaylı mesainin personel kaydı bulunamadı; bordro hazırlanmadan önce personel kaydını kontrol edin",
            )
        base.extend(
            _compute_payroll_for_month(
                [{"staff_id": staff_id, "total_hours": 0}],
                {staff_id: staff},
                period_month,
            )
        )
    adv_map = await _payroll_collect_advances(tenant_id, period_month)

    if {ex["staff_id"] for ex in (extras or [])} - {r["staff_id"] for r in base}:
        raise HTTPException(422, "Ek kalem personeli bu dönemin bordrosunda bulunamadı; başka otel veya dönem personeline kalem eklenemez")
    rates = await _get_payroll_tax_rates(tenant_id)
    enriched = _payroll_apply_extras_and_overtime(
        base,
        extras or [],
        ot_map,
        lv_map,
        adv_map,
        rates,
    )
    for row in enriched:
        staff = agreements.get(row["staff_id"])
        row["calculation_mode"] = "legacy_approximate"
        if row["staff_id"] in agreement_issues:
            row["agreement_issue"] = agreement_issues[row["staff_id"]]
        if not staff:
            continue
        try:
            a = SalaryAgreement.model_validate(staff["salary_agreement"])
            if staff.get("employment_type") == "intern":
                raise ValueError("Stajyer için standart 4/a hesabı kullanılamaz")
            lv = lv_map.get(row["staff_id"], {})
            if int(lv.get("unpaid_days", 0)) > 30 - a.insurance_days:
                raise ValueError("SGK/ücret günü onaylı ücretsiz izinlerle uyuşmuyor")
            approved_hours = money(ot_map.get(row["staff_id"], {}).get("hours", 0))
            if a.unit == "hourly" and money(row.get("attendance_hours", 0)) != a.paid_hours + approved_hours:
                raise ValueError("Saatlik anlaşmada normal saat + onaylı mesai, dönem devam toplamına eşit olmalı; mesaiyi iki kez eklemeyin")
            own_extras = [ex for ex in (extras or []) if ex["staff_id"] == row["staff_id"]]
            if any(ex["kind"] in ("meal", "transport") for ex in own_extras):
                raise ValueError("Yemek/yol istisna türü doğrulanmadan gerçek matrahlı bordroya eklenemez")
            result = calculate_salary(a)
            base_gross = result["gross_pay"]
            hourly = base_gross / (a.paid_hours if a.unit == "hourly" else a.insurance_days * money(7.5))
            ot_hours = approved_hours
            # Attendance-derived >195h is not independently payable again: approved OT is authoritative.
            ot_pay = money(ot_hours * hourly * money(1.5))
            bonus = sum((money(ex["amount"]) for ex in own_extras if ex["kind"] == "bonus"), money(0))
            deductions = sum((money(ex["amount"]) for ex in own_extras if ex["kind"] in ("advance", "deduction")), money(0))
            if bonus and base_gross + ot_pay + bonus > params_for(a.period_month).daily_ceiling * a.insurance_days:
                raise ValueError("Tavanı aşan prim için sonraki aylara SGK devri ayrıca hesaplanmalı")
            result = from_gross(base_gross + ot_pay + bonus, a)
            if deductions > result["net_salary"]:
                raise ValueError("Net kesintiler ödenecek ücreti aşıyor")
            result["net_salary"] -= deductions
            result["total_deductions"] += deductions
            result.update(
                {
                    "calculation_mode": STATUTORY_MODE,
                    "agreement_rolled_forward": bool(staff.get("_agreement_rolled_forward")),
                    "salary_agreement": a.model_dump(),
                    "hourly_rate": money(hourly),
                    "overtime_rate": money(hourly * money(1.5)),
                    "overtime_hours": ot_hours,
                    "attendance_overtime_hours": 0,
                    "extra_earnings": ot_pay + bonus,
                    "extra_deductions": deductions,
                    "sgk_days": a.insurance_days,
                    "eksik_gun": 30 - a.insurance_days,
                    "line_items": [
                        {"kind": "base", "label": "Anlaşma ücreti (dönem)", "amount": base_gross, "direction": "earning"},
                        {"kind": "overtime_approved", "label": "Onaylı mesai", "amount": ot_pay, "direction": "earning"},
                        *[{**ex, "direction": "earning" if ex["kind"] == "bonus" else "deduction"} for ex in own_extras],
                    ],
                }
            )
            row.update(json_values(result))
        except ValueError as exc:
            # Validation errors may embed input PII; return no raw pydantic representation.
            detail = "Ücret anlaşmasının zorunlu matrah bilgileri geçersiz" if isinstance(exc, ValidationError) else str(exc)
            raise HTTPException(status_code=422, detail=f"{staff.get('name', row['staff_id'])}: {detail}") from exc
    summary = {
        "accounting_version": 2,
        "total_employer_contributions": round(sum(r.get("employer_contributions", 0) for r in enriched), 2) if all(r["calculation_mode"] == STATUTORY_MODE for r in enriched) else None,
        "total_employer_cost": round(sum(r.get("employer_cost", r["gross_pay"]) for r in enriched), 2) if all(r["calculation_mode"] == STATUTORY_MODE for r in enriched) else None,
        "staff_count": len(enriched),
        "total_gross": round(sum(r["gross_pay"] for r in enriched), 2),
        "total_net": round(sum(r["net_salary"] for r in enriched), 2),
        "total_extra_earnings": round(sum(r.get("extra_earnings", 0) for r in enriched), 2),
        "total_extra_deductions": round(sum(r.get("extra_deductions", 0) for r in enriched), 2),
        "total_leave_days_paid": sum(r.get("leave_days_paid", 0) for r in enriched),
        "total_leave_days_unpaid": sum(r.get("leave_days_unpaid", 0) for r in enriched),
        "currency": TR_CURRENCY,
    }
    return period_month, enriched, summary


@router.post("/hr/salary/preview", dependencies=[Depends(require_feature("hr", "payroll"))])
async def preview_salary_agreement(
    payload: SalaryAgreement,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Read-only net/gross conversion. Does not create a payroll or post a journal."""
    try:
        return json_values(calculate_salary(payload))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _payroll_run_to_response(
    run: dict,
    current_user: User,
) -> dict:
    """`payroll_runs` doc → API response; IBAN/TC PII mask per row unless
    manage_hr OR self."""
    out = dict(run)
    out.pop("_id", None)
    rows = out.get("rows") or []
    masked: list[dict] = []
    self_id = str(getattr(current_user, "id", "") or "")
    self_email = str(getattr(current_user, "email", "") or "")
    for r in rows:
        # Finance is an explicit payroll consumer: payroll monetary amounts are
        # required for reconciliation and accounting posting.  This exception
        # applies only to the immutable payroll snapshot; the general staff
        # directory and salary-history endpoints remain masked.
        m = _mask_hr_pii(
            r,
            current_user,
            self_id=self_id,
            self_email=self_email,
            allow_finance_unmask=True,
        )
        masked.append(m or r)
    out["rows"] = masked
    return out


_STATUTORY_PAYROLL_FIELDS = (
    "sgk_employer",
    "unemployment_employer",
    "employer_contributions",
    "employer_cost",
    "tax_calculation",
)


def _payroll_statutory_issues(rows: list[dict]) -> list[str]:
    """Return actionable reasons a payroll cannot be finalized/accounted."""
    if not rows:
        return ["Bordroda personel satırı bulunmuyor"]
    issues: list[str] = []
    for row in rows:
        if row.get("calculation_mode") != STATUTORY_MODE:
            reason = row.get("agreement_issue") or "gerçek ücret anlaşması/matrahı eksik"
            issues.append(f"{row.get('staff_name') or row.get('staff_id')}: {reason}")
            continue
        missing = [key for key in _STATUTORY_PAYROLL_FIELDS if row.get(key) is None]
        if missing:
            issues.append(f"{row.get('staff_name') or row.get('staff_id')}: zorunlu bordro alanları eksik ({', '.join(missing)})")
    return issues


# ---------- Payroll v2 RBAC gate (Task #264, post-review P1) ----------
# Contract (Task #264 — entitlement-based, KVKK least-privilege):
#   • FINALIZE (locked, immutable): manage_hr permission (HR Admin) OR
#     finance/super_admin role.
#   • DRAFT / REVISION (mutable preview): yukarıdakiler + view_hr_payroll
#     permission (HR Manager — finalize edemez ama hazırlayabilir).
#   • Diğer herkes 403.
# Ham `admin` rolü ARTIK YETMEZ — HR Admin yetkisi `manage_hr` perm'i ile
# açıkça verilmelidir (role-literal gating kaldırıldı).
_PAYROLL_PRIVILEGED_ROLES = frozenset({"finance", "super_admin"})


def _payroll_lifecycle_gate(user: User, *, allow_hr_manager: bool) -> None:
    role = (getattr(user, "role", "") or "").lower()
    # Full-lifecycle gate (finalize dahil).
    if _user_has_hr_op(user, "manage_hr") or role in _PAYROLL_PRIVILEGED_ROLES:
        return
    # Draft/revision için ek olarak view_hr_payroll perm'i yeterli.
    if allow_hr_manager and _user_has_hr_op(user, "view_hr_payroll"):
        return
    raise HTTPException(
        status_code=403,
        detail=("Bordro yaşam döngüsü yetkiniz yok (yalnızca HR Admin (manage_hr) / Finance / Süper Admin" + (" / HR Manager (view_hr_payroll)" if allow_hr_manager else "") + ")."),
    )


# ---------- Payroll v2 endpoints (Task #264) ----------


@router.get("/hr/payroll/runs", dependencies=[Depends(require_feature("hr", "payroll"))])
async def list_payroll_runs(
    month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$"),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr_payroll")),
):
    """Tenant'a ait payroll_runs listele — opsiyonel month filtresi."""
    q: dict[str, Any] = {"tenant_id": current_user.tenant_id}
    if month:
        q["period_month"] = month
    cursor = db.payroll_runs.find(q, {"_id": 0, "rows": 0}).sort("created_at", -1)
    items = await cursor.to_list(200)
    return {"items": items, "count": len(items)}


@router.get("/hr/payroll/runs/{run_id}", dependencies=[Depends(require_feature("hr", "payroll"))])
async def get_payroll_run(
    run_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr_payroll")),
):
    """Tek run + line_items detay (PII masked unless manage_hr/self)."""
    run = await db.payroll_runs.find_one(
        {"id": run_id, "tenant_id": current_user.tenant_id},
        {"_id": 0},
    )
    if not run:
        raise HTTPException(status_code=404, detail="Bordro çalışması bulunamadı")
    return _payroll_run_to_response(run, current_user)


@router.get("/hr/payroll/runs/{run_id}/revisions", dependencies=[Depends(require_feature("hr", "payroll"))])
async def list_payroll_revisions(
    run_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr_payroll")),
):
    """Bir run için açılmış tüm revizyonlar (zaman sıralı, audit trail)."""
    run = await db.payroll_runs.find_one(
        {"id": run_id, "tenant_id": current_user.tenant_id},
        {"_id": 0, "id": 1},
    )
    if not run:
        raise HTTPException(status_code=404, detail="Bordro çalışması bulunamadı")
    items = (
        await db.payroll_revisions.find(
            {"tenant_id": current_user.tenant_id, "parent_run_id": run_id},
            {"_id": 0},
        )
        .sort("created_at", -1)
        .to_list(200)
    )
    return {"items": items, "count": len(items)}


@router.post("/hr/payroll/{month}/save", dependencies=[Depends(require_feature("hr", "payroll"))])
async def save_payroll_draft(
    month: str,
    payload: PayrollSavePayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Draft bordro kaydet — idempotent upsert (aynı ay için var olan
    draft üstüne yazılır). LOCKED bir run varsa 409 → revizyon yolu açılmalı.

    Bu endpoint HİÇBİR muhasebe kaydı oluşturmaz; sadece `payroll_runs`
    koleksiyonuna draft snapshot yazar. Asıl muhasebe etkisi `finalize` ile.

    RBAC: HR Admin / Finance / Süper Admin / HR Manager / Supervisor.
    """
    _payroll_lifecycle_gate(current_user, allow_hr_manager=True)

    existing_locked = await db.payroll_runs.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "period_month": month,
            "status": "locked",
        },
        {"_id": 0, "id": 1},
    )
    if existing_locked:
        raise HTTPException(
            status_code=409,
            detail=(f"Bu ay ({month}) için kilitlenmiş bir bordro var (run_id={existing_locked['id']}). Değişiklik için revizyon açın."),
        )

    extras = [ex.model_dump() for ex in payload.extras]
    period_month, rows, summary = await _build_payroll_v2(
        current_user.tenant_id,
        month,
        extras=extras,
    )
    if not rows:
        raise HTTPException(
            status_code=400,
            detail="Bu ay için devam kaydı yok — draft oluşturulamaz.",
        )

    now_iso = datetime.now(UTC).isoformat()
    uid = getattr(current_user, "id", None)
    filter_q = {
        "tenant_id": current_user.tenant_id,
        "period_month": period_month,
        "status": "draft",
    }
    update_q = {
        "$setOnInsert": {
            "id": str(uuid.uuid4()),
            "created_at": now_iso,
            "created_by": uid,
            "parent_run_id": None,
            "finalized_at": None,
            "finalized_by": None,
        },
        "$set": {
            "tenant_id": current_user.tenant_id,
            "period_month": period_month,
            "status": "draft",
            "rows": rows,
            "summary": summary,
            "extras": extras,
            "note": payload.note,
            "updated_at": now_iso,
            "updated_by": uid,
        },
    }
    try:
        res = await db.payroll_runs.update_one(filter_q, update_q, upsert=True)
        is_idempotent_update = res.upserted_id is None
        upserted_id = res.upserted_id
    except DuplicateKeyError:
        # Post-review P1 (round 1): concurrent insert race; partial unique on
        # (tenant_id, period_month) where status='draft' rejected the
        # second insert. Re-apply update on the now-existing draft.
        res = await db.payroll_runs.update_one(filter_q, {"$set": update_q["$set"]})
        is_idempotent_update = True
        upserted_id = None
    # Post-review P1 (round 2): save↔finalize TOCTOU. existing_locked
    # kontrolü ile upsert arasında başka bir istek draft'ı locked'a
    # çevirebilir. Bu durumda upsert filter (status='draft') eşleşmez ve
    # AYNI ay için YENİ bir draft insert edilir → "locked + new draft"
    # immutability ihlali. Çözüm: yazımdan sonra locked yeniden doğrula;
    # eğer locked varsa ve biz az önce insert ettiysek, draft'ı geri al.
    locked_after = await db.payroll_runs.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "period_month": period_month,
            "status": "locked",
        },
        {"_id": 0, "id": 1},
    )
    if locked_after and upserted_id is not None:
        # Bizim insert ettiğimiz draft satırını geri al (rollback).
        try:
            await db.payroll_runs.delete_one(
                {
                    "tenant_id": current_user.tenant_id,
                    "period_month": period_month,
                    "status": "draft",
                    "_id": upserted_id,
                }
            )
        except Exception:
            pass
        raise HTTPException(
            status_code=409,
            detail=(f"Bu ay ({period_month}) için bordro arada kilitlendi (run_id={locked_after['id']}). Değişiklik için revizyon açın."),
        )
    doc = await db.payroll_runs.find_one(filter_q, {"_id": 0, "id": 1})
    run_id = (doc or {}).get("id")
    await _audit(
        current_user,
        "payroll.save_draft",
        "payroll_run",
        run_id or "?",
        f"Draft bordro kaydedildi (ay={period_month}, satır={len(rows)})",
        severity="info",
    )
    return {
        "success": True,
        "run_id": run_id,
        "period_month": period_month,
        "status": "draft",
        "summary": summary,
        "is_idempotent_update": is_idempotent_update,
    }


@router.put("/hr/payroll/runs/{run_id}/extras", dependencies=[Depends(require_feature("hr", "payroll"))])
async def update_payroll_extras(
    run_id: str,
    payload: PayrollExtrasUpdatePayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Recompute an existing draft, including revisions. Never write a locked run."""
    _payroll_lifecycle_gate(current_user, allow_hr_manager=True)
    query = {"id": run_id, "tenant_id": current_user.tenant_id}
    run = await db.payroll_runs.find_one(query, {"_id": 0})
    if not run:
        raise HTTPException(404, "Bordro bulunamadı")
    if run.get("status") != "draft":
        raise HTTPException(409, "Yalnızca taslak kalemleri değiştirilebilir; kilitli bordro için revizyon açın")
    if run.get("updated_at") != payload.expected_updated_at:
        raise HTTPException(409, "Bordro başka bir oturumda değişti; yeniden yükleyin")
    extras = [ex.model_dump() for ex in payload.extras]
    _, rows, summary = await _build_payroll_v2(current_user.tenant_id, run["period_month"], extras)
    result = await db.payroll_runs.update_one(
        {**query, "status": "draft", "updated_at": run.get("updated_at")},
        {"$set": {"extras": extras, "rows": rows, "summary": summary, "updated_at": datetime.now(UTC).isoformat(), "updated_by": current_user.id}},
    )
    if not result.modified_count:
        raise HTTPException(409, "Bordro değişti veya kilitlendi; yeniden yükleyin")
    await _audit(current_user, "payroll.update_extras", "payroll_run", run_id, f"Taslak ek kalemleri güncellendi (adet={len(extras)})", severity="warning")
    return {"success": True, "run_id": run_id, "summary": summary}


@router.post("/hr/payroll/{run_id}/finalize", dependencies=[Depends(require_feature("hr", "payroll"))])
async def finalize_payroll_run(
    run_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Draft → locked geçişi. Bir kere kilitlenince satırlar immutable.
    Değişiklik için `revisions` yolu kullanılmalı.

    RBAC: yalnızca HR Admin / Finance / Süper Admin (HR Manager finalize
    edemez — iş kuralı, _payroll_lifecycle_gate ile zorlanır)."""
    _payroll_lifecycle_gate(current_user, allow_hr_manager=False)

    run = await db.payroll_runs.find_one(
        {"id": run_id, "tenant_id": current_user.tenant_id},
        {"_id": 0},
    )
    if not run:
        raise HTTPException(status_code=404, detail="Bordro çalışması bulunamadı")
    if run.get("status") == "locked":
        return {
            "success": True,
            "run_id": run_id,
            "status": "locked",
            "message": "Zaten kilitli (idempotent).",
        }
    if run.get("status") != "draft":
        raise HTTPException(
            status_code=409,
            detail=f"Sadece draft durumdaki bordro kilitlenebilir (mevcut={run.get('status')}).",
        )

    statutory_issues = _payroll_statutory_issues(run.get("rows") or [])
    if statutory_issues:
        preview = "; ".join(statutory_issues[:3])
        if len(statutory_issues) > 3:
            preview += f"; ayrıca {len(statutory_issues) - 3} personel"
        raise HTTPException(
            status_code=422,
            detail=(
                "Yaklaşık hesaplı bordro kesinleştirilemez veya muhasebeye aktarılamaz. "
                "Personel ücret anlaşmasında dönem, gerçek açılış vergi/istisna matrahı, "
                f"SGK günü ve net/brüt seçimini tamamlayın. {preview}"
            ),
        )

    now_iso = datetime.now(UTC).isoformat()
    result = await db.payroll_runs.update_one(
        {
            "id": run_id,
            "tenant_id": current_user.tenant_id,
            "status": "draft",  # CAS guard
        },
        {
            "$set": {
                "status": "locked",
                "finalized_at": now_iso,
                "finalized_by": getattr(current_user, "id", None),
                "updated_at": now_iso,
                "updated_by": getattr(current_user, "id", None),
            }
        },
    )
    if result.modified_count == 0:
        raise HTTPException(
            status_code=409,
            detail="Bordro kilitlenemedi (yarış durumu); tekrar deneyin.",
        )

    await _audit(
        current_user,
        "payroll.finalize",
        "payroll_run",
        run_id,
        f"Bordro kilitlendi (ay={run.get('period_month')})",
        severity="warning",
    )
    return {
        "success": True,
        "run_id": run_id,
        "status": "locked",
        "period_month": run.get("period_month"),
        "finalized_at": now_iso,
    }


@router.post("/hr/payroll/{run_id}/revisions", dependencies=[Depends(require_feature("hr", "payroll"))])
async def revise_payroll_run(
    run_id: str,
    payload: PayrollRevisionPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Locked run için revizyon: parent IMMUTABLE kalır; yeni bir DRAFT
    run açılır + `payroll_revisions` audit satırı yazılır. Reason zorunlu.

    RBAC: HR Admin / Finance / Süper Admin / HR Manager / Supervisor.
    Aynı ay için açık draft varsa partial unique index `DuplicateKeyError`
    fırlatır — revizyon açılamaz (önce mevcut draft kilitlenmeli)."""
    _payroll_lifecycle_gate(current_user, allow_hr_manager=True)
    parent = await db.payroll_runs.find_one(
        {"id": run_id, "tenant_id": current_user.tenant_id},
        {"_id": 0},
    )
    if not parent:
        raise HTTPException(status_code=404, detail="Üst bordro bulunamadı")
    if parent.get("status") != "locked":
        raise HTTPException(
            status_code=409,
            detail="Revizyon yalnızca kilitlenmiş bordro üzerinden açılabilir.",
        )

    extras = [ex.model_dump() for ex in payload.extras]
    period_month, rows, summary = await _build_payroll_v2(
        current_user.tenant_id,
        parent["period_month"],
        extras=extras,
    )
    now_iso = datetime.now(UTC).isoformat()
    new_run_id = str(uuid.uuid4())
    new_doc = {
        "id": new_run_id,
        "tenant_id": current_user.tenant_id,
        "period_month": period_month,
        "status": "draft",
        "rows": rows,
        "summary": summary,
        "extras": extras,
        "note": f"Revizyon: {payload.reason}",
        "created_at": now_iso,
        "created_by": getattr(current_user, "id", None),
        "updated_at": now_iso,
        "updated_by": getattr(current_user, "id", None),
        "finalized_at": None,
        "finalized_by": None,
        "parent_run_id": run_id,
    }
    try:
        await db.payroll_runs.insert_one(new_doc)
    except DuplicateKeyError:
        raise HTTPException(
            status_code=409,
            detail=("Bu ay için açık bir taslak zaten var — yeni revizyon açabilmek için önce mevcut taslağı kilitleyin (tek-aktif-draft kuralı)."),
        )

    diff = {
        "gross_before": parent.get("summary", {}).get("total_gross"),
        "gross_after": summary["total_gross"],
        "net_before": parent.get("summary", {}).get("total_net"),
        "net_after": summary["total_net"],
        "staff_before": parent.get("summary", {}).get("staff_count"),
        "staff_after": summary["staff_count"],
    }
    rev_doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "parent_run_id": run_id,
        "new_run_id": new_run_id,
        "period_month": period_month,
        "reason": payload.reason,
        "diff": diff,
        "created_at": now_iso,
        "created_by": getattr(current_user, "id", None),
    }
    await db.payroll_revisions.insert_one(rev_doc)
    await _audit(
        current_user,
        "payroll.revision_open",
        "payroll_run",
        run_id,
        (f"Revizyon açıldı (ay={period_month}, yeni_draft={new_run_id}, sebep={payload.reason[:80]})"),
        severity="warning",
    )
    return {
        "success": True,
        "parent_run_id": run_id,
        "new_run_id": new_run_id,
        "status": "draft",
        "diff": diff,
    }


@router.get("/hr/payroll/runs/{run_id}/export.csv", dependencies=[Depends(require_feature("hr", "payroll"))])
async def export_payroll_run_csv(
    run_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr_payroll")),
):
    """CSV of the saved snapshot, including extras; never recompute current payroll."""
    import csv

    from core.csv_safe import safe_dict_writerow

    run = await db.payroll_runs.find_one({"id": run_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not run:
        raise HTTPException(404, "Bordro bulunamadı")
    rows = _payroll_run_to_response(run, current_user).get("rows") or []
    fields = [
        "staff_id",
        "staff_name",
        "department",
        "gross_pay",
        "sgk_employee",
        "unemployment",
        "income_tax",
        "stamp_tax",
        "extra_earnings",
        "extra_deductions",
        "net_salary",
        "sgk_employer",
        "unemployment_employer",
        "employer_contributions",
        "employer_cost",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        safe_dict_writerow(writer, {field: row.get(field) for field in fields})
    await _audit(current_user, "payroll.export_csv", "payroll_run", run_id, f"Kayıtlı bordro CSV (satır={len(rows)})", severity="info")
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="payroll_run_{run_id}.csv"'})


@router.get("/hr/payroll/runs/{run_id}/export.xlsx", dependencies=[Depends(require_feature("hr", "payroll"))])
async def export_payroll_run_xlsx(
    run_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr_payroll")),
):
    """Bir run'ı Excel olarak indir (line_items detay)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    run = await db.payroll_runs.find_one(
        {"id": run_id, "tenant_id": current_user.tenant_id},
        {"_id": 0},
    )
    if not run:
        raise HTTPException(status_code=404, detail="Bordro çalışması bulunamadı")
    resp_run = _payroll_run_to_response(run, current_user)
    rows = resp_run.get("rows") or []

    wb = Workbook()
    ws = wb.active
    ws.title = f"Bordro {run.get('period_month', '')}"
    headers = [
        "Personel",
        "Departman",
        "Toplam Saat",
        "Mesai Saat",
        "Brüt",
        "SGK+İşsizlik",
        "Vergi+Damga",
        "Ek Kazanç",
        "Ek Kesinti",
        "Net",
        "Para Birimi",
        "İşveren SGK",
        "İşveren İşsizlik",
        "İşveren Prim Toplamı",
        "İşveren Maliyeti",
        "Hesap Modu",
        "Kontrol Notu",
    ]
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    for col, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=col, value=h)
        c.font = header_font
        c.fill = header_fill
    for r_idx, row in enumerate(rows, 2):
        ws.cell(row=r_idx, column=1, value=row.get("staff_name") or row.get("staff_id"))
        ws.cell(row=r_idx, column=2, value=row.get("department"))
        ws.cell(row=r_idx, column=3, value=float(row.get("total_hours") or 0))
        ws.cell(row=r_idx, column=4, value=float(row.get("overtime_hours") or 0))
        ws.cell(row=r_idx, column=5, value=float(row.get("gross_pay") or 0))
        ws.cell(row=r_idx, column=6, value=float((row.get("sgk_employee") or 0) + (row.get("unemployment") or 0)))
        ws.cell(row=r_idx, column=7, value=float((row.get("income_tax") or 0) + (row.get("stamp_tax") or 0)))
        ws.cell(row=r_idx, column=8, value=float(row.get("extra_earnings") or 0))
        ws.cell(row=r_idx, column=9, value=float(row.get("extra_deductions") or 0))
        ws.cell(row=r_idx, column=10, value=float(row.get("net_salary") or 0))
        ws.cell(row=r_idx, column=11, value=row.get("currency") or TR_CURRENCY)
        for col, key in enumerate(("sgk_employer", "unemployment_employer", "employer_contributions", "employer_cost"), 12):
            value = row.get(key)
            ws.cell(row=r_idx, column=col, value=float(value) if value is not None else None)
        is_statutory = row.get("calculation_mode") == STATUTORY_MODE
        tax_year = (row.get("tax_calculation") or {}).get("tax_year") or str(row.get("period_month") or "")[:4] or "2026"
        ws.cell(row=r_idx, column=16, value=f"Gerçek {tax_year} / standart 4/a" if is_statutory else "Yaklaşık hesap")
        ws.cell(
            row=r_idx,
            column=17,
            value=(
                "Vergi matrahı, asgari ücret istisnası ve işveren primleri doğrulandı" if is_statutory else "Ücret anlaşması ve gerçek açılış matrahı eksik; kesinleştirme/muhasebe aktarımı yapılamaz"
            ),
        )
        for col in range(5, 16):
            if col != 11:
                ws.cell(row=r_idx, column=col).number_format = "#,##0.00"
    total_row = len(rows) + 2
    ws.cell(total_row, 1, "TOPLAM").font = Font(bold=True)
    for col in (3, 4, 5, 6, 7, 8, 9, 10):
        ws.cell(total_row, col, value=round(sum(float(ws.cell(r, col).value or 0) for r in range(2, total_row)), 2))
        ws.cell(total_row, col).number_format = "#,##0.00"
        ws.cell(total_row, col).font = Font(bold=True)
    for col in (12, 13, 14, 15):
        values = [ws.cell(r, col).value for r in range(2, total_row)]
        if values and all(value is not None for value in values):
            ws.cell(total_row, col, value=round(sum(float(value) for value in values), 2))
            ws.cell(total_row, col).number_format = "#,##0.00"
            ws.cell(total_row, col).font = Font(bold=True)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:Q{max(1, len(rows) + 1)}"
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    for cell in ws[1]:
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for col_idx in range(1, len(headers) + 1):
        max_len = max(len(str(ws.cell(row, col_idx).value or "")) for row in range(1, total_row + 1))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 2, 12), 42)

    # Detail sheet: line_items per staff
    ws2 = wb.create_sheet("Kalemler")
    ws2_headers = ["Personel", "Kalem", "Açıklama", "Saat", "Tarife", "Tutar", "Yön", "Not"]
    for col, h in enumerate(ws2_headers, 1):
        c = ws2.cell(row=1, column=col, value=h)
        c.font = header_font
        c.fill = header_fill
    row_cursor = 2
    for row in rows:
        name = row.get("staff_name") or row.get("staff_id")
        for li in row.get("line_items") or []:
            ws2.cell(row=row_cursor, column=1, value=name)
            ws2.cell(row=row_cursor, column=2, value=li.get("kind"))
            ws2.cell(row=row_cursor, column=3, value=li.get("label"))
            ws2.cell(row=row_cursor, column=4, value=li.get("hours"))
            ws2.cell(row=row_cursor, column=5, value=li.get("rate"))
            ws2.cell(row=row_cursor, column=6, value=li.get("amount"))
            ws2.cell(row=row_cursor, column=7, value=li.get("direction"))
            ws2.cell(row=row_cursor, column=8, value=li.get("note"))
            row_cursor += 1
    ws2.freeze_panes = "A2"
    ws2.auto_filter.ref = f"A1:H{max(1, row_cursor - 1)}"
    ws2.sheet_view.showGridLines = False
    for cell in ws2[1]:
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for col_idx in range(1, len(ws2_headers) + 1):
        max_len = max(len(str(ws2.cell(row, col_idx).value or "")) for row in range(1, row_cursor))
        ws2.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 2, 12), 42)

    resp = _xlsx_stream(wb)
    resp.headers["Content-Disposition"] = f'attachment; filename="payroll_run_{run_id}.xlsx"'
    await _audit(
        current_user,
        "payroll.export_xlsx",
        "payroll_run",
        run_id,
        f"Bordro XLSX indirildi (run_id={run_id})",
        severity="info",
    )
    return resp


# Task #264 round 6: explicit allow-list (fail-closed). Sadece iç staff
# rolleri kendi bordrosuna erişebilir; agency/guest/bilinmeyen rol 403.
# UserRole enum tabanlı — yeni eklenen roller buraya bilinçli olarak
# dahil edilmedikçe otomatik olarak reddedilir.
_PAYROLL_ME_ALLOWED_ROLES = frozenset(
    {
        "super_admin",
        "admin",
        "supervisor",
        "front_desk",
        "housekeeping",
        "sales",
        "finance",
        "procurement",
        "staff",
    }
)


MUHSGK_WORKSHEET_COLUMNS = (
    ("tckn", "TC Kimlik No"),
    ("name", "Ad Soyad"),
    ("document_type", "Belge Türü"),
    ("law_no", "Kanun No"),
    ("insurance_days", "Prim Günü"),
    ("missing_days", "Eksik Gün"),
    ("missing_reason", "Eksik Gün Nedeni"),
    ("wage", "Hak Edilen Ücret"),
    ("premium_base", "Prime Esas Kazanç"),
    ("sgk_employee", "SGK İşçi Payı"),
    ("unemployment_employee", "İşsizlik İşçi Payı"),
    ("tax_base", "GV Matrahı"),
    ("cumulative_tax_base", "Kümülatif GV Matrahı"),
    ("income_tax_before_exemption", "Hesaplanan GV"),
    ("income_tax_exemption", "Asgari Ücret GV İstisnası"),
    ("income_tax", "Kesilecek GV"),
    ("stamp_tax", "Damga Vergisi"),
    ("bes", "BES Kesintisi"),
    ("note", "Kontrol Notu"),
)


def _decrypt_national_id(value) -> str:
    if not value:
        return ""
    try:
        from security.field_encryption import get_field_encryption_service

        value = get_field_encryption_service().decrypt_value(value)
    except Exception:
        logger.debug("national_id decrypt unavailable", exc_info=True)
    value = str(value or "")
    return value if value.isdigit() and len(value) == 11 else ""


def build_muhsgk_worksheet_rows(run: dict, staff_by_id: dict[str, dict]) -> list[dict]:
    """Kilitli bordro anlık görüntüsünden MUHSGK çalışan satırları.

    Değerler kaydedilmiş satırdan okunur, yeniden hesap yapılmaz. Belge türü
    01 (tüm sigorta kolları) ve kanun no 00000 (teşviksiz) varsayılır; bordro
    işveren hesabı da teşviksizdir. Eksik gün nedeni SGK kod listesinden
    seçilmelidir, PMS bunu bilmediği için boş bırakılır ve notta belirtilir.
    """
    out = []
    for row in run.get("rows") or []:
        staff = staff_by_id.get(row.get("staff_id")) or {}
        calc = row.get("tax_calculation") or {}
        statutory = row.get("calculation_mode") == STATUTORY_MODE
        notes = []
        tckn = _decrypt_national_id(staff.get("national_id"))
        if not tckn:
            notes.append("TC kimlik no eksik")
        if not statutory:
            notes.append("gerçek matrahlı bordro değil, beyana alınamaz")
        days = int(row.get("sgk_days") or calc.get("insurance_days") or 0)
        missing = 30 - days if statutory else None
        if missing:
            notes.append("eksik gün nedeni kodunu seçin")
        out.append(
            {
                "tckn": tckn,
                "name": row.get("staff_name") or staff.get("name") or row.get("staff_id"),
                "document_type": "01",
                "law_no": "00000",
                "insurance_days": days if statutory else None,
                "missing_days": missing,
                "missing_reason": "",
                "wage": row.get("gross_pay") if statutory else None,
                "premium_base": calc.get("premium_base"),
                "sgk_employee": row.get("sgk_employee") if statutory else None,
                "unemployment_employee": row.get("unemployment") if statutory else None,
                "tax_base": calc.get("current_tax_base"),
                "cumulative_tax_base": calc.get("closing_tax_base"),
                "income_tax_before_exemption": calc.get("income_tax_before_exemption"),
                "income_tax_exemption": calc.get("income_tax_exemption"),
                "income_tax": row.get("income_tax") if statutory else None,
                "stamp_tax": row.get("stamp_tax") if statutory else None,
                "bes": row.get("bes_contribution") or 0,
                "note": "; ".join(notes),
            }
        )
    return out


@router.get("/hr/payroll/runs/{run_id}/muhsgk.xlsx", dependencies=[Depends(require_feature("hr", "payroll"))])
async def export_payroll_run_muhsgk_worksheet(
    run_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Muhtasar ve Prim Hizmet Beyannamesi için çalışma tablosu (XLSX).

    GİB e-Beyanname'ye girişte ve mali müşavire teslimde kullanılır; resmi
    beyanname dosyası değildir ve beyan göndermez. Yalnız kilitli bordrodan
    üretilir. TC kimlik numarası içerdiği için manage_hr yetkisi ister.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font

    run = await db.payroll_runs.find_one({"id": run_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not run:
        raise HTTPException(status_code=404, detail="Bordro bulunamadı")
    if run.get("status") != "locked":
        raise HTTPException(status_code=409, detail="MUHSGK çalışma tablosu yalnız kilitli bordrodan alınır")
    staff_ids = [r.get("staff_id") for r in run.get("rows") or [] if r.get("staff_id")]
    staff_by_id = {
        s["id"]: s
        async for s in db.staff_members.find(
            {"tenant_id": current_user.tenant_id, "id": {"$in": staff_ids}},
            {"_id": 0, "id": 1, "name": 1, "national_id": 1},
        )
    }
    rows = build_muhsgk_worksheet_rows(run, staff_by_id)

    wb = Workbook()
    ws = wb.active
    ws.title = "Çalışanlar"
    for col, (_, label) in enumerate(MUHSGK_WORKSHEET_COLUMNS, 1):
        ws.cell(row=1, column=col, value=label).font = Font(bold=True)
    for r_idx, row in enumerate(rows, 2):
        for col, (key, _) in enumerate(MUHSGK_WORKSHEET_COLUMNS, 1):
            value = row.get(key)
            ws.cell(row=r_idx, column=col, value=float(value) if isinstance(value, Decimal) else value)
    info = wb.create_sheet("Bilgi")
    for line in (
        f"Dönem: {run.get('period_month')}",
        "Bu dosya GİB e-Beyanname'ye girişe yardımcı çalışma tablosudur; resmi beyanname dosyası değildir.",
        "Belge türü 01 ve kanun no 00000 (teşviksiz) varsayıldı. Teşvik uygulanacaksa beyanda ayrıca seçin.",
        "Eksik gün nedeni kodlarını SGK listesinden seçin. Beyanı göndermek işverenin veya mali müşavirin sorumluluğundadır.",
    ):
        info.append([line])
    buf = io.BytesIO()
    wb.save(buf)
    await _audit(current_user, "payroll.export_muhsgk", "payroll_run", run_id, f"MUHSGK çalışma tablosu (satır={len(rows)})", severity="info")
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="muhsgk_{run.get("period_month", run_id)}.xlsx"'},
    )


@router.get("/hr/payroll/me", dependencies=[Depends(require_feature("hr", "payroll"))])
async def get_my_payroll(
    month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$"),
    current_user: User = Depends(get_current_user),
):
    """Self-service: kullanıcının kendi locked bordro satırı. Yalnız `locked`
    runlardan veri döner — taslak görünmez (KVKK + iş hukuku doktrin).

    RBAC (Task #264 post-review round 6, fail-closed allow-list):
    `_PAYROLL_ME_ALLOWED_ROLES` setindeki iç staff rolleri erişebilir;
    guest / agency_admin / agency_agent / bilinmeyen rol 403 alır. Erişim
    açılsa bile object-level self-match (`staff_id`/e-posta) ile yalnız
    kendi satırı döner.
    """
    role_lc = (getattr(current_user, "role", "") or "").lower()
    if role_lc not in _PAYROLL_ME_ALLOWED_ROLES:
        raise HTTPException(
            status_code=403,
            detail="Bordro self-service yalnız iç staff için açıktır.",
        )
    self_id = str(getattr(current_user, "id", "") or "")
    self_email = (str(getattr(current_user, "email", "") or "")).strip().lower()
    q: dict[str, Any] = {
        "tenant_id": current_user.tenant_id,
        "status": "locked",
    }
    if month:
        q["period_month"] = month
    runs = await db.payroll_runs.find(q, {"_id": 0}).sort("period_month", -1).to_list(24)
    my_rows: list[dict] = []
    for run in runs:
        for r in run.get("rows") or []:
            rid = str(r.get("staff_id") or "")
            remail = (str(r.get("email") or "")).strip().lower()
            if (self_id and rid == self_id) or (self_email and remail and remail == self_email):
                my_rows.append(
                    {
                        "period_month": run["period_month"],
                        "run_id": run["id"],
                        "finalized_at": run.get("finalized_at"),
                        **r,
                    }
                )
    return {"items": my_rows, "count": len(my_rows)}


@router.get("/hr/payroll/{month}/dept-summary", dependencies=[Depends(require_feature("hr", "payroll"))])
async def get_payroll_dept_summary(
    month: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Departman müdürü için aggregate özet — NET ve BRÜT TUTAR DÖNMEZ
    (Task #264 post-review: no-amount doktrin); yalnızca personel sayısı,
    gün toplamı ve mesai saat toplamı.

    Tüm runlar değil, en güncel LOCKED runlardan; locked yoksa son draft'tan
    (manager planlama amaçlı). Tek bir periyot için."""
    runs = (
        await db.payroll_runs.find(
            {"tenant_id": current_user.tenant_id, "period_month": month},
            {"_id": 0},
        )
        .sort("finalized_at", -1)
        .to_list(20)
    )
    chosen = next((r for r in runs if r.get("status") == "locked"), None)
    if chosen is None:
        chosen = next((r for r in runs if r.get("status") == "draft"), None)
    if chosen is None:
        return {"period_month": month, "departments": [], "source": "none"}

    assigned = _user_assigned_department(current_user)
    by_dept: dict[str, dict] = {}
    for r in chosen.get("rows") or []:
        dept = (r.get("department") or "unknown").strip().lower() or "unknown"
        if (
            assigned
            and dept != assigned.strip().lower()
            and not _user_has_hr_op(
                current_user,
                "view_hr_payroll",
            )
        ):
            continue
        agg = by_dept.setdefault(
            dept,
            {
                "department": dept,
                "staff_count": 0,
                "total_hours": 0.0,
                "overtime_hours": 0.0,
                "sgk_days": 0,
            },
        )
        agg["staff_count"] += 1
        agg["total_hours"] = round(agg["total_hours"] + (r.get("total_hours") or 0), 2)
        agg["overtime_hours"] = round(
            agg["overtime_hours"] + (r.get("overtime_hours") or 0),
            2,
        )
        agg["sgk_days"] += int(r.get("sgk_days") or 0)
    return {
        "period_month": month,
        "run_id": chosen["id"],
        "source": chosen.get("status"),
        "departments": list(by_dept.values()),
    }


@router.get("/hr/payroll/{month}", dependencies=[Depends(require_feature("hr", "payroll"))])
async def get_payroll(
    month: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Per-month payroll preview — DAİMA dry-run (saf hesap, hiç yazma).

    `runs`: bu aya ait `payroll_runs` (draft+locked) özet listesi.
    `latest_locked` / `latest_draft`: en güncel ilgili run referansları.
    `payroll`: dry-run hesap (legacy `payroll_records` kayıtları DA döner —
    geri uyum; UI yeni `runs` listesini tercih etmelidir).

    Task #264: tüm muhasebe etkili veriler `payroll_runs` üzerinden;
    bu endpoint asla DB'ye yazmaz (`is_dry_run=true`).
    """
    if not _user_assigned_department(current_user):
        _payroll_lifecycle_gate(current_user, allow_hr_manager=True)
    # Dry-run compute (extras yok — pure baseline)
    period_month, rows, summary = await _build_payroll_v2(
        current_user.tenant_id,
        month,
        extras=[],
    )

    # Dept-scope (Task #264 post-review round 2): department-manager
    # (view_hr + assigned_department + view_hr_payroll YOK + manage_hr YOK)
    # için response degrade modu:
    #   • rows yalnız kendi departman + monetary alanlar strip
    #   • summary kendi scope üzerinden YENİDEN hesap, brüt/net yok
    #   • runs özetlerindeki `summary.total_gross/net` strip
    #   • legacy payroll_records hiç döndürülmez (no-amount doktrin)
    assigned = _user_assigned_department(current_user)
    is_dept_only = bool(
        assigned
        and not _user_has_hr_op(current_user, "view_hr_payroll")
        and not _user_has_hr_op(current_user, "manage_hr")
        and (getattr(current_user, "role", "") or "").lower()
        not in (
            "admin",
            "super_admin",
            "finance",
        )
    )

    if is_dept_only:
        a_lc = assigned.strip().lower()  # type: ignore[union-attr]
        rows = [r for r in rows if (r.get("department") or "").strip().lower() == a_lc]
        # Monetary alanları strip — yalnız days/hours metrikleri kalsın.
        _AMOUNT_FIELDS = (
            "salary_agreement",
            "tax_calculation",
            "gross_pay",
            "net_salary",
            "sgk_employee",
            "unemployment",
            "income_tax",
            "stamp_tax",
            "total_deductions",
            "tax_deductions",
            "extra_deductions",
            "extra_earnings",
            "hourly_rate",
            "overtime_rate",
            "base_salary",
            "line_items",
        )
        scoped_rows: list[dict] = []
        for r in rows:
            r2 = {k: v for k, v in r.items() if k not in _AMOUNT_FIELDS}
            scoped_rows.append(r2)
        rows = scoped_rows
        # Summary'i scoped rows üzerinden yeniden hesapla — no-amount.
        summary = {
            "staff_count": len(rows),
            "total_hours": round(sum(r.get("total_hours", 0) for r in rows), 2),
            "overtime_hours": round(
                sum(r.get("overtime_hours", 0) for r in rows),
                2,
            ),
            "total_leave_days_paid": sum(r.get("leave_days_paid", 0) for r in rows),
            "total_leave_days_unpaid": sum(r.get("leave_days_unpaid", 0) for r in rows),
            "total_sgk_days": sum(r.get("sgk_days", 0) for r in rows),
            "scope": "department_only",
            "department": assigned,
        }

    # PII mask satırlar üzerinde
    self_id = str(getattr(current_user, "id", "") or "")
    self_email = str(getattr(current_user, "email", "") or "")
    masked_rows = [
        _mask_hr_pii(
            r,
            current_user,
            self_id=self_id,
            self_email=self_email,
            allow_finance_unmask=True,
        )
        or r
        for r in rows
    ]

    runs_cursor = db.payroll_runs.find(
        {"tenant_id": current_user.tenant_id, "period_month": month},
        {"_id": 0, "rows": 0},
    ).sort("created_at", -1)
    runs = await runs_cursor.to_list(50)
    if is_dept_only:
        # Run özetlerinden tutar bilgilerini strip.
        for r in runs:
            s = r.get("summary")
            if isinstance(s, dict):
                for k in (
                    "total_gross",
                    "total_net",
                    "total_extra_earnings",
                    "total_extra_deductions",
                ):
                    s.pop(k, None)
    latest_locked = next((r for r in runs if r.get("status") == "locked"), None)
    latest_draft = next((r for r in runs if r.get("status") == "draft"), None)

    # Geri uyum: legacy finalize edilmiş `payroll_records` — dept-only için
    # legacy satırlar gizlenir (no-amount doktrin).
    legacy: list[dict] = []
    if not is_dept_only:
        legacy = await db.payroll_records.find(
            {"tenant_id": current_user.tenant_id, "period_month": month},
            {"_id": 0},
        ).to_list(500)

    payload: dict[str, Any] = {
        "is_dry_run": True,
        "period_month": period_month,
        "payroll": masked_rows,
        "summary": summary,
        "staff_count": summary.get("staff_count"),
        "currency": TR_CURRENCY,
        "runs": runs,
        "latest_locked_run": latest_locked,
        "latest_draft_run": latest_draft,
        "legacy_payroll_records": legacy,
        "legacy_count": len(legacy),
    }
    if not is_dept_only:
        payload["total_gross_pay"] = summary.get("total_gross")
        payload["total_net_pay"] = summary.get("total_net")
    else:
        payload["scope"] = "department_only"
        payload["department"] = assigned

    # Backward-compat (F8D-v2 spec 33 contract — payroll numeric typing):
    # top-level `count`/`total_gross`/`total_net` numeric fields. Yeni v2
    # response shape `staff_count`/`total_gross_pay`/`total_net_pay` kullanır,
    # ancak stress contract + dış tüketiciler (legacy export adapters) eski
    # adlandırmaya bağlı. Numeric type guarantee (her zaman number, hiç None):
    # dept-only scope'ta totals=0 (gizli), aksi halde summary'den okunur.
    payload["count"] = int(summary.get("staff_count") or 0)
    if not is_dept_only:
        payload["total_gross"] = float(summary.get("total_gross") or 0)
        payload["total_net"] = float(summary.get("total_net") or 0)
    else:
        payload["total_gross"] = 0.0
        payload["total_net"] = 0.0
    return payload


# ============= Performance =============


@router.post("/hr/performance")
async def create_performance_review(
    payload: PerformanceReviewPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    staff = await _verify_staff_in_tenant(payload.staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")

    # Task #254 (F8D-v2 § 32 P1): terminal-state guard — bir personel için
    # aynı `period` (örn. "2027-Q4") tekrar review oluşturulmamalı. Olmayan
    # uniqueness gate olmadan stres testlerinde duplicate kayıt oluşuyor ve
    # raporlarda çift sayım, kazanç hesabında çift faktör riskine yol açıyor.
    # `period` boş ise ad-hoc review sayılır (rapor dönemi yok) → guard
    # uygulanmaz. Aksi halde (tenant_id, staff_id, period) tekil olmalı.
    if payload.period:
        existing = await db.performance_reviews.find_one(
            {
                "tenant_id": current_user.tenant_id,
                "staff_id": payload.staff_id,
                "period": payload.period,
            },
            {"_id": 0, "id": 1},
        )
        if existing:
            raise HTTPException(
                status_code=409,
                detail=f"Bu personel için {payload.period} dönemine ait performans değerlendirmesi zaten mevcut (id={existing.get('id')}).",
            )

    review = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": payload.staff_id,
        "staff_name": staff.get("name"),
        "reviewer_id": getattr(current_user, "id", None),
        "reviewer_name": payload.reviewer_name,
        "period": payload.period,
        "overall_score": payload.overall_score,
        "goals": payload.goals,
        "strengths": payload.strengths,
        "improvement_areas": payload.improvement_areas,
        "template_id": payload.template_id,
        "competency_scores": payload.competency_scores or {},
        "reviewed_at": datetime.now(UTC).isoformat(),
    }
    await db.performance_reviews.insert_one(review)
    return {"success": True, "review_id": review["id"]}


@router.get("/hr/performance")
async def list_performance_reviews(
    staff_id: str | None = None,
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Performans değerlendirme listesi — RBAC: SADECE `manage_hr`.

    Performans notları hassas veridir; `GET /hr/performance/{staff_id}` ve
    `POST /hr/performance` ile aynı posture: HR Admin / Supervisor / super_admin
    (manage_hr) görebilir. Finance (`view_hr`) ve diğer departman rolleri
    (front_desk/housekeeping/sales) erişemez — cross-department leakage guard.
    """
    query: dict[str, Any] = {"tenant_id": current_user.tenant_id}
    if staff_id:
        query["staff_id"] = staff_id
    total = await db.performance_reviews.count_documents(query)
    skip = (page - 1) * limit
    items = await db.performance_reviews.find(query, {"_id": 0}).sort("reviewed_at", -1).skip(skip).limit(limit).to_list(None)

    # Global average score using aggregation
    pipeline = [{"$match": query}, {"$group": {"_id": None, "avg_score": {"$avg": "$overall_score"}}}]
    agg = await db.performance_reviews.aggregate(pipeline).to_list(1)
    avg = round(agg[0]["avg_score"], 2) if agg and agg[0].get("avg_score") is not None else 0

    # KPI'lar sayfalanmış liste üzerinden hesaplanamaz: 25 kaydın dışındaki
    # değerlendirmeler görünmez ve aynı personelin eski değerlendirmeleri iki
    # kez sayılabilir. Her personelin son değerlendirmesini alarak tesis geneli
    # doğru yüksek/düşük performans sayısını üret.
    latest_score_pipeline = [
        {"$match": query},
        {"$sort": {"staff_id": 1, "reviewed_at": -1}},
        {"$group": {"_id": "$staff_id", "overall_score": {"$first": "$overall_score"}}},
        {
            "$group": {
                "_id": None,
                "high_performers": {"$sum": {"$cond": [{"$gte": ["$overall_score", 8]}, 1, 0]}},
                "low_performers": {"$sum": {"$cond": [{"$lt": ["$overall_score", 5]}, 1, 0]}},
            }
        },
    ]
    metric_rows = await db.performance_reviews.aggregate(latest_score_pipeline).to_list(1)
    metrics = metric_rows[0] if metric_rows else {}

    total_pages = (total + limit - 1) // limit if limit > 0 else 0
    return {
        "items": items,
        "total": total,
        "avg_score": avg,
        "high_performers": metrics.get("high_performers", 0),
        "low_performers": metrics.get("low_performers", 0),
        "page": page,
        "limit": limit,
        "total_pages": total_pages,
    }


# ============= Recruitment =============


@router.post("/hr/job-posting", dependencies=[Depends(require_feature("hr", "recruitment"))])
async def create_job_posting(
    payload: JobPostingPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Personel ihtiyaç talebi oluştur (HR yönetimi / yetkili müdür).

    - internal_request → status=pending_approval, HR yöneticisine bildirim gider.
    - public_posting → yalnızca HR yetkisi ile, doğrudan status=active.
    """
    # Route-level manage_hr gate hem iç talebi hem doğrudan ilanı salt-okunur
    # finance/çalışan oturumlarından korur.
    if payload.request_type == "public_posting":
        role = (getattr(current_user, "role", None) or "").lower()
        if role not in {"admin", "supervisor", "finance", "hr_manager"}:
            raise HTTPException(status_code=403, detail="Doğrudan ilan yayınlamak için HR yöneticisi yetkisi gerekir")
        initial_status = "active"
    else:
        initial_status = "pending_approval"

    job = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "title": payload.title,
        "department": payload.department,
        "description": payload.description,
        "employment_type": payload.employment_type,
        "location": payload.location,
        "salary_range": payload.salary_range,
        "request_type": payload.request_type,
        "headcount_needed": payload.headcount_needed,
        "urgency": payload.urgency,
        "justification": payload.justification,
        "needed_by": payload.needed_by,
        "status": initial_status,
        "applicants_count": 0,
        "created_by": getattr(current_user, "id", None),
        "created_by_name": getattr(current_user, "name", None) or getattr(current_user, "email", None),
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.job_postings.insert_one(job)

    # Yöneticiye bildirim — onay gerektiren talepler için
    if initial_status == "pending_approval":
        await _notify_hr_managers(
            current_user.tenant_id,
            kind="hr_request",
            title="Yeni personel talebi",
            body=(
                f"{job.get('created_by_name') or 'Bir müdür'} • "
                f"{payload.department} • {payload.title} ({payload.headcount_needed} kişi)" + (f" • aciliyet: {payload.urgency}" if payload.urgency != "normal" else "")
            ),
            link=f"/hr?tab=recruitment&job={job['id']}",
            ref_id=job["id"],
        )

    return {"success": True, "job_id": job["id"], "status": initial_status}


@router.post("/hr/job-posting/{job_id}/approve", dependencies=[Depends(require_feature("hr", "recruitment"))])
async def approve_job_posting(
    job_id: str,
    payload: JobDecisionPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    job = await db.job_postings.find_one({"tenant_id": current_user.tenant_id, "id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Talep bulunamadı")
    if job.get("status") not in ("pending_approval", None):
        raise HTTPException(status_code=400, detail="Bu talep zaten karara bağlanmış")
    await db.job_postings.update_one(
        {"tenant_id": current_user.tenant_id, "id": job_id},
        {
            "$set": {
                "status": "active",
                "approved_by": getattr(current_user, "id", None),
                "approved_by_name": getattr(current_user, "name", None),
                "approved_at": datetime.now(UTC).isoformat(),
                "decision_note": payload.note,
            }
        },
    )
    # Talep sahibine bildirim
    if job.get("created_by"):
        await _notify_user(
            current_user.tenant_id,
            user_id=job["created_by"],
            kind="hr_request_approved",
            title="Personel talebiniz onaylandı",
            body=f"{job.get('title')} • aday eklemeye açıldı",
            link=f"/hr?tab=recruitment&job={job_id}",
            ref_id=job_id,
        )
    return {"success": True, "status": "active"}


@router.post("/hr/job-posting/{job_id}/reject", dependencies=[Depends(require_feature("hr", "recruitment"))])
async def reject_job_posting(
    job_id: str,
    payload: JobDecisionPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    job = await db.job_postings.find_one({"tenant_id": current_user.tenant_id, "id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Talep bulunamadı")
    await db.job_postings.update_one(
        {"tenant_id": current_user.tenant_id, "id": job_id},
        {
            "$set": {
                "status": "rejected",
                "rejected_by": getattr(current_user, "id", None),
                "rejected_at": datetime.now(UTC).isoformat(),
                "decision_note": payload.note,
            }
        },
    )
    if job.get("created_by"):
        await _notify_user(
            current_user.tenant_id,
            user_id=job["created_by"],
            kind="hr_request_rejected",
            title="Personel talebiniz reddedildi",
            body=(payload.note or job.get("title") or "—"),
            link=f"/hr?tab=recruitment&job={job_id}",
            ref_id=job_id,
        )
    return {"success": True, "status": "rejected"}


@router.get("/hr/job-postings", dependencies=[Depends(require_feature("hr", "recruitment"))])
async def list_job_postings(
    status: str | None = None,
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=500),
    current_user: User = Depends(get_current_user),
):
    query: dict[str, Any] = {"tenant_id": current_user.tenant_id}
    if status:
        query["status"] = status
    total = await db.job_postings.count_documents(query)
    skip = (page - 1) * limit
    items = await db.job_postings.find(query, {"_id": 0}).sort("created_at", -1).skip(skip).limit(limit).to_list(None)
    total_pages = (total + limit - 1) // limit if limit > 0 else 0
    return {"items": items, "total": total, "page": page, "limit": limit, "total_pages": total_pages}


@router.post("/hr/job-posting/{job_id}/close", dependencies=[Depends(require_feature("hr", "recruitment"))])
async def close_job_posting(
    job_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    res = await db.job_postings.update_one({"tenant_id": current_user.tenant_id, "id": job_id}, {"$set": {"status": "closed", "closed_at": datetime.now(UTC).isoformat()}})
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="İş ilanı bulunamadı")
    return {"success": True}


# ============= F&B COMPLETE SUITE =============

# Separate mount: restaurant staff never need access to HR records. The POS
# role/licence guards do not replace the operation guard on cost/config data.
from core.entitlements.enforcement import require_module as require_licensed_module
from modules.pms_core.role_permission_service import require_module_role

fnb_router = APIRouter(prefix='/api', dependencies=[Depends(require_licensed_module('pos_fnb')), Depends(require_module_role('pos'))])


async def _get_ingredient_map(tenant_id: str):
    ingredients = await db.ingredients.find({"tenant_id": tenant_id}, {"_id": 0}).to_list(1000)
    return {ing["id"]: ing for ing in ingredients}, ingredients


def _enrich_recipe_cost(recipe: dict, ingredient_map: dict[str, dict]):
    enriched_lines = []
    total_cost = 0
    for line in recipe.get("ingredients", []):
        ingredient = ingredient_map.get(line.get("ingredient_id"))
        unit_cost = line.get("unit_cost") or (ingredient.get("unit_cost") if ingredient else 0)
        quantity = line.get("quantity", 1)
        waste_pct = line.get("waste_pct", 0)
        line_cost = unit_cost * quantity * (1 + waste_pct / 100)
        total_cost += line_cost

        enriched_lines.append(
            {
                "ingredient_id": line.get("ingredient_id"),
                "ingredient_name": line.get("ingredient_name") or (ingredient.get("name") if ingredient else "Unknown"),
                "unit": line.get("unit") or (ingredient.get("unit") if ingredient else ""),
                "quantity": quantity,
                "unit_cost": round(unit_cost, 2),
                "waste_pct": waste_pct,
                "line_cost": round(line_cost, 2),
                "supplier": ingredient.get("supplier") if ingredient else None,
            }
        )

    recipe["cost_breakdown"] = enriched_lines
    recipe["total_cost"] = round(total_cost, 2)
    selling_price = recipe.get("selling_price", 0)
    recipe["gp_percentage"] = round(((selling_price - total_cost) / selling_price * 100), 1) if selling_price else 0
    recipe["ingredient_count"] = len(enriched_lines)
    return recipe


@fnb_router.post("/fnb/recipes")
async def create_recipe(
    recipe_data: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    ingredient_map, _ = await _get_ingredient_map(current_user.tenant_id)

    recipe = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "dish_name": recipe_data.get("recipe_name") or recipe_data.get("dish_name", "Unnamed Recipe"),
        "category": recipe_data.get("category", "general"),
        "portion_size": recipe_data.get("portion_size", "1 portion"),
        "preparation_time": recipe_data.get("preparation_time", 15),
        "ingredients": recipe_data.get("ingredients", []),
        "selling_price": recipe_data.get("selling_price", 0),
        "active": True,
        "created_at": datetime.now(UTC).isoformat(),
    }

    recipe = _enrich_recipe_cost(recipe, ingredient_map)
    await db.recipes.insert_one(recipe)

    return {"success": True, "recipe_id": recipe["id"], "gp_percentage": recipe["gp_percentage"], "total_cost": recipe["total_cost"]}


@fnb_router.get("/fnb/recipes")
async def get_recipes(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    ingredient_map, _ = await _get_ingredient_map(current_user.tenant_id)
    recipes = await db.recipes.find({"tenant_id": current_user.tenant_id, "active": True}, {"_id": 0}).sort("dish_name", 1).to_list(200)

    enriched = [_enrich_recipe_cost(dict(recipe), ingredient_map) for recipe in recipes]
    avg_gp = sum([r.get("gp_percentage", 0) for r in enriched]) / len(enriched) if enriched else 0
    avg_food_cost = sum([r.get("total_cost", 0) for r in enriched]) / len(enriched) if enriched else 0

    return {"recipes": enriched, "total": len(enriched), "avg_gp": round(avg_gp, 1), "avg_food_cost": round(avg_food_cost, 2)}


@fnb_router.get("/fnb/recipes/{recipe_id}")
async def get_recipe(
    recipe_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    recipe = await db.recipes.find_one({"tenant_id": current_user.tenant_id, "id": recipe_id}, {"_id": 0})
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    ingredient_map, _ = await _get_ingredient_map(current_user.tenant_id)
    recipe = _enrich_recipe_cost(recipe, ingredient_map)
    return {"recipe": recipe}


@fnb_router.put("/fnb/recipes/{recipe_id}")
async def update_recipe(
    recipe_id: str,
    recipe_data: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    recipe = await db.recipes.find_one({"tenant_id": current_user.tenant_id, "id": recipe_id})
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")

    allowed = {'dish_name', 'category', 'portion_size', 'preparation_time', 'ingredients', 'selling_price', 'active', 'notes', 'menu_item_id'}
    updated = {**recipe, **{key: value for key, value in recipe_data.items() if key in allowed}}
    updated.pop('_id', None)
    ingredient_map, _ = await _get_ingredient_map(current_user.tenant_id)
    updated = _enrich_recipe_cost(updated, ingredient_map)

    await db.recipes.update_one({"tenant_id": current_user.tenant_id, "id": recipe_id}, {"$set": updated})
    updated.pop("_id", None)
    return {"success": True, "recipe": updated}


@fnb_router.post("/fnb/beo")
async def create_beo(
    beo_data: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    beo = {**{key: value for key, value in beo_data.items() if key not in {'_id', 'id', 'tenant_id'}}, "id": str(uuid.uuid4()), "tenant_id": current_user.tenant_id, "status": "confirmed", "created_at": datetime.now(UTC).isoformat()}
    await db.banquet_event_orders.insert_one(beo)
    return {"success": True, "beo_id": beo["id"], "message": "BEO olusturuldu"}


# NOTE: Kitchen Display System endpoints moved to pos_fnb_router.py


@fnb_router.get("/fnb/ingredients")
async def list_ingredients(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    ingredients = await db.ingredients.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).sort("name", 1).to_list(500)

    low_stock = [ing for ing in ingredients if ing.get("current_stock", 0) <= ing.get("reorder_point", 0)]
    total_value = sum((ing.get("current_stock", 0) * ing.get("unit_cost", 0)) for ing in ingredients)

    categories = {}
    for ing in ingredients:
        cat = ing.get("category", "other")
        categories.setdefault(cat, 0)
        categories[cat] += 1

    return {"ingredients": ingredients, "summary": {"total_items": len(ingredients), "low_stock": len(low_stock), "inventory_value": round(total_value, 2), "categories": categories}}


@fnb_router.post("/fnb/ingredients")
async def add_ingredient(
    ing_data: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    ingredient = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "name": ing_data["name"],
        "category": ing_data.get("category", "general"),
        "unit": ing_data.get("unit", "kg"),
        "current_stock": ing_data.get("current_stock", 0),
        "par_level": ing_data.get("par_level", 0),
        "reorder_point": ing_data.get("reorder_point", 0),
        "unit_cost": ing_data.get("unit_cost", 0),
        "supplier": ing_data.get("supplier"),
        "last_order_date": ing_data.get("last_order_date"),
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.ingredients.insert_one(ingredient)
    ingredient.pop("_id", None)
    return {"success": True, "ingredient": ingredient}


@fnb_router.put("/fnb/ingredients/{ingredient_id}")
async def update_ingredient(
    ingredient_id: str,
    ing_data: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    ingredient = await db.ingredients.find_one({"tenant_id": current_user.tenant_id, "id": ingredient_id})
    if not ingredient:
        raise HTTPException(status_code=404, detail="Ingredient not found")

    allowed = {'name', 'category', 'unit', 'current_stock', 'par_level', 'reorder_point', 'unit_cost', 'supplier', 'last_order_date'}
    updated = {**ingredient, **{key: value for key, value in ing_data.items() if key in allowed}}
    updated.pop('_id', None)
    await db.ingredients.update_one({"tenant_id": current_user.tenant_id, "id": ingredient_id}, {"$set": updated})
    updated.pop("_id", None)
    return {"success": True, "ingredient": updated}


# ============= Departments / Positions (HR settings) =============


class DepartmentPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    code: str | None = Field(None, max_length=40)
    description: str | None = Field(None, max_length=300)


class PositionPayload(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    # v2 HR (Task #262): department FK ZORUNLU. Pozisyon dept'siz yaratılırsa
    # RBAC scope'u (Department Manager) ve raporlama tutarsız kalır; KVKK
    # forensic için master-data referans bütünlüğü gerekli.
    department: str = Field(..., min_length=1, max_length=80)
    default_hourly_rate: float | None = Field(None, ge=0, le=100000)


@router.get("/hr/departments")
async def list_departments(
    include_inactive: bool = False,
    current_user: User = Depends(get_current_user),
):
    """Departman master data. Varsayılan: yalnızca aktif. `include_inactive=true`
    pasif kayıtları da döner (settings ekranı için)."""
    q: dict = {"tenant_id": current_user.tenant_id}
    if not include_inactive:
        # Eski kayıtlarda `active` alanı yok → varsayılan aktif say (yok ya da True).
        q["$or"] = [{"active": {"$exists": False}}, {"active": True}]
    items = await db.hr_departments.find(q, {"_id": 0}).sort("name", 1).to_list(200)
    return {"items": items, "total": len(items)}


@router.post("/hr/departments")
async def create_department(
    payload: DepartmentPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    code = (payload.code or payload.name.lower().replace(" ", "_"))[:40]
    if await db.hr_departments.find_one({"tenant_id": current_user.tenant_id, "code": code}):
        raise HTTPException(status_code=409, detail="Bu departman kodu zaten var")
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "name": payload.name,
        "code": code,
        "description": payload.description,
        "active": True,
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.hr_departments.insert_one(item)
    item.pop("_id", None)
    await _audit(
        current_user,
        "hr.department.create",
        "hr_department",
        item["id"],
        f"Departman oluşturuldu: {item['name']} (kod={code})",
        after=item,
        severity="info",
    )
    return {"success": True, "department": item}


@router.delete("/hr/departments/{dept_id}")
async def delete_department(
    dept_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Soft-delete (pasifleştirme). Aktif personeli olan departman silinemez.

    v2 Foundation guard: dept_code/dept_name eşleşen aktif staff_members veya
    role→dept eşlemesi ile uyumlu aktif kullanıcı varsa 409 atılır. Pasifleşme
    sonrası kayıt listede görünmez (`include_inactive=true` ile geri gelir).
    """
    tid = current_user.tenant_id
    existing = await db.hr_departments.find_one({"tenant_id": tid, "id": dept_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=404, detail="Departman bulunamadı")
    dept_codes = {existing.get("code"), existing.get("name")}
    dept_codes.discard(None)
    active_count = (
        await db.staff_members.count_documents(
            {
                "tenant_id": tid,
                "department": {"$in": list(dept_codes)},
                "$or": [{"active": {"$exists": False}}, {"active": True}],
            }
        )
        if dept_codes
        else 0
    )
    if active_count > 0:
        raise HTTPException(
            status_code=409,
            detail=f"Departmanda {active_count} aktif personel var. Önce personeli başka departmana taşıyın veya ayrılış işleyin.",
        )
    await db.hr_departments.update_one(
        {"tenant_id": tid, "id": dept_id},
        {"$set": {"active": False, "deactivated_at": datetime.now(UTC).isoformat()}},
    )
    await _audit(
        current_user,
        "hr.department.deactivate",
        "hr_department",
        dept_id,
        f"Departman pasifleştirildi: {existing.get('name')}",
        before=existing,
        severity="warning",
    )
    return {"success": True, "soft_deleted": True}


@router.post("/hr/departments/sync-from-staff")
async def sync_departments_from_staff(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Personelde geçen serbest departman string'lerinden master data oluştur.

    Idempotent: mevcut `code` ile çakışan kayıtlar atlanır. `staff_members` +
    `users` (role→dept eşlemesi) taranır. UI'daki "Personelden Senkronize Et"
    aksiyonu bunu çağırır.
    """
    tid = current_user.tenant_id
    # Mevcut master data code seti.
    existing = await db.hr_departments.find(
        {"tenant_id": tid},
        {"_id": 0, "code": 1, "name": 1},
    ).to_list(500)
    existing_codes = {(d.get("code") or "").lower() for d in existing if d.get("code")}
    existing_codes |= {(d.get("name") or "").lower() for d in existing if d.get("name")}
    # Staff'tan benzersiz departmanlar.
    pipeline = [
        {"$match": {"tenant_id": tid, "department": {"$type": "string", "$ne": ""}}},
        {"$group": {"_id": "$department", "count": {"$sum": 1}}},
    ]
    seen: dict[str, int] = {}
    async for row in db.staff_members.aggregate(pipeline):
        key = (row.get("_id") or "").strip()
        if key:
            seen[key] = seen.get(key, 0) + int(row.get("count", 0))
    # Users-derived role'lerden (rol→dept) ekle.
    role_to_dept = {
        "housekeeping": "housekeeping",
        "front_desk": "front_desk",
        "supervisor": "management",
        "finance": "finance",
        "sales": "sales",
        "admin": "management",
    }
    async for u in db.users.find(
        {"tenant_id": tid, "is_active": True, "role": {"$in": list(role_to_dept.keys())}},
        {"_id": 0, "role": 1},
    ):
        d = role_to_dept.get(u.get("role"))
        if d:
            seen[d] = seen.get(d, 0) + 1
    created: list[dict] = []
    now_iso = datetime.now(UTC).isoformat()
    for code, count in seen.items():
        if code.lower() in existing_codes:
            continue
        item = {
            "id": str(uuid.uuid4()),
            "tenant_id": tid,
            "name": code,
            "code": code.lower().replace(" ", "_")[:40],
            "description": f"Personel verisinden senkronize edildi (sayı={count})",
            "active": True,
            "created_at": now_iso,
            "source": "staff_sync",
        }
        await db.hr_departments.insert_one(item)
        item.pop("_id", None)
        created.append(item)
    if created:
        await _audit(
            current_user,
            "hr.department.sync_from_staff",
            "hr_department",
            "",
            f"{len(created)} departman personelden senkronize edildi",
            after={"created_codes": [c["code"] for c in created]},
            severity="info",
        )
    return {"success": True, "created_count": len(created), "created": created, "scanned_unique": len(seen)}


@router.get("/hr/positions")
async def list_positions(
    include_inactive: bool = False,
    department: str | None = None,
    current_user: User = Depends(get_current_user),
):
    q: dict = {"tenant_id": current_user.tenant_id}
    if not include_inactive:
        q["$or"] = [{"active": {"$exists": False}}, {"active": True}]
    if department:
        q["department"] = department
    items = await db.hr_positions.find(q, {"_id": 0}).sort("title", 1).to_list(300)
    return {"items": items, "total": len(items)}


@router.post("/hr/positions")
async def create_position(
    payload: PositionPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    # v2 Foundation: pozisyon departmana bağlanmalı (FK semantiği).
    if payload.department:
        dept = await db.hr_departments.find_one(
            {
                "tenant_id": current_user.tenant_id,
                "$or": [{"code": payload.department}, {"name": payload.department}],
                "$and": [{"$or": [{"active": {"$exists": False}}, {"active": True}]}],
            }
        )
        if not dept:
            raise HTTPException(
                status_code=400,
                detail=f"Departman '{payload.department}' master data'da bulunamadı. Önce departmanı oluşturun veya 'Personelden Senkronize Et' aksiyonunu çalıştırın.",
            )
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "title": payload.title,
        "department": payload.department,
        "default_hourly_rate": payload.default_hourly_rate,
        "active": True,
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.hr_positions.insert_one(item)
    item.pop("_id", None)
    await _audit(
        current_user,
        "hr.position.create",
        "hr_position",
        item["id"],
        f"Pozisyon oluşturuldu: {item['title']} (dept={payload.department})",
        after=item,
        severity="info",
    )
    return {"success": True, "position": item}


@router.delete("/hr/positions/{pos_id}")
async def delete_position(
    pos_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Soft-delete (pasifleştirme). Aktif personeli olan pozisyon silinemez."""
    tid = current_user.tenant_id
    existing = await db.hr_positions.find_one({"tenant_id": tid, "id": pos_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=404, detail="Pozisyon bulunamadı")
    active_count = await db.staff_members.count_documents(
        {
            "tenant_id": tid,
            "position": existing.get("title"),
            "$or": [{"active": {"$exists": False}}, {"active": True}],
        }
    )
    if active_count > 0:
        raise HTTPException(
            status_code=409,
            detail=f"Pozisyonda {active_count} aktif personel var. Önce personeli başka pozisyona taşıyın veya ayrılış işleyin.",
        )
    await db.hr_positions.update_one(
        {"tenant_id": tid, "id": pos_id},
        {"$set": {"active": False, "deactivated_at": datetime.now(UTC).isoformat()}},
    )
    await _audit(
        current_user,
        "hr.position.deactivate",
        "hr_position",
        pos_id,
        f"Pozisyon pasifleştirildi: {existing.get('title')}",
        before=existing,
        severity="warning",
    )
    return {"success": True, "soft_deleted": True}


# ============= Staff CRUD (POST/GET/PUT/DELETE/profile) =============


def _scrub_encrypted(value):
    if _is_encrypted_pii(value):
        return ""
    return value or ""


@router.post("/hr/staff")
async def add_staff_member(
    request: Request,
    staff_data: dict,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Yeni personel ekle.

    Zorunlu: name. Diğer alanlar opsiyonel; UI form akışı eksik bilgiyle
    de minimum personel kaydı oluşturabilsin diye gevşetildi.
    Ek finansal alanlar (hourly_rate, monthly_hours, annual_leave_entitlement)
    payroll ve izin bakiyesi hesaplarında kullanılır.

    İdempotency: isteğe bağlı `Idempotency-Key` HTTP başlığı ile korunur.
    Aynı anahtar + başarılı sonuç → kayıtlı yanıt döner, kayıt tekrar oluşturulmaz.
    """
    if not staff_data.get("name"):
        raise HTTPException(status_code=400, detail="Personel adı zorunludur")

    agreement = None
    if staff_data.get("salary_agreement") is not None:
        if staff_data.get("employment_type") == "intern":
            raise HTTPException(status_code=422, detail="Stajyer için standart 4/a ücret anlaşması kullanılamaz")
        try:
            agreement = SalaryAgreement.model_validate(staff_data["salary_agreement"])
            calculate_salary(agreement)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Ücret anlaşması, SGK günü ve gerçek matrah bilgilerini kontrol edin") from exc

    # Idempotency: HTTP Idempotency-Key başlığından (opsiyonel)
    guard, replay = await begin_idempotency(
        db,
        request,
        tenant_id=current_user.tenant_id,
        scope="hr_staff_create",
        payload=staff_data,
    )
    if replay is not None:
        return replay or {"success": True, "source": "idempotent"}

    # Ensure existing active staff are reflected in the quota ledger before
    # enforcing the limit for the first time on this tenant.
    await bootstrap_hr_active_employees(current_user.tenant_id)

    staff_limit = await get_tenant_limit(current_user.tenant_id, "hr", "active_employees")
    staff_id = str(uuid.uuid4())

    staff = {
        "id": staff_id,
        "tenant_id": current_user.tenant_id,
        "name": staff_data["name"],
        "email": staff_data.get("email"),
        "phone": staff_data.get("phone"),
        "national_id": staff_data.get("national_id"),
        "iban": staff_data.get("iban"),
        "department": staff_data.get("department"),
        "position": staff_data.get("position"),
        "hire_date": staff_data.get("hire_date"),
        "employment_type": staff_data.get("employment_type", "full_time"),
        "hourly_rate": staff_data.get("hourly_rate"),
        "monthly_hours": staff_data.get("monthly_hours"),
        "salary_agreement": json_values(agreement.model_dump()) if agreement else None,
        "annual_leave_entitlement": staff_data.get("annual_leave_entitlement", 14),
        "performance_score": 0.0,
        "active": True,
        "created_at": datetime.now(UTC).isoformat(),
    }

    # Entitlement ekranı ve istemci `0` değerini tanımsız/sınırsız limit olarak
    # gösterir. Aynı anlamı burada da koru; aksi halde observe modunda açık olan
    # İK modülünde ilk personel dahi eklenemiyordu.
    if staff_limit and staff_limit > 0:
        try:
            await reserve_quota(current_user.tenant_id, "hr", "active_employees", staff_id, staff_limit)
        except QuotaExceededException as e:
            await guard.release(error=str(e))
            raise HTTPException(status_code=403, detail=str(e))

    try:
        await db.staff_members.insert_one(staff)
    except Exception as e:
        if staff_limit and staff_limit > 0:
            await release_quota(current_user.tenant_id, "hr", "active_employees", staff_id)
        await guard.release(error=str(e))
        raise e

    result = {"success": True, "staff_id": staff_id}
    await guard.complete(result)
    await _audit(
        current_user,
        "hr.staff.create",
        "staff_member",
        staff["id"],
        f"Personel oluşturuldu: {staff['name']} (dept={staff.get('department')}, pozisyon={staff.get('position')})",
        after={k: v for k, v in staff.items() if k not in _PII_SALARY_FIELDS},
        severity="info",
    )
    return {"success": True, "staff_id": staff["id"]}


@router.get("/hr/staff")
async def get_staff_list(
    department: str | None = None,
    source: Literal["hr", "users", "all"] = "hr",
    include_inactive: bool = False,
    employment_type: str | None = None,
    hire_date_from: str | None = None,
    hire_date_to: str | None = None,
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Personel listesi — v2 Foundation (Task #262) refactor.

    `source` parametresi UI sekme akışını kontrol eder:
      - `hr` (varsayılan): yalnızca `staff_members` koleksiyonu — gerçek
        HR-managed personel; sistem kullanıcıları DAHIL DEĞİL.
      - `users`: yalnızca `users` koleksiyonundan role bazlı türetilmiş kayıt
        (RBAC test login'leri / tenant admin'leri — "Sistem Kullanıcıları" tab).
      - `all`: ikisinin birleşimi (geriye-uyum — v1 davranışı).

    Department-Manager scope: kullanıcının `assigned_department` alanı varsa
    ve `manage_hr` perm'i yoksa, listeleme bu departmana otomatik daraltılır.

    PII maskeleme: response serializer rol-bazlı maskelemeyi uygular
    (`view_hr_payroll`/`manage_hr` perm yoksa phone/IBAN/maaş/TC maskelenir).
    Self-service: kendi kayıt id'siyle eşleşen satırlar unmask edilir.
    """
    tid = current_user.tenant_id
    role_to_dept = {
        "housekeeping": "housekeeping",
        "front_desk": "front_desk",
        "supervisor": "management",
        "finance": "finance",
        "procurement": "procurement",
        "sales": "sales",
        "admin": "management",
        "staff": "staff",
    }

    # Department-Manager scope override (kullanıcı manage_hr'a sahip değilse).
    scope_dept = _user_assigned_department(current_user)
    if scope_dept and not _user_has_hr_op(current_user, "manage_hr"):
        department = scope_dept

    skip = (page - 1) * limit
    total = 0

    explicit: list = []
    if source in ("hr", "all"):
        explicit_query: dict = {"tenant_id": tid}
        if not include_inactive:
            explicit_query["active"] = True
        if department:
            explicit_query["department"] = department
        if employment_type:
            explicit_query["employment_type"] = employment_type
        if hire_date_from or hire_date_to:
            rng: dict = {}
            if hire_date_from:
                rng["$gte"] = hire_date_from
            if hire_date_to:
                rng["$lte"] = hire_date_to
            explicit_query["hire_date"] = rng

        total_hr = await db.staff_members.count_documents(explicit_query)
        total += total_hr

        q_skip = skip if source == "hr" else 0
        q_limit = limit if source == "hr" else (skip + limit)
        explicit = await db.staff_members.find(explicit_query, {"_id": 0}).skip(q_skip).limit(q_limit).to_list(None)

    seen_emails = {(s.get("email") or "").lower() for s in explicit if s.get("email")}

    derived: list = []
    if source in ("users", "all"):
        user_query: dict = {
            "tenant_id": tid,
            "is_active": True,
            "role": {"$in": list(role_to_dept.keys())},
        }
        if department:
            roles_in_dept = [r for r, d in role_to_dept.items() if d == department or r == department]
            user_query["role"] = {"$in": roles_in_dept or ["__none__"]}

        user_projection = {
            "_id": 0,
            "id": 1,
            "name": 1,
            "email": 1,
            "phone": 1,
            "role": 1,
            "created_at": 1,
        }

        total_users = await db.users.count_documents(user_query)
        if source == "all":
            hr_emails = await db.staff_members.distinct("email", explicit_query)
            hr_emails = [e for e in hr_emails if e]
            # to handle case sensitivity, we might not be perfect with $in, but this covers 99%
            overlap = await db.users.count_documents({**user_query, "email": {"$in": hr_emails}})
            total += total_users - overlap
        else:
            total += total_users

        q_skip = skip if source == "users" else 0
        q_limit = limit if source == "users" else (skip + limit)
        cursor = db.users.find(user_query, user_projection).skip(q_skip).limit(q_limit)
        async for u in cursor:
            decoded = decrypt_user_doc(u)
            email_raw = decoded.get("email") or ""
            em = email_raw.lower()
            # `all` modu için dedup; `users` modunda dedup yok (kasıtlı).
            if source == "all" and em and em in seen_emails:
                continue
            role = decoded.get("role") or u.get("role")
            email_clean = _scrub_encrypted(email_raw)
            phone_clean = _scrub_encrypted(decoded.get("phone"))
            derived.append(
                {
                    "id": decoded.get("id") or u.get("id"),
                    "tenant_id": tid,
                    "name": decoded.get("name") or email_clean or "Personel",
                    "email": email_clean,
                    "phone": phone_clean,
                    "department": role_to_dept.get(role, role or "other"),
                    "position": role or "staff",
                    "hire_date": (u.get("created_at") or "")[:10],
                    "employment_type": "full_time",
                    "performance_score": 0.0,
                    "active": True,
                    "derived_from": "users",
                }
            )
            if em:
                seen_emails.add(em)

    combined = explicit + derived
    if source == "all":
        combined = combined[skip : skip + limit]

    # Rol-bazlı PII maskeleme (post-query, response serializer aşamasında).
    # Personel DİZİNİ: finance burada PII'yi maskeli görür (operatör kararı —
    # bordro uçlarında unmask kalır, genel dizinde değil).
    self_id = str(getattr(current_user, "id", "") or "")
    self_email = str(getattr(current_user, "email", "") or "")
    masked = [_mask_hr_pii(s, current_user, self_id=self_id, self_email=self_email, allow_finance_unmask=False) for s in combined]

    total_pages = (total + limit - 1) // limit if limit > 0 else 0

    return {"staff": [json_safe(s) for s in masked], "total": total, "page": page, "limit": limit, "total_pages": total_pages, "source": source}


@router.get("/hr/system-users")
async def get_system_users(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Sistem kullanıcıları (RBAC test login'leri / tenant admin'leri).

    UI'daki "Sistem Kullanıcıları" sekmesi bunu çağırır — `/hr/staff?source=users`
    ile aynı veri ama semantik olarak ayrı endpoint (HR Manager yetkisi yetmez
    daha kısıtlı yapmak istenirse buradan değiştirilebilir).
    """
    # Implementation: delegate to /hr/staff?source=users semantics.
    return await get_staff_list(
        department=None,
        source="users",
        include_inactive=False,
        employment_type=None,
        hire_date_from=None,
        hire_date_to=None,
        page=1,
        limit=50,
        current_user=current_user,
        _perm=None,
    )


@router.get("/hr/performance/{staff_id}")
async def get_staff_performance_summary(
    staff_id: str,
    current_user: User = Depends(get_current_user),
):
    """Personel performans özeti (son 10 review + ortalama puan).

    RBAC: performans notları hassas → SADECE `manage_hr` perm'iyle (HR Admin /
    Supervisor / super_admin) görüntülenebilir. Self-service istisnası
    KORUNUR (kendi performansını görebilir). Finance (`view_hr`) erişemez.
    """
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    _authorize_staff_access(staff, current_user, require_manage=True)
    reviews = (
        await db.performance_reviews.find(
            {
                "staff_id": staff_id,
                "tenant_id": current_user.tenant_id,
            },
            {"_id": 0},
        )
        .sort("reviewed_at", -1)
        .to_list(10)
    )

    avg_score = sum([r.get("overall_score", 0) for r in reviews]) / len(reviews) if reviews else 0

    return {
        "staff_id": staff_id,
        "recent_reviews": reviews,
        "avg_performance_score": round(avg_score, 2),
        "total_reviews": len(reviews),
    }


class StaffUpdatePayload(BaseModel):
    salary_agreement: SalaryAgreement | None = None
    name: str | None = Field(None, max_length=200)
    email: str | None = Field(None, max_length=200)
    phone: str | None = Field(None, max_length=40)
    national_id: str | None = Field(None, pattern=r"^\d{11}$")
    iban: str | None = Field(None, min_length=15, max_length=34, pattern=r"^[A-Z]{2}\d{2}[A-Z0-9]+$")
    department: str | None = Field(None, max_length=80)
    position: str | None = Field(None, max_length=120)
    hire_date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    employment_type: Literal["full_time", "part_time", "seasonal", "contract", "intern"] | None = None
    hourly_rate: float | None = Field(None, ge=0, le=100000)
    monthly_hours: float | None = Field(None, ge=0, le=400)
    annual_leave_entitlement: int | None = Field(None, ge=0, le=365)
    active: bool | None = None

    @field_validator("national_id", mode="before")
    @classmethod
    def normalize_national_id(cls, value):
        if value is None:
            return None
        normalized = "".join(ch for ch in str(value) if ch.isdigit())
        return normalized or None

    @field_validator("iban", mode="before")
    @classmethod
    def normalize_iban(cls, value):
        if value is None:
            return None
        normalized = "".join(str(value).split()).upper()
        return normalized or None

    @field_validator("hire_date", mode="before")
    @classmethod
    def blank_hire_date_is_unspecified(cls, value):
        # Legacy staff can have no hire date. Empty optional form inputs must
        # not prevent unrelated edits or overwrite an existing date.
        if isinstance(value, str) and not value.strip():
            return None
        return value


@router.put("/hr/staff/{staff_id}")
async def update_staff_member(
    staff_id: str,
    payload: StaffUpdatePayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Personel güncelle.

    HR-managed (`staff_members`): tüm alanlar güncellenebilir.
    Users-derived (kullanıcı kaydından türetilmiş): sadece isim ve telefon
    güncellenebilir; giriş e-postası, rol/departman/maaş gibi alanlar
    Kullanıcı Yönetimi üzerinden değiştirilir.
    """
    existing = await db.staff_members.find_one({"tenant_id": current_user.tenant_id, "id": staff_id})
    if existing:
        if payload.salary_agreement:
            if (payload.employment_type or existing.get("employment_type")) == "intern":
                raise HTTPException(status_code=422, detail="Stajyer için standart 4/a ücret anlaşması kullanılamaz")
            try:
                calculate_salary(payload.salary_agreement)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        update = {k: v for k, v in json_values(payload.model_dump(exclude_unset=True)).items() if v is not None}
        if payload.salary_agreement:
            # exclude_unset also drops defaulted fields inside the agreement
            # (e.g. bes_auto_enrollment); store the whole agreement as saved.
            update["salary_agreement"] = json_values(payload.salary_agreement.model_dump())
        if not update:
            return {"success": True, "updated_fields": 0}
        update["updated_at"] = datetime.now(UTC).isoformat()

        is_deactivating = (existing.get("active", True) is True) and (update.get("active") is False)
        is_reactivating = (existing.get("active", True) is False) and (update.get("active") is True)

        resource_id = staff_id  # stable resource id — same id used in add/release

        if is_reactivating:
            # Ensure legacy active staff are reflected in ledger before enforcing.
            await bootstrap_hr_active_employees(current_user.tenant_id)
            staff_limit = await get_tenant_limit(current_user.tenant_id, "hr", "active_employees")
            if staff_limit and staff_limit > 0:
                try:
                    await reserve_quota(current_user.tenant_id, "hr", "active_employees", resource_id, staff_limit)
                except QuotaExceededException as e:
                    raise HTTPException(status_code=403, detail=str(e))

        try:
            await db.staff_members.update_one({"tenant_id": current_user.tenant_id, "id": staff_id}, {"$set": update})
        except Exception as e:
            if is_reactivating and staff_limit and staff_limit > 0:
                await release_quota(current_user.tenant_id, "hr", "active_employees", resource_id)
            raise e

        if is_deactivating:
            await release_quota(current_user.tenant_id, "hr", "active_employees", resource_id)

        # Audit: salary alanı değiştiyse severity=warning, diğerleri info.
        sensitive_fields = set(_PII_PHONE_FIELDS + _PII_ID_FIELDS + _PII_BANK_FIELDS + _PII_SALARY_FIELDS)
        sev = "warning" if any(k in update for k in sensitive_fields) else "info"
        await _audit(
            current_user,
            "hr.staff.update",
            "staff_member",
            staff_id,
            f"Personel güncellendi (alan sayısı={len(update) - 1})",
            before={k: existing.get(k) for k in update.keys() if k != "updated_at" and k not in sensitive_fields},
            after={k: v for k, v in update.items() if k not in sensitive_fields},
            severity=sev,
        )
        return {"success": True, "updated_fields": len(update) - 1, "source": "staff"}

    # Users-derived path — sadece iletişim alanları
    user = await db.users.find_one({"tenant_id": current_user.tenant_id, "id": staff_id, "is_active": True}, {"_id": 0, "id": 1, "email": 1})
    if not user:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")

    raw = payload.model_dump(exclude_unset=True)
    # Bu kayıttaki e-posta giriş kimliğidir ve şifre sıfırlama bağlantısı oraya
    # gider. manage_hr yetkisi (ör. süpervizör) onu değiştirebilseydi yönetici
    # ya da süperadmin hesabını devralabilirdi; tek yol yöneticiye açık olan
    # PATCH /admin/users/{id}/profile ucudur.
    requested_email = (raw.pop("email", None) or "").strip().lower()
    current_email = _scrub_encrypted(decrypt_user_doc(dict(user)).get("email")) or ""
    if requested_email and requested_email != current_email.strip().lower():
        raise HTTPException(
            status_code=403,
            detail="Giriş e-postası buradan değiştirilemez. Otel yöneticisi Otel Kullanıcıları ekranından değiştirebilir.",
        )
    allowed = {k: v for k, v in raw.items() if k in {"name", "phone"} and v is not None}
    if not allowed:
        raise HTTPException(status_code=400, detail="Kullanıcı hesabından gelen personel için yalnızca isim ve telefon güncellenebilir.")
    allowed["updated_at"] = datetime.now(UTC).isoformat()
    await db.users.update_one({"tenant_id": current_user.tenant_id, "id": staff_id}, {"$set": allowed})
    return {"success": True, "updated_fields": len(allowed) - 1, "source": "users"}


@router.delete("/hr/staff/{staff_id}")
async def delete_staff_member(
    staff_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """İşten ayrılış (soft deactivate). Personel ASLA hard-delete edilmez —
    bordro / devam / izin geçmişi korunur, listeden çıkar.

    HR-managed: `staff_members.active=False`; `user_id` ile bağlı bir giriş
    hesabı varsa aynı işlemde pasifleştirilir ve mevcut jetonları geçersizleşir.
    Users-derived: `users.is_active=False`.
    """
    now_iso = datetime.now(UTC).isoformat()
    existing_staff = await db.staff_members.find_one({"tenant_id": current_user.tenant_id, "id": staff_id})
    await _ensure_can_close_login(current_user, existing_staff.get("user_id") if existing_staff else staff_id)
    res = await db.staff_members.update_one(
        {"tenant_id": current_user.tenant_id, "id": staff_id},
        {
            "$set": {
                "active": False,
                "deactivated_at": now_iso,
            }
        },
    )
    if res.matched_count > 0:
        linked_user_id = existing_staff.get("user_id") if existing_staff else None
        if linked_user_id:
            await db.users.update_one(
                {
                    "tenant_id": current_user.tenant_id,
                    "id": linked_user_id,
                    "is_active": {"$ne": False},
                },
                {
                    "$set": {
                        "is_active": False,
                        "deactivated_at": now_iso,
                        "tokens_invalid_before": datetime.now(UTC).timestamp(),
                    }
                },
            )
        if existing_staff and existing_staff.get("active", False):
            resource_id = existing_staff.get("client_request_id") or staff_id
            await release_quota(current_user.tenant_id, "hr", "active_employees", resource_id)
        await _audit(
            current_user,
            "hr.staff.deactivate",
            "staff_member",
            staff_id,
            "Personel pasifleştirildi (HR-managed)",
            severity="warning",
        )
        return {"success": True, "source": "staff", "deactivated_at": now_iso}

    # Users-derived ayrılış
    res2 = await db.users.update_one(
        {"tenant_id": current_user.tenant_id, "id": staff_id, "is_active": True},
        {
            "$set": {
                "is_active": False,
                "deactivated_at": now_iso,
                "tokens_invalid_before": datetime.now(UTC).timestamp(),
            }
        },
    )
    if res2.matched_count == 0:
        raise HTTPException(status_code=404, detail="Personel bulunamadı veya zaten ayrılmış")
    await _audit(
        current_user,
        "hr.staff.deactivate",
        "user_account",
        staff_id,
        "Kullanıcı hesabı pasifleştirildi (users-derived staff)",
        severity="warning",
    )
    return {"success": True, "source": "users", "deactivated_at": now_iso}


@router.get("/hr/staff/{staff_id}/profile")
async def get_staff_profile(
    staff_id: str,
    current_user: User = Depends(get_current_user),
):
    """Aggregate profil: kişi + son 30g devam + izinler + performans + bordro + vardiya.

    RBAC: tenant + assigned_department + self-service gate (`_authorize_staff_access`).
    Performans bölümü SADECE `manage_hr` perm'iyle döner (Finance gizlenir).
    PII alanları rol-bazlı maskelenir (`_mask_hr_pii`).
    """
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    _authorize_staff_access(staff, current_user)
    today = _today_local()
    start_30 = today - timedelta(days=30)

    attendance = (
        await db.attendance_records.find(
            {
                "tenant_id": current_user.tenant_id,
                "staff_id": staff_id,
                "date": {"$gte": start_30.isoformat(), "$lte": today.isoformat()},
            },
            {"_id": 0},
        )
        .sort("date", -1)
        .to_list(100)
    )

    leaves = (
        await db.leave_requests.find(
            {
                "tenant_id": current_user.tenant_id,
                "staff_id": staff_id,
            },
            {"_id": 0},
        )
        .sort("created_at", -1)
        .to_list(100)
    )

    reviews = (
        await db.performance_reviews.find(
            {
                "tenant_id": current_user.tenant_id,
                "staff_id": staff_id,
            },
            {"_id": 0},
        )
        .sort("reviewed_at", -1)
        .to_list(50)
    )

    payroll = (
        await db.payroll_records.find(
            {
                "tenant_id": current_user.tenant_id,
                "staff_id": staff_id,
            },
            {"_id": 0},
        )
        .sort("period_month", -1)
        .to_list(12)
    )

    shifts = (
        await db.shift_schedules.find(
            {
                "tenant_id": current_user.tenant_id,
                "staff_id": staff_id,
                "shift_date": {"$gte": today.isoformat()},
            },
            {"_id": 0},
        )
        .sort("shift_date", 1)
        .to_list(20)
    )

    total_hours = round(sum(r.get("total_hours", 0) for r in attendance), 2)
    days_present = len({r["date"] for r in attendance if r.get("clock_out")})
    avg_score = round(sum(r.get("overall_score", 0) for r in reviews) / len(reviews), 2) if reviews else 0

    balance = await db.leave_balances.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "staff_id": staff_id,
            "year": today.year,
        },
        {"_id": 0},
    )

    # v2 Foundation: rol-bazlı PII maskeleme — staff kayıt + bordro satırları.
    self_id = str(getattr(current_user, "id", "") or "")
    self_email = str(getattr(current_user, "email", "") or "")
    staff_masked = _mask_hr_pii(staff, current_user, self_id=self_id, self_email=self_email) or staff
    payroll_masked = [_mask_hr_pii(p, current_user, self_id=self_id, self_email=self_email) or p for p in payroll]
    # Performans notları hassas — Finance (`view_hr`) gizlenir, sadece manage_hr
    # veya kendi kaydı görebilir. Aksi halde içerik boşaltılır (UI tab gizler).
    is_self = bool((self_id and str(staff.get("id") or "") == self_id) or (self_email and (staff.get("email") or "").strip().lower() == self_email))
    can_view_perf = _user_has_hr_op(current_user, "manage_hr") or is_self
    perf_section = {
        "items": reviews if can_view_perf else [],
        "avg_score": avg_score if can_view_perf else 0,
        "total": len(reviews) if can_view_perf else 0,
        "redacted": not can_view_perf,
    }
    return {
        "staff": staff_masked,
        "attendance": {
            "records": attendance,
            "total_hours_30d": total_hours,
            "days_present_30d": days_present,
        },
        "leaves": {
            "items": leaves,
            "total": len(leaves),
            "pending": sum(1 for leave in leaves if leave.get("status") == "pending"),
        },
        "leave_balance": balance,
        "performance": perf_section,
        "payroll": {
            "recent": payroll_masked,
            "count": len(payroll),
        },
        "upcoming_shifts": shifts,
    }


# ============= Leave Balance (yıllık izin bakiyesi) =============


class LeaveBalancePayload(BaseModel):
    staff_id: str = Field(..., min_length=1)
    year: int = Field(..., ge=2020, le=2100)
    annual_entitlement: int = Field(..., ge=0, le=365)
    carry_over: int | None = Field(0, ge=0, le=365)
    sick_entitlement: int | None = Field(None, ge=0, le=365)


@router.get("/hr/leave-balance/{staff_id}", dependencies=[Depends(require_feature("hr", "leave"))])
async def get_leave_balance(
    staff_id: str,
    year: int | None = None,
    current_user: User = Depends(get_current_user),
):
    yr = year or _today_local().year
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    _authorize_staff_access(staff, current_user)
    return await _leave_balance_view(current_user.tenant_id, staff, yr)


async def _leave_balance_view(tenant_id: str, staff: dict, yr: int) -> dict:
    staff_id = staff["id"]
    balance = await db.leave_balances.find_one(
        {
            "tenant_id": tenant_id,
            "staff_id": staff_id,
            "year": yr,
        },
        {"_id": 0},
    )
    # İş Kanunu m.53: hak kıdeme (ve yaşa) göre 14/20/26 gün; otelin girdiği
    # değer kanuni asgarinin altındaysa kanuni değer geçerlidir.
    entitlement = leave_rules.annual_entitlement(balance, staff, yr)
    annual_ent = entitlement["days"]
    rest_days = leave_rules.weekly_rest_days(staff)
    carry = balance.get("carry_over", 0) if balance else 0
    carry_source = "entered" if balance else "none"
    if balance is None and await db.leave_balances.find_one(
        {"tenant_id": tenant_id, "staff_id": staff_id, "year": yr - 1}, {"_id": 1}
    ):
        # Unused annual leave is not lost at new year. Last year's balance was
        # kept here, so its remainder carries until HR enters this year's.
        carry = (await _leave_balance_view(tenant_id, staff, yr - 1))["annual"]["remaining"]
        carry_source = "previous_year"
    sick_ent = balance.get("sick_entitlement", 5) if balance else 5

    approved = await db.leave_requests.find(
        {
            "tenant_id": tenant_id,
            "staff_id": staff_id,
            "status": {"$in": ["approved", "hr_approved"]},
            "start_date": {"$lte": f"{yr}-12-31"},
            "end_date": {"$gte": f"{yr}-01-01"},
        },
        {"_id": 0},
    ).to_list(None)
    used_annual = sum(_annual_leave_days_in_year(leave, yr, rest_days) for leave in approved if leave.get("leave_type") == "annual")
    used_sick = sum(_leave_days_in_year(leave, yr) for leave in approved if leave.get("leave_type") == "sick")
    total_annual = annual_ent + carry
    return {
        "staff_id": staff_id,
        "staff_name": staff.get("name"),
        "year": yr,
        "configured": bool(balance),
        "annual": {
            "entitlement": annual_ent,
            "statutory_entitlement": entitlement["statutory"],
            "entitlement_source": entitlement["source"],
            "carry_over": carry,
            "carry_over_source": carry_source,
            "total": total_annual,
            "used": used_annual,
            "remaining": max(0, total_annual - used_annual),
            "counted_in": "working_days",
            "holiday_calendar_complete": leave_rules.has_holiday_calendar(yr),
        },
        "sick": {
            "entitlement": sick_ent,
            "used": used_sick,
            "remaining": max(0, sick_ent - used_sick),
        },
    }


@router.post("/hr/leave-balance", dependencies=[Depends(require_feature("hr", "leave"))])
async def set_leave_balance(
    payload: LeaveBalancePayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    staff = await _verify_staff_in_tenant(payload.staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    doc = {
        "tenant_id": current_user.tenant_id,
        "staff_id": payload.staff_id,
        "year": payload.year,
        "annual_entitlement": payload.annual_entitlement,
        "carry_over": payload.carry_over or 0,
        "sick_entitlement": (payload.sick_entitlement if payload.sick_entitlement is not None else 5),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    await db.leave_balances.update_one(
        {
            "tenant_id": current_user.tenant_id,
            "staff_id": payload.staff_id,
            "year": payload.year,
        },
        {"$set": doc},
        upsert=True,
    )
    return {"success": True}


# ============= Shifts (vardiya planlaması) =============
#
# Task #254 (concurrency follow-up): vardiya çakışma koruması
# `shift_schedule_locks` koleksiyonuna delege edilmiştir. Bu koleksiyon
# (tenant_id, staff_id, shift_date) üzerinde UNIQUE compound index taşır
# (bkz. `backend/bootstrap/phases/d_perf.py`). Her dokümanın `intervals`
# array'i o güne ait AKTİF (cancelled/deleted DEĞİL) vardiya
# entry'lerini tutar (`{shift_id, start_time, end_time}`).
#
# Kontrat:
#   * create  → `_acquire_shift_lock_interval` atomik findOneAndUpdate +
#               upsert. Overlap varsa unique index DuplicateKeyError →
#               HTTPException(409).
#   * delete  → `_release_shift_lock_interval` $pull. Aksi halde silinmiş
#               vardiya hala yeni create'i bloke eder (false 409).
#   * swap    → from_staff lock entry'sini at, target_staff'a ata. Sıra:
#               önce hedef için acquire (çakışma → 409 + abort), sonra
#               shift_schedules update; update başarısızsa target'ten
#               release ile rollback; başarılıysa from_staff'tan release.
# Bu invariant'ı kıran her mutation `shift_schedule_locks` ile drift
# yaratır ve overlap enforcement sessizce eskir.


async def _acquire_shift_lock_interval(
    *,
    tenant_id: str,
    staff_id: str,
    shift_date: str,
    start_time: str,
    end_time: str,
    shift_id: str,
    now_iso: str,
) -> None:
    """Atomic overlap-rejecting reservation for one (staff, day) slot.

    Half-open interval rule: ``new.start < ex.end AND new.end > ex.start``.
    Boundary equality (09:00-13:00 + 13:00-17:00) is NOT overlap.

    Raises HTTPException(409) with a Turkish description if the slot
    overlaps an existing reserved interval. The DuplicateKeyError branch
    is what makes the concurrent case safe — without the unique index in
    `d_perf.py` this collapses back into a TOCTOU race.
    """
    lock_filter = {
        "tenant_id": tenant_id,
        "staff_id": staff_id,
        "shift_date": shift_date,
        "$or": [
            {"intervals": {"$exists": False}},
            {
                "intervals": {
                    "$not": {
                        "$elemMatch": {
                            "start_time": {"$lt": end_time},
                            "end_time": {"$gt": start_time},
                        }
                    }
                }
            },
        ],
    }
    lock_update = {
        "$setOnInsert": {
            "tenant_id": tenant_id,
            "staff_id": staff_id,
            "shift_date": shift_date,
            "created_at": now_iso,
        },
        "$push": {
            "intervals": {
                "shift_id": shift_id,
                "start_time": start_time,
                "end_time": end_time,
            }
        },
    }
    # `DuplicateKeyError` iki ayrı senaryoda fırlayabilir:
    #   (a) Gerçek overlap: doc zaten var, filtre overlap nedeniyle
    #       match etmedi → upsert mevcut key'e insert denedi → 409.
    #   (b) Doküman yaratım yarışı: doc henüz yokken iki eşzamanlı
    #       upsert; biri kazanır insert eder, diğeri (b) DuplicateKey
    #       alır AMA aslında overlap yoktu. Bu durumda retry'da doc
    #       artık var ve filtre overlap kontrolünü doğru yapar →
    #       overlap yoksa $push başarılı olur.
    # Bu yüzden bounded retry + post-DuplicateKey "gerçek overlap mı?"
    # doğrulaması yapıyoruz; sadece gerçek overlap'ta 409 atıyoruz.
    last_exc: DuplicateKeyError | None = None
    for _attempt in range(3):
        try:
            await db.shift_schedule_locks.find_one_and_update(
                lock_filter,
                lock_update,
                upsert=True,
            )
            return
        except DuplicateKeyError as e:
            last_exc = e
            existing_doc = await db.shift_schedule_locks.find_one(
                {
                    "tenant_id": tenant_id,
                    "staff_id": staff_id,
                    "shift_date": shift_date,
                },
                {"_id": 0, "intervals": 1},
            )
            conflicting = None
            for iv in (existing_doc or {}).get("intervals") or []:
                if iv.get("start_time", "") < end_time and iv.get("end_time", "") > start_time:
                    conflicting = iv
                    break
            if conflicting:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Bu personelin {shift_date} tarihinde "
                        f"{conflicting.get('start_time')}-"
                        f"{conflicting.get('end_time')} saatleri arası "
                        f"başka bir vardiyası var "
                        f"(id={conflicting.get('shift_id')}). Çakışan "
                        f"vardiya oluşturulamaz."
                    ),
                )
            # Overlap yok → creation race'iydi, retry.
            continue
    # 3 retry sonrası hâlâ DuplicateKeyError + overlap yok: patolojik.
    raise HTTPException(
        status_code=503,
        detail=(f"Vardiya kilidi alınamadı, lütfen tekrar deneyin (son hata: {last_exc})"),
    )


async def _acquire_shift_lock_for_shift(
    *,
    tenant_id: str,
    staff_id: str,
    shift_date: str,
    start_time: str,
    end_time: str,
    crosses_midnight: bool,
    shift_id: str,
    now_iso: str,
) -> None:
    """Night-shift aware wrapper over `_acquire_shift_lock_interval`.

    Same-day shifts (crosses_midnight=False) acquire a single interval on
    `shift_date`. Overnight shifts (crosses_midnight=True) acquire TWO
    intervals atomically:
        - `shift_date`           → [start_time, '24:00')
        - `next_date`            → ['00:00', end_time)

    String lex compare is exact within a single day's HH:MM domain, so the
    existing `_acquire_shift_lock_interval` overlap math remains correct on
    each per-day lock document. If the second leg fails (overlap on the
    next day), the first leg is released to avoid orphan reservations.
    """
    if not crosses_midnight:
        await _acquire_shift_lock_interval(
            tenant_id=tenant_id,
            staff_id=staff_id,
            shift_date=shift_date,
            start_time=start_time,
            end_time=end_time,
            shift_id=shift_id,
            now_iso=now_iso,
        )
        return
    next_date = (date.fromisoformat(shift_date) + timedelta(days=1)).isoformat()
    # Leg 1: günün geri kalanı (start_time → 24:00 sentinel).
    await _acquire_shift_lock_interval(
        tenant_id=tenant_id,
        staff_id=staff_id,
        shift_date=shift_date,
        start_time=start_time,
        end_time="24:00",
        shift_id=shift_id,
        now_iso=now_iso,
    )
    # Leg 2: ertesi günün başlangıcı (00:00 → end_time). Başarısız olursa
    # birinci leg'i geri al → orphan lock kalmaz.
    try:
        await _acquire_shift_lock_interval(
            tenant_id=tenant_id,
            staff_id=staff_id,
            shift_date=next_date,
            start_time="00:00",
            end_time=end_time,
            shift_id=shift_id,
            now_iso=now_iso,
        )
    except HTTPException:
        await _release_shift_lock_interval(
            tenant_id=tenant_id,
            staff_id=staff_id,
            shift_date=shift_date,
            shift_id=shift_id,
        )
        raise


async def _release_shift_lock_for_shift(
    *,
    tenant_id: str,
    staff_id: str,
    shift_date: str,
    crosses_midnight: bool,
    shift_id: str,
) -> None:
    """Release locks acquired by `_acquire_shift_lock_for_shift`.

    Idempotent: releasing a missing entry is a no-op. For overnight
    shifts, both the start-day and next-day lock entries are pulled.
    """
    await _release_shift_lock_interval(
        tenant_id=tenant_id,
        staff_id=staff_id,
        shift_date=shift_date,
        shift_id=shift_id,
    )
    if crosses_midnight:
        next_date = (date.fromisoformat(shift_date) + timedelta(days=1)).isoformat()
        await _release_shift_lock_interval(
            tenant_id=tenant_id,
            staff_id=staff_id,
            shift_date=next_date,
            shift_id=shift_id,
        )


async def _release_shift_lock_interval(
    *,
    tenant_id: str,
    staff_id: str,
    shift_date: str,
    shift_id: str,
) -> None:
    """Remove the locked interval for a shift after delete/swap.

    Idempotent: missing lock doc or missing entry is a no-op. Best-effort
    — failure here must not block the primary mutation; the worst case is
    a stale lock entry that future creates report as overlap (operator
    can re-issue with a different time or delete the lock).
    """
    try:
        await db.shift_schedule_locks.update_one(
            {
                "tenant_id": tenant_id,
                "staff_id": staff_id,
                "shift_date": shift_date,
            },
            {"$pull": {"intervals": {"shift_id": shift_id}}},
        )
    except Exception:  # pragma: no cover - defensive, never block parent
        pass


class ShiftPayload(BaseModel):
    staff_id: str = Field(..., min_length=1)
    shift_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    shift_type: Literal["morning", "afternoon", "evening", "night", "split"] = "morning"
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    crosses_midnight: bool = False
    notes: str | None = Field(None, max_length=300)


# Task #263 — leave↔shift bağı: onaylı (`approved` / `hr_approved`) izin
# günlerinde personele vardiya atanamaz. `_apply_leave_to_shifts` final
# onayda `shift_schedules` üstüne status='on_leave' satırı upsert eder;
# bu helper o satırları (veya klasik leave_requests) tarama yapar.
LEAVE_APPROVED_STATUSES = ("approved", "hr_approved")
LEAVE_OPEN_STATUSES = ("pending", "dept_approved")


async def _open_leave_warning(tenant_id: str, staff_id: str, staff_name: str | None, first_day: str, last_day: str) -> str | None:
    """Karar bekleyen izin vardiyayı engellemez; planlayan kişi uyarılır."""
    doc = await db.leave_requests.find_one(
        {
            "tenant_id": tenant_id,
            "staff_id": staff_id,
            "status": {"$in": list(LEAVE_OPEN_STATUSES)},
            "start_date": {"$lte": last_day},
            "end_date": {"$gte": first_day},
        },
        {"_id": 0, "start_date": 1, "end_date": 1},
    )
    if not doc:
        return None
    return f"{staff_name or 'Personel'} için {doc['start_date']} → {doc['end_date']} tarihlerinde onay bekleyen izin talebi var"


async def _staff_has_approved_leave_on(
    tenant_id: str,
    staff_id: str,
    date_iso: str,
) -> dict | None:
    """O gün için onaylı izin var mı? Varsa leave doc'unu döner, yoksa None."""
    doc = await db.leave_requests.find_one(
        {
            "tenant_id": tenant_id,
            "staff_id": staff_id,
            "status": {"$in": list(LEAVE_APPROVED_STATUSES)},
            "start_date": {"$lte": date_iso},
            "end_date": {"$gte": date_iso},
        },
        {"_id": 0, "id": 1, "leave_type": 1, "start_date": 1, "end_date": 1},
    )
    return doc


async def _staff_is_active(tenant_id: str, staff_id: str) -> bool:
    """Pasif (active=False) staff_members'a vardiya atanmaz. Users-türevli
    derived staff için is_active=True kabul edilir."""
    sm = await db.staff_members.find_one(
        {"id": staff_id, "tenant_id": tenant_id},
        {"_id": 0, "active": 1},
    )
    if sm:
        return sm.get("active", True) is not False
    # users türevli kayıt → _verify_staff_in_tenant zaten is_active=True filtreler.
    return True


def _shift_datetimes(shift_date: str, start_time: str, end_time: str, crosses_midnight: bool) -> tuple[datetime, datetime]:
    """Compute (start_dt, end_dt) for a shift record. Naive UTC datetimes;
    only used for relative overlap math, not wall-clock conversions."""
    d = date.fromisoformat(shift_date)
    sh, sm = (int(x) for x in start_time.split(":"))
    eh, em = (int(x) for x in end_time.split(":"))
    start_dt = datetime(d.year, d.month, d.day, sh, sm)
    end_d = d + timedelta(days=1) if crosses_midnight else d
    end_dt = datetime(end_d.year, end_d.month, end_d.day, eh, em)
    return start_dt, end_dt


@router.post("/hr/shifts", dependencies=[Depends(require_feature("hr", "shift"))])
async def create_shift_v2(
    payload: ShiftPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    staff = await _verify_staff_in_tenant(payload.staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")

    # Task #263: pasif personele vardiya atanamaz.
    if not await _staff_is_active(current_user.tenant_id, payload.staff_id):
        raise HTTPException(
            status_code=400,
            detail="Pasif personele vardiya atanamaz",
        )

    # Task #263: onaylı izin günlerinde vardiya atanamaz (lock acquire
    # öncesi, sahte 409 yaratmamak için).
    leave = await _staff_has_approved_leave_on(
        current_user.tenant_id,
        payload.staff_id,
        payload.shift_date,
    )
    if leave:
        raise HTTPException(
            status_code=409,
            detail=(f"{payload.shift_date} tarihinde {staff.get('name')} onaylı izinde ({leave.get('leave_type')}, {leave.get('start_date')} → {leave.get('end_date')}). Vardiya atanamaz."),
        )
    if payload.crosses_midnight:
        # Gece vardiyası ertesi güne sarktığı için sonraki günü de izinde
        # geçiriyorsa engellenir.
        next_iso = (date.fromisoformat(payload.shift_date) + timedelta(days=1)).isoformat()
        leave_next = await _staff_has_approved_leave_on(
            current_user.tenant_id,
            payload.staff_id,
            next_iso,
        )
        if leave_next:
            raise HTTPException(
                status_code=409,
                detail=(f"Gece vardiyası {next_iso} gününe sarkıyor ve o gün personel onaylı izinde."),
            )

    # Task #255: Gece vardiyaları artık tek kayıtta planlanabilir
    # (`crosses_midnight=True`). Aksi halde tek-gün kontratı korunur
    # (end > start). crosses_midnight=True iken end > start mantıksızdır
    # (aynı gün biten vardiya overnight olamaz) → reddedilir.
    if payload.crosses_midnight:
        if payload.end_time >= payload.start_time:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Gece vardiyası işaretlendi ama bitiş saati ({payload.end_time}) "
                    f"başlangıç saatinden ({payload.start_time}) önce olmalı "
                    f"(ör. 22:00 → 06:00). Aynı gün biten vardiyalarda gece "
                    f"vardiyası seçeneğini kapatın."
                ),
            )
    else:
        if payload.end_time <= payload.start_time:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Vardiya bitiş saati ({payload.end_time}) başlangıç saatinden "
                    f"({payload.start_time}) sonra olmalı. Gece vardiyaları için "
                    f"'gece vardiyası (ertesi güne sarkar)' seçeneğini işaretleyin."
                ),
            )

    # Task #254 (concurrency lock) + #255 (overnight contract): atomic
    # overlap guard `_acquire_shift_lock_for_shift` helper'ına delege edildi.
    # crosses_midnight=True iken helper iki ayrı (start_date, next_date)
    # lock dokümanına yazar — string lex compare aynı gün içinde doğru
    # kalır, ertesi güne sarkan kısım next_date dokümanında ayrı interval
    # olarak kontrol edilir. Böylece TOCTOU race + datetime sınır geçişi
    # birlikte kapatılır. Helper overlap'ta HTTPException(409) atar.
    shift_id = str(uuid.uuid4())
    now_iso = datetime.now(UTC).isoformat()
    await _acquire_shift_lock_for_shift(
        tenant_id=current_user.tenant_id,
        staff_id=payload.staff_id,
        shift_date=payload.shift_date,
        start_time=payload.start_time,
        end_time=payload.end_time,
        crosses_midnight=payload.crosses_midnight,
        shift_id=shift_id,
        now_iso=now_iso,
    )
    d = date.fromisoformat(payload.shift_date)

    end_date = (d + timedelta(days=1)).isoformat() if payload.crosses_midnight else payload.shift_date
    item = {
        "id": shift_id,
        "tenant_id": current_user.tenant_id,
        "staff_id": payload.staff_id,
        "staff_name": staff.get("name"),
        "shift_date": payload.shift_date,
        "shift_type": payload.shift_type,
        "start_time": payload.start_time,
        "end_time": payload.end_time,
        "crosses_midnight": payload.crosses_midnight,
        "end_date": end_date,
        "notes": payload.notes,
        "status": "scheduled",
        "created_at": datetime.now(UTC).isoformat(),
    }
    # Task #254 follow-up: lock acquired ama insert başarısızsa lock
    # entry'sini geri al → orphan lock + future false 409 olmasın.
    try:
        await db.shift_schedules.insert_one(item)
    except Exception:
        await _release_shift_lock_interval(
            tenant_id=current_user.tenant_id,
            staff_id=payload.staff_id,
            shift_date=payload.shift_date,
            shift_id=shift_id,
        )
        raise
    item.pop("_id", None)
    warning = await _open_leave_warning(current_user.tenant_id, payload.staff_id, staff.get("name"), payload.shift_date, end_date)
    return {"success": True, "shift": item, "warning": warning}


@router.get("/hr/shifts", dependencies=[Depends(require_feature("hr", "shift"))])
async def list_shifts(
    start: str | None = None,
    end: str | None = None,
    staff_id: str | None = None,
    department: str | None = None,
    current_user: User = Depends(get_current_user),
):
    today = _today_local()
    start_dt = datetime.fromisoformat(start).date() if start else today - timedelta(days=7)
    end_dt = datetime.fromisoformat(end).date() if end else today + timedelta(days=14)
    # Task #257: overnight (crosses_midnight) vardiyalar bitiş gününde de
    # görünmeli. Frontend ertesi gün hücresinde "← 06:00 (önceki gün)"
    # rozeti çizebilmek için, sorgu penceresinden bir gün önce başlayan
    # gece vardiyalarını da dahil ediyoruz. Çift sayım yapılmaz: tek kayıt
    # döner, sadece tarih penceresi genişletilir.
    pre_start_dt = start_dt - timedelta(days=1)
    query: dict[str, Any] = {
        "tenant_id": current_user.tenant_id,
        "$or": [
            {"shift_date": {"$gte": start_dt.isoformat(), "$lte": end_dt.isoformat()}},
            {
                "shift_date": pre_start_dt.isoformat(),
                "crosses_midnight": True,
            },
        ],
    }
    if staff_id:
        query["staff_id"] = staff_id

    # Task #263: department filter — staff_members.department üzerinden
    # `staff_id $in` listesine indirgenir; users-türevli derived staff
    # (role = department proxy) için role eşleşmesi de katılır.
    if department:
        dept_ids: set[str] = set()
        sm_cursor = db.staff_members.find(
            {"tenant_id": current_user.tenant_id, "department": department},
            {"_id": 0, "id": 1},
        )
        async for s in sm_cursor:
            dept_ids.add(s["id"])
        usr_cursor = db.users.find(
            {
                "tenant_id": current_user.tenant_id,
                "is_active": True,
                "role": department,
            },
            {"_id": 0, "id": 1},
        )
        async for u in usr_cursor:
            dept_ids.add(u["id"])
        if not dept_ids:
            return {
                "items": [],
                "total": 0,
                "range": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
                "department": department,
            }
        if "staff_id" in query:
            if query["staff_id"] not in dept_ids:
                return {
                    "items": [],
                    "total": 0,
                    "range": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
                    "department": department,
                }
        else:
            query["staff_id"] = {"$in": list(dept_ids)}

    items = await db.shift_schedules.find(query, {"_id": 0}).sort("shift_date", 1).to_list(2000)

    # Personel adıyla zenginleştir (hem staff_members hem türeyen users)
    staff_map = await _get_staff_map(current_user.tenant_id)
    user_cursor = db.users.find(
        {
            "tenant_id": current_user.tenant_id,
            "is_active": True,
            "role": {"$in": ["housekeeping", "front_desk", "supervisor", "finance", "sales", "admin"]},
        },
        {"_id": 0, "id": 1, "name": 1},
    )
    async for u in user_cursor:
        if u["id"] not in staff_map:
            staff_map[u["id"]] = {"id": u["id"], "name": u.get("name") or "Personel"}
    for item in items:
        if not item.get("staff_name"):
            sm = staff_map.get(item.get("staff_id"), {})
            item["staff_name"] = sm.get("name", item.get("staff_id"))
    return {
        "items": items,
        "total": len(items),
        "range": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
    }


@router.delete("/hr/shifts/{shift_id}", dependencies=[Depends(require_feature("hr", "shift"))])
async def delete_shift(
    shift_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    # Task #254 follow-up: önce shift'i okuyup (staff_id, shift_date)
    # parametrelerini al; sonra schedule sil, son olarak overlap lock
    # entry'sini at. Aksi halde silinmiş vardiya `shift_schedule_locks`
    # üzerinde stale kalır ve aynı saat aralığında yeni create false 409
    # döner.
    existing = await db.shift_schedules.find_one(
        {"tenant_id": current_user.tenant_id, "id": shift_id},
        {"_id": 0, "staff_id": 1, "shift_date": 1, "crosses_midnight": 1},
    )
    if not existing:
        raise HTTPException(status_code=404, detail="Vardiya bulunamadı")
    res = await db.shift_schedules.delete_one({"tenant_id": current_user.tenant_id, "id": shift_id})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Vardiya bulunamadı")
    await _release_shift_lock_for_shift(
        tenant_id=current_user.tenant_id,
        staff_id=existing.get("staff_id"),
        shift_date=existing.get("shift_date"),
        crosses_midnight=bool(existing.get("crosses_midnight", False)),
        shift_id=shift_id,
    )
    return {"success": True}


# ============= Bulk shift create (Task #263) =============


class BulkShiftPayload(BaseModel):
    """Toplu vardiya oluştur — (staff_ids × dates) × tek şablon."""

    staff_ids: list[str] = Field(..., min_length=1, max_length=200)
    dates: list[str] = Field(..., min_length=1, max_length=62)
    shift_type: Literal["morning", "afternoon", "evening", "night", "split"] = "morning"
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    crosses_midnight: bool = False
    notes: str | None = Field(None, max_length=300)

    @field_validator("dates")
    @classmethod
    def _valid_dates(cls, v: list[str]) -> list[str]:
        for d in v:
            try:
                date.fromisoformat(d)
            except Exception as exc:
                raise ValueError(f"Geçersiz tarih: {d}") from exc
        return v


@router.post("/hr/shifts/bulk", dependencies=[Depends(require_feature("hr", "shift"))])
async def create_shifts_bulk(
    payload: BulkShiftPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """(staff × date) toplu vardiya oluşturma. Idempotent değildir; her
    başarılı satır kendi `shift_id`'sini alır. Çakışan / pasif / izinli
    satırlar atlanır ve `skipped` listesinde sebep ile döner. Her
    iterasyon mevcut tekil `create_shift_v2` ile aynı invariant'ları
    çalıştırır (active check → leave check → overnight contract → lock
    acquire → insert). Lock entry başarılı olup insert başarısız olursa
    aynı rollback uygulanır."""
    # Aynı isteğin overnight + same-day kontratını payload seviyesinde doğrula:
    if payload.crosses_midnight:
        if payload.end_time >= payload.start_time:
            raise HTTPException(
                status_code=422,
                detail=(f"Gece vardiyası işaretlendi ama bitiş saati ({payload.end_time}) başlangıç saatinden ({payload.start_time}) önce olmalı."),
            )
    else:
        if payload.end_time <= payload.start_time:
            raise HTTPException(
                status_code=422,
                detail=(f"Vardiya bitiş saati ({payload.end_time}) başlangıç saatinden ({payload.start_time}) sonra olmalı."),
            )

    created: list[dict] = []
    skipped: list[dict] = []
    warnings: list[str] = []
    now_iso_base = datetime.now(UTC).isoformat()

    for staff_id in payload.staff_ids:
        staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
        if not staff:
            for d_iso in payload.dates:
                skipped.append(
                    {
                        "staff_id": staff_id,
                        "shift_date": d_iso,
                        "reason": "staff_not_found",
                    }
                )
            continue
        if not await _staff_is_active(current_user.tenant_id, staff_id):
            for d_iso in payload.dates:
                skipped.append(
                    {
                        "staff_id": staff_id,
                        "shift_date": d_iso,
                        "reason": "staff_inactive",
                    }
                )
            continue

        for d_iso in payload.dates:
            # Leave check (start + opsiyonel next day).
            leave = await _staff_has_approved_leave_on(
                current_user.tenant_id,
                staff_id,
                d_iso,
            )
            if leave:
                skipped.append(
                    {
                        "staff_id": staff_id,
                        "shift_date": d_iso,
                        "reason": "on_approved_leave",
                        "leave_type": leave.get("leave_type"),
                    }
                )
                continue
            if payload.crosses_midnight:
                next_iso = (date.fromisoformat(d_iso) + timedelta(days=1)).isoformat()
                leave_n = await _staff_has_approved_leave_on(
                    current_user.tenant_id,
                    staff_id,
                    next_iso,
                )
                if leave_n:
                    skipped.append(
                        {
                            "staff_id": staff_id,
                            "shift_date": d_iso,
                            "reason": "overnight_overlaps_leave",
                        }
                    )
                    continue

            shift_id = str(uuid.uuid4())
            try:
                await _acquire_shift_lock_for_shift(
                    tenant_id=current_user.tenant_id,
                    staff_id=staff_id,
                    shift_date=d_iso,
                    start_time=payload.start_time,
                    end_time=payload.end_time,
                    crosses_midnight=payload.crosses_midnight,
                    shift_id=shift_id,
                    now_iso=now_iso_base,
                )
            except HTTPException as exc:
                skipped.append(
                    {
                        "staff_id": staff_id,
                        "shift_date": d_iso,
                        "reason": "conflict" if exc.status_code == 409 else "lock_failed",
                        "detail": str(exc.detail),
                    }
                )
                continue

            d_obj = date.fromisoformat(d_iso)
            end_date_iso = (d_obj + timedelta(days=1)).isoformat() if payload.crosses_midnight else d_iso
            item = {
                "id": shift_id,
                "tenant_id": current_user.tenant_id,
                "staff_id": staff_id,
                "staff_name": staff.get("name"),
                "shift_date": d_iso,
                "shift_type": payload.shift_type,
                "start_time": payload.start_time,
                "end_time": payload.end_time,
                "crosses_midnight": payload.crosses_midnight,
                "end_date": end_date_iso,
                "notes": payload.notes,
                "status": "scheduled",
                "created_at": datetime.now(UTC).isoformat(),
                "created_via": "bulk",
            }
            try:
                await db.shift_schedules.insert_one(item)
            except Exception:
                await _release_shift_lock_for_shift(
                    tenant_id=current_user.tenant_id,
                    staff_id=staff_id,
                    shift_date=d_iso,
                    crosses_midnight=payload.crosses_midnight,
                    shift_id=shift_id,
                )
                skipped.append(
                    {
                        "staff_id": staff_id,
                        "shift_date": d_iso,
                        "reason": "insert_failed",
                    }
                )
                continue
            item.pop("_id", None)
            created.append(
                {
                    "id": shift_id,
                    "staff_id": staff_id,
                    "shift_date": d_iso,
                }
            )
            last_day = (date.fromisoformat(d_iso) + timedelta(days=1)).isoformat() if payload.crosses_midnight else d_iso
            warning = await _open_leave_warning(current_user.tenant_id, staff_id, staff.get("name"), d_iso, last_day)
            if warning and warning not in warnings:
                warnings.append(warning)

    return {
        "success": True,
        "created_count": len(created),
        "skipped_count": len(skipped),
        "created": created,
        "skipped": skipped,
        "warnings": warnings,
    }


# ============= Recruitment Applicants =============


class ApplicantPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    email: str | None = Field(None, max_length=200)
    phone: str | None = Field(None, max_length=40)
    notes: str | None = Field(None, max_length=2000)
    cv_url: str | None = Field(None, max_length=500)


class ApplicantStatusPayload(BaseModel):
    status: Literal["new", "screening", "interview", "offer", "hired", "rejected"]
    note: str | None = Field(None, max_length=500)


@router.post("/hr/job-postings/{job_id}/applicants", dependencies=[Depends(require_feature("hr", "recruitment"))])
async def add_applicant(
    job_id: str,
    payload: ApplicantPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    job = await db.job_postings.find_one({"tenant_id": current_user.tenant_id, "id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="İş ilanı bulunamadı")
    if job.get("status") != "active":
        raise HTTPException(
            status_code=400,
            detail="Sadece aktif (yayında) ilanlara aday eklenebilir",
        )
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "job_id": job_id,
        "job_title": job.get("title"),
        "name": payload.name,
        "email": payload.email,
        "phone": payload.phone,
        "notes": payload.notes,
        "cv_url": payload.cv_url,
        "status": "new",
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.job_applicants.insert_one(item)
    await db.job_postings.update_one(
        {"tenant_id": current_user.tenant_id, "id": job_id},
        {"$inc": {"applicants_count": 1}},
    )
    item.pop("_id", None)
    return {"success": True, "applicant": item}


@router.get("/hr/job-postings/{job_id}/applicants", dependencies=[Depends(require_feature("hr", "recruitment"))])
async def list_applicants(
    job_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    items = (
        await db.job_applicants.find(
            {
                "tenant_id": current_user.tenant_id,
                "job_id": job_id,
            },
            {"_id": 0},
        )
        .sort("created_at", -1)
        .to_list(500)
    )
    counts: dict[str, int] = {}
    can_view_cv = _user_has_hr_op(current_user, "manage_hr")
    for it in items:
        s = it.get("status", "new")
        counts[s] = counts.get(s, 0) + 1
        if not can_view_cv:
            it["cv_url"] = None
            it["cv_document_id"] = None
            it["cv_filename"] = None
    return {"items": items, "total": len(items), "counts": counts}


@router.post("/hr/applicants/{applicant_id}/cv", dependencies=[Depends(require_feature("hr", "recruitment"))])
async def upload_applicant_cv(
    applicant_id: str,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Store an applicant CV inside the tenant-scoped HR document store."""
    applicant = await db.job_applicants.find_one({"tenant_id": current_user.tenant_id, "id": applicant_id})
    if not applicant:
        raise HTTPException(status_code=404, detail="Aday bulunamadı")
    if file.content_type not in ALLOWED_DOC_MIME:
        raise HTTPException(status_code=400, detail=f"Geçersiz dosya türü: {file.content_type}")
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Boş dosya")
    if len(content) > DOC_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Dosya çok büyük (>5MB)")
    verified_content_type = validate_document_bytes(
        content,
        declared_mime=file.content_type,
        max_bytes=DOC_MAX_BYTES,
        field_label="Aday CV'si",
    )
    safe_filename = _sanitize_doc_filename(file.filename)
    grid_in = _get_hr_docs_bucket().open_upload_stream(
        safe_filename,
        metadata={
            "tenant_id": current_user.tenant_id,
            "applicant_id": applicant_id,
            "document_type": "applicant_cv",
            "content_type": verified_content_type,
        },
    )
    await grid_in.write(content)
    await grid_in.close()
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "applicant_id": applicant_id,
        "job_id": applicant.get("job_id"),
        "filename": safe_filename,
        "content_type": verified_content_type,
        "size_bytes": len(content),
        "gridfs_id": str(grid_in._id),
        "uploaded_by": getattr(current_user, "id", None),
        "uploaded_at": datetime.now(UTC).isoformat(),
    }
    await db.applicant_documents.insert_one(item)
    await db.job_applicants.update_one(
        {"tenant_id": current_user.tenant_id, "id": applicant_id},
        {
            "$set": {
                "cv_document_id": item["id"],
                "cv_filename": safe_filename,
                "cv_content_type": verified_content_type,
            }
        },
    )
    return {"success": True, "document": {k: v for k, v in item.items() if k != "_id"}}


@router.get("/hr/applicant-cvs/{doc_id}/download", dependencies=[Depends(require_feature("hr", "recruitment"))])
async def download_applicant_cv(
    doc_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Download an applicant CV; finance and unrelated roles fail closed."""
    doc = await db.applicant_documents.find_one({"tenant_id": current_user.tenant_id, "id": doc_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Aday CV'si bulunamadı")
    try:
        gridfs_oid = ObjectId(doc["gridfs_id"])
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Aday CV'si depolamada bulunamadı") from exc
    gf_meta = (
        await _get_hr_docs_bucket()
        .find(
            {
                "_id": gridfs_oid,
                "metadata.tenant_id": current_user.tenant_id,
                "metadata.applicant_id": doc.get("applicant_id"),
                "metadata.document_type": "applicant_cv",
            }
        )
        .to_list(1)
    )
    if not gf_meta:
        raise HTTPException(status_code=404, detail="Aday CV'si depolamada bulunamadı")
    try:
        stream = await _get_hr_docs_bucket().open_download_stream(gridfs_oid)
        raw = await stream.read()
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Aday CV'si depolamada bulunamadı") from exc
    filename = _sanitize_doc_filename(doc.get("filename")) or doc_id
    return StreamingResponse(
        iter([raw]),
        media_type=doc.get("content_type", "application/octet-stream"),
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(raw)),
        },
    )


async def _trigger_staff_onboarding(applicant: dict, tenant_id: str, actor_id: str, current_user: User):
    staff_id = str(uuid.uuid4())

    staff = {
        "id": staff_id,
        "tenant_id": tenant_id,
        "name": applicant["name"],
        "email": applicant.get("email"),
        "phone": applicant.get("phone"),
        "department": None,
        "position": None,
        "hire_date": _today_local().isoformat(),
        "employment_type": "full_time",
        "performance_score": 0.0,
        "active": False,
        "created_at": datetime.now(UTC).isoformat(),
        "onboarding_status": "pending",
    }
    await db.staff_members.insert_one(staff)

    checklist = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "staff_id": staff_id,
        "applicant_id": applicant["id"],
        "status": "pending",
        "steps": [
            {"key": "document_id", "title": "Kimlik belgesi / nüfus cüzdanı sureti", "completed": False, "completed_at": None, "document_id": None},
            {"key": "document_criminal_record", "title": "Adli sicil belgesi (sabıka kaydı)", "completed": False, "completed_at": None, "document_id": None},
            {"key": "document_health_certificate", "title": "Sağlık raporu", "completed": False, "completed_at": None, "document_id": None},
            {"key": "orientation", "title": "Oryantasyon eğitimi planla", "completed": False, "completed_at": None, "training_id": None},
            {"key": "equipment", "title": "Zimmet tanımla (üniforma, kart, telsiz vb.)", "completed": False, "completed_at": None, "equipment_id": None},
        ],
        "created_at": datetime.now(UTC).isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    await db.staff_onboarding.insert_one(checklist)

    await _audit(
        current_user,
        "hr.staff.onboarding_start",
        "staff_member",
        staff_id,
        f"Personel onboarding süreci başlatıldı (Staff ID: {staff_id})",
        severity="info",
    )


@router.post("/hr/applicants/{applicant_id}/status", dependencies=[Depends(require_feature("hr", "recruitment"))])
async def update_applicant_status(
    applicant_id: str,
    payload: ApplicantStatusPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    applicant = await db.job_applicants.find_one({"tenant_id": current_user.tenant_id, "id": applicant_id})
    if not applicant:
        raise HTTPException(status_code=404, detail="Aday bulunamadı")

    old_status = applicant.get("status")

    res = await db.job_applicants.update_one(
        {"tenant_id": current_user.tenant_id, "id": applicant_id},
        {
            "$set": {
                "status": payload.status,
                "status_note": payload.note,
                "status_updated_by": getattr(current_user, "id", None),
                "status_updated_at": datetime.now(UTC).isoformat(),
            }
        },
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Aday bulunamadı")

    if payload.status == "hired" and old_status != "hired":
        await _trigger_staff_onboarding(applicant, current_user.tenant_id, getattr(current_user, "id", None), current_user)

    return {"success": True, "status": payload.status}


# ============= Staff Onboarding Workflow =============


class OnboardingStepCompletePayload(BaseModel):
    reference_id: str | None = Field(None, max_length=100)
    note: str | None = Field(None, max_length=500)


@router.get("/hr/staff/{staff_id}/onboarding")
async def get_staff_onboarding_status(
    staff_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Fetches the onboarding checklist and progress for a staff member."""
    checklist = await db.staff_onboarding.find_one({"tenant_id": current_user.tenant_id, "staff_id": staff_id}, {"_id": 0})
    if not checklist:
        raise HTTPException(status_code=404, detail="Onboarding kaydı bulunamadı")

    staff = await db.staff_members.find_one({"tenant_id": current_user.tenant_id, "id": staff_id}, {"_id": 0})
    return {"checklist": checklist, "staff": staff}


@router.post("/hr/staff/{staff_id}/onboarding/steps/{step_key}/complete")
async def complete_onboarding_step(
    staff_id: str,
    step_key: str,
    payload: OnboardingStepCompletePayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Marks a specific onboarding step as completed."""
    checklist = await db.staff_onboarding.find_one({"tenant_id": current_user.tenant_id, "staff_id": staff_id})
    if not checklist:
        raise HTTPException(status_code=404, detail="Onboarding kaydı bulunamadı")

    steps = checklist.get("steps") or []
    step_found = False
    completed_steps = 0

    for step in steps:
        if step["key"] == step_key:
            step_found = True
            step["completed"] = True
            step["completed_at"] = datetime.now(UTC).isoformat()
            if step_key.startswith("document_"):
                step["document_id"] = payload.reference_id
            elif step_key == "orientation":
                step["training_id"] = payload.reference_id
            elif step_key == "equipment":
                step["equipment_id"] = payload.reference_id
            if payload.note:
                step["note"] = payload.note
        if step.get("completed"):
            completed_steps += 1

    if not step_found:
        raise HTTPException(status_code=400, detail="Geçersiz adım anahtarı")

    new_status = "completed" if completed_steps == len(steps) else "in_progress"

    await db.staff_onboarding.update_one({"tenant_id": current_user.tenant_id, "staff_id": staff_id}, {"$set": {"steps": steps, "status": new_status, "updated_at": datetime.now(UTC).isoformat()}})

    await db.staff_members.update_one({"tenant_id": current_user.tenant_id, "id": staff_id}, {"$set": {"onboarding_status": new_status, "updated_at": datetime.now(UTC).isoformat()}})

    return {"success": True, "status": new_status}


@router.post("/hr/staff/{staff_id}/onboarding/complete")
async def finalize_onboarding(
    staff_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Finalizes onboarding, validating that all steps are complete, and activates the staff member."""
    checklist = await db.staff_onboarding.find_one({"tenant_id": current_user.tenant_id, "staff_id": staff_id})
    if not checklist:
        raise HTTPException(status_code=404, detail="Onboarding kaydı bulunamadı")

    steps = checklist.get("steps") or []
    incomplete = [s["title"] for s in steps if not s.get("completed")]
    if incomplete:
        raise HTTPException(status_code=409, detail=f"Onboarding tamamlanamaz. Eksik adımlar var: {incomplete}")

    now = datetime.now(UTC).isoformat()
    await db.staff_onboarding.update_one({"tenant_id": current_user.tenant_id, "staff_id": staff_id}, {"$set": {"status": "completed", "completed_at": now, "updated_at": now}})

    await db.staff_members.update_one({"tenant_id": current_user.tenant_id, "id": staff_id}, {"$set": {"active": True, "onboarding_status": "completed", "updated_at": now}})

    await _audit(current_user, "hr.staff.onboarding_complete", "staff_member", staff_id, f"Personel onboarding süreci başarıyla tamamlandı ve aktif edildi. (Staff ID: {staff_id})", severity="info")

    return {"success": True}


# ============= Performance Templates =============


class CompetencyItem(BaseModel):
    name: str = Field(..., max_length=100)
    weight: float = Field(1.0, ge=0, le=10)


class PerformanceTemplatePayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(None, max_length=1000)
    competencies: list[CompetencyItem] = Field(default_factory=list)


@router.get("/hr/performance-templates")
async def list_performance_templates(
    current_user: User = Depends(get_current_user),
):
    items = (
        await db.performance_templates.find(
            {
                "tenant_id": current_user.tenant_id,
            },
            {"_id": 0},
        )
        .sort("name", 1)
        .to_list(100)
    )
    return {"items": items, "total": len(items)}


@router.post("/hr/performance-templates")
async def create_performance_template(
    payload: PerformanceTemplatePayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "name": payload.name,
        "description": payload.description,
        "competencies": [c.model_dump() for c in payload.competencies],
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.performance_templates.insert_one(item)
    item.pop("_id", None)
    return {"success": True, "template": item}


@router.delete("/hr/performance-templates/{tpl_id}")
async def delete_performance_template(
    tpl_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    res = await db.performance_templates.delete_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": tpl_id,
        }
    )
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Şablon bulunamadı")
    return {"success": True}


# ============================================================================
# HR FAZ 2 — Eklentiler (Mayıs 2026)
#   1. Mesai (overtime) talep + onay/red + 270h/yıl üst sınırı
#   2. Vardiya değişim talebi + onay (atomic swap)
#   3. Maaş geçmişi / zam kaydı
#   4. İşten ayrılma süreci (Türk İş K. m.14 kıdem tazminatı hesabı)
#   5. Eğitim/sertifika takibi (expiry alarmı)
#   6. Personel belgeleri (multipart upload, MongoDB inline base64, max 5MB)
#   7. Performans hedef-ilerleme check-in
# ============================================================================

# TR İş Kanunu m.41/3: yıllık fazla mesai üst sınırı 270 saat.
TR_ANNUAL_OVERTIME_CAP_HOURS = 270
# 1475 s. İş K. m.14: kıdem tazminatı = her tam yıl için 30 günlük brüt ücret,
# yıldan artan süre orantılı. Bir yıl için ödenecek tutar, fesih tarihinde
# yürürlükteki kıdem tazminatı tavanını geçemez. Tavanlar ÇSGB'nin resmi
# "Kıdem Tazminatı Tavanı (1980-2026)" tablosundan alındı:
# https://csgb.gov.tr/Media/ydelgoxf/kidem-tazminati-yillar-1980-2026.pdf
# Yeni dönem tavanı yayımlanınca buraya eklenir. 2027/1 (Ocak-Haziran 2027)
# tavanı 28.12.2026 itibarıyla yayımlanmadı: Ocak 2027 memur aylık katsayısına
# bağlı, Aralık enflasyonu 4.1.2027'de açıklanınca Hazine genelgesiyle duyurulur.
# O zamana kadar otel, yalnız tablonun kapsamadığı dönem için tavanı ayardan
# girer (tenant_settings.severance_cap_periods); tahmin yapılmaz.
SEVERANCE_DAYS_PER_YEAR = 30
TR_SEVERANCE_MONTHLY_CAPS: tuple[tuple[str, str, float], ...] = (
    ("2025-01-01", "2025-06-30", 46655.43),
    ("2025-07-01", "2025-12-31", 53919.68),
    ("2026-01-01", "2026-06-30", 64948.77),
    ("2026-07-01", "2026-12-31", 73729.87),
)
# Geriye dönük uyumluluk: eski sabit (2025/2. dönem tavanının günlük karşılığı).
TR_SEVERANCE_DAILY_CAP_DEFAULT = round(53919.68 / 30, 2)


def severance_monthly_cap_for(last_day: date) -> float | None:
    """Fesih tarihindeki resmi kıdem tazminatı tavanı; bilinmiyorsa None."""
    iso = last_day.isoformat()
    for start, end, cap in TR_SEVERANCE_MONTHLY_CAPS:
        if start <= iso <= end:
            return cap
    return None


def severance_half_year(day: date) -> tuple[str, str]:
    """Kıdem tavanı dönemleri yarıyıldır: 1 Ocak-30 Haziran, 1 Temmuz-31 Aralık."""
    if day.month <= 6:
        return f"{day.year}-01-01", f"{day.year}-06-30"
    return f"{day.year}-07-01", f"{day.year}-12-31"


def severance_period_label(start: str) -> str:
    return f"{start[:4]}/{1 if start[5:7] == '01' else 2}"


def first_unpublished_severance_period() -> tuple[str, str]:
    """Resmi tabloda olmayan ilk yarıyıl (tablonun son döneminden sonraki)."""
    last_end = date.fromisoformat(TR_SEVERANCE_MONTHLY_CAPS[-1][1])
    return severance_half_year(date.fromordinal(last_end.toordinal() + 1))


def manual_severance_cap_for(last_day: date, periods: list | None) -> float | None:
    """Otelin, resmi tabloda olmayan bir dönem için girdiği tavan."""
    start, _end = severance_half_year(last_day)
    for row in periods or []:
        try:
            cap = float(row.get("monthly_cap") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if row.get("period_start") == start and cap > 0:
            return cap
    return None


# Ayrılma nedenine göre kıdem tazminatı hakkı (1475 s. İş K. m.14).
# due: işveren feshi (m.25/II hariç), emeklilik, ölüm.
# not_due: istifa; yalnızca m.24 haklı neden, askerlik, yaş/emeklilik veya
#   evlilik (kadın işçi, 1 yıl içinde) hallerinde doğar, bu durumda tutar elle girilir.
# review: ikale ve belirli süreli sözleşmenin bitişi; sözleşme ve koşullara bağlı.
SEVERANCE_ENTITLEMENT_BY_REASON = {
    "dismiss": "due",
    "retire": "due",
    "death": "due",
    "resign": "not_due",
    "mutual": "review",
    "end_of_contract": "review",
}
HR_ELEVATED_ROLES = {"admin", "owner", "supervisor", "manager", "hr", "finance"}
# Belge boyut sınırı (MongoDB document ~16MB üst sınırı; güvenli marj).
DOC_MAX_BYTES = 5 * 1024 * 1024


# ============= 1. Mesai Talebi =============


class OvertimeRequestPayload(BaseModel):
    staff_id: str = Field(..., min_length=1, max_length=128)
    work_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    hours: float = Field(..., gt=0, le=12)
    reason: str = Field(..., min_length=3, max_length=1000)

    @field_validator("work_date")
    @classmethod
    def validate_work_date(cls, value: str) -> str:
        date.fromisoformat(value)
        return value

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("Mesai gerekçesi en az 3 karakter olmalı")
        return value


class OvertimeDecisionPayload(BaseModel):
    # Task #263: 2-aşamalı onay. pending → dept_approve → dept_approved →
    # approve → approved. Reject note ZORUNLU.
    action: Literal["dept_approve", "approve", "reject"]
    note: str | None = Field(None, max_length=500)


class AdvanceRequestPayload(BaseModel):
    staff_id: str = Field(..., min_length=1, max_length=128)
    amount: float = Field(..., gt=0)
    currency: str = Field("TRY", min_length=3, max_length=3)
    reason: str = Field(..., min_length=3, max_length=500)
    request_month: str = Field(..., pattern=r"^\d{4}-\d{2}$", description="Avansin yansiyacagi bordro ayi, YYYY-MM formatinda")


class AdvanceDecisionPayload(BaseModel):
    action: Literal["approve", "reject"]
    note: str | None = Field(None, max_length=500)


async def _yearly_overtime_hours(tenant_id: str, staff_id: str, year: int, *, database=None) -> float:
    """Onaylanmış (status=approved) yıllık fazla mesai toplamı."""
    database = database if database is not None else db
    cursor = database.overtime_requests.find(
        {
            "tenant_id": tenant_id,
            "staff_id": staff_id,
            "status": "approved",
            "work_date": {"$gte": f"{year}-01-01", "$lte": f"{year}-12-31"},
        },
        {"_id": 0, "hours": 1},
    )
    total = 0.0
    async for d in cursor:
        total += float(d.get("hours") or 0)
    return total


@router.post("/hr/advances")
async def create_advance_request(
    payload: AdvanceRequestPayload,
    current_user: User = Depends(get_current_user),
):
    staff = await _verify_staff_in_tenant(payload.staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")

    is_self = payload.staff_id == getattr(current_user, "id", None) or _is_own_record(staff, current_user)
    if not is_self and not _user_has_hr_op(current_user, "manage_hr"):
        raise HTTPException(status_code=403, detail="Başka personel adına talep edemezsiniz")

    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": payload.staff_id,
        "amount": payload.amount,
        "currency": payload.currency,
        "reason": payload.reason,
        "request_month": payload.request_month,
        "status": "pending",
        "created_at": datetime.now(UTC).isoformat(),
        "created_by": current_user.id,
    }
    await db.hr_advances.insert_one(doc)

    if not _user_has_hr_op(current_user, "manage_hr"):
        await _notify_hr_managers(
            current_user.tenant_id,
            kind="advance_request",
            title="Yeni avans talebi",
            body=f"{staff.get('name') or 'Personel'} {payload.amount} {payload.currency} avans istedi.",
            link="/hr?tab=advances",
            ref_id=doc["id"],
        )
    return {"success": True, "id": doc["id"]}


@router.get("/hr/advances")
async def list_advance_requests(
    staff_id: str | None = None,
    status: str | None = None,
    month: str | None = None,
    current_user: User = Depends(get_current_user),
):
    query = {"tenant_id": current_user.tenant_id}
    if not _user_has_hr_op(current_user, "manage_hr"):
        query["staff_id"] = current_user.id
    elif staff_id:
        query["staff_id"] = staff_id

    if status:
        query["status"] = status
    if month:
        query["request_month"] = month

    pipeline = [
        {"$match": query},
        {
            "$lookup": {
                "from": "users",
                "localField": "staff_id",
                "foreignField": "id",
                "as": "_staff",
            }
        },
        # Most staff are HR records without a login; the rest come from users.
        {
            "$lookup": {
                "from": "staff_members",
                "localField": "staff_id",
                "foreignField": "id",
                "as": "_member",
            }
        },
        {"$addFields": {"_staff": {"$ifNull": [{"$first": "$_member"}, {"$first": "$_staff"}]}}},
        {"$addFields": {"staff_name": {"$ifNull": ["$_staff.name", "Personel"]}, "staff_department": "$_staff.department"}},
        {"$project": {"_staff": 0, "_member": 0, "_id": 0}},
        {"$sort": {"created_at": -1}},
    ]
    items = await db.hr_advances.aggregate(pipeline).to_list(1000)
    return {"success": True, "items": items}


@router.post("/hr/advances/{request_id}/decide")
async def decide_advance_request(
    request_id: str,
    payload: AdvanceDecisionPayload,
    current_user: User = Depends(get_current_user),
):
    if not _user_has_hr_op(current_user, "manage_hr"):
        raise HTTPException(status_code=403, detail="Avans onaylama yetkiniz yok")

    req = await db.hr_advances.find_one({"id": request_id, "tenant_id": current_user.tenant_id})
    if not req:
        raise HTTPException(status_code=404, detail="Talep bulunamadı")

    if req["status"] != "pending":
        raise HTTPException(status_code=400, detail="Sadece bekleyen talepler yanıtlanabilir")

    if payload.action == "reject" and not payload.note:
        raise HTTPException(status_code=400, detail="Reddedilen taleplerde açıklama zorunludur")

    update = {
        "status": "approved" if payload.action == "approve" else "rejected",
        "decision_note": payload.note,
        "decided_by": current_user.id,
        "decided_at": datetime.now(UTC).isoformat(),
    }
    decided = await db.hr_advances.update_one({"_id": req["_id"], "status": "pending"}, {"$set": update})
    if not decided.modified_count:
        raise HTTPException(status_code=409, detail="Talep başka biri tarafından yanıtlandı; listeyi yenileyin")

    await _notify_user(
        current_user.tenant_id,
        user_id=req.get("created_by") or req["staff_id"],
        kind=f"advance_{update['status']}",
        title="Avans talebi sonucu",
        body=f"{req['request_month']} ayı için istediğiniz {req['amount']} {req['currency']} avans talebiniz {'onaylandı' if payload.action == 'approve' else 'reddedildi'}.",
        link="/app/izin-avans",
        ref_id=request_id,
    )
    return {"success": True}


@router.post("/hr/overtime-request", dependencies=[Depends(require_feature("hr", "shift"))])
async def create_overtime_request(
    payload: OvertimeRequestPayload,
    current_user: User = Depends(get_current_user),
):
    staff = await _verify_staff_in_tenant(payload.staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    # Self-service guard: yetkisi olmayan kullanıcı sadece kendi adına talep açabilir.
    if getattr(current_user, "role", None) not in HR_ELEVATED_ROLES and not _user_has_hr_op(current_user, "manage_hr"):
        user_email = (getattr(current_user, "email", None) or "").lower()
        staff_email = (staff.get("email") or "").lower()
        if not user_email or user_email != staff_email:
            raise HTTPException(status_code=403, detail="Sadece kendi adınıza talep açabilirsiniz")
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": payload.staff_id,
        "staff_name": staff.get("name"),
        "work_date": payload.work_date,
        "hours": payload.hours,
        "reason": payload.reason,
        "status": "pending",
        "requested_by": getattr(current_user, "id", None),
        "requested_at": datetime.now(UTC).isoformat(),
    }
    await db.overtime_requests.insert_one(item)
    item.pop("_id", None)
    await _notify_hr_managers(
        current_user.tenant_id,
        kind="overtime_request",
        title=f"Mesai talebi: {staff.get('name')}",
        body=f"{payload.work_date} — {payload.hours:g} saat. Sebep: {payload.reason[:120]}",
        link=f"/hr-complete?tab=overtime",
        ref_id=item["id"],
    )
    return {"success": True, "overtime_request": item}


@router.get("/hr/overtime-requests", dependencies=[Depends(require_feature("hr", "shift"))])
async def list_overtime_requests(
    staff_id: str | None = None,
    status: str | None = None,
    current_user: User = Depends(get_current_user),
):
    query: dict[str, Any] = {"tenant_id": current_user.tenant_id}
    if staff_id:
        query["staff_id"] = staff_id
    if status:
        query["status"] = status
    items = await db.overtime_requests.find(query, {"_id": 0}).sort("requested_at", -1).to_list(500)
    counts = {"pending": 0, "approved": 0, "rejected": 0}
    for it in items:
        counts[it.get("status", "pending")] = counts.get(it.get("status", "pending"), 0) + 1
    return {"items": items, "total": len(items), "counts": counts}


@router.post("/hr/overtime-request/{req_id}/decision", dependencies=[Depends(require_feature("hr", "shift"))])
async def decide_overtime_request(
    req_id: str,
    payload: OvertimeDecisionPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    req = await db.overtime_requests.find_one({"tenant_id": current_user.tenant_id, "id": req_id})
    if not req:
        raise HTTPException(404, "Talep bulunamadı")

    async def decide(database):
        return await _decide_overtime_request(req_id, payload, current_user, database)

    return await run_atomic(db, get_motor_database().client, current_user.tenant_id, f"hr-overtime:{req['staff_id']}", decide)


async def _decide_overtime_request(req_id, payload, current_user, database):
    req = await database.overtime_requests.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": req_id,
        }
    )
    if not req:
        raise HTTPException(status_code=404, detail="Talep bulunamadı")

    current_status = req.get("status", "pending")
    expected = {"approve": "approved", "dept_approve": "dept_approved", "reject": "rejected"}[payload.action]
    if current_status == expected:
        return {"success": True, "status": current_status}

    if payload.action == "reject":
        if current_status not in ("pending", "dept_approved"):
            raise HTTPException(
                status_code=400,
                detail=f"Talep zaten karara bağlanmış (status={current_status})",
            )
        if not (payload.note and payload.note.strip()):
            raise HTTPException(
                status_code=400,
                detail="Red için gerekçe (note) zorunludur",
            )
        new_status = "rejected"
        notify_kind = "overtime_rejected"
        notify_title = "Mesai talebiniz reddedildi"
    elif payload.action == "dept_approve":
        if current_status != "pending":
            raise HTTPException(
                status_code=400,
                detail=f"Departman onayı sadece pending durumdan verilebilir (mevcut: {current_status})",
            )
        new_status = "dept_approved"
        notify_kind = "overtime_dept_approved"
        notify_title = "Mesai talebiniz departman onayı aldı (final onay bekleniyor)"
    else:  # 'approve' (final HR/Finance) — Task #263: strict chain enforcement
        if current_status != "dept_approved":
            raise HTTPException(
                status_code=400,
                detail=(f"Final onay sadece departman onayından sonra verilebilir (mevcut: {current_status}). Önce 'dept_approve' aşaması gerekli."),
            )
        # 270h/yıl kontrolü (İş K. m.41/3) — final aşamada
        year = int(req["work_date"][:4])
        already = await _yearly_overtime_hours(
            current_user.tenant_id,
            req["staff_id"],
            year,
            database=database,
        )
        proposed = float(req.get("hours") or 0)
        if already + proposed > TR_ANNUAL_OVERTIME_CAP_HOURS:
            raise HTTPException(
                status_code=400,
                detail=(f"Yıllık 270 saat fazla mesai üst sınırı aşılır (mevcut: {already:g}h, talep: {proposed:g}h, sınır: 270h)"),
            )
        new_status = "approved"
        notify_kind = "overtime_approved"
        notify_title = "Mesai talebiniz onaylandı"

    update_set: dict[str, Any] = {
        "status": new_status,
        "decision_note": payload.note,
        "decided_at": datetime.now(UTC).isoformat(),
    }
    history = req.get("decision_history") or []
    history.append(
        {
            "stage": payload.action,
            "status": new_status,
            "by": getattr(current_user, "id", None),
            "at": datetime.now(UTC).isoformat(),
            "note": payload.note,
        }
    )
    update_set["decision_history"] = history
    if new_status == "dept_approved":
        update_set["dept_approved_by"] = getattr(current_user, "id", None)
        update_set["dept_approved_at"] = datetime.now(UTC).isoformat()
    elif new_status == "approved":
        update_set["decided_by"] = getattr(current_user, "id", None)
        update_set["approved_by"] = getattr(current_user, "id", None)
        update_set["approved_at"] = datetime.now(UTC).isoformat()
        # Bordro entegrasyon kontratı: payroll_ready=True (append-only)
        update_set["payroll_ready"] = True
    else:
        update_set["decided_by"] = getattr(current_user, "id", None)

    result = await database.overtime_requests.update_one(
        {"tenant_id": current_user.tenant_id, "id": req_id, "status": current_status},
        {"$set": update_set},
    )
    if result.matched_count != 1:
        raise HTTPException(409, "Mesai durumu değişti; yenileyip tekrar deneyin")

    requester = req.get("requested_by")
    if requester:
        await _notify_user(
            current_user.tenant_id,
            user_id=requester,
            kind=notify_kind,
            title=notify_title,
            body=f"{req['work_date']} — {req['hours']:g}h. " + (payload.note or ""),
            ref_id=req_id,
            link=f"/hr?tab=overtime&id={req_id}",
            database=database,
        )
    return {"success": True, "status": new_status}


@router.get("/hr/overtime/ready-for-payroll", dependencies=[Depends(require_feature("hr", "shift"))])
async def overtime_ready_for_payroll(
    month: str = Query(..., pattern=r"^\d{4}-\d{2}$"),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Bordro modülü için onaylı mesai özetini döndüren read-only kontrat.
    Append-only: bordro task'ı bu endpoint'i TÜKETIR, değiştirmez. Şema:
        {month, total_hours, total_requests, by_staff: [...], items: [...]}
    Her satır: {staff_id, staff_name, hours, work_date, request_id,
    approved_at, multiplier=1.5 (TR varsayılan)}."""
    yyyy, mm = month.split("-")
    start_iso = f"{yyyy}-{mm}-01"
    nm = date(int(yyyy), int(mm), 28) + timedelta(days=4)
    end_iso = (nm - timedelta(days=nm.day)).isoformat()
    cursor = db.overtime_requests.find(
        {
            "tenant_id": current_user.tenant_id,
            "status": "approved",
            "work_date": {"$gte": start_iso, "$lte": end_iso},
        },
        {"_id": 0},
    ).sort("work_date", 1)
    items: list[dict] = []
    by_staff: dict[str, dict] = {}
    total_hours = 0.0
    async for r in cursor:
        hours = float(r.get("hours") or 0)
        total_hours += hours
        sid = r["staff_id"]
        by_staff.setdefault(
            sid,
            {
                "staff_id": sid,
                "staff_name": r.get("staff_name"),
                "hours": 0.0,
                "requests": 0,
            },
        )
        by_staff[sid]["hours"] = round(by_staff[sid]["hours"] + hours, 2)
        by_staff[sid]["requests"] += 1
        items.append(
            {
                "request_id": r["id"],
                "staff_id": sid,
                "staff_name": r.get("staff_name"),
                "work_date": r["work_date"],
                "hours": hours,
                "approved_at": r.get("approved_at") or r.get("decided_at"),
                "multiplier": TR_DEFAULT_OVERTIME_MULTIPLIER,
            }
        )
    return {
        "month": month,
        "range": {"start": start_iso, "end": end_iso},
        "total_hours": round(total_hours, 2),
        "total_requests": len(items),
        "overtime_multiplier": TR_DEFAULT_OVERTIME_MULTIPLIER,
        "currency": TR_CURRENCY,
        "by_staff": sorted(by_staff.values(), key=lambda x: x["staff_name"] or ""),
        "items": items,
    }


# ============= 2. Vardiya Değişim Talebi =============


class ShiftSwapRequestPayload(BaseModel):
    shift_id: str = Field(..., min_length=1)
    target_staff_id: str = Field(..., min_length=1)
    reason: str | None = Field(None, max_length=500)


class ShiftSwapDecisionPayload(BaseModel):
    action: Literal["approve", "reject"]
    note: str | None = Field(None, max_length=500)


@router.post("/hr/shift-swap-request", dependencies=[Depends(require_feature("hr", "shift"))])
async def create_shift_swap(
    payload: ShiftSwapRequestPayload,
    current_user: User = Depends(get_current_user),
):
    shift = await db.shift_schedules.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": payload.shift_id,
        }
    )
    if not shift:
        raise HTTPException(status_code=404, detail="Vardiya bulunamadı")
    target = await _verify_staff_in_tenant(payload.target_staff_id, current_user.tenant_id)
    if not target:
        raise HTTPException(status_code=404, detail="Hedef personel bulunamadı")
    if shift["staff_id"] == payload.target_staff_id:
        raise HTTPException(status_code=400, detail="Hedef personel mevcut sahibinin aynısı olamaz")
    # Self-service guard: yetkisiz kullanıcı sadece kendi vardiyasını değişime sunabilir.
    if getattr(current_user, "role", None) not in HR_ELEVATED_ROLES:
        user_email = (getattr(current_user, "email", None) or "").lower()
        owner = await db.staff.find_one(
            {"tenant_id": current_user.tenant_id, "id": shift["staff_id"]},
            {"_id": 0, "email": 1},
        )
        owner_email = ((owner or {}).get("email") or "").lower()
        if not user_email or user_email != owner_email:
            raise HTTPException(status_code=403, detail="Sadece kendi vardiyanızı değişime sunabilirsiniz")
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "shift_id": payload.shift_id,
        "shift_date": shift.get("shift_date"),
        "shift_type": shift.get("shift_type"),
        "from_staff_id": shift["staff_id"],
        "from_staff_name": shift.get("staff_name"),
        "target_staff_id": payload.target_staff_id,
        "target_staff_name": target.get("name"),
        "reason": payload.reason,
        "status": "pending",
        # Çift onay akışı: önce hedef personelin rızası, sonra İK kararı.
        "target_consent_status": "pending",
        "target_consent_at": None,
        "target_consent_note": None,
        "requested_by": getattr(current_user, "id", None),
        "requested_at": datetime.now(UTC).isoformat(),
    }
    await db.shift_swap_requests.insert_one(item)
    item.pop("_id", None)
    # Hedef personele bildirim — rıza bekleniyor.
    target_user = (
        await db.users.find_one(
            {"tenant_id": current_user.tenant_id, "email": (target.get("email") or "").lower()},
            {"_id": 0, "id": 1},
        )
        if target.get("email")
        else None
    )
    if target_user and target_user.get("id"):
        await _notify_user(
            current_user.tenant_id,
            user_id=target_user["id"],
            kind="shift_swap_consent_request",
            title="Vardiya devralma talebi",
            body=f"{shift.get('staff_name')} {shift.get('shift_date')} {shift.get('shift_type')} vardiyasını size devretmek istiyor",
            link="/hr/shifts",
            ref_id=item["id"],
        )
    await _notify_hr_managers(
        current_user.tenant_id,
        kind="shift_swap_request",
        title="Vardiya değişim talebi (hedef onayı bekliyor)",
        body=f"{shift.get('staff_name')} → {target.get('name')} ({shift.get('shift_date')} {shift.get('shift_type')})",
        link="/hr/shifts",
        ref_id=item["id"],
    )
    return {"success": True, "request": item}


class ShiftSwapConsentPayload(BaseModel):
    action: Literal["approve", "reject"]
    note: str | None = Field(None, max_length=500)


@router.post("/hr/shift-swap-request/{req_id}/consent", dependencies=[Depends(require_feature("hr", "shift"))])
async def consent_shift_swap(
    req_id: str,
    payload: ShiftSwapConsentPayload,
    current_user: User = Depends(get_current_user),
):
    """Hedef personelin vardiyayı devralmaya rıza/red bildirmesi."""
    req = await db.shift_swap_requests.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": req_id,
        }
    )
    if not req:
        raise HTTPException(status_code=404, detail="Talep bulunamadı")
    if req.get("status") != "pending":
        raise HTTPException(status_code=400, detail="Talep zaten karara bağlanmış")
    if req.get("target_consent_status") != "pending":
        raise HTTPException(status_code=400, detail="Bu talebe daha önce yanıt verilmiş")

    # Sadece hedef personel rıza verebilir (yöneticiler dahil değil — etik gereği bizzat hedef).
    target = await db.staff.find_one(
        {"tenant_id": current_user.tenant_id, "id": req["target_staff_id"]},
        {"_id": 0, "email": 1},
    )
    user_email = (getattr(current_user, "email", None) or "").lower()
    target_email = ((target or {}).get("email") or "").lower()
    if not user_email or user_email != target_email:
        raise HTTPException(status_code=403, detail="Bu talep size ait değil — sadece hedef personel yanıtlayabilir")

    new_consent = "approved" if payload.action == "approve" else "rejected"
    new_status = req.get("status") if new_consent == "approved" else "rejected"
    # Atomik update: target_consent_status hâlâ 'pending' iken yaz; aksi halde başka bir
    # eşzamanlı çağrı yanıt vermiş demektir (race koruması).
    res = await db.shift_swap_requests.update_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": req_id,
            "target_consent_status": "pending",
        },
        {
            "$set": {
                "target_consent_status": new_consent,
                "target_consent_at": datetime.now(UTC).isoformat(),
                "target_consent_note": payload.note,
                "status": new_status,
            }
        },
    )
    if res.modified_count == 0:
        raise HTTPException(status_code=409, detail="Bu talebe bu sırada başka bir yanıt verildi")
    # Talep sahibine bildir.
    if req.get("requested_by"):
        await _notify_user(
            current_user.tenant_id,
            user_id=req["requested_by"],
            kind=f"shift_swap_consent_{new_consent}",
            title=f"Hedef personel vardiyayı {('kabul etti' if new_consent == 'approved' else 'reddetti')}",
            body=f"{req.get('shift_date')} {req.get('shift_type')} — " + (payload.note or ""),
            ref_id=req_id,
        )
    return {"success": True, "target_consent_status": new_consent, "status": new_status}


@router.get("/hr/shift-swap-requests", dependencies=[Depends(require_feature("hr", "shift"))])
async def list_shift_swap_requests(
    status: str | None = None,
    current_user: User = Depends(get_current_user),
):
    query: dict[str, Any] = {"tenant_id": current_user.tenant_id}
    if status:
        query["status"] = status
    items = await db.shift_swap_requests.find(query, {"_id": 0}).sort("requested_at", -1).to_list(500)
    return {"items": items, "total": len(items)}


@router.post("/hr/shift-swap-request/{req_id}/decision", dependencies=[Depends(require_feature("hr", "shift"))])
async def decide_shift_swap(
    req_id: str,
    payload: ShiftSwapDecisionPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    req = await db.shift_swap_requests.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": req_id,
        }
    )
    if not req:
        raise HTTPException(status_code=404, detail="Talep bulunamadı")
    if req.get("status") != "pending":
        raise HTTPException(status_code=400, detail="Bu talep zaten karara bağlanmış")

    if payload.action == "approve":
        # Çift onay gate: hedef personelin rızası alınmadan İK onaylayamaz.
        if req.get("target_consent_status") != "approved":
            raise HTTPException(
                status_code=409,
                detail="Hedef personel henüz rıza vermedi — önce rıza beklenmeli",
            )
        # Atomik swap: shift'i target_staff_id'ye devret
        target = await _verify_staff_in_tenant(req["target_staff_id"], current_user.tenant_id)
        if not target:
            raise HTTPException(status_code=400, detail="Hedef personel artık aktif değil")
        # Task #254 follow-up: swap, overlap lock'ı `from_staff` → `target`
        # taşır. Sıra önemli:
        #   1) Mevcut shift'i oku (start/end/shift_date) — lock filtresi
        #      için lazım.
        #   2) Target için aynı saat aralığını acquire et: target'ın o
        #      gününde başka çakışan vardiyası varsa 409 + abort.
        #   3) shift_schedules update'ini atomik filtreli yap; matched=0
        #      ise (yarış: silindi/değişti) az önce acquire ettiğimiz
        #      target lock entry'sini release ile geri al → orphan lock yok.
        #   4) Başarılıysa from_staff lock entry'sini release et.
        original_shift = await db.shift_schedules.find_one(
            {
                "tenant_id": current_user.tenant_id,
                "id": req["shift_id"],
                "staff_id": req["from_staff_id"],
            },
            {"_id": 0, "shift_date": 1, "start_time": 1, "end_time": 1, "crosses_midnight": 1},
        )
        if not original_shift:
            raise HTTPException(
                status_code=409,
                detail="Vardiya bu sürede değişti veya silindi — talebi yeniden değerlendirin",
            )
        swap_now_iso = datetime.now(UTC).isoformat()
        orig_crosses = bool(original_shift.get("crosses_midnight", False))
        await _acquire_shift_lock_for_shift(
            tenant_id=current_user.tenant_id,
            staff_id=req["target_staff_id"],
            shift_date=original_shift.get("shift_date"),
            start_time=original_shift.get("start_time"),
            end_time=original_shift.get("end_time"),
            crosses_midnight=orig_crosses,
            shift_id=req["shift_id"],
            now_iso=swap_now_iso,
        )
        # Atomik filtre: vardiyanın hâlâ orijinal sahibinde olduğunu doğrula.
        # Aksi halde başka bir swap zaten uygulanmış demektir (race koruması).
        upd = await db.shift_schedules.update_one(
            {
                "tenant_id": current_user.tenant_id,
                "id": req["shift_id"],
                "staff_id": req["from_staff_id"],
            },
            {
                "$set": {
                    "staff_id": req["target_staff_id"],
                    "staff_name": target.get("name"),
                    "swapped_from": req["from_staff_id"],
                    "swapped_at": swap_now_iso,
                }
            },
        )
        if upd.matched_count == 0:
            # Rollback: target için almış olduğumuz lock'ı bırak.
            await _release_shift_lock_for_shift(
                tenant_id=current_user.tenant_id,
                staff_id=req["target_staff_id"],
                shift_date=original_shift.get("shift_date"),
                crosses_midnight=orig_crosses,
                shift_id=req["shift_id"],
            )
            raise HTTPException(
                status_code=409,
                detail="Vardiya bu sürede değişti veya silindi — talebi yeniden değerlendirin",
            )
        # Sahiplik transferi başarılı: from_staff lock entry'sini bırak.
        await _release_shift_lock_for_shift(
            tenant_id=current_user.tenant_id,
            staff_id=req["from_staff_id"],
            shift_date=original_shift.get("shift_date"),
            crosses_midnight=orig_crosses,
            shift_id=req["shift_id"],
        )
        new_status = "approved"
    else:
        new_status = "rejected"

    await db.shift_swap_requests.update_one(
        {"tenant_id": current_user.tenant_id, "id": req_id},
        {
            "$set": {
                "status": new_status,
                "decision_note": payload.note,
                "decided_by": getattr(current_user, "id", None),
                "decided_at": datetime.now(UTC).isoformat(),
            }
        },
    )
    if req.get("requested_by"):
        await _notify_user(
            current_user.tenant_id,
            user_id=req["requested_by"],
            kind=f"shift_swap_{new_status}",
            title=f"Vardiya değişimi {('onaylandı' if new_status == 'approved' else 'reddedildi')}",
            body=f"{req.get('shift_date')} {req.get('shift_type')} — " + (payload.note or ""),
            ref_id=req_id,
        )
    return {"success": True, "status": new_status}


# ============= 3. Maaş Geçmişi / Zam Kaydı =============


class SalaryChangePayload(BaseModel):
    new_hourly_rate: float = Field(..., gt=0, le=100000)
    effective_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    change_type: Literal["raise", "promotion", "correction", "demotion"] = "raise"
    reason: str | None = Field(None, max_length=500)


@router.post("/hr/staff/{staff_id}/salary-change")
async def create_salary_change(
    staff_id: str,
    payload: SalaryChangePayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    if staff.get("salary_agreement"):
        raise HTTPException(status_code=409, detail="Bu personelin net/brüt ücret anlaşmasını Personel Düzenle ekranından güncelleyin")
    old_rate = float(staff.get("hourly_rate") or TR_DEFAULT_HOURLY_RATE)
    delta_pct = round(((payload.new_hourly_rate - old_rate) / old_rate) * 100, 2) if old_rate else 0
    record = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": staff_id,
        "staff_name": staff.get("name"),
        "old_hourly_rate": old_rate,
        "new_hourly_rate": payload.new_hourly_rate,
        "delta_pct": delta_pct,
        "effective_date": payload.effective_date,
        "change_type": payload.change_type,
        "reason": payload.reason,
        "created_by": getattr(current_user, "id", None),
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.salary_history.insert_one(record)
    # Aktüel ücreti güncelle (basit yaklaşım: effective_date geçmişse hemen uygula)
    if payload.effective_date <= _today_local().isoformat():
        await db.staff_members.update_one(
            {"tenant_id": current_user.tenant_id, "id": staff_id},
            {
                "$set": {
                    "hourly_rate": payload.new_hourly_rate,
                    "updated_at": datetime.now(UTC).isoformat(),
                }
            },
        )
    record.pop("_id", None)
    return {"success": True, "record": record, "applied_now": payload.effective_date <= _today_local().isoformat()}


@router.get("/hr/staff/{staff_id}/salary-history")
async def list_salary_history(
    staff_id: str,
    page: int = Query(1, ge=1),
    limit: int = Query(25, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    """Maaş geçmişi — RBAC: tenant + dept scope + self-service (`_authorize_staff_access`).

    Route-level `require_op` YOK — self-service kullanıcının kendi maaş
    geçmişine erişebilmesi için. Authz tek noktada (`_authorize_staff_access`)
    yapılır; o kullanıcıya manage_hr yoksa PII maskelenir (`_mask_hr_pii`).
    """
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    _authorize_staff_access(staff, current_user)
    q = {"tenant_id": current_user.tenant_id, "staff_id": staff_id}
    total = await db.salary_history.count_documents(q)
    skip = (page - 1) * limit
    items = await db.salary_history.find(q, {"_id": 0}).sort("effective_date", -1).skip(skip).limit(limit).to_list(limit)
    # v2 Foundation: maaş alanları rol-bazlı maskelenir — sadece manage_hr unmask.
    self_id = str(getattr(current_user, "id", "") or "")
    self_email = str(getattr(current_user, "email", "") or "")
    masked = [_mask_hr_pii(it, current_user, self_id=self_id, self_email=self_email) or it for it in items]
    return {
        "items": masked,
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": max(1, -(-total // limit)),
    }


# ============= 4. İşten Ayrılma Süreci =============


class TerminationPayload(BaseModel):
    reason: Literal["resign", "dismiss", "mutual", "retire", "end_of_contract", "death"]
    last_day: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    notice_period_days: int = Field(0, ge=0, le=180)
    exit_interview_notes: str | None = Field(None, max_length=4000)
    severance_override: float | None = Field(None, ge=0, le=10_000_000)
    # İşveren feshi 4857 s. İş K. m.25/II (ahlak ve iyi niyet kurallarına
    # aykırılık) dayanıyorsa kıdem tazminatı doğmaz.
    just_cause_article_25_ii: bool = False
    eligible_for_rehire: bool = True


def _add_years(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 29 Şubat
        return day.replace(year=day.year + years, day=28)


def _service_years(hire: date, last: date) -> tuple[int, int]:
    """Tam hizmet yılı ve kalan gün; işe giriş ve son gün dahil sayılır."""
    end = last + timedelta(days=1)
    full = 0
    while _add_years(hire, full + 1) <= end:
        full += 1
    return full, (end - _add_years(hire, full)).days


def _calc_severance_tr(
    hire_date_str: str | None,
    last_day_str: str,
    monthly_gross: float,
    *,
    reason: str | None = None,
    just_cause_article_25_ii: bool = False,
    cap_periods: list | None = None,
) -> dict:
    """1475 s. İş K. m.14 kıdem tazminatı.

    Her tam yıl için 30 günlük brüt, artan süre orantılı. Yıllık tutar fesih
    tarihindeki resmi tavanı geçemez. Resmi tablo her zaman önce gelir; otel
    ayarı (``cap_periods``) yalnız tablonun kapsamadığı yarıyıl için kullanılır.
    Dönemsiz eski ayar (``severance_daily_cap``) resmi tavanı ezdiği için
    artık hesaba girmez. Fesih tarihi tablonun dışındaysa ve o
    dönem için ayar yoksa, ücret son bilinen tavanın altında kalmadıkça tutar
    hesaplanmaz. Ayrılma nedeni hakkı belirler.
    """
    entitlement = SEVERANCE_ENTITLEMENT_BY_REASON.get(reason or "dismiss", "review")
    if reason == "dismiss" and just_cause_article_25_ii:
        entitlement = "not_due"
    base = {"entitlement": entitlement, "reason": reason}
    if not hire_date_str:
        return {**base, "years_of_service": 0, "severance_amount": 0, "note": "İşe başlama tarihi yok"}
    try:
        hire = date.fromisoformat(str(hire_date_str)[:10])
        last = date.fromisoformat(last_day_str)
    except ValueError:
        return {**base, "years_of_service": 0, "severance_amount": 0, "note": "Geçersiz tarih"}
    full_years, remainder_days = _service_years(hire, last)
    if full_years < 1:
        return {
            **base,
            "years_of_service": round(remainder_days / 365, 2),
            "severance_amount": 0,
            "note": "1 yıldan az kıdem, kıdem tazminatına hak kazanılmaz",
        }
    years = full_years + remainder_days / 365.0
    raw_monthly = float(monthly_gross)

    cap = severance_monthly_cap_for(last)
    cap_source = "ÇSGB kıdem tazminatı tavanı tablosu" if cap else None
    if cap is None:
        cap = manual_severance_cap_for(last, cap_periods)
        if cap is not None:
            period = severance_period_label(severance_half_year(last)[0])
            cap_source = f"otel ayarı ({period} dönemi, resmi tablo henüz yok)"

    if cap is None:
        last_known = TR_SEVERANCE_MONTHLY_CAPS[-1]
        if raw_monthly <= last_known[2]:
            cap, cap_source = last_known[2], f"son yayımlanan tavan ({last_known[0]}), ücret altında kaldığı için etkisiz"
        else:
            return {
                **base,
                "years_of_service": round(years, 2),
                "raw_daily_gross": round(raw_monthly / 30, 2),
                "severance_amount": 0,
                "cap_unknown": True,
                "note": (
                    f"{last.isoformat()} için kıdem tavanı henüz kodda yok ve ücret son bilinen tavanı aşıyor. "
                    f"Resmi tavan yayımlanınca İK ayarlarından {severance_period_label(severance_half_year(last)[0])} "
                    "dönemi için girin (severance_cap_periods) veya tutarı elle yazın."
                ),
            }

    capped = raw_monthly > cap
    yearly = min(raw_monthly, cap)
    computed = round(years * yearly, 2)
    note = f"{years:.2f} yıl × {yearly:.2f} TL (30 günlük brüt)"
    if capped:
        note += f", yasal tavan uygulandı (ham: {raw_monthly:.2f} TL)"
    severance = computed
    if entitlement == "not_due":
        severance = 0
        note = (
            "Bu ayrılma nedeninde kıdem tazminatı doğmaz. Haklı nedenle istifa (m.24), askerlik, emeklilik/yaş "
            f"veya evlilik halinde tutarı elle girin. Hesaplanan tutar: {computed:.2f} TL"
        )
    elif entitlement == "review":
        note += ". Ayrılma nedeni koşullara bağlı; ödemeden önce kontrol edin"
    return {
        **base,
        "years_of_service": round(years, 2),
        "daily_gross": round(yearly / 30, 2),
        "raw_daily_gross": round(raw_monthly / 30, 2),
        "daily_cap_applied": capped,
        "daily_cap": round(cap / 30, 2),
        "monthly_cap": round(cap, 2),
        "cap_source": cap_source,
        "computed_amount": computed,
        "severance_amount": severance,
        "note": note,
    }


@router.post("/hr/staff/{staff_id}/terminate")
async def terminate_staff(
    staff_id: str,
    payload: TerminationPayload,
    force_release: bool = Query(False),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    if staff.get("terminated_at"):
        raise HTTPException(status_code=400, detail="Personel zaten ayrılmış")

    # Older derived payloads may not include an explicit user_id; their staff
    # id is the user id. Checked before any write so nothing is half-applied.
    linked_user_id = staff.get("user_id") or (staff_id if staff.get("derived_from") == "users" else None)
    await _ensure_can_close_login(current_user, linked_user_id)

    # Task #270: outstanding equipment soft-block. Returning all assigned items
    # surfaces the list to the caller so the off-boarding dialog can offer a
    # quick "iade alındı" action before forcing termination.
    outstanding = (
        await db.staff_equipment.find(
            {"tenant_id": current_user.tenant_id, "staff_id": staff_id, "status": "assigned"},
            {"_id": 0},
        )
        .sort("assigned_at", -1)
        .to_list(500)
    )
    if outstanding and not force_release:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "outstanding_equipment",
                "message": (f"Personelin üzerinde {len(outstanding)} adet iade alınmamış zimmet var. Önce iade alın veya 'force_release=true' ile devam edin."),
                "outstanding_equipment": outstanding,
            },
        )

    monthly_hours = float(staff.get("monthly_hours") or TR_DEFAULT_MONTHLY_HOURS)
    hourly_rate = float(staff.get("hourly_rate") or TR_DEFAULT_HOURLY_RATE)
    monthly_gross = monthly_hours * hourly_rate

    # Otelin, resmi tabloda olmayan yarıyıl için girdiği tavan.
    tenant_settings = (
        await db.tenant_settings.find_one(
            {"tenant_id": current_user.tenant_id},
            {"_id": 0, "severance_cap_periods": 1},
        )
        or {}
    )
    severance_calc = _calc_severance_tr(
        staff.get("hire_date"),
        payload.last_day,
        monthly_gross,
        reason=payload.reason,
        just_cause_article_25_ii=payload.just_cause_article_25_ii,
        cap_periods=tenant_settings.get("severance_cap_periods"),
    )
    final_severance = payload.severance_override if payload.severance_override is not None else severance_calc["severance_amount"]

    record = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": staff_id,
        "staff_name": staff.get("name"),
        "reason": payload.reason,
        "last_day": payload.last_day,
        "notice_period_days": payload.notice_period_days,
        "exit_interview_notes": payload.exit_interview_notes,
        "monthly_gross_at_exit": round(monthly_gross, 2),
        "severance_calc": severance_calc,
        "severance_paid": final_severance,
        "eligible_for_rehire": payload.eligible_for_rehire,
        "processed_by": getattr(current_user, "id", None),
        "processed_at": datetime.now(UTC).isoformat(),
    }
    await db.staff_terminations.insert_one(record)

    await db.staff_members.update_one(
        {"tenant_id": current_user.tenant_id, "id": staff_id},
        {
            "$set": {
                "active": False,
                "terminated_at": datetime.now(UTC).isoformat(),
                "termination_reason": payload.reason,
                "last_day": payload.last_day,
            }
        },
    )

    if linked_user_id:
        await db.users.update_one(
            {
                "tenant_id": current_user.tenant_id,
                "id": linked_user_id,
                "is_active": {"$ne": False},
            },
            {
                "$set": {
                    "is_active": False,
                    "deactivated_at": record["processed_at"],
                    "tokens_invalid_before": datetime.now(UTC).timestamp(),
                }
            },
        )

    resource_id = staff.get("client_request_id") or staff_id
    if staff.get("active", True):
        await release_quota(current_user.tenant_id, "hr", "active_employees", resource_id)

    record.pop("_id", None)
    return {"success": True, "termination": record}


@router.get("/hr/staff/{staff_id}/termination")
async def get_termination_record(
    staff_id: str,
    current_user: User = Depends(get_current_user),
):
    """İşten ayrılma kaydı — RBAC: dept scope + self bypass (`_authorize_staff_access`)."""
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    _authorize_staff_access(staff, current_user)
    rec = await db.staff_terminations.find_one(
        {"tenant_id": current_user.tenant_id, "staff_id": staff_id},
        {"_id": 0},
        sort=[("processed_at", -1)],
    )
    return {"record": rec}


# ============= 5. Eğitim/Sertifika Takibi =============


class CertificationPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    issuer: str | None = Field(None, max_length=200)
    issue_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    expiry_date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    certificate_no: str | None = Field(None, max_length=100)
    file_url: str | None = Field(None, max_length=500)
    notes: str | None = Field(None, max_length=1000)


@router.post("/hr/staff/{staff_id}/certifications")
async def add_certification(
    staff_id: str,
    payload: CertificationPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": staff_id,
        "staff_name": staff.get("name"),
        "name": payload.name,
        "issuer": payload.issuer,
        "issue_date": payload.issue_date,
        "expiry_date": payload.expiry_date,
        "certificate_no": payload.certificate_no,
        "file_url": payload.file_url,
        "notes": payload.notes,
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.staff_certifications.insert_one(item)
    item.pop("_id", None)
    return {"success": True, "certification": item}


@router.get("/hr/staff/{staff_id}/certifications")
async def list_staff_certifications(
    staff_id: str,
    page: int = Query(1, ge=1),
    limit: int = Query(25, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    _authorize_staff_access(staff, current_user)
    q = {"tenant_id": current_user.tenant_id, "staff_id": staff_id}
    total = await db.staff_certifications.count_documents(q)
    skip = (page - 1) * limit
    items = await db.staff_certifications.find(q, {"_id": 0}).sort("issue_date", -1).skip(skip).limit(limit).to_list(limit)
    today = _today_local().isoformat()
    # Aggregate counts reflect the full dataset, not just the current page
    active_total = await db.staff_certifications.count_documents({**q, "expiry_date": {"$gte": today}})
    expired_total = await db.staff_certifications.count_documents({**q, "expiry_date": {"$lt": today}})
    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": max(1, -(-total // limit)),
        "active": active_total,
        "expired": expired_total,
    }


@router.delete("/hr/certifications/{cert_id}")
async def delete_certification(
    cert_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    res = await db.staff_certifications.delete_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": cert_id,
        }
    )
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Sertifika bulunamadı")
    return {"success": True}


@router.get("/hr/certifications/expiring")
async def list_expiring_certifications(
    days_ahead: int = Query(90, ge=1, le=365),
    current_user: User = Depends(get_current_user),
):
    """Önümüzdeki N gün içinde süresi dolan sertifikalar (compliance dashboard)."""
    today = _today_local()
    end = (today + timedelta(days=days_ahead)).isoformat()
    items = (
        await db.staff_certifications.find(
            {
                "tenant_id": current_user.tenant_id,
                "expiry_date": {"$gte": today.isoformat(), "$lte": end},
            },
            {"_id": 0},
        )
        .sort("expiry_date", 1)
        .to_list(500)
    )
    return {"items": items, "total": len(items), "window_days": days_ahead}


# ============= 6. Personel Belgeleri (PDF/sözleşme yükleme) =============

ALLOWED_DOC_TYPES = {"contract", "id", "diploma", "health", "insurance", "tax", "other"}
ALLOWED_DOC_MIME = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/webp",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}

# F8S § 64 (2026-05-24): Path traversal / unsafe filename hardening.
# Saldırı yüzeyi: upload `file.filename` raw kabul ediliyordu → DB'ye literal
# `../../../../etc/passwd` yazılıyor, download `Content-Disposition` header'ında
# yansıyor (client-side path traversal + header injection). Sanitize stratejisi:
#   1) Sadece basename (path separator'lar atılır: `/`, `\`).
#   2) Leading dot'lar atılır (`..`, `.hidden` dosya adı oluşmasın).
#   3) Whitelist [A-Za-z0-9._\- ] dışındaki karakter `_` ile değiştirilir
#      (CR/LF/quote header injection vektörleri dahil temizlenir).
#   4) Boş kalırsa fallback "document".
#   5) 200 char hard cap (filesystem + header sanity).
_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._\- ]")


def _sanitize_doc_filename(raw: str | None) -> str:
    if not raw:
        return "document"
    name = str(raw).replace("\\", "/").rsplit("/", 1)[-1]
    name = name.lstrip(".")
    name = _FILENAME_SAFE_RE.sub("_", name).strip()
    return (name or "document")[:200]


@router.post("/hr/staff/{staff_id}/documents")
async def upload_staff_document(
    staff_id: str,
    file: UploadFile = File(...),
    doc_type: str = Query("other", max_length=20),
    label: str = Query("", max_length=200),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    if doc_type not in ALLOWED_DOC_TYPES:
        raise HTTPException(status_code=400, detail=f"Geçersiz belge türü. İzinli: {sorted(ALLOWED_DOC_TYPES)}")
    if file.content_type not in ALLOWED_DOC_MIME:
        raise HTTPException(status_code=400, detail=f"Geçersiz dosya türü: {file.content_type}")

    content = await file.read()
    if len(content) > DOC_MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"Dosya çok büyük (>5MB)")
    if len(content) == 0:
        raise HTTPException(status_code=400, detail="Boş dosya")

    # F8S § 64 (magic-bytes hardening): MIME header'a güvenmek polyglot
    # saldırısına açıktı (HTML body + Content-Type: application/pdf kabul
    # ediliyordu → stored XSS). İçerik imzasını doğrula ve saklanacak
    # content_type'ı saldırgan-beyanlı değerden değil, TESPIT edilen gerçek
    # türden türet.
    verified_content_type = validate_document_bytes(
        content,
        declared_mime=file.content_type,
        max_bytes=DOC_MAX_BYTES,
        field_label="Belge",
    )

    # F8S § 64: filename sanitize — path traversal / header injection guard.
    safe_filename = _sanitize_doc_filename(file.filename)
    safe_label = _sanitize_doc_filename(label) if label else safe_filename

    # GridFS'e yaz — büyük dosyalar memory'de tutulmaz, koleksiyon liste sorguları hızlı kalır.
    grid_in = _get_hr_docs_bucket().open_upload_stream(
        safe_filename,
        metadata={
            "tenant_id": current_user.tenant_id,
            "staff_id": staff_id,
            "doc_type": doc_type,
            "content_type": verified_content_type,
        },
    )
    await grid_in.write(content)
    await grid_in.close()
    gridfs_id = grid_in._id

    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": staff_id,
        "staff_name": staff.get("name"),
        "doc_type": doc_type,
        "label": safe_label or "Belge",
        "filename": safe_filename,
        "content_type": verified_content_type,
        "size_bytes": len(content),
        "gridfs_id": str(gridfs_id),
        "storage": "gridfs",
        "uploaded_by": getattr(current_user, "id", None),
        "uploaded_at": datetime.now(UTC).isoformat(),
    }
    await db.staff_documents.insert_one(item)
    response = {k: v for k, v in item.items() if k != "_id"}
    return {"success": True, "document": response}


@router.get("/hr/staff/{staff_id}/documents")
async def list_staff_documents(
    staff_id: str,
    page: int = Query(1, ge=1),
    limit: int = Query(25, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    """Personel belge listesi — yalnız HR yönetimi veya belgenin sahibi."""
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    _authorize_staff_access(staff, current_user, require_manage=True)
    q = {"tenant_id": current_user.tenant_id, "staff_id": staff_id}
    total = await db.staff_documents.count_documents(q)
    skip = (page - 1) * limit
    items = (
        await db.staff_documents.find(q, {"_id": 0, "data_b64": 0})  # Legacy binary alanı liste yanıtında olmasın
        .sort("uploaded_at", -1)
        .skip(skip)
        .limit(limit)
        .to_list(limit)
    )
    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": max(1, -(-total // limit)),
    }


@router.get("/hr/documents/{doc_id}/download")
async def download_staff_document(
    doc_id: str,
    current_user: User = Depends(get_current_user),
):
    """Belge indir — tenant + HR yönetimi veya self-service bypass.

    Route-level `require_op` YOK; authz `_authorize_staff_access` ile doc'un
    bağlı olduğu staff üzerinden yapılır. Bu, kendi sözleşmesini/diplomasını
    indirebilen self-service kullanıcı durumunu kapsar.
    """
    doc = await db.staff_documents.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": doc_id,
        }
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Belge bulunamadı")
    # Doc'un sahibi olan staff'ı yükleyip per-record authz uygula.
    doc_staff_id = doc.get("staff_id")
    if doc_staff_id:
        doc_staff = await _verify_staff_in_tenant(doc_staff_id, current_user.tenant_id)
        _authorize_staff_access(doc_staff, current_user, require_manage=True)
    elif not _user_has_hr_op(current_user, "manage_hr"):
        # Legacy/unlinked documents have no owner against which self-service
        # access can be proven, so only HR managers may download them.
        raise HTTPException(status_code=403, detail="Yetkiniz yok (manage_hr gerekir).")

    # GridFS'ten oku; eski (data_b64) kayıtlar için geriye dönük destek.
    if doc.get("gridfs_id"):
        try:
            gridfs_oid = ObjectId(doc["gridfs_id"])
        except Exception:
            raise HTTPException(status_code=404, detail="Belge depolamada bulunamadı")
        # Defense-in-depth: GridFS bucket tenant-aware proxy bypass'lı (_raw_db) olduğundan
        # metadata.tenant_id'yi tekrar doğrula. Meta kaydı zaten scoped ama belge bütünlüğü
        # için cross-check yapıyoruz.
        gf_meta = (
            await _get_hr_docs_bucket()
            .find(
                {
                    "_id": gridfs_oid,
                    "metadata.tenant_id": current_user.tenant_id,
                }
            )
            .to_list(1)
        )
        if not gf_meta:
            raise HTTPException(status_code=404, detail="Belge depolamada bulunamadı")
        try:
            stream = await _get_hr_docs_bucket().open_download_stream(gridfs_oid)
            raw = await stream.read()
        except Exception:
            raise HTTPException(status_code=404, detail="Belge depolamada bulunamadı")
    elif doc.get("data_b64"):
        raw = base64.b64decode(doc["data_b64"])
    else:
        raise HTTPException(status_code=410, detail="Belge içeriği yok")

    # F8S § 64: defense-in-depth — legacy kayıtlarda raw filename varsa
    # download anında da sanitize et (Content-Disposition header injection guard).
    dl_filename = _sanitize_doc_filename(doc.get("filename")) or doc_id
    headers = {
        "Content-Disposition": f'attachment; filename="{dl_filename}"',
        "Content-Length": str(len(raw)),
    }
    return StreamingResponse(
        iter([raw]),
        media_type=doc.get("content_type", "application/octet-stream"),
        headers=headers,
    )


@router.delete("/hr/documents/{doc_id}")
async def delete_staff_document(
    doc_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    doc = await db.staff_documents.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": doc_id,
        }
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Belge bulunamadı")
    # Önce GridFS chunk'larını temizle (varsa); sonra meta kaydını sil.
    if doc.get("gridfs_id"):
        try:
            await _get_hr_docs_bucket().delete(ObjectId(doc["gridfs_id"]))
        except Exception:
            pass  # Çoktan silinmiş olabilir — meta silmeyi engellemesin.
    await db.staff_documents.delete_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": doc_id,
        }
    )
    return {"success": True}


# ============= 6b. Kıdem Tazminatı Tavanı Ayarı =============


class SeveranceCapPayload(BaseModel):
    """Resmi tabloda olmayan yarıyıl için tavan. Dönem verilmezse tablodan
    sonraki ilk yarıyıla (ör. 2027/1) yazılır."""

    daily_cap: float | None = Field(None, gt=0, le=100000, description="Günlük brüt tavan TL")
    monthly_cap: float | None = Field(None, gt=0, le=3000000, description="30 günlük brüt tavan TL")
    period_start: str | None = Field(None, pattern=r"^\d{4}-(01|07)-01$")
    source: str | None = Field(None, max_length=300, description="Resmi duyuru (ör. Hazine genelgesi)")


def _severance_cap_view(settings: dict, today: date) -> dict:
    periods = settings.get("severance_cap_periods") or []
    official = severance_monthly_cap_for(today)
    manual_today = None if official is not None else manual_severance_cap_for(today, periods)
    in_force = official if official is not None else manual_today
    pending_start, pending_end = first_unpublished_severance_period()
    pending_row = next((row for row in periods if row.get("period_start") == pending_start), None)
    official_row = next(((s_, e_, c_) for s_, e_, c_ in TR_SEVERANCE_MONTHLY_CAPS if s_ <= today.isoformat() <= e_), None)
    return {
        # Eski ekranlar bu alanları okur: bugün yürürlükteki tavan.
        "daily_cap": round(in_force / 30, 2) if in_force else None,
        "monthly_cap_estimate": round(in_force, 2) if in_force else None,
        "is_default": official is not None,
        "source": "ÇSGB kıdem tazminatı tavanı tablosu" if official is not None else ("otel ayarı" if manual_today else None),
        "official_period": {"start": official_row[0], "end": official_row[1], "monthly_cap": official_row[2]} if official_row else None,
        "pending_period": {
            "start": pending_start, "end": pending_end,
            "label": severance_period_label(pending_start),
            "monthly_cap": (pending_row or {}).get("monthly_cap"),
            "source": (pending_row or {}).get("source"),
        },
        "pending_period_label": severance_period_label(pending_start),
        "manual_periods": periods,
        "updated_at": settings.get("severance_cap_updated_at"),
        "legacy_daily_cap_ignored": settings.get("severance_daily_cap"),
        "note": (
            "Resmi tavan tablosu kodda tutulur ve her zaman önce gelir. "
            f"{severance_period_label(pending_start)} dönemi tavanı kodda yok; "
            + ("bu dönem için otelin girdiği değer kullanılır."
               if pending_row else
               "Hazine ve Maliye Bakanlığı genelgesi çıkınca bu dönem için girin, tahmin girmeyin.")
        ),
    }


@router.get("/hr/settings/severance-cap")
async def get_severance_cap(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    s = (
        await db.tenant_settings.find_one(
            {"tenant_id": current_user.tenant_id},
            {"_id": 0, "severance_daily_cap": 1, "severance_cap_periods": 1, "severance_cap_updated_at": 1},
        )
        or {}
    )
    return _severance_cap_view(s, datetime.now(UTC).date())


@router.put("/hr/settings/severance-cap")
async def set_severance_cap(
    payload: SeveranceCapPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    if payload.monthly_cap is None and payload.daily_cap is None:
        raise HTTPException(status_code=422, detail="Günlük veya aylık tavan girin.")
    monthly = payload.monthly_cap if payload.monthly_cap is not None else round(payload.daily_cap * 30, 2)
    start = payload.period_start or first_unpublished_severance_period()[0]
    if severance_monthly_cap_for(date.fromisoformat(start)) is not None:
        raise HTTPException(
            status_code=409,
            detail=f"{severance_period_label(start)} dönemi için resmi tavan zaten kodda var; otel ayarı bu dönemde kullanılmaz.",
        )
    end = severance_half_year(date.fromisoformat(start))[1]
    now = datetime.now(UTC).isoformat()
    row = {
        "period_start": start, "period_end": end, "monthly_cap": round(float(monthly), 2),
        "source": (payload.source or "").strip() or None,
        "updated_at": now, "updated_by": getattr(current_user, "id", None),
    }
    current = (
        await db.tenant_settings.find_one(
            {"tenant_id": current_user.tenant_id}, {"_id": 0, "severance_cap_periods": 1}
        )
        or {}
    )
    periods = [p for p in current.get("severance_cap_periods") or [] if p.get("period_start") != start]
    periods.append(row)
    periods.sort(key=lambda p: p.get("period_start") or "")
    await db.tenant_settings.update_one(
        {"tenant_id": current_user.tenant_id},
        {
            "$set": {
                "severance_cap_periods": periods,
                "severance_cap_updated_at": now,
                "severance_cap_updated_by": getattr(current_user, "id", None),
            }
        },
        upsert=True,
    )
    return {"success": True, "period": severance_period_label(start), "period_start": start,
            "period_end": end, "monthly_cap": row["monthly_cap"], "daily_cap": round(row["monthly_cap"] / 30, 2)}


# ============= 6c. Bordro Vergi Oranları Ayarı =============


class PayrollTaxRatesPayload(BaseModel):
    """Bordro kesinti oranları (YÜZDE). Örn. sgk_employee=14.0 → %14.
    Üst sınır negatif/aşırı yüksek oranları reddeder (le=100)."""

    sgk_employee: float = Field(..., ge=0, le=100, description="SGK işçi payı %")
    unemployment: float = Field(..., ge=0, le=100, description="İşsizlik sigortası işçi payı %")
    income_tax: float = Field(..., ge=0, le=100, description="Gelir vergisi %")
    stamp_tax: float = Field(..., ge=0, le=100, description="Damga vergisi %")


@router.get("/hr/settings/payroll-tax-rates", dependencies=[Depends(require_feature("hr", "payroll"))])
async def get_payroll_tax_rates(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    s = (
        await db.tenant_settings.find_one(
            {"tenant_id": current_user.tenant_id},
            {"_id": 0, "payroll_tax_rates": 1, "payroll_tax_rates_updated_at": 1},
        )
        or {}
    )
    overrides = s.get("payroll_tax_rates") or {}
    effective = await _get_payroll_tax_rates(current_user.tenant_id)
    return {
        "rates": effective,
        "defaults": dict(TR_PAYROLL_TAX_RATES_DEFAULT),
        "is_default": not (isinstance(overrides, dict) and overrides),
        "updated_at": s.get("payroll_tax_rates_updated_at"),
        "can_edit": _user_has_hr_op(current_user, "manage_hr"),
        "note": (
            "Oranlar yüzde cinsindendir (ör. 14 = %14). Boş bırakılırsa varsayılan oranlar uygulanır. Değişiklik yalnızca ileriye dönük yeni hesaplamalarda geçerlidir; kilitli bordrolar değişmez."
        ),
    }


@router.put("/hr/settings/payroll-tax-rates", dependencies=[Depends(require_feature("hr", "payroll"))])
async def set_payroll_tax_rates(
    payload: PayrollTaxRatesPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    new_rates = {
        "sgk_employee": payload.sgk_employee,
        "unemployment": payload.unemployment,
        "income_tax": payload.income_tax,
        "stamp_tax": payload.stamp_tax,
    }
    before = (
        await db.tenant_settings.find_one(
            {"tenant_id": current_user.tenant_id},
            {"_id": 0, "payroll_tax_rates": 1},
        )
        or {}
    )
    now_iso = datetime.now(UTC).isoformat()
    await db.tenant_settings.update_one(
        {"tenant_id": current_user.tenant_id},
        {
            "$set": {
                "payroll_tax_rates": new_rates,
                "payroll_tax_rates_updated_at": now_iso,
                "payroll_tax_rates_updated_by": getattr(current_user, "id", None),
            }
        },
        upsert=True,
    )
    await _audit(
        current_user,
        "hr.payroll_tax_rates.update",
        "tenant_settings",
        current_user.tenant_id,
        "Bordro vergi oranları güncellendi",
        before=before.get("payroll_tax_rates") or None,
        after=new_rates,
        severity="info",
    )
    return {"success": True, "rates": new_rates, "updated_at": now_iso}


# ============= 7. Performans Hedef Check-in =============


class GoalCheckinPayload(BaseModel):
    goal_text: str = Field(..., min_length=1, max_length=1000)
    progress_pct: int = Field(..., ge=0, le=100)
    status: Literal["on_track", "at_risk", "blocked", "done"] = "on_track"
    note: str | None = Field(None, max_length=2000)
    checkin_date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")


@router.post("/hr/performance/{review_id}/checkin")
async def add_goal_checkin(
    review_id: str,
    payload: GoalCheckinPayload,
    current_user: User = Depends(get_current_user),
):
    review = await db.performance_reviews.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": review_id,
        }
    )
    if not review:
        raise HTTPException(status_code=404, detail="Performans değerlendirmesi bulunamadı")
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "review_id": review_id,
        "staff_id": review.get("staff_id"),
        "goal_text": payload.goal_text,
        "progress_pct": payload.progress_pct,
        "status": payload.status,
        "note": payload.note,
        "checkin_date": payload.checkin_date or _today_local().isoformat(),
        "created_by": getattr(current_user, "id", None),
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.performance_checkins.insert_one(item)
    item.pop("_id", None)
    return {"success": True, "checkin": item}


@router.get("/hr/performance/{review_id}/checkins")
async def list_goal_checkins(
    review_id: str,
    current_user: User = Depends(get_current_user),
):
    items = (
        await db.performance_checkins.find(
            {
                "tenant_id": current_user.tenant_id,
                "review_id": review_id,
            },
            {"_id": 0},
        )
        .sort("checkin_date", -1)
        .to_list(500)
    )
    return {"items": items, "total": len(items)}


@router.delete("/hr/performance/checkins/{checkin_id}")
async def delete_goal_checkin(
    checkin_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    res = await db.performance_checkins.delete_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": checkin_id,
        }
    )
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Check-in bulunamadı")
    return {"success": True}


# ============= Coverage Rules + Weekly Hours (Task #263 / T002) =============


class CoverageRulePayload(BaseModel):
    """Departman-bazlı minimum kapasite kuralı.

    weekday: 0-6 (Pzt-Pzr) veya -1 (her gün).
    shift_type: 'morning'|'afternoon'|'evening'|'night'|'split'|'any'.
    """

    department: str = Field(..., min_length=1, max_length=100)
    weekday: int = Field(..., ge=-1, le=6)
    shift_type: Literal["morning", "afternoon", "evening", "night", "split", "any"] = "any"
    min_staff: int = Field(..., ge=1, le=200)
    note: str | None = Field(None, max_length=300)


@router.post("/hr/coverage-rules")
async def create_coverage_rule(
    payload: CoverageRulePayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    # Idempotent create — the (tenant_id, department, weekday, shift_type)
    # bucket is backed by a unique index (`uniq_tenant_dept_weekday_shifttype`,
    # bootstrap/phases/d_perf.py). A naive `insert_one` therefore raised an
    # *unhandled* `DuplicateKeyError` → HTTP 500 the second time the same
    # bucket was POSTed (caught by stress spec 35B idem_window, Run #171
    # REVIEW). Per the Atomic-Operations doctrine, a repeated identical create
    # must be a deterministic idempotent REPLAY, not a 500: insert on first
    # call, and on duplicate return the existing rule with an explicit
    # `idempotent_replay` flag so callers (and the stress harness) can tell a
    # replay from a fresh insert.
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "department": payload.department,
        "weekday": payload.weekday,
        "shift_type": payload.shift_type,
        "min_staff": payload.min_staff,
        "note": payload.note,
        "created_by": getattr(current_user, "id", None),
        "created_at": datetime.now(UTC).isoformat(),
    }
    try:
        await db.hr_coverage_rules.insert_one(item)
    except DuplicateKeyError:
        existing = await db.hr_coverage_rules.find_one(
            {
                "tenant_id": current_user.tenant_id,
                "department": payload.department,
                "weekday": payload.weekday,
                "shift_type": payload.shift_type,
            },
            {"_id": 0},
        )
        # Race-safe: the row that won the insert is now visible. If it somehow
        # vanished between the failed insert and this read, surface the
        # conflict honestly rather than fabricating a body.
        if not existing:
            raise HTTPException(
                status_code=409,
                detail="Kapsama kuralı çakışması (eşzamanlı oluşturma).",
            )
        return {"success": True, "rule": existing, "idempotent_replay": True}
    item.pop("_id", None)
    return {"success": True, "rule": item, "idempotent_replay": False}


@router.get("/hr/coverage-rules")
async def list_coverage_rules(
    department: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    query: dict[str, Any] = {"tenant_id": current_user.tenant_id}
    if department:
        query["department"] = department
    items = await db.hr_coverage_rules.find(query, {"_id": 0}).sort([("department", 1), ("weekday", 1)]).to_list(500)
    return {"items": items, "total": len(items)}


@router.delete("/hr/coverage-rules/{rule_id}")
async def delete_coverage_rule(
    rule_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    res = await db.hr_coverage_rules.delete_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": rule_id,
        }
    )
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Kural bulunamadı")
    return {"success": True}


async def _build_staff_department_map(tenant_id: str) -> dict[str, str]:
    """staff_id → department lookup (staff_members + users.role fallback)."""
    out: dict[str, str] = {}
    async for s in db.staff_members.find(
        {"tenant_id": tenant_id},
        {"_id": 0, "id": 1, "department": 1},
    ):
        out[s["id"]] = s.get("department") or "unknown"
    async for u in db.users.find(
        {"tenant_id": tenant_id, "is_active": True},
        {"_id": 0, "id": 1, "role": 1},
    ):
        if u["id"] not in out:
            out[u["id"]] = u.get("role") or "staff"
    return out


@router.get("/hr/coverage/check")
async def coverage_check(
    start: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Date×dept×shift_type matrisinde gerçekleşen sayım vs kural min_staff
    kıyaslaması. `gaps` listesi coverage altındaki kombinasyonları döner."""
    start_d = date.fromisoformat(start)
    end_d = date.fromisoformat(end)
    if end_d < start_d:
        raise HTTPException(status_code=400, detail="end < start")
    rules = await db.hr_coverage_rules.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).to_list(500)
    if not rules:
        return {"rules_count": 0, "gaps": [], "days_checked": (end_d - start_d).days + 1}

    shifts = await db.shift_schedules.find(
        {
            "tenant_id": current_user.tenant_id,
            "shift_date": {"$gte": start, "$lte": end},
            "status": {"$ne": "on_leave"},
        },
        {"_id": 0, "staff_id": 1, "shift_date": 1, "shift_type": 1, "status": 1},
    ).to_list(20000)
    staff_dept = await _build_staff_department_map(current_user.tenant_id)

    # bucket[(date,dept,shift_type)] = set(staff_ids)
    bucket: dict[tuple[str, str, str], set[str]] = {}
    for s in shifts:
        dept = staff_dept.get(s["staff_id"], "unknown")
        key = (s["shift_date"], dept, s.get("shift_type") or "any")
        bucket.setdefault(key, set()).add(s["staff_id"])

    gaps: list[dict] = []
    cur = start_d
    while cur <= end_d:
        d_iso = cur.isoformat()
        wd = cur.weekday()
        for r in rules:
            if r["weekday"] not in (-1, wd):
                continue
            # count = belirli shift_type ise tek bucket; 'any' ise tüm shift_type'lar
            if r["shift_type"] == "any":
                staff_set: set[str] = set()
                for k, v in bucket.items():
                    if k[0] == d_iso and k[1] == r["department"]:
                        staff_set |= v
                actual = len(staff_set)
            else:
                actual = len(bucket.get((d_iso, r["department"], r["shift_type"]), set()))
            if actual < r["min_staff"]:
                gaps.append(
                    {
                        "date": d_iso,
                        "weekday": wd,
                        "department": r["department"],
                        "shift_type": r["shift_type"],
                        "min_staff": r["min_staff"],
                        "actual": actual,
                        "gap": r["min_staff"] - actual,
                        "rule_id": r["id"],
                    }
                )
        cur += timedelta(days=1)
    return {
        "range": {"start": start, "end": end},
        "rules_count": len(rules),
        "gaps": gaps,
        "gaps_count": len(gaps),
    }


@router.get("/hr/shifts/weekly-hours", dependencies=[Depends(require_feature("hr", "shift"))])
async def shifts_weekly_hours(
    week_start: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Hafta başlangıcından 7 gün için per-staff toplam planlı saat ve
    >45h üzeri 'overtime estimate' uyarı flag'i."""
    start_d = date.fromisoformat(week_start)
    end_d = start_d + timedelta(days=6)
    items = await db.shift_schedules.find(
        {
            "tenant_id": current_user.tenant_id,
            "shift_date": {"$gte": start_d.isoformat(), "$lte": end_d.isoformat()},
            "status": {"$ne": "on_leave"},
        },
        {"_id": 0, "staff_id": 1, "staff_name": 1, "shift_date": 1, "start_time": 1, "end_time": 1, "crosses_midnight": 1},
    ).to_list(None)  # report totals/exports: every record, no list cap

    def _hours_of(sh: dict) -> float:
        try:
            sdt, edt = _shift_datetimes(
                sh["shift_date"],
                sh["start_time"],
                sh["end_time"],
                bool(sh.get("crosses_midnight", False)),
            )
            return round((edt - sdt).total_seconds() / 3600.0, 2)
        except Exception:
            return 0.0

    agg: dict[str, dict] = {}
    for sh in items:
        sid = sh["staff_id"]
        agg.setdefault(
            sid,
            {
                "staff_id": sid,
                "staff_name": sh.get("staff_name"),
                "total_hours": 0.0,
                "shifts_count": 0,
            },
        )
        agg[sid]["total_hours"] = round(agg[sid]["total_hours"] + _hours_of(sh), 2)
        agg[sid]["shifts_count"] += 1
    out: list[dict] = []
    for v in agg.values():
        v["overtime_estimate"] = round(max(0.0, v["total_hours"] - 45.0), 2)
        v["exceeds_legal_week"] = v["total_hours"] > 45.0
        out.append(v)
    out.sort(key=lambda x: (-x["total_hours"], x["staff_name"] or ""))
    return {
        "week_start": start_d.isoformat(),
        "week_end": end_d.isoformat(),
        "legal_weekly_hours": 45,
        "items": out,
        "total_staff": len(out),
    }


# ============= Attendance v2 — Missing Clockout + Late/Early + Dept Summary (Task #263 / T005) =============


@router.post("/hr/attendance/flag-missing", dependencies=[Depends(require_feature("hr", "shift"))])
async def flag_missing_clockouts(
    cutoff_date: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Cron tetikleyici: belirtilen tarihten (varsayılan: dün) önceki
    `clock_out=null` kayıtlarını `missing_clockout=True` ile flag'ler.
    Bugünün açık kayıtları (henüz mesai bitmedi) DOKUNULMAZ."""
    cutoff = date.fromisoformat(cutoff_date) if cutoff_date else _today_local() - timedelta(days=1)
    res = await db.attendance_records.update_many(
        {
            "tenant_id": current_user.tenant_id,
            "date": {"$lte": cutoff.isoformat()},
            "clock_out": None,
            "$or": [
                {"missing_clockout": {"$exists": False}},
                {"missing_clockout": False},
            ],
        },
        {
            "$set": {
                "missing_clockout": True,
                "missing_clockout_flagged_at": datetime.now(UTC).isoformat(),
            }
        },
    )
    return {
        "success": True,
        "flagged_count": res.modified_count,
        "cutoff_date": cutoff.isoformat(),
    }


def _parse_hhmm_on_date(d_iso: str, hhmm: str) -> datetime:
    sh, sm = (int(x) for x in hhmm.split(":"))
    dd = date.fromisoformat(d_iso)
    return datetime(dd.year, dd.month, dd.day, sh, sm, tzinfo=UTC)


def _derive_late_early(record: dict, shift: dict | None) -> dict:
    """Vardiya start/end ile karşılaştırarak late/early dakika hesabı."""
    out = {"late_minutes": 0, "early_minutes": 0, "shift_matched": False}
    if not shift:
        return out
    try:
        sched_start = _parse_hhmm_on_date(shift["shift_date"], shift["start_time"])
        end_dt = date.fromisoformat(shift["shift_date"]) + (timedelta(days=1) if shift.get("crosses_midnight") else timedelta())
        sched_end = datetime(
            end_dt.year,
            end_dt.month,
            end_dt.day,
            int(shift["end_time"].split(":")[0]),
            int(shift["end_time"].split(":")[1]),
            tzinfo=UTC,
        )
    except Exception:
        return out
    out["shift_matched"] = True
    ci = record.get("clock_in")
    co = record.get("clock_out")
    if ci:
        try:
            ci_dt = datetime.fromisoformat(ci.replace("Z", "+00:00"))
            delta_min = int((ci_dt - sched_start).total_seconds() / 60)
            if delta_min > 0:
                out["late_minutes"] = delta_min
        except Exception:
            pass
    if co:
        try:
            co_dt = datetime.fromisoformat(co.replace("Z", "+00:00"))
            delta_min = int((sched_end - co_dt).total_seconds() / 60)
            if delta_min > 0:
                out["early_minutes"] = delta_min
        except Exception:
            pass
    return out


@router.get("/hr/attendance/department-summary", dependencies=[Depends(require_feature("hr", "shift"))])
async def attendance_department_summary(
    start: str | None = None,
    end: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Departman bazlı çalışma saati özet kartları."""
    start_dt, end_dt = _parse_date_range(
        start,
        end,
        days=30,
        default_today=await _attendance_date(current_user.tenant_id),
    )
    records = await db.attendance_records.find(
        {
            "tenant_id": current_user.tenant_id,
            "date": {"$gte": start_dt.isoformat(), "$lte": end_dt.isoformat()},
        },
        {"_id": 0},
    ).to_list(None)  # report totals/exports: every record, no list cap
    staff_dept = await _build_staff_department_map(current_user.tenant_id)
    agg: dict[str, dict] = {}
    for r in records:
        dept = staff_dept.get(r["staff_id"], "unknown")
        agg.setdefault(
            dept,
            {
                "department": dept,
                "total_hours": 0.0,
                "records_count": 0,
                "staff_set": set(),
                "missing_clockouts": 0,
            },
        )
        agg[dept]["total_hours"] = round(
            agg[dept]["total_hours"] + float(r.get("total_hours") or 0),
            2,
        )
        agg[dept]["records_count"] += 1
        agg[dept]["staff_set"].add(r["staff_id"])
        if r.get("missing_clockout"):
            agg[dept]["missing_clockouts"] += 1
    out = []
    for v in agg.values():
        v["unique_staff"] = len(v["staff_set"])
        del v["staff_set"]
        out.append(v)
    out.sort(key=lambda x: -x["total_hours"])
    return {
        "range": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
        "departments": out,
    }


# ============= Excel Exports (Task #263 / T005) =============


def _xlsx_stream(workbook) -> StreamingResponse:
    """openpyxl Workbook → value-only StreamingResponse. Filename is caller-owned."""
    # HR exports contain values, never executable spreadsheet formulas.
    # openpyxl infers '=' strings as formulas; force user-controlled text back.
    for sheet in workbook:
        for row in sheet.iter_rows():
            for cell in row:
                if cell.data_type == "f":
                    cell.data_type = "s"
    buf = io.BytesIO()
    workbook.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.get("/hr/shifts/export/xlsx", dependencies=[Depends(require_feature("hr", "shift"))])
async def export_shifts_xlsx(
    start: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Vardiya planı Excel — departman başına ayrı sayfa."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    items = (
        await db.shift_schedules.find(
            {
                "tenant_id": current_user.tenant_id,
                "shift_date": {"$gte": start, "$lte": end},
            },
            {"_id": 0},
        )
        .sort("shift_date", 1)
        .to_list(20000)
    )
    staff_dept = await _build_staff_department_map(current_user.tenant_id)
    wb = Workbook()
    wb.remove(wb.active)
    by_dept: dict[str, list[dict]] = {}
    for it in items:
        d = staff_dept.get(it["staff_id"], "unknown")
        by_dept.setdefault(d, []).append(it)
    if not by_dept:
        ws = wb.create_sheet("Boş")
        ws["A1"] = "Bu aralıkta vardiya yok"
    else:
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
        for dept, rows in sorted(by_dept.items()):
            sheet_name = (dept or "Bölüm")[:30]
            ws = wb.create_sheet(sheet_name)
            headers = ["Tarih", "Personel", "Vardiya", "Başlangıç", "Bitiş", "Gece", "Durum", "Not"]
            for col, h in enumerate(headers, 1):
                c = ws.cell(row=1, column=col, value=h)
                c.font = header_font
                c.fill = header_fill
            for r_idx, it in enumerate(rows, 2):
                ws.cell(row=r_idx, column=1, value=it.get("shift_date"))
                ws.cell(row=r_idx, column=2, value=it.get("staff_name") or it.get("staff_id"))
                ws.cell(row=r_idx, column=3, value=it.get("shift_type"))
                ws.cell(row=r_idx, column=4, value=it.get("start_time"))
                ws.cell(row=r_idx, column=5, value=it.get("end_time"))
                ws.cell(row=r_idx, column=6, value="Evet" if it.get("crosses_midnight") else "Hayır")
                ws.cell(row=r_idx, column=7, value=it.get("status"))
                ws.cell(row=r_idx, column=8, value=(it.get("notes") or "")[:200])
            for col_idx in range(1, len(headers) + 1):
                ws.column_dimensions[chr(64 + col_idx)].width = 16
    resp = _xlsx_stream(wb)
    resp.headers["Content-Disposition"] = f'attachment; filename="vardiyalar_{start}_{end}.xlsx"'
    return resp


@router.get("/hr/attendance/export/xlsx", dependencies=[Depends(require_feature("hr", "shift"))])
async def export_attendance_xlsx(
    month: str = Query(..., pattern=r"^\d{4}-\d{2}$"),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Puantaj aylık: personel × gün matrisi (saat değerleri)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    yyyy, mm = month.split("-")
    start = date(int(yyyy), int(mm), 1)
    nm = start.replace(day=28) + timedelta(days=4)
    end = nm - timedelta(days=nm.day)
    records = await db.attendance_records.find(
        {
            "tenant_id": current_user.tenant_id,
            "date": {"$gte": start.isoformat(), "$lte": end.isoformat()},
        },
        {"_id": 0},
    ).to_list(10000)
    staff_map = await _get_staff_map(current_user.tenant_id)
    days_in_month = (end - start).days + 1
    # matrix[staff_id][day_num] = hours
    matrix: dict[str, dict[int, float]] = {}
    name_map: dict[str, str] = {}
    for r in records:
        sid = r["staff_id"]
        d_num = int(r["date"][-2:])
        matrix.setdefault(sid, {})
        matrix[sid][d_num] = round(matrix[sid].get(d_num, 0.0) + float(r.get("total_hours") or 0), 2)
        if sid not in name_map:
            sm = staff_map.get(sid)
            name_map[sid] = (sm or {}).get("name") or r.get("staff_name") or sid

    wb = Workbook()
    ws = wb.active
    ws.title = f"Puantaj {month}"
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    ws.cell(row=1, column=1, value="Personel").font = header_font
    ws.cell(row=1, column=1).fill = header_fill
    for d in range(1, days_in_month + 1):
        c = ws.cell(row=1, column=1 + d, value=d)
        c.font = header_font
        c.fill = header_fill
        c.alignment = Alignment(horizontal="center")
    total_col = days_in_month + 2
    tc = ws.cell(row=1, column=total_col, value="Toplam")
    tc.font = header_font
    tc.fill = header_fill
    row_idx = 2
    for sid in sorted(matrix.keys(), key=lambda s: name_map.get(s, "")):
        ws.cell(row=row_idx, column=1, value=name_map.get(sid, sid))
        total = 0.0
        for d in range(1, days_in_month + 1):
            v = matrix[sid].get(d, 0)
            if v:
                ws.cell(row=row_idx, column=1 + d, value=v)
                total += v
        ws.cell(row=row_idx, column=total_col, value=round(total, 2)).font = Font(bold=True)
        row_idx += 1
    ws.column_dimensions["A"].width = 28
    resp = _xlsx_stream(wb)
    resp.headers["Content-Disposition"] = f'attachment; filename="puantaj_{month}.xlsx"'
    return resp


@router.get("/hr/leave/export/xlsx", dependencies=[Depends(require_feature("hr", "leave"))])
async def export_leave_xlsx(
    start: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """İzin geçmişi Excel."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    # Task #263 review carryover: range overlap doctrini —
    # `start_date<=end AND end_date>=start` (eski $or pencereyi tamamen
    # kapsayan izinleri kaçırıyordu).
    items = (
        await db.leave_requests.find(
            {
                "tenant_id": current_user.tenant_id,
                "start_date": {"$lte": end},
                "end_date": {"$gte": start},
            },
            {"_id": 0},
        )
        .sort("start_date", -1)
        .to_list(None)  # report totals/exports: every record, no list cap
    )
    wb = Workbook()
    ws = wb.active
    ws.title = "İzin Geçmişi"
    staff_by_id = await _leave_staff(current_user.tenant_id, items)
    headers = ["Personel", "Tip", "Başlangıç", "Bitiş", "İzinden Düşülen Gün", "Takvim Günü", "Durum", "Sebep", "Onay Notu"]
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    for col, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=col, value=h)
        c.font = header_font
        c.fill = header_fill
    for r_idx, it in enumerate(items, 2):
        ws.cell(row=r_idx, column=1, value=it.get("staff_name") or it.get("staff_id"))
        total_days, chargeable_days = _leave_day_counts(it, staff_by_id.get(it.get("staff_id")))
        ws.cell(row=r_idx, column=2, value=LEAVE_TYPE_LABELS.get(it.get("leave_type"), it.get("leave_type")))
        ws.cell(row=r_idx, column=3, value=it.get("start_date"))
        ws.cell(row=r_idx, column=4, value=it.get("end_date"))
        ws.cell(row=r_idx, column=5, value=chargeable_days)
        ws.cell(row=r_idx, column=6, value=total_days)
        ws.cell(row=r_idx, column=7, value=LEAVE_STATUS_LABELS.get(it.get("status"), it.get("status")))
        ws.cell(row=r_idx, column=8, value=(it.get("reason") or "")[:200])
        ws.cell(row=r_idx, column=9, value=(it.get("decision_note") or "")[:200])
    for col_idx in range(1, len(headers) + 1):
        ws.column_dimensions[chr(64 + col_idx)].width = 18
    resp = _xlsx_stream(wb)
    resp.headers["Content-Disposition"] = f'attachment; filename="izinler_{start}_{end}.xlsx"'
    return resp


@router.get("/hr/overtime/export/xlsx", dependencies=[Depends(require_feature("hr", "shift"))])
async def export_overtime_xlsx(
    year: int = Query(..., ge=2020, le=2100),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Mesai geçmişi Excel — yıl bazlı."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    items = (
        await db.overtime_requests.find(
            {
                "tenant_id": current_user.tenant_id,
                "work_date": {"$gte": f"{year}-01-01", "$lte": f"{year}-12-31"},
            },
            {"_id": 0},
        )
        .sort("work_date", -1)
        .to_list(None)  # report totals/exports: every record, no list cap
    )
    wb = Workbook()
    ws = wb.active
    ws.title = f"Mesai {year}"
    headers = ["Personel", "Tarih", "Saat", "Sebep", "Durum", "Onay Notu", "Bordro Hazır"]
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    for col, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=col, value=h)
        c.font = header_font
        c.fill = header_fill
    for r_idx, it in enumerate(items, 2):
        ws.cell(row=r_idx, column=1, value=it.get("staff_name") or it.get("staff_id"))
        ws.cell(row=r_idx, column=2, value=it.get("work_date"))
        ws.cell(row=r_idx, column=3, value=float(it.get("hours") or 0))
        ws.cell(row=r_idx, column=4, value=(it.get("reason") or "")[:200])
        ws.cell(row=r_idx, column=5, value=it.get("status"))
        ws.cell(row=r_idx, column=6, value=(it.get("decision_note") or "")[:200])
        ws.cell(row=r_idx, column=7, value="Evet" if it.get("payroll_ready") else "Hayır")
    for col_idx in range(1, len(headers) + 1):
        ws.column_dimensions[chr(64 + col_idx)].width = 18
    resp = _xlsx_stream(wb)
    resp.headers["Content-Disposition"] = f'attachment; filename="mesai_{year}.xlsx"'
    return resp


# ============================================================================
# Task #265 (İK v2 Lifecycle): eksik 3 modül — Zimmet (staff_equipment) +
# Uyarılar (staff_warnings) + Eğitimler (staff_trainings, sertifikadan ayrı).
#
# Doctrine:
#   - Tüm endpoint'ler tenant-scoped (current_user.tenant_id).
#   - Write yüzeyleri require_op("manage_hr"); read yüzeyleri
#     `_authorize_staff_access` (dept-scope + self-service bypass).
#   - Audit: write işlemleri _audit_event ile (best-effort, mutation bloklamaz).
#   - Atlas 500-koleksiyon limiti: 3 yeni koleksiyon kabul edildi; alternatif
#     `_kind` discriminator yerine ayrı koleksiyon tercihi → index plan basit
#     kalır ve PII/RBAC isolation cleaner.
# ============================================================================

# ---------- Zimmet (Staff Equipment) ----------

EQUIPMENT_ITEM_TYPES = {
    "uniform",
    "card",
    "key",
    "radio",
    "laptop",
    "phone",
    "tablet",
    "tool",
    "vehicle",
    "other",
}
EQUIPMENT_STATUSES = {"assigned", "returned", "lost", "damaged"}
EQUIPMENT_CONDITIONS = {"good", "fair", "poor", "lost", "damaged"}


class EquipmentAssignPayload(BaseModel):
    item_type: str = Field(..., max_length=20)
    item_label: str = Field(..., min_length=1, max_length=200)
    serial_no: str | None = Field(None, max_length=100)
    assigned_at: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    notes: str | None = Field(None, max_length=1000)

    @field_validator("item_type")
    @classmethod
    def _valid_type(cls, v: str) -> str:
        if v not in EQUIPMENT_ITEM_TYPES:
            raise ValueError(f"Geçersiz zimmet tipi. İzinli: {sorted(EQUIPMENT_ITEM_TYPES)}")
        return v


class EquipmentReturnPayload(BaseModel):
    returned_at: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    condition_on_return: str = Field("good", max_length=20)
    notes: str | None = Field(None, max_length=1000)

    @field_validator("condition_on_return")
    @classmethod
    def _valid_condition(cls, v: str) -> str:
        if v not in EQUIPMENT_CONDITIONS:
            raise ValueError(f"Geçersiz iade durumu. İzinli: {sorted(EQUIPMENT_CONDITIONS)}")
        return v


@router.post("/hr/staff/{staff_id}/equipment")
async def assign_equipment(
    staff_id: str,
    payload: EquipmentAssignPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Personele zimmet ata (üniforma/kart/anahtar/telsiz vb)."""
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    now_iso = datetime.now(UTC).isoformat()
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": staff_id,
        "staff_name": staff.get("name"),
        "item_type": payload.item_type,
        "item_label": payload.item_label,
        "serial_no": payload.serial_no,
        "assigned_at": payload.assigned_at or _today_local().isoformat(),
        "returned_at": None,
        "condition_on_return": None,
        "status": "assigned",
        "notes": payload.notes,
        "assigned_by": getattr(current_user, "id", None),
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    await db.staff_equipment.insert_one(item)
    item.pop("_id", None)
    await _audit(
        current_user,
        action="equipment.assign",
        entity_type="staff_equipment",
        entity_id=item["id"],
        details={"staff_id": staff_id, "item_type": payload.item_type, "item_label": payload.item_label},
    )
    return {"success": True, "equipment": item}


@router.get("/hr/staff/{staff_id}/equipment")
async def list_staff_equipment(
    staff_id: str,
    status: str | None = Query(None, max_length=20),
    page: int = Query(1, ge=1),
    limit: int = Query(25, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    """Personelin zimmet listesi — RBAC: dept scope + self bypass."""
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    _authorize_staff_access(staff, current_user)
    q: dict[str, Any] = {"tenant_id": current_user.tenant_id, "staff_id": staff_id}
    if status:
        if status not in EQUIPMENT_STATUSES:
            raise HTTPException(status_code=400, detail=f"Geçersiz durum. İzinli: {sorted(EQUIPMENT_STATUSES)}")
        q["status"] = status
    total = await db.staff_equipment.count_documents(q)
    skip = (page - 1) * limit
    items = await db.staff_equipment.find(q, {"_id": 0}).sort("assigned_at", -1).skip(skip).limit(limit).to_list(limit)
    base_q = {"tenant_id": current_user.tenant_id, "staff_id": staff_id}
    active = await db.staff_equipment.count_documents({**base_q, "status": "assigned"})
    returned = await db.staff_equipment.count_documents({**base_q, "status": "returned"})
    lost = await db.staff_equipment.count_documents({**base_q, "status": {"$in": ["lost", "damaged"]}})
    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": max(1, -(-total // limit)),
        "active": active,
        "returned": returned,
        "lost_or_damaged": lost,
    }


@router.post("/hr/equipment/{equipment_id}/return")
async def return_equipment(
    equipment_id: str,
    payload: EquipmentReturnPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Zimmeti iade al — status: assigned → returned (veya lost/damaged)."""
    eq = await db.staff_equipment.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": equipment_id,
        }
    )
    if not eq:
        raise HTTPException(status_code=404, detail="Zimmet kaydı bulunamadı")
    if eq.get("status") != "assigned":
        raise HTTPException(status_code=409, detail=f"Bu zimmet zaten {eq.get('status')} durumunda")
    cond = payload.condition_on_return
    new_status = "lost" if cond == "lost" else ("damaged" if cond == "damaged" else "returned")
    update = {
        "status": new_status,
        "returned_at": payload.returned_at or _today_local().isoformat(),
        "condition_on_return": cond,
        "notes": (eq.get("notes") or "") + (f"\n[iade] {payload.notes}" if payload.notes else ""),
        "returned_by": getattr(current_user, "id", None),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    await db.staff_equipment.update_one({"tenant_id": current_user.tenant_id, "id": equipment_id}, {"$set": update})
    await _audit(
        current_user,
        action="equipment.return",
        entity_type="staff_equipment",
        entity_id=equipment_id,
        before={"status": "assigned"},
        after={"status": new_status},
        details={"condition": cond},
    )
    return {"success": True, "status": new_status}


@router.delete("/hr/equipment/{equipment_id}")
async def delete_equipment(
    equipment_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Zimmet kaydı sil (yanlış giriş düzeltme)."""
    res = await db.staff_equipment.delete_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": equipment_id,
        }
    )
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Zimmet kaydı bulunamadı")
    await _audit(
        current_user,
        action="equipment.delete",
        entity_type="staff_equipment",
        entity_id=equipment_id,
        details=f"Zimmet kaydı silindi: {equipment_id}",
        severity="warning",
    )
    return {"success": True}


@router.get("/hr/equipment/outstanding")
async def list_outstanding_equipment(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Tüm tenant için iade alınmamış zimmet listesi (offboarding kontrolü)."""
    items = (
        await db.staff_equipment.find(
            {
                "tenant_id": current_user.tenant_id,
                "status": "assigned",
            },
            {"_id": 0},
        )
        .sort("assigned_at", -1)
        .to_list(2000)
    )
    return {"items": items, "total": len(items)}


# ---------- Uyarılar (Staff Warnings) ----------

WARNING_TYPES = {"verbal", "written", "final"}
WARNING_SEVERITIES = {"low", "medium", "high"}


class WarningPayload(BaseModel):
    warning_type: str = Field(..., max_length=20)
    severity: str = Field("medium", max_length=10)
    reason: str = Field(..., min_length=3, max_length=2000)
    related_performance_id: str | None = Field(None, max_length=100)
    issued_at: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")

    @field_validator("warning_type")
    @classmethod
    def _valid_type(cls, v: str) -> str:
        if v not in WARNING_TYPES:
            raise ValueError(f"Geçersiz uyarı tipi. İzinli: {sorted(WARNING_TYPES)}")
        return v

    @field_validator("severity")
    @classmethod
    def _valid_severity(cls, v: str) -> str:
        if v not in WARNING_SEVERITIES:
            raise ValueError(f"Geçersiz şiddet. İzinli: {sorted(WARNING_SEVERITIES)}")
        return v


@router.post("/hr/staff/{staff_id}/warnings")
async def add_warning(
    staff_id: str,
    payload: WarningPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Personele uyarı düş (sözlü/yazılı/son ihtar — İş K. m.25/II referansı)."""
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    now_iso = datetime.now(UTC).isoformat()
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": staff_id,
        "staff_name": staff.get("name"),
        "warning_type": payload.warning_type,
        "severity": payload.severity,
        "reason": payload.reason,
        "related_performance_id": payload.related_performance_id,
        "issued_at": payload.issued_at or _today_local().isoformat(),
        "issued_by": getattr(current_user, "id", None),
        "acknowledged_at": None,
        "acknowledged_by": None,
        "created_at": now_iso,
    }
    await db.staff_warnings.insert_one(item)
    item.pop("_id", None)
    # Audit severity: written/final → warning; verbal → info.
    audit_sev = "warning" if payload.warning_type in ("written", "final") else "info"
    await _audit(
        current_user,
        action="warning.issue",
        entity_type="staff_warnings",
        entity_id=item["id"],
        details={"staff_id": staff_id, "warning_type": payload.warning_type, "severity": payload.severity},
        severity=audit_sev,
    )
    return {"success": True, "warning": item}


@router.get("/hr/staff/{staff_id}/warnings")
async def list_staff_warnings(
    staff_id: str,
    page: int = Query(1, ge=1),
    limit: int = Query(25, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    """Personel uyarı geçmişi — RBAC: dept scope + self bypass (kendi sicilini görür)."""
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    _authorize_staff_access(staff, current_user)
    q = {"tenant_id": current_user.tenant_id, "staff_id": staff_id}
    total = await db.staff_warnings.count_documents(q)
    skip = (page - 1) * limit
    items = await db.staff_warnings.find(q, {"_id": 0}).sort("issued_at", -1).skip(skip).limit(limit).to_list(limit)
    # by_type reflects full dataset counts
    verbal = await db.staff_warnings.count_documents({**q, "warning_type": "verbal"})
    written = await db.staff_warnings.count_documents({**q, "warning_type": "written"})
    final = await db.staff_warnings.count_documents({**q, "warning_type": "final"})
    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": max(1, -(-total // limit)),
        "by_type": {"verbal": verbal, "written": written, "final": final},
    }


@router.post("/hr/warnings/{warning_id}/acknowledge")
async def acknowledge_warning(
    warning_id: str,
    current_user: User = Depends(get_current_user),
):
    """Uyarıyı 'okudum' olarak işaretle (personel self-service)."""
    warn = await db.staff_warnings.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": warning_id,
        }
    )
    if not warn:
        raise HTTPException(status_code=404, detail="Uyarı bulunamadı")
    # Self-service: yalnız uyarı sahibi personel veya manage_hr olan kullanıcı
    # ack edebilir. Dept-scope view_hr ack'i kapalı — disiplin sicilinin
    # tebliğ statüsü kritik (İş K. m.25/II tebellüğ kanıtı).
    staff = await _verify_staff_in_tenant(warn.get("staff_id"), current_user.tenant_id)
    _authorize_staff_access(staff, current_user, require_manage=True)
    if warn.get("acknowledged_at"):
        return {"success": True, "already_acknowledged": True, "acknowledged_at": warn["acknowledged_at"]}
    now_iso = datetime.now(UTC).isoformat()
    await db.staff_warnings.update_one(
        {"tenant_id": current_user.tenant_id, "id": warning_id},
        {
            "$set": {
                "acknowledged_at": now_iso,
                "acknowledged_by": getattr(current_user, "id", None),
            }
        },
    )
    await _audit(
        current_user,
        action="warning.acknowledge",
        entity_type="staff_warnings",
        entity_id=warning_id,
        details=f"Uyarı tebellüğ edildi: {warning_id}",
    )
    return {"success": True, "acknowledged_at": now_iso}


@router.get("/hr/warnings/active")
async def list_active_warnings(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """Aktif (yazılı/son ihtar) uyarılar — staff list rozetleri için kullanılır.
    Sözlü uyarılar bilgi amaçlıdır, listeye dahil edilmez."""
    items = await db.staff_warnings.find(
        {
            "tenant_id": current_user.tenant_id,
            "warning_type": {"$in": ["written", "final"]},
        },
        {"_id": 0, "staff_id": 1, "warning_type": 1, "issued_at": 1},
    ).to_list(2000)
    return {"items": items, "total": len(items)}


@router.delete("/hr/warnings/{warning_id}")
async def delete_warning(
    warning_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Uyarı sil (yanlış kayıt düzeltme — audit warning)."""
    warn = await db.staff_warnings.find_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": warning_id,
        }
    )
    if not warn:
        raise HTTPException(status_code=404, detail="Uyarı bulunamadı")
    await db.staff_warnings.delete_one({"tenant_id": current_user.tenant_id, "id": warning_id})
    await _audit(
        current_user,
        action="warning.delete",
        entity_type="staff_warnings",
        entity_id=warning_id,
        details=f"Uyarı silindi: {warn.get('warning_type', 'unknown')}",
        severity="warning",
        before={"warning_type": warn.get("warning_type"), "reason": warn.get("reason", "")[:100]},
    )
    return {"success": True}


# ---------- Eğitimler (Staff Trainings — sertifikadan ayrı) ----------
#
# `staff_certifications` kalıcı belge (diploma, lisans, MEB sertifikası).
# `staff_trainings` operasyonel zorunlu eğitim takvimi (hijyen tazeleme,
# iş güvenliği yıllık, oryantasyon vb). Ayrı koleksiyon — compliance
# raporlama (`/hr/trainings/expiring`) sertifika raporundan bağımsız çıkar.

TRAINING_TYPES = {
    "hygiene",
    "safety",
    "orientation",
    "technical",
    "language",
    "leadership",
    "compliance",
    "other",
}


class TrainingPayload(BaseModel):
    training_type: str = Field(..., max_length=20)
    title: str = Field(..., min_length=1, max_length=200)
    provider: str | None = Field(None, max_length=200)
    completed_at: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    valid_until: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    hours: float | None = Field(None, ge=0, le=1000)
    score: float | None = Field(None, ge=0, le=100)
    notes: str | None = Field(None, max_length=1000)

    @field_validator("training_type")
    @classmethod
    def _valid_type(cls, v: str) -> str:
        if v not in TRAINING_TYPES:
            raise ValueError(f"Geçersiz eğitim tipi. İzinli: {sorted(TRAINING_TYPES)}")
        return v


@router.post("/hr/staff/{staff_id}/trainings")
async def add_training(
    staff_id: str,
    payload: TrainingPayload,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Personel eğitim kaydı (hijyen, iş güvenliği, oryantasyon vb)."""
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    if payload.valid_until and payload.valid_until < payload.completed_at:
        raise HTTPException(status_code=400, detail="Geçerlilik tarihi tamamlanma tarihinden önce olamaz")
    item = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "staff_id": staff_id,
        "staff_name": staff.get("name"),
        "training_type": payload.training_type,
        "title": payload.title,
        "provider": payload.provider,
        "completed_at": payload.completed_at,
        "valid_until": payload.valid_until,
        "hours": payload.hours,
        "score": payload.score,
        "notes": payload.notes,
        "recorded_by": getattr(current_user, "id", None),
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.staff_trainings.insert_one(item)
    item.pop("_id", None)
    await _audit(
        current_user,
        action="training.add",
        entity_type="staff_trainings",
        entity_id=item["id"],
        details={"staff_id": staff_id, "training_type": payload.training_type, "title": payload.title},
    )
    return {"success": True, "training": item}


@router.get("/hr/staff/{staff_id}/trainings")
async def list_staff_trainings(
    staff_id: str,
    page: int = Query(1, ge=1),
    limit: int = Query(25, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    """Personel eğitim geçmişi + bitmek üzere olan eğitim sayısı."""
    staff = await _verify_staff_in_tenant(staff_id, current_user.tenant_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Personel bulunamadı")
    _authorize_staff_access(staff, current_user)
    q = {"tenant_id": current_user.tenant_id, "staff_id": staff_id}
    total = await db.staff_trainings.count_documents(q)
    skip = (page - 1) * limit
    items = await db.staff_trainings.find(q, {"_id": 0}).sort("completed_at", -1).skip(skip).limit(limit).to_list(limit)
    today = _today_local().isoformat()
    # valid/expired counts reflect full dataset, not just current page
    expired_total = await db.staff_trainings.count_documents({**q, "valid_until": {"$lt": today, "$exists": True}})
    valid_total = total - expired_total
    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": max(1, -(-total // limit)),
        "valid": valid_total,
        "expired": expired_total,
    }


@router.delete("/hr/trainings/{training_id}")
async def delete_training(
    training_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_hr")),
):
    """Eğitim kaydı sil."""
    res = await db.staff_trainings.delete_one(
        {
            "tenant_id": current_user.tenant_id,
            "id": training_id,
        }
    )
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Eğitim kaydı bulunamadı")
    await _audit(
        current_user,
        action="training.delete",
        entity_type="staff_trainings",
        entity_id=training_id,
        details=f"Eğitim kaydı silindi: {training_id}",
        severity="warning",
    )
    return {"success": True}


@router.get("/hr/trainings/expiring")
async def list_expiring_trainings(
    days_ahead: int = Query(60, ge=1, le=365),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_hr")),
):
    """N gün içinde tazelenmesi gereken eğitimler (compliance dashboard)."""
    today = _today_local()
    end = (today + timedelta(days=days_ahead)).isoformat()
    items = (
        await db.staff_trainings.find(
            {
                "tenant_id": current_user.tenant_id,
                "valid_until": {"$gte": today.isoformat(), "$lte": end},
            },
            {"_id": 0},
        )
        .sort("valid_until", 1)
        .to_list(1000)
    )
    return {"items": items, "total": len(items), "window_days": days_ahead}
