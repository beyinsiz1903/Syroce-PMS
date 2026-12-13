"""
Oda QR Talepleri (Room QR Requests)
====================================
Her odaya özel QR kod; misafir QR'ı okutup giriş yapmadan talep iletir.
Talep otomatik olarak ilgili departmana yönlendirilir ve takip edilebilir.

Veri modeli (MongoDB `room_qr_requests` koleksiyonu):
- tenant_id, room_id, room_number
- category, department (DepartmentType), title, description
- status (new/assigned/in_progress/completed/cancelled)
- priority, guest_name, guest_phone, language, booking_id
- assigned_to, created_at, updated_at, completed_at
- status_history[]

QR token: HMAC-SHA256(tenant_id|room_id, JWT_SECRET) — DB'de ekstra state yok.
"""

import hashlib
import hmac
import ipaddress
import logging
import os
import re
import secrets
import unicodedata
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, ValidationError
from pymongo import ReturnDocument

from cache_manager import cache as _cache
from core.database import _raw_db as raw_db
from core.guest_property import guest_property_context, room_property_id
from core.security import JWT_SECRET, generate_qr_code, get_current_user
from domains.guest.qr_catalogue_defaults import DEFAULT_SERVICE_LABELS
from domains.guest.room_qr_guide import SETTINGS as GUIDE_SETTINGS
from domains.guest.room_qr_guide import GuestGuide, guest_checkout_time, read_guide, settings_key
from modules.pms_core.role_permission_service import require_op

logger = logging.getLogger("room_qr_requests")

# Güvenlik: HMAC için ayrı bir sır değişkeni önerilir; yoksa JWT_SECRET kullanılır.
# Üretim güvenliği için ikisi de yoksa fail-closed davranır.
_QR_SECRET = os.environ.get("ROOM_QR_SECRET") or JWT_SECRET

# IP-bazlı rate limit (Redis-backed → multi-instance dağıtık koruma)
_RL_WINDOW_SEC = 600  # 10 dakika
_RL_MAX_HITS = 20  # 10 dakikada 20 submit / IP+oda

# Per-room/day complaint mirror kotası (DoS / spam guard'ı için)
# Aşıldığında room_qr_requests kaydı YİNE oluşur (talep iletilir) ama
# service_complaints'a mirror yapılmaz — sahte misafir DoS'u şikayet
# yönetimini boğamasın.
_COMPLAINT_QUOTA_PER_ROOM_DAY = 10

# Trusted proxy IP listesi: TRUSTED_PROXIES env var virgülle ayrılmış
# IP veya CIDR (örn: "10.0.0.0/8,127.0.0.1"). request.client.host bu
# listede DEĞİLSE x-forwarded-for header'ına güvenilmez (spoofing'i
# engellemek için). Boşsa varsayılan loopback + private RFC1918.
_DEFAULT_TRUSTED_CIDRS = "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"


def _parse_trusted_proxies() -> list:
    raw = os.environ.get("TRUSTED_PROXIES", _DEFAULT_TRUSTED_CIDRS)
    networks = []
    for token in (raw or "").split(","):
        token = token.strip()
        if not token:
            continue
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            logger.warning("[room_qr] invalid TRUSTED_PROXIES entry: %r", token)
    return networks


_TRUSTED_PROXIES = _parse_trusted_proxies()


def _is_trusted_proxy(ip_str: str) -> bool:
    if not ip_str or not _TRUSTED_PROXIES:
        return False
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(ip in net for net in _TRUSTED_PROXIES)


def _client_ip(request: Request) -> str:
    """Misafir IP'sini döndürür. x-forwarded-for'a SADECE direct connection
    güvenilir bir proxy'den geliyorsa güvenir; aksi halde header spoof
    edilebilir. Bu fonksiyon hem rate-limit hem audit için kullanılır."""
    direct_ip = request.client.host if request.client else ""
    if _is_trusted_proxy(direct_ip):
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            # En soldaki IP gerçek client'tır (RFC 7239)
            candidate = xff.split(",")[0].strip()
            if candidate:
                return candidate
    return direct_ip or "unknown"


def _rl_check(key: str, *, fail_closed: bool = False) -> bool:
    """True = izin, False = limit aşıldı.
    Redis-backed counter: tüm backend instance'ları aynı limiti paylaşır.
    Cache erişilemezse fail-open (loglanır, talep işlenir)."""
    full_key = f"qr:rl:{key}"
    count = _cache.incr_with_ttl(full_key, _RL_WINDOW_SEC)
    if count == 0:
        if fail_closed:
            return False
        # Backend hata verdi (Redis down + in-memory yok) — fail-open
        logger.warning("[room_qr] rate-limit counter unavailable, allowing %s", key)
        return True
    return count <= _RL_MAX_HITS


def _complaint_quota_check(tenant_id: str, room_id: str) -> tuple:
    """Şikayet mirror kotası: gün+oda başına max N.
    Tuple: (allowed, count).
    Fail-CLOSED: Redis erişilemezse mirror'a izin verilmez (DoS bypass'ı
    önlemek için). Talep kaydı (room_qr_requests) yine oluşur — sadece
    ServiceRecovery'ye otomatik düşmez."""
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    full_key = f"qr:complaint_quota:{tenant_id}:{room_id}:{today}"
    # 24 saat TTL (gün sonu otomatik sıfırlanır)
    count = _cache.incr_with_ttl(full_key, 86400)
    if count == 0:
        # Cache fail → fail-CLOSED (mirror'ı engelle, warn + denied flag)
        logger.warning("[room_qr] complaint quota counter unavailable — mirror DENIED (fail-closed) for %s/%s", tenant_id, room_id)
        return False, 0
    return count <= _COMPLAINT_QUOTA_PER_ROOM_DAY, count


def _mask_name(name: str | None) -> str | None:
    """'John Doe' → 'J*** D***' (misafir gizliliği için)."""
    if not name:
        return None
    parts = [p for p in name.strip().split() if p]
    if not parts:
        return None
    return " ".join((p[0] + "***") if len(p) >= 1 else "*" for p in parts)


router = APIRouter(tags=["Room QR Requests"])

COLL = "room_qr_requests"


class RoomServiceProductInput(BaseModel):
    """Manager-owned catalogue input for QR room-service products."""

    service_code: str = Field(..., min_length=3, max_length=64)
    labels: dict[str, str]
    description: dict[str, str] | None = None
    unit_price_minor: int = Field(..., ge=1, le=100_000_000)
    tax_rate: float | None = Field(default=None, ge=0, le=1)
    currency: str = Field(..., min_length=3, max_length=3)
    estimated_minutes: int = Field(default=30, ge=0, le=1440)
    enabled: bool = True
    icon: str = Field(default="utensils", min_length=1, max_length=64)


class RoomServiceMenuInput(BaseModel):
    property_id: str = Field(..., min_length=1, max_length=128)
    items: list[RoomServiceProductInput] = Field(default_factory=list, max_length=100)


def _require_qr_catalogue_manager(current_user):
    if getattr(current_user, "role", "") not in {"admin", "super_admin", "general_manager", "owner", "manager"}:
        raise HTTPException(status_code=403, detail="QR oda servisi kataloğunu yönetme yetkiniz yok")


_INDEXES_READY = False


async def _ensure_indexes() -> None:
    """Idempotent index creation. Cheap on subsequent calls; mongo no-ops if
    the index already exists. Indexed fields match every staff query path
    (tenant scoping + status/department filters + created_at sort)."""
    global _INDEXES_READY
    if _INDEXES_READY:
        return
    try:
        await raw_db[COLL].create_index([("tenant_id", 1), ("created_at", -1)], name="rqr_tenant_created")
        await raw_db[COLL].create_index([("tenant_id", 1), ("status", 1), ("created_at", -1)], name="rqr_tenant_status_created")
        await raw_db[COLL].create_index([("tenant_id", 1), ("department", 1), ("status", 1)], name="rqr_tenant_dept_status")
        await raw_db[COLL].create_index([("tenant_id", 1), ("room_id", 1)], name="rqr_tenant_room")
        # Guest sessions indexes
        await raw_db["room_guest_sessions"].create_index("token_hash", unique=True, name="rgs_token_hash")
        await raw_db["room_guest_sessions"].create_index("expires_at", expireAfterSeconds=0, name="rgs_expires_at")
        await raw_db["room_guest_sessions"].create_index([("tenant_id", 1), ("property_id", 1), ("room_id", 1), ("booking_id", 1)], name="rgs_lookup")
        await raw_db["room_guest_sessions"].create_index("revoked_at", name="rgs_revoked_at")

        _INDEXES_READY = True
    except Exception as e:
        # Atlas may reject new collections (cluster limit reached); we skip
        # silently — query still works on tenant_id full scan for empty data.
        logger.debug(f"room_qr_requests index setup skipped: {e}")

    # Guest Service Catalogue Indexes
    try:
        await raw_db["guest_service_catalogue_settings"].create_index([("tenant_id", 1), ("property_id", 1)], unique=True, name="gsc_settings_lookup")
        await raw_db["guest_service_departments"].create_index([("tenant_id", 1), ("property_id", 1), ("department_code", 1)], unique=True, name="gsc_dept_unique")
        await raw_db["guest_service_departments"].create_index([("tenant_id", 1), ("property_id", 1), ("enabled", 1), ("display_order", 1)], name="gsc_dept_order")
        await raw_db["guest_service_items"].create_index([("tenant_id", 1), ("property_id", 1), ("service_code", 1)], unique=True, name="gsc_item_unique")
        await raw_db["guest_service_items"].create_index([("tenant_id", 1), ("property_id", 1), ("department_code", 1), ("enabled", 1), ("display_order", 1)], name="gsc_item_order")
        await raw_db["guest_service_submissions"].create_index([("tenant_id", 1), ("property_id", 1), ("booking_id", 1), ("idempotency_key", 1)], unique=True, name="gsc_ledger_unique")
        await raw_db["guest_service_submissions"].create_index([("tenant_id", 1), ("submission_reference", 1)], unique=True, name="gsc_ledger_reference_unique")
        await raw_db["folio_charges"].create_index(
            [("tenant_id", 1), ("folio_id", 1), ("external_reference", 1)],
            unique=True,
            partialFilterExpression={"external_reference": {"$exists": True}},
            name="folio_external_reference_unique",
        )
        await raw_db["qr_requests"].create_index(
            [("tenant_id", 1), ("submission_group_id", 1), ("service_code", 1)],
            unique=True,
            partialFilterExpression={"submission_group_id": {"$exists": True}, "service_code": {"$exists": True}},
            name="gsc_request_group_service_unique",
        )
        await raw_db["qr_requests"].create_index(
            [("tenant_id", 1), ("request_reference", 1)], unique=True, partialFilterExpression={"request_reference": {"$exists": True}}, name="gsc_request_reference_unique"
        )
        for collection in (COLL, "qr_requests"):
            await raw_db[collection].create_index(
                [("tenant_id", 1), ("property_id", 1), ("room_id", 1), ("booking_id", 1), ("created_at", -1)],
                name="guest_stay_request_history",
            )

    except Exception as e:
        logger.warning(f"[room_qr] Failed to create catalogue indexes: group=catalogue_indexes error_class={e.__class__.__name__}")


from domains.guest.qr_constants import CATEGORY_CATALOG, CATEGORY_LABELS, CATEGORY_MAP, VALID_PRIORITIES

VALID_STATUSES = {"new", "assigned", "in_progress", "completed", "cancelled"}


# ── Per-tenant QR secret rotation (backward-compatible) ──────────────
# Un-rotated tenants carry NO salt → token derivation is byte-identical to
# the original `HMAC(tenant_id|room_id)` scheme (zero migration, no churn on
# already-printed QR codes). After an operator rotates, a per-tenant salt is
# mixed into the HMAC so every previously issued token fails `_verify_token`.
_QR_SALT_COLL = "room_qr_secret_versions"
_QR_SALT_CACHE_PREFIX = "room_qr_salt"
_QR_SALT_CACHE_TTL = 300  # saniye — public scan hot-path'ini tek-RTT tutar


async def _get_qr_salt(tenant_id: str) -> str | None:
    """Tenant'ın aktif QR HMAC tuzunu döndürür; None → legacy (rotate edilmemiş).

    Negatif sonuç (tuz yok) de cache'lenir (sentinel "") → her public taramada
    DB lookup yapılmaz. Rotation cache'i hemen günceller, eski tokenlar düşer.
    """
    try:
        doc = await raw_db[_QR_SALT_COLL].find_one({"tenant_id": tenant_id})
        salt = (doc or {}).get("salt") or ""
    except Exception:
        salt = ""
    return salt or None


def _token_for(tenant_id: str, room_id: str, salt: str | None = None) -> str:
    if not _QR_SECRET:
        # Üretimde sır yoksa fail-closed — güvensiz sabit fallback yok
        raise HTTPException(
            status_code=503,
            detail="QR servisi yapılandırılmamış: ROOM_QR_SECRET veya JWT_SECRET gerekir",
        )
    secret = _QR_SECRET.encode("utf-8")
    # salt yoksa legacy mesaj formatı korunur (byte-identik token).
    raw = f"{tenant_id}|{room_id}" if not salt else f"{tenant_id}|{room_id}|{salt}"
    return hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()  # tam digest (64 char)


def _verify_token(tenant_id: str, room_id: str, token: str, salt: str | None = None) -> bool:
    if not _QR_SECRET:
        return False
    expected = _token_for(tenant_id, room_id, salt)
    return hmac.compare_digest(expected, token or "")


def _public_url_base(request: Request) -> str:
    env_url = os.environ.get("PUBLIC_APP_URL") or os.environ.get("CLOUD_DEV_DOMAIN")
    if env_url:
        if not env_url.startswith("http"):
            env_url = f"https://{env_url}"
        return env_url.rstrip("/")
    # İstek başlığından türet
    proto = request.headers.get("x-forwarded-proto", "https")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    return f"{proto}://{host}".rstrip("/")


# Otel adindan URL-guvenli slug uretimi (YALNIZCA dekoratif — QR token
# tenant_id|room_id|salt uzerinde dogrulanir; slug dogrulamaya GIRMEZ).
# Turkce karakterler ASCII'ye indirgenir; slug bossa slug'siz URL'ye dusulur.
_TR_SLUG_MAP = str.maketrans(
    {
        "s": "s",
        "S": "s",
        "c": "c",
        "C": "c",
        "g": "g",
        "G": "g",
        "i": "i",
        "I": "i",
        "o": "o",
        "O": "o",
        "u": "u",
        "U": "u",
        "\u015f": "s",
        "\u015e": "s",
        "\u00e7": "c",
        "\u00c7": "c",
        "\u011f": "g",
        "\u011e": "g",
        "\u0131": "i",
        "\u0130": "i",
        "\u00f6": "o",
        "\u00d6": "o",
        "\u00fc": "u",
        "\u00dc": "u",
    }
)


def _slugify_hotel(name: str | None) -> str:
    if not name:
        return ""
    s = name.translate(_TR_SLUG_MAP)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s[:60]


async def _hotel_slug(tenant_id: str) -> str:
    """Tenant'in otel adindan dekoratif slug (QR URL'sinde marka gorunurlugu)."""
    try:
        tenant = await raw_db["tenants"].find_one({"id": tenant_id}, {"_id": 0, "name": 1, "display_name": 1}) or {}
    except Exception:
        return ""
    return _slugify_hotel(tenant.get("name") or tenant.get("display_name"))


def _guest_url_with_salt(
    request: Request,
    tenant_id: str,
    room_id: str,
    salt: str | None,
    slug: str | None = None,
) -> str:
    base = _public_url_base(request)
    token = _token_for(tenant_id, room_id, salt)
    # Slug yalnizca dekoratif segment; dogrulama tenant_id/room_id ile yapilir.
    # Bossa geriye donuk uyumlu (slug'siz) URL → eski QR'lar bozulmaz.
    if slug:
        return f"{base}/g/{slug}/room/{tenant_id}/{room_id}?t={token}"
    return f"{base}/g/room/{tenant_id}/{room_id}?t={token}"


async def _guest_url(request: Request, tenant_id: str, room_id: str) -> str:
    salt = await _get_qr_salt(tenant_id)
    slug = await _hotel_slug(tenant_id)
    return _guest_url_with_salt(request, tenant_id, room_id, salt, slug)


async def _find_active_booking(tenant_id: str, room_id: str) -> dict | None:
    """Odadaki aktif rezervasyonu bulur (check-in yapmış misafir)."""
    try:
        b = await raw_db["bookings"].find_one(
            {
                "tenant_id": tenant_id,
                "room_id": room_id,
                "status": {"$in": ["checked_in", "in_house"]},
            }
        )
        return b
    except Exception:
        return None


def _resolve_property_id(tenant_id: str, room: dict, booking: dict) -> str | None:
    """Resolve the property scope for canonical and legacy PMS records.

    Older single-property tenants may have no ``property_id`` on rooms and
    bookings. The tenant id is the canonical fallback used elsewhere in the
    PMS for those records. An explicit room/booking mismatch still fails
    closed. The caller has already matched both records by tenant + room id,
    so accepting one populated side does not widen the room boundary.
    """
    return room_property_id(tenant_id, room, booking)


def _public_contact_phone(value) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"[+0-9(). \-]{7,32}", value.strip()):
        return None
    phone = re.sub(r"[(). \-]", "", value.strip())
    return phone if re.fullmatch(r"\+?[0-9]{7,15}", phone) else None


# ═══════════════════════════════════════════════════════════════
# GUEST SESSION MANAGEMENT (Phase 1 Security Hardening)
# ═══════════════════════════════════════════════════════════════


async def _verify_guest_session(tenant_id: str, room_id: str, session_token: str | None) -> tuple[dict, dict]:
    if not session_token:
        raise HTTPException(status_code=401, detail="Yetkisiz: Misafir oturumu eksik")

    token_hash = hashlib.sha256(session_token.encode()).hexdigest()

    # Verify room is still active to resolve property_id safely
    room = await raw_db["rooms"].find_one({"id": room_id, "tenant_id": tenant_id})
    if not room or room.get("is_active") is False:
        raise HTTPException(status_code=410, detail="Oda kullanımda değil")

    # Verify booking is still active
    booking = await _find_active_booking(tenant_id, room_id)
    if not booking:
        raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")

    property_id = _resolve_property_id(tenant_id, room, booking)
    if not property_id:
        raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")

    booking = {**booking, "property_id": property_id}

    # Check session exists with all strict mandatory fields
    session = await raw_db["room_guest_sessions"].find_one(
        {
            "tenant_id": tenant_id,
            "property_id": property_id,
            "room_id": room_id,
            "booking_id": booking["id"],
            "token_hash": token_hash,
        }
    )

    if not session or session.get("stay_code_verified") is not True:
        raise HTTPException(status_code=401, detail="Yetkisiz: Geçersiz oturum")

    # Require mandatory fields exist
    if "expires_at" not in session or not session["expires_at"]:
        raise HTTPException(status_code=401, detail="Yetkisiz: Geçersiz oturum")

    now = datetime.now(UTC)
    if session["expires_at"].tzinfo is None:
        session["expires_at"] = session["expires_at"].replace(tzinfo=UTC)

    if session["expires_at"] < now:
        raise HTTPException(status_code=401, detail="Yetkisiz: Oturum süresi dolmuş")
    if session.get("revoked_at") is not None:
        raise HTTPException(status_code=401, detail="Yetkisiz: Oturum iptal edilmiş")

    return booking, session


class GuestStayCode(BaseModel):
    code: str = Field(default="", max_length=16)


def _stay_code(tenant_id: str, property_id: str, room_id: str, booking_id: str, salt: str | None) -> str:
    if not _QR_SECRET:
        raise HTTPException(503, "QR servisi yapılandırılmamış")
    scope = "|".join(f"{len(item)}:{item}" for item in (tenant_id, property_id, room_id, booking_id, salt or ""))
    digest = hmac.new(_QR_SECRET.encode(), f"qr-stay-code:v1:{scope}".encode(), hashlib.sha256).digest()
    return f"{int.from_bytes(digest, 'big') % 100_000_000:08d}"


@router.post("/api/public/room-qr/{tenant_id}/{room_id}/session")
async def public_create_guest_session(
    tenant_id: str, room_id: str, request: Request, response: Response,
    payload: GuestStayCode | None = None, t: str = Query(...),
):
    """Static QR okutulduktan sonra aktif rezervasyona bağlı kısa ömürlü session üretir."""
    client_ip = _client_ip(request)
    if not _rl_check(f"{tenant_id}:{room_id}:{client_ip}:session"):
        raise HTTPException(status_code=429, detail="Çok fazla deneme — lütfen sonra deneyin")

    salt = await _get_qr_salt(tenant_id)
    if not _verify_token(tenant_id, room_id, t, salt):
        raise HTTPException(status_code=403, detail="Geçersiz QR token")

    code = payload.code.strip() if payload else ""
    if not re.fullmatch(r"[0-9]{8}", code):
        raise HTTPException(401, "Konaklama kodu gerekli")

    room = await raw_db["rooms"].find_one({"id": room_id, "tenant_id": tenant_id})
    if not room or room.get("is_active") is False:
        raise HTTPException(status_code=410, detail="Oda kullanımda değil")

    booking = await _find_active_booking(tenant_id, room_id)
    if not booking:
        # Do not leak occupancy. Just return generic 403.
        raise HTTPException(401, "Konaklama kodu doğrulanamadı")

    property_id = _resolve_property_id(tenant_id, room, booking)
    if not property_id:
        raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")

    if not _rl_check(f"{tenant_id}:{room_id}:{booking['id']}:stay-code", fail_closed=True):
        raise HTTPException(429, "Çok fazla deneme — lütfen sonra deneyin")
    if not hmac.compare_digest(code, _stay_code(tenant_id, property_id, room_id, booking["id"], salt)):
        raise HTTPException(401, "Konaklama kodu doğrulanamadı")

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    now = datetime.now(UTC)

    prop = await guest_property_context(raw_db, tenant_id, property_id) or {}
    guide = await read_guide(raw_db, tenant_id, property_id)
    expires_at = now + timedelta(hours=24)
    departure_date = booking.get("departure_date") or booking.get("check_out")
    if departure_date:
        try:
            is_date_only = False
            if isinstance(departure_date, str):
                departure_date_str = departure_date.strip()
                if re.match(r"^\d{4}-\d{2}-\d{2}$", departure_date_str):
                    is_date_only = True

                if is_date_only:
                    import zoneinfo
                    from datetime import date

                    y, m, d = map(int, departure_date_str.split("-"))
                    dep_date = date(y, m, d)

                    checkout_time_str = guide.checkout_time or guest_checkout_time(prop)
                    prop_tz_str = prop.get("timezone", "UTC")
                    try:
                        tz = zoneinfo.ZoneInfo(prop_tz_str)
                    except Exception:
                        tz = UTC

                    try:
                        hh, mm = map(int, checkout_time_str.split(":"))
                    except Exception:
                        hh, mm = 12, 0

                    dep = datetime(dep_date.year, dep_date.month, dep_date.day, hh, mm, 0, tzinfo=tz).astimezone(UTC)
                else:
                    dep = datetime.fromisoformat(departure_date_str.replace("Z", "+00:00"))
                    if dep.tzinfo is None:
                        dep = dep.replace(tzinfo=UTC)
            else:
                dep = departure_date
                if dep.tzinfo is None:
                    dep = dep.replace(tzinfo=UTC)

            expires_at = min(expires_at, dep)
        except Exception:
            # If checkout/departure exists but cannot be safely parsed, fail closed
            raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")
    if expires_at < now:
        raise HTTPException(401, "Konaklama kodu doğrulanamadı")

    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "property_id": property_id,
        "room_id": room_id,
        "booking_id": booking["id"],
        "token_hash": token_hash,
        "created_at": now,
        "expires_at": expires_at,
        "revoked_at": None,
        "stay_code_verified": True,
    }
    await raw_db["room_guest_sessions"].insert_one(doc)

    response.headers["Cache-Control"] = "private, no-store"
    return {
        "session_token": raw_token,
        "expires_at": expires_at.isoformat(),
        "contact_phone": guide.phone or _public_contact_phone(prop.get("contact_phone") or prop.get("phone")),
    }


# ═══════════════════════════════════════════════════════════════
# PUBLIC ENDPOINTS (misafir — auth yok)
# ═══════════════════════════════════════════════════════════════


@router.get("/api/public/room-qr/{tenant_id}/{room_id}")
async def public_room_info(tenant_id: str, room_id: str, response: Response, t: str = Query(...)):
    """QR tarayıp formu açmak için oda & otel bilgilerini döner."""
    salt = await _get_qr_salt(tenant_id)
    if not _verify_token(tenant_id, room_id, t, salt):
        raise HTTPException(status_code=403, detail="Geçersiz QR token")

    room = await raw_db["rooms"].find_one({"id": room_id, "tenant_id": tenant_id})
    if not room or room.get("is_active") is False:
        raise HTTPException(status_code=410, detail="Oda kullanımda değil")

    tenant = await raw_db["tenants"].find_one({"id": tenant_id}) or {}
    property_id = room.get("property_id") or tenant.get("property_id") or tenant_id
    prop = {}
    if property_id:
        prop = await guest_property_context(raw_db, tenant_id, property_id) or {}

    hotel_name = (
        prop.get("property_name")
        or prop.get("name")
        or prop.get("display_name")
        or tenant.get("property_name")
        or tenant.get("name")
        or tenant.get("display_name")
        or "Hotel"
    )

    guide = await read_guide(raw_db, tenant_id, property_id) if prop else GuestGuide()
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "hotel_name": hotel_name,
        "hotel_logo": prop.get("logo_url") or prop.get("logo") or tenant.get("logo_url"),
        "primary_color": prop.get("primary_color") or tenant.get("primary_color") or "#0ea5e9",
        "room_number": room.get("room_number"),
        "room_type": room.get("room_type"),
        "requires_stay_code": True,
        "guide": {
            **guide.model_dump(exclude={"response_minutes"}),
            "checkout_time": (guide.checkout_time or guest_checkout_time(prop)) if prop else None,
            "phone": guide.phone or _public_contact_phone(prop.get("contact_phone") or prop.get("phone")),
        },
        "categories": [
            {
                "id": c["id"],
                "department": c["department"],
                "icon": c["icon"],
                "labels": CATEGORY_LABELS.get(c["id"], {"en": c["id"]}),
                "default_priority": c["default_priority"],
            }
            for c in CATEGORY_CATALOG
        ],
    }


from models.schemas.qr_catalogue_submission import LegacyRequestSubmit, StructuredRequestSubmit


@router.post("/api/public/room-qr/{tenant_id}/{room_id}/submit")
async def public_submit_request(tenant_id: str, room_id: str, payload: dict, request: Request, x_guest_session: str = Header(None)):
    """Misafir talep gönderir (aktif rezervasyon gerektirir)."""
    client_ip = _client_ip(request)
    if not _rl_check(f"{tenant_id}:{room_id}:{client_ip}:submit"):
        raise HTTPException(status_code=429, detail="Çok fazla talep — lütfen sonra deneyin")
    booking, guest_session = await _verify_guest_session(tenant_id, room_id, x_guest_session)
    room = await raw_db["rooms"].find_one({"id": room_id, "tenant_id": tenant_id})
    if not room or room.get("is_active") is False:
        raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")

    property_id = _resolve_property_id(tenant_id, room, booking)
    session_prop = guest_session.get("property_id")

    if not property_id or not session_prop:
        raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")

    if property_id != session_prop:
        raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")

    booking = {**booking, "property_id": property_id}

    room_number = room.get("room_number")

    if "items" in payload:
        try:
            struct_payload = StructuredRequestSubmit.model_validate(payload)
        except ValidationError:
            raise HTTPException(status_code=422, detail="Geçersiz girdi")

        from domains.guest.qr_submission_service import handle_structured_submission

        guest_name = payload.get("guest_name") or booking.get("guest_name") or booking.get("primary_guest_name")
        guest_phone = payload.get("guest_phone") or booking.get("guest_phone")

        res = await handle_structured_submission(
            tenant_id=tenant_id,
            property_id=booking.get("property_id"),
            room_id=room_id,
            booking_id=booking["id"],
            session_id=guest_session["id"],
            room_number=room_number,
            payload=struct_payload,
            guest_name=guest_name,
            guest_phone=guest_phone,
        )

        docs_to_emit = res.pop("docs_to_emit", [])

        for doc in docs_to_emit:
            try:
                from domains.guest.qr_task_projection import record_new_request

                await record_new_request(doc, "qr_requests")
            except Exception as exc:
                logger.warning("[room_qr] görev projeksiyonu oluşturulamadı: %s", exc)

            if doc["category"] == "complaint":
                quota_ok, quota_count = _complaint_quota_check(tenant_id, room_id)
                if not quota_ok:
                    logger.warning("[room_qr] complaint mirror quota exceeded for room=%s", room_id)
                else:
                    try:
                        desc = doc["description"].strip()
                        subject = desc[:80] + ("..." if len(desc) > 80 else "")
                        severity_map = {"urgent": "critical", "high": "high", "normal": "medium", "low": "low"}
                        complaint_doc = {
                            "id": str(uuid.uuid4()),
                            "tenant_id": tenant_id,
                            "source": "guest_qr",
                            "qr_request_id": doc["_id"],
                            "category": "service_recovery",
                            "severity": severity_map.get(doc["priority"], "medium"),
                            "subject": subject,
                            "description": desc,
                            "guest_name": doc.get("guest_name"),
                            "guest_phone": doc.get("guest_phone"),
                            "room_id": room_id,
                            "room_number": doc.get("room_number"),
                            "booking_id": doc.get("booking_id"),
                            "assigned_department": "front_office",
                            "status": "open",
                            "created_by": None,
                            "created_at": doc["created_at"].isoformat() if isinstance(doc["created_at"], datetime) else doc["created_at"],
                            "updated_at": doc["updated_at"].isoformat() if isinstance(doc["updated_at"], datetime) else doc["updated_at"],
                            "history": [
                                {
                                    "action": "created",
                                    "actor_id": None,
                                    "actor_name": doc.get("guest_name") or "Misafir",
                                    "at": doc["created_at"].isoformat() if isinstance(doc["created_at"], datetime) else doc["created_at"],
                                    "notes": "Misafir tarafından oda QR üzerinden iletildi (Structured)",
                                }
                            ],
                        }
                        await raw_db["service_complaints"].insert_one(complaint_doc)
                    except Exception as exc:
                        logger.warning(f"[room_qr] complaint mirror failed: {exc}")

            try:
                from domains.guest.messaging import guest_requests as _gr

                await _gr.add_guest_message(
                    tenant_id=tenant_id,
                    room_id=room_id,
                    property_id=booking.get("property_id"),
                    room_number=doc.get("room_number"),
                    sender_type="guest",
                    body=doc["description"],
                    booking_id=doc.get("booking_id"),
                    sender_name=doc.get("guest_name") or "Misafir",
                    request_id=doc["_id"],
                    category=doc["category"],
                    department=doc["department"],
                    priority=doc["priority"],
                    guest_session_id=guest_session["id"],
                )
                cat_label_tr = CATEGORY_LABELS.get(doc["category"], {}).get("tr", doc["category"])
                await _gr.notify_department(tenant_id=tenant_id, room_number=doc.get("room_number"), qr_department=doc["department"], category_label=cat_label_tr)
                await _gr.emit_guest_requests_ping(tenant_id, room_id)
            except Exception as exc:
                logger.warning(f"[room_qr] guest-requests chat entegrasyonu atlandı: {exc}")

            try:
                from core.ws_rooms import tenant_broadcast_room
                from websocket_server import sio  # type: ignore

                await sio.emit(
                    "room_request:new",
                    {
                        "id": doc["_id"],
                        "tenant_id": tenant_id,
                        "room_number": doc.get("room_number"),
                        "category": doc["category"],
                        "department": doc["department"],
                        "priority": doc["priority"],
                    },
                    room=tenant_broadcast_room(tenant_id),
                )
            except Exception as e:
                logger.debug(f"WS emit atlandı: {e}")

        return res

    else:
        try:
            legacy_payload = LegacyRequestSubmit.model_validate(payload)
        except ValidationError:
            raise HTTPException(status_code=422, detail="Geçersiz girdi")

        payload_obj = legacy_payload

        if payload_obj.category not in CATEGORY_MAP:
            raise HTTPException(status_code=400, detail=f"Geçersiz kategori: {payload_obj.category}")

        if payload_obj.priority not in VALID_PRIORITIES:
            payload_obj.priority = "normal"

        cat = CATEGORY_MAP[payload_obj.category]
        now = datetime.now(UTC)
        title_label = CATEGORY_LABELS.get(payload_obj.category, {}).get(payload_obj.language, payload_obj.category)

        doc = {
            "_id": str(uuid.uuid4()),
            "tenant_id": tenant_id,
            "property_id": property_id,
            "room_id": room_id,
            "room_number": room.get("room_number"),
            "category": payload_obj.category,
            "department": cat["department"],
            "title": f"{title_label} — Oda {room.get('room_number')}",
            "description": payload_obj.description.strip(),
            "priority": payload_obj.priority,
            "status": "new",
            "language": payload_obj.language,
            "guest_name": payload_obj.guest_name or booking.get("guest_name") or booking.get("primary_guest_name"),
            "guest_phone": payload_obj.guest_phone or booking.get("guest_phone"),
            "booking_id": booking["id"],
            "guest_session_id": guest_session["id"],
            "assigned_to": None,
            "created_at": now,
            "updated_at": now,
            "completed_at": None,
            "source": "qr",
            "status_history": [{"status": "new", "by": "guest", "at": now, "note": "QR üzerinden gönderildi"}],
        }
        await raw_db[COLL].insert_one(doc)
        try:
            from domains.guest.qr_task_projection import record_new_request

            await record_new_request(doc, COLL)
        except Exception as exc:
            logger.warning("[room_qr] görev projeksiyonu oluşturulamadı: %s", exc)

        if payload_obj.category == "complaint":
            quota_ok, quota_count = _complaint_quota_check(tenant_id, room_id)
            if not quota_ok:
                logger.warning(
                    "[room_qr] complaint mirror quota exceeded for room=%s (today=%d, limit=%d)",
                    room_id,
                    quota_count,
                    _COMPLAINT_QUOTA_PER_ROOM_DAY,
                )
            else:
                try:
                    desc = payload_obj.description.strip()
                    subject = desc[:80] + ("..." if len(desc) > 80 else "")
                    severity_map = {
                        "urgent": "critical",
                        "high": "high",
                        "normal": "medium",
                        "low": "low",
                    }
                    complaint_doc = {
                        "id": str(uuid.uuid4()),
                        "tenant_id": tenant_id,
                        "source": "guest_qr",
                        "qr_request_id": doc["_id"],
                        "category": "service_recovery",
                        "severity": severity_map.get(payload_obj.priority, "medium"),
                        "subject": subject,
                        "description": desc,
                        "guest_name": doc.get("guest_name"),
                        "guest_phone": doc.get("guest_phone"),
                        "room_id": room_id,
                        "room_number": doc.get("room_number"),
                        "booking_id": doc.get("booking_id"),
                        "assigned_department": "front_office",
                        "status": "open",
                        "created_by": None,
                        "created_at": now.isoformat(),
                        "updated_at": now.isoformat(),
                        "history": [
                            {
                                "action": "created",
                                "actor_id": None,
                                "actor_name": doc.get("guest_name") or "Misafir",
                                "at": now.isoformat(),
                                "notes": "Misafir tarafından oda QR üzerinden iletildi",
                            }
                        ],
                    }
                    await raw_db["service_complaints"].insert_one(complaint_doc)
                    logger.info(f"[room_qr] guest complaint mirrored: {complaint_doc['id']} (quota_today={quota_count}/{_COMPLAINT_QUOTA_PER_ROOM_DAY})")
                except Exception as exc:
                    logger.warning(f"[room_qr] complaint mirror failed: {exc}")

        try:
            from domains.guest.messaging import guest_requests as _gr

            await _gr.add_guest_message(
                tenant_id=tenant_id,
                room_id=room_id,
                property_id=booking["property_id"],
                room_number=doc.get("room_number"),
                sender_type="guest",
                body=doc["description"],
                booking_id=doc.get("booking_id"),
                sender_name=doc.get("guest_name") or "Misafir",
                request_id=doc["_id"],
                category=payload_obj.category,
                department=doc["department"],
                priority=doc["priority"],
                guest_session_id=guest_session["id"],
            )
            cat_label_tr = CATEGORY_LABELS.get(payload_obj.category, {}).get("tr", payload_obj.category)
            await _gr.notify_department(
                tenant_id=tenant_id,
                room_number=doc.get("room_number"),
                qr_department=doc["department"],
                category_label=cat_label_tr,
            )
            await _gr.emit_guest_requests_ping(tenant_id, room_id)
        except Exception as exc:
            logger.warning("[room_qr] guest-requests chat entegrasyonu atlandı: %s", exc)

        try:
            from core.ws_rooms import tenant_broadcast_room
            from websocket_server import sio  # type: ignore

            await sio.emit(
                "room_request:new",
                {
                    "id": doc["_id"],
                    "tenant_id": tenant_id,
                    "room_number": doc["room_number"],
                    "category": doc["category"],
                    "department": doc["department"],
                    "priority": doc["priority"],
                },
                room=tenant_broadcast_room(tenant_id),
            )
        except Exception as e:
            logger.debug(f"WS emit atlandı: {e}")

        return {
            "success": True,
            "request_id": doc["_id"],
            "department": doc["department"],
            "message": "Talebiniz alındı, ilgili departmana iletildi.",
        }


def _utc_now():
    from datetime import UTC, datetime

    return datetime.now(UTC)


@router.get("/api/public/room-qr/{tenant_id}/{room_id}/catalogue")
async def public_get_catalogue(tenant_id: str, room_id: str, response: Response, lang: str = Query("en"), x_guest_session: str = Header(None)):
    """Misafir için dinamik QR hizmet kataloğunu döndürür."""

    try:
        booking, guest_session = await _verify_guest_session(tenant_id, room_id, x_guest_session)
        property_id = booking.get("property_id")
        if not property_id:
            raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")

        session_prop = guest_session.get("property_id")
        if session_prop and session_prop != property_id:
            raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")

    except HTTPException:
        raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")
    from domains.guest.qr_catalogue_service import fetch_catalogue_data, is_service_available, process_lang, resolve_catalogue_mode

    mode = await resolve_catalogue_mode(tenant_id, property_id)
    if mode == "disabled":
        raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")

    prop = await guest_property_context(raw_db, tenant_id, property_id) or {}
    prop_tz = prop.get("timezone", "UTC")
    prop_lang = prop.get("default_language", "en")

    depts_out, services_out = await fetch_catalogue_data(tenant_id, property_id, mode)

    def local_process_lang(labels: dict | None) -> str:
        return process_lang(labels, lang, prop_lang)

    def local_process_lang_dict(data: dict | None) -> str | None:
        if not data:
            return None
        return local_process_lang(data)

    enabled_dept_codes = set()
    initial_depts = []

    for d in depts_out:
        if not d.get("enabled", True):
            continue
        dept_code = d.get("department_code")
        if not dept_code:
            continue
        initial_depts.append({"department_code": dept_code, "display_order": d.get("display_order", 0), "label": local_process_lang(d.get("labels")), "icon": d.get("icon")})
        enabled_dept_codes.add(dept_code)

    formatted_services = []
    used_dept_codes = set()

    for s in services_out:
        if not s.get("enabled", True):
            continue
        dept_code = s.get("department_code")
        if dept_code not in enabled_dept_codes:
            continue

        if not is_service_available(s.get("service_hours"), prop_tz):
            continue

        config = s.get("input_config", {})
        if s.get("input_type") in ("single_choice", "multi_choice"):
            opts = config.get("options", [])
            mapped_opts = []
            for opt in opts:
                mapped_opts.append({"code": opt.get("code"), "label": local_process_lang(opt.get("labels"))})
            config["options"] = mapped_opts

        formatted_services.append(
            {
                "service_code": s.get("service_code"),
                "department_code": dept_code,
                "label": local_process_lang(s.get("labels")),
                "description": local_process_lang_dict(s.get("description")),
                "icon": s.get("icon"),
                "input_type": s.get("input_type"),
                "input_config": config,
                "auto_priority": s.get("auto_priority", "normal"),
                "estimated_minutes": s.get("estimated_minutes", 0),
                "is_chargeable": s.get("is_chargeable", False),
                "charge_warning": local_process_lang_dict(s.get("charge_warning")),
                # Pricing is only exposed for explicitly room-chargeable
                # catalogue products; the submit endpoint recomputes it from
                # the same server-side catalogue record.
                "unit_price_minor": s.get("unit_price_minor", 0) if s.get("room_charge_enabled") else 0,
                "currency": s.get("currency") if s.get("room_charge_enabled") else None,
                "room_charge_enabled": bool(s.get("room_charge_enabled")),
            }
        )
        used_dept_codes.add(dept_code)

    formatted_depts = []
    for d in initial_depts:
        if d["department_code"] in used_dept_codes:
            d.pop("display_order", None)
            formatted_depts.append(d)

    response.headers["Cache-Control"] = "private, no-store"
    return {"catalogue_version": 1, "departments": formatted_depts, "services": formatted_services, "server_timestamp": _utc_now().isoformat()}


# ═══════════════════════════════════════════════════════════════
# GUEST THREAD ENDPOINTS (public, QR token'lı — iki yönlü sohbet)
# ═══════════════════════════════════════════════════════════════


class GuestThreadMessage(BaseModel):
    body: str = Field(..., min_length=1, max_length=2000)
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    reopen: bool = False


def _guest_facing_messages(messages: list[dict]) -> list[dict]:
    """Misafire dönmeden önce personel kimliğini maskele.

    Personel mesajlarında gerçek personel adı yerine jenerik "Otel Ekibi"
    gösterilir (anonim misafire personel adını sızdırma). Okuma-takip alanı
    (read) zaten viewer_user_id=None ile serileştirmede yok.
    """
    out = []
    for m in messages:
        mm = dict(m)
        if mm.get("sender_type") == "staff":
            mm["sender_name"] = "Otel Ekibi"
        out.append(mm)
    return out


def _request_timestamp(value):
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _request_labels(row: dict) -> dict:
    snapshot = row.get("catalogue_snapshot") or {}
    labels = snapshot.get("labels") or CATEGORY_LABELS.get(row.get("category"), {})
    if snapshot.get("catalogue_mode") == "default":
        # Older stays captured the built-in services with Turkish and English
        # only. Supplement the missing languages without changing saved names.
        builtin = DEFAULT_SERVICE_LABELS.get(snapshot.get("service_code"), {})
        return {**builtin, **labels}
    return labels


_FREE_LEGACY_QR = {"cleaning", "towels", "amenities", "maintenance", "wifi", "tv", "ac_heating"}


def _guest_can_cancel(row: dict) -> bool:
    if row.get("status") != "new" or row.get("assigned_to") or row.get("room_charge") or row.get("reopened_at"):
        return False
    snapshot = row.get("catalogue_snapshot")
    if snapshot is not None:
        return snapshot.get("is_chargeable_snapshot") is False and not snapshot.get("room_charge_snapshot")
    return row.get("category") in _FREE_LEGACY_QR


async def _guest_owned_request(scope: dict, request_id: str, session):
    query = {"_id": request_id, "source": "qr", **scope}
    row = await raw_db[COLL].find_one(query, session=session)
    if row:
        return COLL, row
    row = await raw_db["qr_requests"].find_one(query, session=session)
    if row and row.get("submission_group_id") and await raw_db["guest_service_submissions"].find_one({
        "tenant_id": scope["tenant_id"], "property_id": scope["property_id"], "booking_id": scope["booking_id"],
        "submission_group_id": row["submission_group_id"], "status": "completed",
    }, {"_id": 1}, session=session):
        return "qr_requests", row
    raise HTTPException(404, "Talep bulunamadı")


async def _guest_request_progress(tenant_id: str, property_id: str, room_id: str, booking_id: str) -> list[dict]:
    scope = {"tenant_id": tenant_id, "property_id": property_id, "room_id": room_id, "booking_id": booking_id}
    # Structured requests can exist before their submission (including any
    # room charge) commits. Only list requests from completed submissions.
    submissions = await raw_db["guest_service_submissions"].find(
        {"tenant_id": tenant_id, "property_id": property_id, "booking_id": booking_id, "status": "completed"},
        {"_id": 0, "submission_group_id": 1},
    ).sort("completed_at", -1).limit(20).to_list(20)
    group_ids = [row["submission_group_id"] for row in submissions if row.get("submission_group_id")]
    projection = {
        "_id": 1, "category": 1, "status": 1, "created_at": 1, "updated_at": 1,
        "assigned_to": 1, "room_charge": 1, "reopened_at": 1,
        "catalogue_snapshot.labels": 1, "catalogue_snapshot.catalogue_mode": 1, "catalogue_snapshot.service_code": 1,
        "catalogue_snapshot.is_chargeable_snapshot": 1, "catalogue_snapshot.room_charge_snapshot": 1,
    }
    legacy = await raw_db[COLL].find({**scope, "source": "qr"}, projection).sort("created_at", -1).limit(20).to_list(20)
    structured = await raw_db["qr_requests"].find(
        {**scope, "source": "qr", "submission_group_id": {"$in": group_ids}}, projection,
    ).sort("created_at", -1).limit(20).to_list(20) if group_ids else []
    latest = sorted([*legacy, *structured], key=lambda row: str(row.get("created_at") or ""), reverse=True)
    return [{
        "id": str(row["_id"]),
        "labels": _request_labels(row),
        "status": row["status"] if row.get("status") in VALID_STATUSES else "unknown",
        "created_at": _request_timestamp(row.get("created_at")),
        "updated_at": _request_timestamp(row.get("updated_at")),
        "can_cancel": _guest_can_cancel(row),
    } for row in latest[:20]]


@router.get("/api/public/room-qr/{tenant_id}/{room_id}/thread")
async def public_get_thread(tenant_id: str, room_id: str, response: Response, x_guest_session: str = Header(None)):
    """Misafir kendi mesaj thread'ini görür."""
    booking, guest_session = await _verify_guest_session(tenant_id, room_id, x_guest_session)

    from domains.guest.messaging import guest_requests as _gr

    # Strict property and booking scoped query for guest isolation
    messages = await _gr.public_get_guest_thread(tenant_id=tenant_id, property_id=booking["property_id"], room_id=room_id, booking_id=booking["id"])
    requests = await _guest_request_progress(tenant_id, booking["property_id"], room_id, booking["id"])
    response.headers["Cache-Control"] = "private, no-store"
    return {"messages": _guest_facing_messages(messages), "requests": requests}


@router.post("/api/public/room-qr/{tenant_id}/{room_id}/requests/{request_id}/cancel")
async def public_cancel_guest_request(
    tenant_id: str, room_id: str, request_id: str, request: Request, x_guest_session: str = Header(None),
):
    if not _rl_check(f"{tenant_id}:{room_id}:{_client_ip(request)}:cancel"):
        raise HTTPException(429, "Çok fazla istek")
    booking, _ = await _verify_guest_session(tenant_id, room_id, x_guest_session)
    scope = {"tenant_id": tenant_id, "property_id": booking["property_id"], "room_id": room_id, "booking_id": booking["id"]}

    async def cancel(session):
        from domains.guest.qr_task_projection import project_request

        collection, row = await _guest_owned_request(scope, request_id, session)
        if row.get("status") == "cancelled" and row.get("guest_cancelled"):
            return
        if not _guest_can_cancel(row):
            raise HTTPException(409, "Talep artık iptal edilemiyor")
        now = datetime.now(UTC)
        updated = await raw_db[collection].find_one_and_update(
            {**scope, "_id": request_id, "status": "new", "assigned_to": None, "qr_revision": row.get("qr_revision")},
            {"$set": {"status": "cancelled", "guest_cancelled": True, "updated_at": now}, "$inc": {"qr_revision": 1},
             "$push": {"status_history": {"at": now, "by": "guest", "status": "cancelled"}}},
            return_document=ReturnDocument.AFTER, session=session,
        )
        if not updated:
            raise HTTPException(409, "Talep artık iptal edilemiyor")
        await project_request(updated, collection, session=session)

    async with await raw_db.client.start_session() as session:
        await session.with_transaction(cancel)
    return {"success": True}


@router.post("/api/public/room-qr/{tenant_id}/{room_id}/thread/message")
async def public_post_thread_message(
    tenant_id: str,
    room_id: str,
    payload: GuestThreadMessage,
    request: Request,
    x_guest_session: str = Header(None),
):
    """Misafir mevcut thread'ine yanıt yazar (iki yönlü)."""
    # Rate limit BEFORE session verify (submit ile aynı DoS-sentinel deseni).
    client_ip = _client_ip(request)
    if not _rl_check(f"{tenant_id}:{room_id}:{client_ip}:message"):
        raise HTTPException(status_code=429, detail="Çok fazla mesaj — lütfen sonra deneyin")

    # Thread GET ve ilk talep gönderimiyle aynı booking-scoped oturum
    # sözleşmesini kullan. Statik QR'ın `t` parametresi yalnızca kısa ömürlü
    # misafir oturumunu oluşturmak içindir; konuşma sırasında tekrar
    # istenmemelidir.
    booking, guest_session = await _verify_guest_session(
        tenant_id,
        room_id,
        x_guest_session,
    )

    text = (payload.body or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="Mesaj boş olamaz")

    room = await raw_db["rooms"].find_one({"id": room_id, "tenant_id": tenant_id})
    if not room:
        raise HTTPException(status_code=404, detail="Oda bulunamadı")

    from domains.guest.messaging import guest_requests as _gr

    property_id = _resolve_property_id(tenant_id, room, booking)
    session_property_id = guest_session.get("property_id")
    if not property_id or not session_property_id or property_id != session_property_id:
        raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")

    booking = {**booking, "property_id": property_id}
    booking_id = booking.get("id")
    sender_name = booking.get("guest_name") or booking.get("primary_guest_name") or "Misafir"

    scope = {"tenant_id": tenant_id, "property_id": property_id, "room_id": room_id, "booking_id": booking_id}
    message = {**scope, "room_number": room.get("room_number"), "sender_type": "guest", "body": text, "sender_name": sender_name}
    if payload.reopen and not payload.request_id:
        raise HTTPException(422, "Talep seçilmedi")
    if payload.request_id:
        async def follow_up(session):
            from domains.guest.qr_task_projection import project_request

            collection, row = await _guest_owned_request(scope, payload.request_id, session)
            allowed = {"completed"} if payload.reopen else {"new", "assigned", "in_progress"}
            if row.get("status") not in allowed:
                raise HTTPException(409, "Talep güncellendi")
            now = datetime.now(UTC)
            changes = {"guest_follow_up": text, "guest_follow_up_at": now, "guest_response_at": None, "updated_at": now}
            if payload.reopen:
                changes.update(
                    status="new", completed_at=None, assigned_to=None, resolution_note=None, resolved_by=None,
                    reopened_at=now,
                )
            updated = await raw_db[collection].find_one_and_update(
                {**scope, "_id": payload.request_id, "status": row["status"], "qr_revision": row.get("qr_revision")},
                {"$set": changes, "$inc": {"qr_revision": 1},
                 "$push": {"status_history": {"at": now, "by": "guest", "action": "reopened" if payload.reopen else "follow_up"}}},
                return_document=ReturnDocument.AFTER, session=session,
            )
            if not updated:
                raise HTTPException(409, "Talep güncellendi")
            await project_request(updated, collection, session=session)
            return await _gr.add_guest_message(**message, request_id=payload.request_id, session=session)

        async with await raw_db.client.start_session() as session:
            doc = await session.with_transaction(follow_up)
    else:
        doc = await _gr.add_guest_message(**message)
    await _gr.emit_guest_requests_ping(tenant_id, room_id)
    return {
        "success": True,
        "message": {
            "id": doc["id"],
            "sender_type": "guest",
            "body": text,
            "request_id": payload.request_id,
            "created_at": doc["created_at"].astimezone(UTC).isoformat(),
        },
    }


# ═══════════════════════════════════════════════════════════════
# STAFF ENDPOINTS (auth'lu)
# ═══════════════════════════════════════════════════════════════


def _tenant_of(user) -> str:
    tid = getattr(user, "tenant_id", None)
    if not tid:
        raise HTTPException(status_code=400, detail="Tenant bulunamadı")
    return tid


@router.post("/api/rooms/{room_id}/qr-stay-code")
async def staff_guest_stay_code(
    room_id: str, response: Response, booking_id: str | None = None,
    current_user=Depends(get_current_user), _permission=Depends(require_op("check_in")),
):
    if getattr(current_user, "is_impersonating", False):
        raise HTTPException(403, "Salt okunur tesis oturumunda konaklama kodu gösterilemez")
    tenant_id = _tenant_of(current_user)
    room = await raw_db["rooms"].find_one({"id": room_id, "tenant_id": tenant_id})
    booking = await _find_active_booking(tenant_id, room_id) if room and room.get("is_active") is not False else None
    if not booking or (booking_id and booking_id != booking["id"]):
        raise HTTPException(409, "Bu oda için eşleşen aktif konaklama bulunamadı")
    property_id = _resolve_property_id(tenant_id, room, booking)
    if not property_id:
        raise HTTPException(403, "Tesis doğrulanamadı")
    salt = await _get_qr_salt(tenant_id)
    response.headers["Cache-Control"] = "private, no-store"
    return {"code": _stay_code(tenant_id, property_id, room_id, booking["id"], salt)}


@router.get("/api/room-qr/guide")
async def staff_get_room_guide(property_id: str, current_user=Depends(get_current_user)):
    _require_qr_catalogue_manager(current_user)
    tenant_id = _tenant_of(current_user)
    prop = await guest_property_context(raw_db, tenant_id, property_id)
    if not prop:
        raise HTTPException(404, "Tesis bulunamadı")
    guide = await read_guide(raw_db, tenant_id, property_id)
    return {**guide.model_dump(), "default_checkout_time": guest_checkout_time(prop),
            "default_phone": _public_contact_phone(prop.get("contact_phone") or prop.get("phone"))}


@router.put("/api/room-qr/guide")
async def staff_save_room_guide(property_id: str, payload: GuestGuide, current_user=Depends(get_current_user)):
    _require_qr_catalogue_manager(current_user)
    tenant_id = _tenant_of(current_user)
    if not await guest_property_context(raw_db, tenant_id, property_id):
        raise HTTPException(404, "Tesis bulunamadı")
    await raw_db[GUIDE_SETTINGS].update_one(
        settings_key(tenant_id, property_id), {"$set": payload.model_dump()}, upsert=True,
    )
    return payload


@router.get("/api/room-qr/room-service-menu")
async def get_room_service_menu(property_id: str, current_user=Depends(get_current_user)):
    """Return the manager-editable F&B catalogue for one property."""
    _require_qr_catalogue_manager(current_user)
    tenant_id = _tenant_of(current_user)
    if not await guest_property_context(raw_db, tenant_id, property_id):
        raise HTTPException(status_code=404, detail="Tesis bulunamadı")
    items = await raw_db["guest_service_items"].find(
        {"tenant_id": tenant_id, "property_id": property_id, "department_code": "fnb", "room_charge_enabled": True},
        {"_id": 0},
    ).sort("display_order", 1).to_list(100)
    return {"property_id": property_id, "items": items}


@router.put("/api/room-qr/room-service-menu")
async def replace_room_service_menu(payload: RoomServiceMenuInput, current_user=Depends(get_current_user)):
    """Replace the chargeable F&B portion of a property's QR catalogue."""
    _require_qr_catalogue_manager(current_user)
    tenant_id = _tenant_of(current_user)
    property_id = payload.property_id
    if not await guest_property_context(raw_db, tenant_id, property_id):
        raise HTTPException(status_code=404, detail="Tesis bulunamadı")
    if len({item.service_code for item in payload.items}) != len(payload.items):
        raise HTTPException(status_code=422, detail="Ürün kodları benzersiz olmalı")

    from domains.guest.qr_catalogue_defaults import get_default_catalogue
    from models.schemas.qr_catalogue import GuestServiceDepartment, GuestServiceItem

    now = datetime.now(UTC)
    settings = await raw_db["guest_service_catalogue_settings"].find_one({"tenant_id": tenant_id, "property_id": property_id})
    # First save turns the static default into a property-owned catalogue, so
    # saving a food menu never makes housekeeping or reception disappear.
    if not settings or settings.get("mode") == "default":
        for department in get_default_catalogue()["departments"]:
            doc = GuestServiceDepartment.model_validate({**department, "tenant_id": tenant_id, "property_id": property_id, "created_at": now, "updated_at": now}).model_dump()
            await raw_db["guest_service_departments"].update_one(
                {"tenant_id": tenant_id, "property_id": property_id, "department_code": doc["department_code"]}, {"$setOnInsert": doc}, upsert=True
            )
        for service in get_default_catalogue()["services"]:
            doc = GuestServiceItem.model_validate({**service, "tenant_id": tenant_id, "property_id": property_id, "created_at": now, "updated_at": now}).model_dump()
            await raw_db["guest_service_items"].update_one(
                {"tenant_id": tenant_id, "property_id": property_id, "service_code": doc["service_code"]}, {"$setOnInsert": doc}, upsert=True
            )
        await raw_db["guest_service_catalogue_settings"].update_one(
            {"tenant_id": tenant_id, "property_id": property_id}, {"$set": {"mode": "configured"}, "$setOnInsert": {"tenant_id": tenant_id, "property_id": property_id}}, upsert=True
        )

    department = GuestServiceDepartment.model_validate({
        "tenant_id": tenant_id, "property_id": property_id, "department_code": "fnb", "labels": {"tr": "Oda Servisi", "en": "Room Service"},
        "icon": "utensils", "enabled": True, "display_order": 50, "created_at": now, "updated_at": now,
    }).model_dump()
    await raw_db["guest_service_departments"].update_one(
        {"tenant_id": tenant_id, "property_id": property_id, "department_code": "fnb"}, {"$set": department}, upsert=True
    )
    await raw_db["guest_service_items"].delete_many({"tenant_id": tenant_id, "property_id": property_id, "department_code": "fnb", "room_charge_enabled": True})

    menu_items = []
    for index, product in enumerate(payload.items):
        doc = GuestServiceItem.model_validate({
            "tenant_id": tenant_id, "property_id": property_id, "service_code": product.service_code, "department_code": "fnb",
            "labels": product.labels, "description": product.description, "icon": product.icon, "input_type": "quantity",
            "input_config": {"min": 1, "max": 20, "default": 1}, "estimated_minutes": product.estimated_minutes,
            "is_chargeable": True, "charge_warning": {"tr": "Tutar oda hesabınıza eklenecektir.", "en": "This amount will be posted to your room account."},
            "unit_price_minor": product.unit_price_minor, "currency": product.currency, "tax_rate": product.tax_rate, "room_charge_enabled": True,
            "folio_category": "room_service", "enabled": product.enabled, "display_order": index, "created_at": now, "updated_at": now,
        }).model_dump()
        await raw_db["guest_service_items"].insert_one(doc)
        doc.pop("_id", None)
        menu_items.append(doc)
    return {"success": True, "property_id": property_id, "items": menu_items}


def _serialize(doc: dict) -> dict:
    if not doc:
        return doc
    d = dict(doc)
    d["id"] = d.pop("_id", None)
    for k in ("created_at", "updated_at", "completed_at"):
        if isinstance(d.get(k), datetime):
            d[k] = d[k].isoformat()
    hist = d.get("status_history") or []
    for h in hist:
        if isinstance(h.get("at"), datetime):
            h["at"] = h["at"].isoformat()
    return d


@router.get("/api/room-requests")
async def list_requests(
    status: str | None = None,
    department: str | None = None,
    room_id: str | None = None,
    limit: int = 200,
    current_user=Depends(get_current_user),
):
    await _ensure_indexes()
    tenant_id = _tenant_of(current_user)
    q: dict = {"tenant_id": tenant_id}
    if status:
        if status == "open":
            q["status"] = {"$in": ["new", "assigned", "in_progress"]}
        else:
            q["status"] = status
    if department:
        q["department"] = department
    if room_id:
        q["room_id"] = room_id

    per_source_limit = min(limit, 500)
    items = []
    for collection in (COLL, "qr_requests"):
        cursor = raw_db[collection].find(q).sort("created_at", -1).limit(per_source_limit)
        async for d in cursor:
            item = _serialize(d)
            item["source_collection"] = collection
            items.append(item)
    items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    items = items[:per_source_limit]
    return {"items": items, "count": len(items)}


@router.get("/api/room-requests/stats/summary")
async def stats_summary(current_user=Depends(get_current_user)):
    await _ensure_indexes()
    tenant_id = _tenant_of(current_user)
    pipeline = [
        {"$match": {"tenant_id": tenant_id}},
        {
            "$group": {
                "_id": {"status": "$status", "department": "$department"},
                "count": {"$sum": 1},
            }
        },
    ]
    by_status: dict = {}
    by_department: dict = {}
    total = 0
    for collection in (COLL, "qr_requests"):
        async for row in raw_db[collection].aggregate(pipeline):
            s = row["_id"]["status"]
            d = row["_id"]["department"]
            c = row["count"]
            by_status[s] = by_status.get(s, 0) + c
            by_department.setdefault(d, {"total": 0, "open": 0})
            by_department[d]["total"] += c
            if s in ("new", "assigned", "in_progress"):
                by_department[d]["open"] += c
            total += c
    return {
        "total": total,
        "by_status": by_status,
        "by_department": by_department,
        "open": sum(by_status.get(s, 0) for s in ("new", "assigned", "in_progress")),
    }


@router.get("/api/room-requests/{request_id}")
async def get_request(request_id: str, current_user=Depends(get_current_user)):
    tenant_id = _tenant_of(current_user)
    from domains.guest.qr_task_projection import find_source_request

    found = await find_source_request(tenant_id, request_id)
    if not found:
        raise HTTPException(status_code=404, detail="Talep bulunamadı")
    collection, d = found
    item = _serialize(d)
    item["source_collection"] = collection
    return item


class RequestUpdate(BaseModel):
    status: str | None = None
    assigned_to: str | None = None
    priority: str | None = None
    department: str | None = None
    note: str | None = None


@router.patch("/api/room-requests/{request_id}")
async def update_request(
    request_id: str,
    payload: RequestUpdate,
    current_user=Depends(get_current_user),
):
    tenant_id = _tenant_of(current_user)
    from domains.guest.qr_task_projection import find_source_request

    found = await find_source_request(tenant_id, request_id)
    if not found:
        raise HTTPException(status_code=404, detail="Talep bulunamadı")
    source_collection, doc = found

    now = datetime.now(UTC)
    update: dict = {"updated_at": now}
    staff_name = getattr(current_user, "name", None) or getattr(current_user, "email", None) or "staff"
    history_entry = {"at": now, "by": staff_name}

    if payload.status is not None:
        if payload.status not in VALID_STATUSES:
            raise HTTPException(status_code=400, detail=f"Geçersiz durum: {payload.status}")
        update["status"] = payload.status
        history_entry["status"] = payload.status
        if payload.status == "completed":
            update["completed_at"] = now
    if payload.assigned_to is not None:
        update["assigned_to"] = payload.assigned_to or None
        history_entry["assigned_to"] = payload.assigned_to
        if doc.get("status") == "new" and "status" not in update:
            update["status"] = "assigned"
            history_entry["status"] = "assigned"
    if payload.priority is not None:
        if payload.priority not in VALID_PRIORITIES:
            raise HTTPException(status_code=400, detail="Geçersiz öncelik")
        update["priority"] = payload.priority
    if payload.department is not None:
        update["department"] = payload.department
    if payload.note:
        history_entry["note"] = payload.note

    if len(update) == 1 and not payload.note:  # sadece updated_at ve note yoksa
        raise HTTPException(status_code=400, detail="Güncellenecek alan yok")

    if payload.note:
        update["guest_response_at"] = now
    result = await raw_db[source_collection].update_one(
        {"_id": request_id, "tenant_id": tenant_id, "qr_revision": doc.get("qr_revision")},
        {"$set": update, "$push": {"status_history": history_entry}, "$inc": {"qr_revision": 1}},
    )
    if not result.matched_count:
        raise HTTPException(409, "Misafir talebi değişti")
    update["qr_revision"] = doc.get("qr_revision", 0) + 1

    try:
        from domains.guest.qr_task_projection import project_request

        await project_request({**doc, **update}, source_collection)
    except Exception as exc:
        logger.warning("[room_qr] görev projeksiyonu güncellenemedi: %s", exc)

    if payload.note:
        try:
            from domains.guest.messaging import guest_requests as _gr

            property_id = doc.get("property_id")
            if not property_id:
                room = await raw_db["rooms"].find_one({"id": doc["room_id"], "tenant_id": tenant_id})
                property_id = room.get("property_id") if room else None

            if not property_id:
                raise HTTPException(status_code=403, detail="Hizmet şu anda kullanılamıyor")

            await _gr.add_guest_message(
                tenant_id=tenant_id,
                property_id=property_id,
                room_id=doc["room_id"],
                room_number=doc.get("room_number"),
                sender_type="staff",
                body=payload.note,
                booking_id=doc.get("booking_id"),
                sender_name=staff_name,
                request_id=request_id,
            )
            await _gr.emit_guest_requests_ping(tenant_id, doc["room_id"])
        except Exception as e:
            logger.warning(f"[room_qr] Error sending note to guest thread: {e}")

    try:
        from core.ws_rooms import tenant_broadcast_room
        from websocket_server import sio  # type: ignore

        # Task #367: same tenant broadcast room as the room_request:new emit.
        await sio.emit(
            "room_request:update",
            {
                "id": request_id,
                "status": update.get("status"),
            },
            room=tenant_broadcast_room(tenant_id),
        )
    except Exception:
        pass

    updated = await raw_db[source_collection].find_one({"_id": request_id, "tenant_id": tenant_id})
    return _serialize(updated)


# ═══════════════════════════════════════════════════════════════
# QR KOD ÜRETİMİ (staff)
# ═══════════════════════════════════════════════════════════════


@router.get("/api/rooms/{room_id}/qr-code")
async def room_qr_code(
    room_id: str,
    request: Request,
    current_user=Depends(get_current_user),
):
    """Oda için QR kod (URL + PNG base64)."""
    tenant_id = _tenant_of(current_user)
    room = await raw_db["rooms"].find_one({"id": room_id, "tenant_id": tenant_id})
    if not room:
        raise HTTPException(status_code=404, detail="Oda bulunamadı")

    salt = await _get_qr_salt(tenant_id)
    slug = await _hotel_slug(tenant_id)
    url = _guest_url_with_salt(request, tenant_id, room_id, salt, slug)
    png = generate_qr_code(url)
    return {
        "tenant_id": tenant_id,  # kanonik internal tenant kimliği — public URL için kullan
        "room_id": room_id,
        "room_number": room.get("room_number"),
        "url": url,
        "qr_png_base64": png,  # data:image/png;base64,...
        "token": _token_for(tenant_id, room_id, salt),
    }


@router.get("/api/rooms/qr-codes/bulk")
async def all_room_qr_codes(
    request: Request,
    current_user=Depends(get_current_user),
):
    """Tüm odalar için QR URL listesi (toplu yazdırma için).

    v95 — Projection (sadece gerekli alanlar) + tek to_list batch fetch.
    """
    tenant_id = _tenant_of(current_user)
    rooms = (
        await raw_db["rooms"]
        .find(
            {"tenant_id": tenant_id, "is_active": {"$ne": False}},
            {"_id": 0, "id": 1, "room_number": 1, "room_type": 1, "floor": 1, "property_id": 1},
        )
        .sort("room_number", 1)
        .to_list(2000)
    )
    salt = await _get_qr_salt(tenant_id)
    slug = await _hotel_slug(tenant_id)
    items = [
        {
            "room_id": room.get("id"),
            "room_number": room.get("room_number"),
            "room_type": room.get("room_type"),
            "floor": room.get("floor"),
            "property_id": room_property_id(tenant_id, room),
            "url": _guest_url_with_salt(request, tenant_id, room.get("id"), salt, slug),
        }
        for room in rooms
    ]
    scopes = {item["property_id"] for item in items}
    return {"items": items, "count": len(items), "property_id": next(iter(scopes)) if len(scopes) == 1 else None}


@router.post("/api/rooms/qr/rotate-secret")
async def rotate_room_qr_secret(
    current_user=Depends(get_current_user),
):
    """Bu tenant'ın oda-QR HMAC tuzunu döndürür (KVKK/güvenlik rotasyonu).

    Tenant-scoped: yalnız çağıranın tenant sırrı döner. Rotasyon sonrası bu
    tenant'a ait daha önce üretilmiş/yazdırılmış tüm QR tokenları
    `_verify_token` HMAC mismatch ile reddedilir; personel QR endpoint'inden
    yeniden basılmalıdır. Tuz değeri ASLA yanıtta dönmez (server-side sır).
    """
    tenant_id = _tenant_of(current_user)
    new_salt = secrets.token_hex(32)
    now = datetime.now(UTC).isoformat()
    existing = await raw_db[_QR_SALT_COLL].find_one({"tenant_id": tenant_id})
    version = int((existing or {}).get("version") or 0) + 1
    await raw_db[_QR_SALT_COLL].update_one(
        {"tenant_id": tenant_id},
        {
            "$set": {
                "tenant_id": tenant_id,
                "salt": new_salt,
                "version": version,
                "rotated_at": now,
                "rotated_by": getattr(current_user, "id", None),
            }
        },
        upsert=True,
    )
    return {"tenant_id": tenant_id, "version": version, "rotated_at": now, "rotated": True}
