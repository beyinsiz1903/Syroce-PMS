"""
users

Auto-split sub-router (shared imports/classes inlined).
"""

"""
Admin / Operations Domain Router
Extracted from legacy_routes.py — Phase B Domain Separation
"""
import logging

from fastapi import APIRouter, Depends, HTTPException, status

from core.database import db
from core.helpers import (
    require_super_admin_guard,
)
from core.security import (
    _is_super_admin,
    get_current_user,
)

try:
    from cache_manager import cache as _cache_mgr
    from cache_manager import cached as _cm_cached
except ImportError:
    _cache_mgr = None  # type: ignore

    def _cm_cached(ttl=300, key_prefix=""):
        def decorator(func):
            return func

        return decorator


def _invalidate_admin_tenants_cache(tenant_id: str | None) -> None:
    """v95.3 — admin/tenants list cache'i temizle. Super-admin tenant_id ile
    set edilir; bu fonksiyon güvenli (hata fırlatmaz)."""
    if not _cache_mgr or not tenant_id:
        return
    try:
        _cache_mgr.invalidate_tenant_cache(tenant_id, "admin_tenants_list")
    except Exception:
        pass


require_super_admin = require_super_admin_guard()
from models.enums import ROLE_PERMISSIONS, Permission, UserRole
from models.schemas import UpdateUserRoleRequest, User


def _has_permission(role: UserRole | str, perm: Permission) -> bool:
    """Lightweight helper: ROLE_PERMISSIONS lookup."""
    role_key = role if isinstance(role, UserRole) else UserRole(role) if role in {r.value for r in UserRole} else None
    if role_key is None:
        return False
    perms = ROLE_PERMISSIONS.get(role_key, [])
    perm_value = perm.value if isinstance(perm, Permission) else perm
    return any((p.value if isinstance(p, Permission) else p) == perm_value for p in perms)


from security.encrypted_lookup import (
    decrypt_user_doc,
)

logger = logging.getLogger(__name__)


def _svc_enc():
    try:
        from security.field_encryption import get_field_encryption_service

        return get_field_encryption_service()
    except Exception:
        return None


ROLES_BY_TIER = {
    "mini": ["admin", "front_desk", "housekeeping"],
    "basic": ["admin", "front_desk", "housekeeping"],
    "professional": ["admin", "front_desk", "housekeeping", "manager", "revenue", "night_audit", "finance", "procurement"],
    "enterprise": ["admin", "front_desk", "housekeeping", "manager", "revenue", "night_audit", "gm", "finance", "procurement", "supervisor", "sales"],
}


def is_role_allowed_for_tier(role: str, tier: str) -> bool:
    allowed = ROLES_BY_TIER.get(tier, ROLES_BY_TIER["basic"])
    return role in allowed


from core.audit import log_audit_event  # Task #28
from domains.admin.schemas import (  # noqa: E402
    UpdateGrantedPermissionsRequest,
)

# ============= CHANNEL MANAGER & RMS =============


# ============= MOBILE APP ENDPOINTS (STAFF & GUEST) =============


# ── Task #28: Kullanıcı bazlı operasyon izinleri ──────────────────────
#
# Rol-bazlı RBAC dışında bazı operasyonlar (şu an yalnız acil mesaj
# gönderme) tek tek kullanıcılara verilip alınabilsin diye User modelinde
# `granted_permissions: list[str]` alanı tutuluyor. Endpoint'ler ADMIN ve
# SUPER_ADMIN'e açık. ADMIN sadece kendi tenant'ı içindeki kullanıcılara
# yazabilir; SUPER_ADMIN her tenant'a yazabilir.

# Whitelist: kötü niyetli/yanlış izin atamalarını önlemek için kabul
# edilen izinler dar tutulur.
GRANTABLE_PERMISSIONS: set[str] = {"send_urgent_message"}


def _require_admin_for_target_user(
    current_user: User,
    target_tenant_id: str | None,
):
    """ADMIN ve SUPER_ADMIN'e izin ver; ADMIN'in başka tenant'a yazmasını
    engelle. Diğer roller 403 alır."""
    if _is_super_admin(current_user):
        return
    role_value = getattr(current_user.role, "value", str(current_user.role))
    if role_value != UserRole.ADMIN.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Yalnızca yöneticiler kullanıcı izinlerini düzenleyebilir.",
        )
    # ADMIN'in tenant_id'si target ile eşleşmeli.
    if not current_user.tenant_id or current_user.tenant_id != target_tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )


# ── Task #32: Web push gönderim metrikleri ────────────────────────────


# ============= ADMIN TENANT INFO & TEAM MANAGEMENT =============


# ============= BILLING HISTORY & PLAN MANAGEMENT =============


# ============= HOTEL TEAM MANAGEMENT ENDPOINTS =============


# ============= DEMO ENVIRONMENT ENDPOINTS =============


# 6. GET /api/sales/follow-ups - Follow-up reminders


# ============================================================================
# COMPREHENSIVE FINANCE MODULE - CASH FLOW & RISK MANAGEMENT
# ============================================================================

# ============================================================================
# DELAYED TASKS MONITORING & PUSH NOTIFICATIONS
# ============================================================================

# MOVED: /tasks/delayed endpoint moved earlier to avoid path conflict with /tasks/{task_id}


# ============================================================================
# SYSTEM MONITORING & PERFORMANCE - APM INTEGRATED
# ============================================================================


# api_metrics is now provided by apm_store from apm_middleware.py
# Backward compat: alias api_metrics to apm_store.requests
try:
    from apm_middleware import apm_store as _apm_store_ref

    api_metrics = _apm_store_ref.requests
except ImportError:
    from collections import deque

    api_metrics = deque(maxlen=1000)

# Legacy APIMetricsMiddleware replaced by APMMiddleware in apm_middleware.py

# 1. SYSTEM PERFORMANCE MONITORING


# 1b. APM DETAILED ENDPOINT STATS


# 1c. RATE LIMIT STATUS


# 1d. DATABASE OPTIMIZATION STATUS


# 1e. RECENT ERRORS


# 2. LOG VIEWER


# 3. NETWORK PING TEST


# 4. ENDPOINT HEALTH CHECK


# ============================================================================
# OPERA CLOUD PARITY FEATURES - CRITICAL ENTERPRISE FUNCTIONALITY
# ============================================================================

# Import night audit models

# ============= 1. NIGHT AUDIT MODULE (ENTERPRISE GRADE) =============

# ============= 2. CASHIERING & CITY LEDGER MODULE =============

# ============= 3. QUEUE ROOMS MODULE (EARLY ARRIVAL MANAGEMENT) =============

# ============= AUDIT TRAIL LOGGING (AUTO-TRACKING) =============


# ──────────────────────────────────────────────────────────────────────────────
# v95.4 — Maintenance: Oda statüsü ↔ rezervasyon defteri sync
# UctanUcaTest 2026-05-02: dashboard "OCCUPANCY-DRIFT" uyarısı için kalıcı
# çözüm. KPI zaten booking ledger'ı kaynak alıyor, bu endpoint rooms.status
# tarafındaki tortu veriyi (eski non-atomic flow'lardan kalan) düzeltir.
# ──────────────────────────────────────────────────────────────────────────────

router = APIRouter(prefix="/api", tags=["Admin / Operations"])


# ── GET /admin/users ──
@router.get("/admin/users")
async def list_all_users(email_filter: str | None = None, role_filter: str | None = None, tenant_id_filter: str | None = None, current_user: User = Depends(require_super_admin)):
    """List all users in the system (SUPER ADMIN only)"""

    from security.query_safety import safe_search_term

    query = {}
    if email_filter:
        s = safe_search_term(email_filter)
        if s:
            svc = _svc_enc()
            if svc:
                email_hash = svc.compute_search_hash(email_filter)
                query["$or"] = [
                    {"_hash_email": email_hash},
                    {"email": {"$regex": s, "$options": "i"}},
                ]
            else:
                query["email"] = {"$regex": s, "$options": "i"}
        else:
            # email_filter explicitly provided but blank/whitespace → return empty (no drift).
            # Use regex-impossible sentinel `a^` (literal 'a' followed by start-anchor never matches)
            query["email"] = {"$regex": "a^"}
    if role_filter:
        query["role"] = role_filter
    if tenant_id_filter:
        query["tenant_id"] = tenant_id_filter

    users_raw = await db.users.find(query, {"_id": 0, "hashed_password": 0, "password_hash": 0}).to_list(100)
    users = [decrypt_user_doc(u) for u in users_raw]

    return {"users": users, "count": len(users)}


# ── PATCH /admin/users/{user_id}/role ──
@router.patch("/admin/users/{user_id}/role")
async def update_user_role(user_id: str, payload: UpdateUserRoleRequest, current_user: User = Depends(require_super_admin)):
    """Update user role (SUPER ADMIN only)

    Allows super admin to change any user's role including making other super admins.
    """

    # Validate role
    valid_roles = [role.value for role in UserRole]
    if payload.role not in valid_roles:
        raise HTTPException(status_code=400, detail=f"Invalid role. Valid roles: {', '.join(valid_roles)}")

    # Find user
    target_user = await db.users.find_one({"id": user_id})
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")

    # Update role
    result = await db.users.update_one({"id": user_id}, {"$set": {"role": payload.role}})

    if result.modified_count == 0:
        raise HTTPException(status_code=400, detail="Role could not be updated")

    return {
        "success": True,
        "message": f"User role updated successfully: {payload.role}",
        "user_id": user_id,
        "user_email": target_user.get("email"),
        "old_role": target_user.get("role"),
        "new_role": payload.role,
    }


# ── GET /admin/tenant-users ──
@router.get("/admin/tenant-users")
async def list_tenant_users(
    tenant_id: str | None = None,
    current_user: User = Depends(get_current_user),
):
    """ADMIN/SUPER_ADMIN için tenant kullanıcı listesi.

    - ADMIN: kendi tenant'ındaki kullanıcılar (tenant_id parametresi yok
      sayılır).
    - SUPER_ADMIN: `tenant_id` query parametresi zorunlu.

    UrgentPermissionAdminPage gibi izin yönetim ekranlarının kullandığı
    hafif endpoint — tek tek `granted_permissions` da döner.
    """
    if _is_super_admin(current_user):
        # SUPER_ADMIN: tenant_id verilmezse kendi tenant'ı default.
        target_tenant = tenant_id or current_user.tenant_id
    else:
        role_value = getattr(current_user.role, "value", str(current_user.role))
        if role_value != UserRole.ADMIN.value:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Yalnızca yöneticiler kullanıcı listesini görebilir.",
            )
        if not current_user.tenant_id:
            raise HTTPException(status_code=400, detail="Tenant tanımsız.")
        target_tenant = current_user.tenant_id

    cursor = db.users.find({"tenant_id": target_tenant})
    items: list[dict] = []
    async for u in cursor:
        # KVKK strict mode: email/name/username DB'de aes256gcm:/SYR1: olarak
        # şifreli tutuluyor. Frontend'e ciphertext sızdırmamak için
        # decrypt_user_doc ile plaintext'e çeviriyoruz (admin RBAC zaten
        # endpoint'te uygulanıyor; aynı helper /admin/users ve
        # /admin/hotel/* listelerinde de kullanılıyor).
        decoded = decrypt_user_doc(u)
        items.append(
            {
                "id": decoded.get("id") or u.get("id"),
                "email": decoded.get("email"),
                "name": decoded.get("name"),
                "username": decoded.get("username"),
                "role": decoded.get("role") or u.get("role"),
                "tenant_id": decoded.get("tenant_id") or u.get("tenant_id"),
                "granted_permissions": (decoded.get("granted_permissions") or u.get("granted_permissions") or []),
                "module_scopes": decoded.get("module_scopes"),
                "page_access": decoded.get("page_access", {}),
                "guest_data_visibility": decoded.get("guest_data_visibility", {}),
                "access_revision": decoded.get("access_revision", 0),
            }
        )
    items.sort(key=lambda x: (x.get("name") or x.get("email") or "").lower())
    return {
        "tenant_id": target_tenant,
        "users": items,
        "grantable": sorted(GRANTABLE_PERMISSIONS),
    }


# ── GET /admin/users/{user_id}/granted-permissions ──
@router.get("/admin/users/{user_id}/granted-permissions")
async def get_user_granted_permissions(
    user_id: str,
    current_user: User = Depends(get_current_user),
):
    """Kullanıcıya tek tek verilmiş operasyon izinlerini döner.

    Yetki: ADMIN (kendi tenant'ı), SUPER_ADMIN (her tenant).
    """
    target_user = await db.users.find_one({"id": user_id})
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
    _require_admin_for_target_user(current_user, target_user.get("tenant_id"))
    raw = target_user.get("granted_permissions") or []
    # Whitelist gerçekten uygulanır: legacy/unknown permission değerleri
    # frontend'e sızdırılmaz. Aksi halde UI toggle'ı bu değerleri payload'a
    # taşır ve PATCH whitelist kontrolü 400 verir → admin için fiili kilit.
    perms = [p for p in raw if isinstance(p, str) and p in GRANTABLE_PERMISSIONS]
    return {
        "user_id": user_id,
        "permissions": perms,
        "grantable": sorted(GRANTABLE_PERMISSIONS),
    }


# ── PATCH /admin/users/{user_id}/granted-permissions ──
@router.patch("/admin/users/{user_id}/granted-permissions")
async def update_user_granted_permissions(
    user_id: str,
    payload: UpdateGrantedPermissionsRequest,
    current_user: User = Depends(get_current_user),
):
    """Kullanıcının operasyon-seviyesi izin listesini değiştirir.

    Yetki: ADMIN (kendi tenant'ı), SUPER_ADMIN (her tenant).
    Whitelist dışı bir izin gönderilirse 400 döner; mevcut izinler
    payload ile YERİ DEĞİŞTİRİLİR (idempotent set semantics).
    """
    target_user = await db.users.find_one({"id": user_id})
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
    _require_admin_for_target_user(current_user, target_user.get("tenant_id"))

    # Whitelist + tekilleştirme.
    requested = []
    for p in payload.permissions or []:
        if not isinstance(p, str):
            continue
        if p not in GRANTABLE_PERMISSIONS:
            raise HTTPException(
                status_code=400,
                detail=(f"Permission '{p}' atanabilir izinler arasında değil. İzinler: {sorted(GRANTABLE_PERMISSIONS)}"),
            )
        if p not in requested:
            requested.append(p)

    before = list(target_user.get("granted_permissions") or [])

    await db.users.update_one(
        {"id": user_id},
        {"$set": {"granted_permissions": requested}},
    )

    # Audit: izin değişiklikleri yöneticiler tarafından izlenebilsin diye
    # warning seviyesinde yazılır (Task #27 desenine paralel).
    await log_audit_event(
        tenant_id=target_user.get("tenant_id") or "",
        user_id=current_user.id,
        action="update_user_granted_permissions",
        entity_type="user",
        entity_id=user_id,
        details=(f"{current_user.name} kullanıcı {user_id} izinlerini güncelledi: {before} -> {requested}"),
        before_value={"granted_permissions": before},
        after_value={"granted_permissions": requested},
        severity="warning",
        db=db,
    )

    return {
        "success": True,
        "user_id": user_id,
        "permissions": requested,
    }


# ── GET /admin/web-push/metrics ──
@router.get("/admin/web-push/metrics")
async def get_web_push_metrics(
    days: int = 30,
    tenant_id: str | None = None,
    current_user: User = Depends(get_current_user),
):
    """Web push gönderim sayaçlarının günlük rollup özeti.

    - ADMIN: kendi tenant'ı (tenant_id parametresi yok sayılır).
    - SUPER_ADMIN: `tenant_id` query parametresi zorunlu (cross-tenant).
    Diğer roller 403.

    Sistem-genelinde çalışan otomatik temizlik worker'ının silmesi
    `system_scheduled_pruned` alanında ayrıca döner.
    """
    if _is_super_admin(current_user):
        # SUPER_ADMIN: tenant_id verilmezse kendi tenant'ı default.
        if not tenant_id:
            tenant_id = current_user.tenant_id
        target_tenant = tenant_id
    else:
        role_value = getattr(current_user.role, "value", str(current_user.role))
        if role_value != UserRole.ADMIN.value:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Yalnızca yöneticiler push metriklerini görebilir.",
            )
        if not current_user.tenant_id:
            raise HTTPException(status_code=400, detail="Tenant tanımsız.")
        target_tenant = current_user.tenant_id

    from shared_kernel.web_push_metrics import get_metrics_summary

    summary = await get_metrics_summary(db, tenant_id=target_tenant, days=days)
    return summary


# ============================================================================
# USER PROVISIONING — tek merkezi "Kullanici Ekle" akisi
# ----------------------------------------------------------------------------
# Yeni personele atomik olarak (1) guvenli giris hesabi + (2) ozluk kaydi acar.
# Davet (magic-link, varsayilan) veya gecici sifre (requires_password_change).
# Roller paket-duyarli + UserRole enum ile SUNUCU tarafinda dogrulanir.
#
# Onemli model ayrimi: DEPARTMAN organizasyoneldir (Spa, F&B, Satinalma...),
# ROL ise yetki seviyesidir (enum-gecerli). Bir spa terapisti = departman "Spa"
# + rol "staff". Bu nedenle asagidaki harita yalniz GERCEK, atanabilir enum
# rollerini icerir; super_admin/guest/agency_*/call_center_agent bilincli
# olarak DISARIDADIR (tenant yoneticisi tarafindan acilamaz).
# ============================================================================
from pydantic import BaseModel, EmailStr  # noqa: E402

ASSIGNABLE_ROLES_BY_TIER: dict[str, list[str]] = {
    "basic": ["admin", "staff"],
    "professional": [
        "admin",
        "supervisor",
        "front_desk",
        "housekeeping",
        "finance",
        "procurement",
        "maintenance_technician",
        "waiter",
        "kitchen",
        "spa_staff",
        "hr_manager",
        "night_auditor",
        "staff",
    ],
    "enterprise": [
        "admin",
        "supervisor",
        "front_desk",
        "housekeeping",
        "finance",
        "procurement",
        "sales",
        "maintenance_technician",
        "revenue_manager",
        "waiter",
        "kitchen",
        "spa_staff",
        "hr_manager",
        "night_auditor",
        "staff",
    ],
}

_ROLE_LABELS_TR: dict[str, str] = {
    "admin": "Yonetici",
    "supervisor": "Supervizor",
    "front_desk": "Resepsiyon",
    "housekeeping": "Kat Hizmetleri",
    "finance": "Muhasebe",
    "procurement": "Satinalma",
    "sales": "Satis",
    "maintenance_technician": "Teknisyen",
    "revenue_manager": "Gelir Muduru",
    "waiter": "Garson / Restoran",
    "kitchen": "Mutfak",
    "spa_staff": "Spa",
    "hr_manager": "Insan Kaynaklari",
    "night_auditor": "Gece Denetcisi",
    "staff": "Personel",
}


def _normalize_tier(tier: str | None) -> str:
    t = (tier or "basic").strip().lower()
    if t in ("pro", "professional"):
        return "professional"
    if t in ("ultra", "enterprise"):
        return "enterprise"
    return "basic"


def _assignable_roles_for_tier(tier: str | None) -> list[str]:
    return ASSIGNABLE_ROLES_BY_TIER.get(_normalize_tier(tier), ASSIGNABLE_ROLES_BY_TIER["basic"])


def _can_provision_users(current_user: User) -> bool:
    """Giris hesabi acmak yuksek-yetki islemidir: super_admin + admin.
    (manage_hr salt-ozluk kaydi icin /hr/staff akisini kullanmaya devam eder.)"""
    if _is_super_admin(current_user):
        return True
    role_value = getattr(current_user.role, "value", str(current_user.role))
    return role_value == UserRole.ADMIN.value


def _gen_temp_password(length: int = 14) -> str:
    import secrets as _s

    # Belirsiz karakterler (0/O, 1/l/I) cikarildi — okunur ama yuksek-entropi.
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
    return "".join(_s.choice(alphabet) for _ in range(length))


class ProvisionUserRequest(BaseModel):
    name: str
    email: EmailStr
    role: str
    department: str | None = None
    position: str | None = None
    phone: str | None = None
    mode: str = "invite"  # "invite" | "temp"
    guest_data_visibility: dict[str, str] | None = None


@router.get("/admin/assignable-roles")
async def list_assignable_roles(current_user: User = Depends(get_current_user)):
    """Tenant'in paketine (subscription_tier) gore atanabilir, enum-gecerli
    rollerin tek dogruluk kaynagi. 'Kullanici Ekle' ekrani bunu kullanir."""
    if not _can_provision_users(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Yetkiniz yok.")
    if not current_user.tenant_id:
        raise HTTPException(status_code=400, detail="Tenant tanimsiz.")
    tenant = await db.tenants.find_one({"id": current_user.tenant_id}, {"_id": 0, "subscription_tier": 1})
    tier = _normalize_tier((tenant or {}).get("subscription_tier"))
    roles = [{"value": r, "label": _ROLE_LABELS_TR.get(r, r)} for r in _assignable_roles_for_tier(tier)]
    return {"tier": tier, "roles": roles}


@router.post("/admin/users")
async def provision_user(
    payload: ProvisionUserRequest,
    current_user: User = Depends(get_current_user),
):
    """Tek merkezi, atomik kullanici olusturma.

    - Yetki: super_admin veya admin (yalniz kendi tenant'i).
    - Atomik: users + staff_members tek transaction'da yazilir (fail-closed).
    - mode='invite': giris sifresiz olusur; davet (magic-link) e-postasi gider.
    - mode='temp': gecici sifre uretilir, requires_password_change=True; sifre
      yanit govdesinde BIR KEZ doner (asla loglanmaz).
    """
    import secrets as _secrets
    import uuid as _uuid
    from datetime import UTC, datetime, timedelta

    from pymongo.errors import DuplicateKeyError

    from core.email import _frontend_base_url, send_email
    from core.security import hash_password
    from security.encrypted_lookup import build_user_email_query, encrypt_user_doc
    from security.guest_data_visibility import normalize_guest_data_visibility

    if not _can_provision_users(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Yalnizca yoneticiler kullanici olusturabilir.",
        )
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(status_code=400, detail="Tenant tanimsiz.")

    name = (payload.name or "").strip()
    email = (payload.email or "").strip().lower()
    role = (payload.role or "").strip()
    mode = (payload.mode or "invite").strip().lower()
    if not name:
        raise HTTPException(status_code=400, detail="Ad Soyad zorunludur.")
    if mode not in ("invite", "temp"):
        raise HTTPException(status_code=400, detail="Gecersiz yontem.")
    try:
        guest_data_visibility = normalize_guest_data_visibility(payload.guest_data_visibility)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Rol dogrulama: hem enum-gecerli hem de tenant paketine uygun olmali.
    if role not in {r.value for r in UserRole}:
        raise HTTPException(status_code=400, detail="Gecersiz rol.")
    tenant = await db.tenants.find_one({"id": tenant_id}, {"_id": 0, "subscription_tier": 1})
    tier = _normalize_tier((tenant or {}).get("subscription_tier"))
    if role not in _assignable_roles_for_tier(tier):
        raise HTTPException(status_code=400, detail=f"'{role}' rolu mevcut paketinizde atanamaz.")

    # Tekillik: ayni e-posta ile kullanici varsa reddet (yetkilendirilmis
    # admin islemi — enumeration riski yok).
    existing = await db.users.find_one(build_user_email_query(email))
    if existing:
        raise HTTPException(status_code=400, detail="Bu e-posta ile bir kullanici zaten var.")

    user_id = str(_uuid.uuid4())
    now_iso = datetime.now(UTC).isoformat()

    if mode == "temp":
        temp_password = _gen_temp_password()
        hashed = hash_password(temp_password)
        requires_change = True
    else:
        temp_password = None
        # Giris yapilamayan rastgele hash — sifre yalniz davet linkiyle belirlenir.
        hashed = hash_password(_secrets.token_urlsafe(32))
        requires_change = False

    user_doc = {
        "id": user_id,
        "user_id": user_id,
        "tenant_id": tenant_id,
        "email": email,
        "username": (email.split("@", 1)[0] or name).lower(),
        "name": name,
        "role": role,
        "phone": payload.phone,
        "is_active": True,
        "email_verified": False,
        "granted_permissions": [],
        "guest_data_visibility": guest_data_visibility,
        "requires_password_change": requires_change,
        "hashed_password": hashed,
        "created_at": now_iso,
        "created_by": current_user.id,
    }
    user_doc = encrypt_user_doc(user_doc)

    staff_doc = {
        "id": str(_uuid.uuid4()),
        "tenant_id": tenant_id,
        "user_id": user_id,
        "name": name,
        "email": email,
        "phone": payload.phone,
        "department": payload.department,
        "position": payload.position,
        "employment_type": "full_time",
        "annual_leave_entitlement": 14,
        "performance_score": 0.0,
        "active": True,
        "created_at": now_iso,
    }

    # Atomik: ikisi de yazilir ya da hicbiri (fail-closed). Tek bir orphan
    # giris hesabi birakmamak kritik. E-posta tekilligi DB-zirhi (unique
    # `uniq_users_hash_email`) yaris durumunda (eszamanli ayni-email istegi)
    # ikinciyi DuplicateKeyError ile reddeder; transaction abort olur ->
    # orphan kalmaz. Bunu 500 DEGIL, tertemiz 400'e ceviriyoruz.
    async def _provision_txn(session):
        await db.users.insert_one(user_doc, session=session)
        await db.staff_members.insert_one(staff_doc, session=session)

    try:
        async with await db.client.start_session() as session:
            # with_transaction, TransientTransactionError etiketli hatalarda
            # (ornegin WriteConflict / code 112 — eszamanli yazimlarda gorulur)
            # ve UnknownTransactionCommitResult'ta transaction'i OTOMATIK yeniden
            # dener (MongoDB'nin onerilen kalibi). Boylece gecici write-conflict
            # 500 yerine sessizce tekrarlanip basarir. DuplicateKeyError (E11000)
            # bu etiketi TASIMAZ -> yeniden denenmez, aninda yukari cikip 400'e
            # maplenir; gercek mukerrer asla sonsuz dongu yapmaz.
            await session.with_transaction(_provision_txn)
    except DuplicateKeyError:
        raise HTTPException(status_code=400, detail="Bu e-posta ile bir kullanici zaten var.")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("provision_user atomic write failed tenant=%s: %s", tenant_id, e)
        raise HTTPException(status_code=500, detail="Kullanici olusturulamadi.")

    # --- Davet e-postasi / token (transaction disinda, best-effort) ---
    email_sent = None
    if mode == "invite":
        try:
            token = _secrets.token_urlsafe(32)
            await db.password_reset_codes.delete_many({"email": email})
            await db.password_reset_codes.insert_one(
                {
                    "email": email,
                    "token": token,
                    "purpose": "invite",
                    "created_at": datetime.now(UTC),
                    "expires_at": datetime.now(UTC) + timedelta(days=7),
                    "used": False,
                }
            )
            link = f"{_frontend_base_url()}/auth/reset-password?token={token}"
            subject = "Syroce PMS — Hesabinizi etkinlestirin"
            html = (
                f"<p>Merhaba {name},</p>"
                f"<p>Syroce PMS hesabiniz olusturuldu. Asagidaki baglantidan sifrenizi "
                f"belirleyerek sisteme giris yapabilirsiniz:</p>"
                f'<p><a href="{link}">Sifremi Belirle</a></p>'
                f"<p>Bu baglanti 7 gun gecerlidir. Bu islemi siz talep etmediyseniz "
                f"yoneticinizle iletisime gecin.</p>"
            )
            res = await send_email(email, subject, html)
            email_sent = bool(res.get("sent"))
        except Exception as e:
            logger.warning("provision_user invite email failed: %s", e)
            email_sent = False

    # Audit (PII/secret YOK — gecici sifre asla yazilmaz).
    try:
        await log_audit_event(
            tenant_id=tenant_id,
            user_id=current_user.id,
            action="admin.user.provision",
            entity_type="user",
            entity_id=user_id,
            details=f"{current_user.name} yeni kullanici olusturdu (rol={role}, yontem={mode})",
            severity="warning",
            db=db,
        )
    except Exception:
        pass

    resp = {
        "success": True,
        "user_id": user_id,
        "mode": mode,
        "role": role,
    }
    if mode == "temp":
        resp["temp_password"] = temp_password  # yalniz bir kez doner
    else:
        resp["email_sent"] = email_sent
    return resp


class UpdateUserAccessRequest(BaseModel):
    module_scopes: list[str]
    page_access: dict[str, bool]
    granted_permissions: list[str]
    revision: int
    reset_to_role: bool = False
    guest_data_visibility: dict[str, str] | None = None


class UpdateTenantUserProfileRequest(BaseModel):
    name: str
    email: EmailStr


@router.patch("/admin/users/{user_id}/profile")
async def update_tenant_user_profile(
    user_id: str,
    payload: UpdateTenantUserProfileRequest,
    current_user: User = Depends(get_current_user),
):
    """Update a non-administrator login identity inside the active hotel.

    E-mail is both PII and the login identifier, so the encrypted value, blind
    lookup hash and linked staff record are changed in one transaction.
    """
    from pymongo.errors import DuplicateKeyError

    from core.security import invalidate_user_doc_cache
    from security.encrypted_lookup import build_user_email_query, encrypt_user_doc

    _require_admin_for_target_user(current_user, current_user.tenant_id)
    if not current_user.tenant_id:
        raise HTTPException(403, "Hotel context required")

    query = {"id": user_id, "tenant_id": current_user.tenant_id}
    target = await db.users.find_one(query)
    if not target:
        raise HTTPException(404, "User not found")
    protected = {"admin", "super_admin", "guest", "agency_admin", "agency_agent"}
    if user_id == current_user.id or target.get("role") in protected or "super_admin" in (target.get("roles") or []):
        raise HTTPException(403, "Yönetici, kendi hesabınız ve portal hesapları bu ekrandan değiştirilemez.")

    name = (payload.name or "").strip()
    email = str(payload.email).strip().lower()
    if not name:
        raise HTTPException(400, "Ad Soyad zorunludur.")

    duplicate_query = build_user_email_query(email)
    duplicate_query["id"] = {"$ne": user_id}
    if await db.users.find_one(duplicate_query):
        raise HTTPException(409, "Bu e-posta başka bir kullanıcı tarafından kullanılıyor.")

    encrypted = encrypt_user_doc({"email": email})
    user_fields = {
        "name": name,
        "email": encrypted["email"],
        "_hash_email": encrypted.get("_hash_email"),
        "_enc_version": encrypted.get("_enc_version", target.get("_enc_version", 1)),
        "_encrypted_at": encrypted.get("_encrypted_at", target.get("_encrypted_at")),
    }
    # Crypto-disabled development installations must not persist null metadata.
    user_fields = {key: value for key, value in user_fields.items() if value is not None}

    async def _update_profile_txn(session):
        result = await db.users.update_one(query, {"$set": user_fields}, session=session)
        if result.matched_count != 1:
            raise HTTPException(404, "User not found")
        await db.staff_members.update_one(
            {"tenant_id": current_user.tenant_id, "user_id": user_id},
            {"$set": {"name": name, "email": email}},
            session=session,
        )

    # Audit the intent before the write so an audit outage cannot leave an
    # unrecorded login-identity mutation behind.
    await log_audit_event(
        tenant_id=current_user.tenant_id,
        user_id=current_user.id,
        action="admin.user.profile_update_requested",
        entity_type="user",
        entity_id=user_id,
        details={"name_changed": name != target.get("name"), "email_changed": True},
        severity="warning",
        db=db,
    )
    try:
        async with await db.client.start_session() as session:
            await session.with_transaction(_update_profile_txn)
    except DuplicateKeyError:
        raise HTTPException(409, "Bu e-posta başka bir kullanıcı tarafından kullanılıyor.")

    invalidate_user_doc_cache(user_id)
    return {"success": True, "user_id": user_id, "name": name, "email": email}


@router.get("/admin/user-access-catalog")
async def user_access_catalog(current_user: User = Depends(get_current_user)):
    _require_admin_for_target_user(current_user, current_user.tenant_id)
    from modules.pms_core.user_access_policy import CATALOG, DELEGABLE_PERMISSIONS, role_access_matrix
    from security.guest_data_visibility import guest_data_visibility_catalog

    return {
        **CATALOG,
        "permissions": sorted(DELEGABLE_PERMISSIONS),
        "roles": role_access_matrix(),
        "guest_data_visibility": guest_data_visibility_catalog(),
    }


@router.get("/admin/data-security-report")
async def data_security_report(current_user: User = Depends(get_current_user)):
    """Return an auditable tenant snapshot of guest-data visibility.

    The report contains policy metadata only; it never includes guest values.
    It is safe to print/share as evidence of configured masking controls.
    """
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from security.encrypted_lookup import decrypt_user_doc
    from security.field_encryption import ENCRYPTED_FIELDS
    from security.guest_data_visibility import guest_data_visibility_catalog, guest_visibility_summary

    _require_admin_for_target_user(current_user, current_user.tenant_id)
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Hotel context required")

    tenant = await db.tenants.find_one(
        {"id": tenant_id},
        {"_id": 0, "property_name": 1, "name": 1},
    )
    users = []
    async for raw_user in db.users.find({"tenant_id": tenant_id}, {"_id": 0, "hashed_password": 0, "password_hash": 0}):
        decoded = decrypt_user_doc(raw_user)
        summary = guest_visibility_summary(SimpleNamespace(**decoded))
        users.append({
            "id": decoded.get("id"),
            "name": decoded.get("name"),
            "email": decoded.get("email"),
            "role": decoded.get("role"),
            "is_active": decoded.get("is_active", True),
            **summary,
        })
    users.sort(key=lambda item: str(item.get("name") or item.get("email") or "").casefold())

    guest_count = await db.guests.count_documents({"tenant_id": tenant_id})
    encrypted_guest_count = await db.guests.count_documents({"tenant_id": tenant_id, "_enc_version": {"$exists": True}})
    configured = sum(1 for item in users if item["policy_source"] == "user")
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "tenant_id": tenant_id,
        "property_name": (tenant or {}).get("property_name") or (tenant or {}).get("name") or tenant_id,
        "generated_by": {"id": current_user.id, "name": current_user.name},
        "controls": {
            "server_side_masking": True,
            "applies_to": ["API ekranları", "raporlar", "CSV/Excel dışa aktarma", "yazdırma/PDF"],
            "policy_model": "Kullanıcı bazlı alan görünürlüğü",
            "available_modes": ["Tam göster", "Maskeli göster", "Tamamen gizle"],
            "encryption_at_rest": "AES-256-GCM alan şifreleme",
            "encrypted_guest_fields": sorted(item["field"] for item in ENCRYPTED_FIELDS.get("guests", [])),
        },
        "coverage": {
            "total_users": len(users),
            "explicit_user_policies": configured,
            "legacy_user_policies": len(users) - configured,
            "guest_records": guest_count,
            "encrypted_guest_records": encrypted_guest_count,
        },
        "field_catalog": guest_data_visibility_catalog()["fields"],
        "users": users,
    }


@router.patch("/admin/users/{user_id}/access")
async def update_user_access(
    user_id: str, payload: UpdateUserAccessRequest,
    current_user: User = Depends(get_current_user),
):
    from core.security import invalidate_user_doc_cache
    from modules.pms_core.module_scope_service import MODULE_SCOPES
    from modules.pms_core.user_access_policy import DELEGABLE_PERMISSIONS, PAGES
    from security.guest_data_visibility import normalize_guest_data_visibility

    _require_admin_for_target_user(current_user, current_user.tenant_id)
    # Even platform admins use their current hotel context here, never an
    # arbitrary tenant supplied by the client.
    if not current_user.tenant_id:
        raise HTTPException(403, "Hotel context required")
    query = {"id": user_id, "tenant_id": current_user.tenant_id}
    target = await db.users.find_one(query)
    if not target:
        raise HTTPException(404, "User not found")
    protected = {"admin", "super_admin", "guest", "agency_admin", "agency_agent"}
    if user_id == current_user.id or target.get("role") in protected or "super_admin" in (target.get("roles") or []):
        raise HTTPException(403, "Yönetici, kendi hesabınız ve portal hesapları bu ekrandan değiştirilemez.")
    if set(payload.module_scopes) - MODULE_SCOPES:
        raise HTTPException(400, "Unknown module")
    if set(payload.page_access) - PAGES.keys():
        raise HTTPException(400, "Unknown page")
    if set(payload.granted_permissions) - DELEGABLE_PERMISSIONS:
        raise HTTPException(400, "Permission cannot be delegated")
    if payload.revision != target.get("access_revision", 0):
        raise HTTPException(409, "Yetkiler başka bir yönetici tarafından değiştirildi. Yenileyin.")
    try:
        guest_data_visibility = normalize_guest_data_visibility(payload.guest_data_visibility)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    fields = {
        "module_scopes": sorted(set(payload.module_scopes)),
        "page_access": payload.page_access,
        # Retain permissions outside this editor instead of silently deleting
        # grants administered by other trusted flows.
        "granted_permissions": sorted(set(payload.granted_permissions)
                                      | (set(target.get("granted_permissions") or []) - DELEGABLE_PERMISSIONS)),
        "guest_data_visibility": guest_data_visibility,
    }
    if payload.reset_to_role:
        fields = {
            "page_access": {},
            "granted_permissions": sorted(set(target.get("granted_permissions") or []) - DELEGABLE_PERMISSIONS),
            # Data visibility is user-specific by design and must never be
            # widened by resetting operational permissions to role defaults.
            "guest_data_visibility": guest_data_visibility,
        }
    cas_query = {**query, "$or": [{"access_revision": payload.revision}]}
    if payload.revision == 0:
        cas_query["$or"].append({"access_revision": {"$exists": False}})
    update = {"$set": fields, "$inc": {"access_revision": 1}}
    if payload.reset_to_role:
        update["$unset"] = {"module_scopes": ""}
    # Log the requested change before writing. A failed audit must not produce
    # an unrecorded permission mutation. CAS prevents stale administrator edits.
    await log_audit_event(
        tenant_id=current_user.tenant_id, user_id=current_user.id,
        action="admin.user.access_change_requested", entity_type="user", entity_id=user_id,
        details={"before": {key: target.get(key) for key in fields}, "requested": fields,
                 "reset_to_role": payload.reset_to_role, "expected_revision": payload.revision},
        severity="warning", db=db,
    )
    result = await db.users.update_one(cas_query, update)
    if result.matched_count != 1:
        raise HTTPException(409, "Yetkiler değişti. Yenileyip tekrar deneyin.")
    invalidate_user_doc_cache(user_id)
    return {"success": True, "revision": payload.revision + 1}
