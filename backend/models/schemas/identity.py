"""Auto-split from schemas.py — domain: identity."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from models.enums import (
    UserRole,
)


class Tenant(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    hotel_id: str | None = None  # 6-digit human-friendly ID (e.g. "482917")
    property_name: str
    property_type: str | None = "hotel"
    contact_email: str | None = None
    contact_phone: str | None = None
    address: str | None = None
    total_rooms: int | None = 50
    subscription_status: str = "active"
    subscription_start_date: str | None = None
    subscription_end_date: str | None = None
    subscription_tier: str | None = "basic"
    plan: str = "core_small_hotel"
    subscription_plan: str | None = None
    location: str | None = None
    amenities: list[str] = []
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    modules: dict[str, bool] = Field(
        default_factory=lambda: {
            "pms": True,
            "reports": True,
            "invoices": True,
            "ai": True,
        }
    )
    features: dict[str, bool] | None = None
    # Property profiles may intentionally hide navigation groups/items.  These
    # fields must survive login/session serialization so the application shell
    # can rebuild the same menu after a page refresh.
    hidden_nav_groups: list[str] = Field(default_factory=list)
    hidden_nav_items: list[str] = Field(default_factory=list)
    # Compact setup presets can be fail-closed: only these navigation entries
    # are exposed, even when the global catalogue grows later.
    visible_nav_items: list[str] = Field(default_factory=list)
    nav_group_labels: dict[str, str] = Field(default_factory=dict)
    nav_item_labels: dict[str, str] = Field(default_factory=dict)
    # Zincir oteller ayrı tenant olarak kalır; ortak chain_id yalnızca
    # yetkili, salt-okunur konsolidasyon kapsamını belirler.
    chain_id: str | None = None
    is_chain_headquarters: bool = False
    # Platform's own artificial hotel: every module is open there
    # (core.development_tenant). Never set for a real hotel.
    is_development: bool = False


class User(BaseModel):
    model_config = ConfigDict(extra="allow")  # Changed from "ignore" to "allow" to fix tenant_id loading
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    tenant_id: str | None = None  # Hotel ID
    agency_id: str | None = None  # Agency ID (new for agency users)
    email: EmailStr
    username: str | None = None  # Login username (unique within tenant)
    name: str
    role: UserRole
    phone: str | None = None
    is_active: bool = True
    email_verified: bool = False
    email_verified_at: datetime | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    password: str | None = Field(None, exclude=True)  # Exclude password from responses
    # Task #28: rol-bazlı izinlere ek olarak kullanıcıya tek tek verilen
    # operasyon-seviyesi izinler (ör. "send_urgent_message"). Boş liste
    # default — geriye dönük uyumlu, yalnız adminler doldurur.
    granted_permissions: list[str] = Field(default_factory=list)
    module_scopes: list[str] | None = None
    page_access: dict[str, bool] = Field(default_factory=dict)
    # Hotel-administered, per-user guest-data visibility.  This is separate
    # from role permissions: two front-desk users may have different masking.
    guest_data_visibility: dict[str, str] = Field(default_factory=dict)
    effective_permissions: list[str] = Field(default_factory=list)
    # Süperadminin kendi hesabından çıkmadan belirli bir otelin çalışma
    # alanına geçebilmesi için sunucu tarafından türetilen, salt-okunur oturum
    # bağlamı. Bu alanlar kullanıcı belgesine yazılmaz; yalnızca imzalı kısa
    # ömürlü bağlam token'ı doğrulandıktan sonra response modeline eklenir.
    is_impersonating: bool = False
    actor_tenant_id: str | None = None
    impersonated_tenant_name: str | None = None
    impersonation_expires_at: int | None = None


# Helper function (defined after User class)
def _ensure_hotel_context(user: User):
    """Ensure user has hotel/tenant context"""
    if not getattr(user, "tenant_id", None):
        raise HTTPException(status_code=403, detail="Hotel context required")


class TenantRegister(BaseModel):
    property_name: str
    property_type: str | None = "city_hotel"
    email: EmailStr
    password: str
    name: str
    username: str | None = None  # Optional; if not provided, derived from email local-part
    phone: str
    address: str
    location: str | None = None
    total_rooms: int | None = None
    description: str | None = None
    subscription_days: int | None = None
    subscription_plan: str | None = None
    subscription_tier: str | None = "basic"
    # Per-tenant module overrides selected during registration. When provided
    # they are merged on top of property-type / tier defaults so the operator
    # can hand-pick which top-level modules and sub-modules (e.g. `pms.frontdesk`,
    # `pms.cashier`) are visible. Missing keys fall back to defaults.
    modules: dict[str, bool] | None = None
    # Kanal yoneticisi altyapisi secimi (super_admin tesis olustururken). None =
    # otomatik tespit; explicit deger fail-closed olarak yalnizca o saglayiciya baglar.
    channel_manager_provider: Literal["exely", "hotelrunner"] | None = None
    # standalone: bağımsız otel, new_chain: yeni zincirin merkezi,
    # existing_chain: daha önce oluşturulmuş zincire bağlı tesis.
    chain_mode: Literal["standalone", "new_chain", "existing_chain"] = "standalone"
    chain_id: str | None = None
    chain_name: str | None = None
    commercial_quote: CommercialQuote | None = None


class CommercialQuoteLineItem(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    module_key: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=160)
    monthly: float = Field(ge=0)
    setup: float = Field(ge=0)
    included: bool = False
    usage_note: str | None = Field(default=None, max_length=500)


class NegotiatedAddonPrice(BaseModel):
    """An explicit EUR agreement, not an inferred conversion of store prices."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)
    monthly: float = Field(ge=0)
    setup: float = Field(ge=0)
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("monthly", "setup")
    @classmethod
    def require_cents(cls, value):
        cents = Decimal(str(value)) * 100
        if cents != cents.to_integral_value():
            raise ValueError("Fiyat en fazla iki ondalık basamak içerebilir")
        return value


class CommercialQuote(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    pricing_version: str = Field(min_length=1, max_length=40)
    currency: Literal["EUR"] = "EUR"
    plan_key: Literal["mini", "basic", "professional", "enterprise"]
    plan_label: str = Field(min_length=1, max_length=80)
    base_monthly: float = Field(ge=0)
    addon_monthly: float = Field(ge=0)
    list_monthly_total: float = Field(ge=0)
    list_setup_total: float = Field(ge=0)
    final_monthly_total: float = Field(ge=0)
    final_setup_total: float = Field(ge=0)
    override_reason: str | None = Field(default=None, max_length=1000)
    line_items: list[CommercialQuoteLineItem] = Field(default_factory=list, max_length=100)
    negotiated_addon_prices: dict[Literal["hr", "golf", "parking"], NegotiatedAddonPrice] = Field(default_factory=dict)
    included_addon: Literal["spa", "mice", "hr"] | None = None
    quoted_at: datetime | None = None
    quoted_by: str | None = None

    @model_validator(mode="after")
    def require_override_reason(self):
        changed = abs(self.final_monthly_total - self.list_monthly_total) > 0.001 or abs(self.final_setup_total - self.list_setup_total) > 0.001
        if changed and not (self.override_reason or "").strip():
            raise ValueError("Fiyat değişikliği nedeni zorunludur")
        return self


TenantRegister.model_rebuild()


class GuestRegister(BaseModel):
    email: EmailStr
    password: str
    name: str
    phone: str


class UserLogin(BaseModel):
    """Hotel staff login. Either (hotel_id + username) or legacy email is accepted."""

    hotel_id: str | None = None
    username: str | None = None
    email: EmailStr | None = None  # Legacy fallback (guest login still uses email)
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: User
    tenant: Tenant | None = None
    # 2FA challenge: when True, access_token is empty and the client
    # must POST /auth/2fa/verify with `challenge_token` + 6-digit code
    # to obtain a real access_token.
    requires_2fa: bool = False
    challenge_token: str | None = None
    # V3 (Syroce mobil): long-lived refresh token for the mobile app.
    # Optional so legacy/web flows that don't ask for one don't break.
    # When present the client should store it in SecureStore and POST
    # it (in the body) to /api/auth/refresh-token to rotate the access
    # token without a fresh password prompt.
    refresh_token: str | None = None
    # Access-token lifetime in seconds — lets the mobile client schedule
    # its proactive refresh exactly instead of hard-coding 15 min.
    expires_in: int | None = None


class NotificationPreferences(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: str
    email_notifications: bool = True
    whatsapp_notifications: bool = False
    in_app_notifications: bool = True
    booking_updates: bool = True
    promotional: bool = True
    room_service_updates: bool = True
