"""
Entitlement Enforcement Middleware
Intercepts API requests and enforces plan-based access + quota limits.
Integrates with metering to record usage events.

Uses pure ASGI middleware (not BaseHTTPMiddleware) to avoid event-loop
conflicts in async test runners and improve performance.
"""

import logging
import time
from datetime import UTC, datetime
from typing import Any

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse

from core.database import db
from core.development_tenant import DEVELOPMENT_FIELD, is_development_tenant
from core.metering import UsageEventType, record_usage

logger = logging.getLogger(__name__)

# ─── Route → Required Module Mapping ───
# First matching prefix wins (insertion order): specific prefixes come first.
# A tuple value = any one of those modules grants access.
ROUTE_MODULE_MAP: dict[str, str | tuple[str, ...]] = {
    # Agency Extranet (hotel side) is its own module, separate from the OTA
    # channel manager. Agency-portal calls carry no tenant and are not gated.
    "/api/marketplace/v1": "agency_extranet",
    "/api/marketplace/hotel/": "agency_extranet",
    "/api/marketplace/incoming-requests": "agency_extranet",
    # Rates & availability: shared with agencies or pushed to OTAs; either
    # module opens it (OTA connections and ARI pushes stay channel-manager).
    "/api/channel-manager/unified-rate-manager": ("channel_manager", "agency_extranet"),
    "/api/channel-manager": "channel_manager",
    "/api/cm/": "channel_manager",
    "/api/webhooks/exely": "channel_manager",
    "/api/webhooks/hotelrunner": "channel_manager",
    "/api/lockdown": "channel_manager",
    "/api/night-audit": "night_audit",
    "/api/pos/": "pos_fnb",
    "/api/revenue/": "revenue_management",
    "/api/rms/": "revenue_management",
    "/api/ai/": "ai",
    "/api/sales/": "sales_crm",
    "/api/groups/": "group_sales",
    "/api/loyalty/": "loyalty_program",
    "/api/analytics/gm": "gm_dashboards",
    # The remaining /api/marketplace/* routes are the hotel supplies market
    # (products, stock, purchase orders, suppliers, deliveries). It is not a
    # channel-manager product: every route carries the opt-in
    # hidden_marketplace feature check itself (domains/pms/marketplace_router).
    # Marketplace-purchased integration. Aliases (quick_id_integration)
    # are resolved inside core.subscriptions.tenant_has_module.
    "/api/quick-id/": "quick_id",
    # Add-on modules — sold separately, default OFF for all tiers.
    # Super-admin enables per-tenant from Admin > Modül Yönetimi.
    "/api/spa": "spa",
    "/api/mice": "mice",
    # Golf, like spa: a paid add-on, closed until the hotel is licensed.
    "/api/golf": "golf",
    # HR (personnel, shifts, leave, payroll) is an add-on as well. Its routes
    # also carry per-feature checks; this gate is the module licence itself.
    "/api/hr/": "hr",
    # General ledger and the books behind it come with the "invoices" module,
    # the same key the menu uses for Genel Muhasebe: plans without it (Mini,
    # PMS Lite) do not reach the ledger.
    "/api/gl/": "invoices",
    "/api/ap/": "invoices",
    "/api/budget": "invoices",
    "/api/fixed-assets": "invoices",
    "/api/payroll-gl/": "invoices",
    # Syroce Academy — add-on training module, default OFF for all tiers.
    "/api/academy/": "academy",
    # Syroce Contact Center — omnichannel add-on, default OFF for all tiers.
    "/api/contact-center/": "contact_center",
    # Alternate MICE entry-point in sales router (Meeting & Events).
    # Without this mapping, MICE-equivalent functionality is reachable
    # via /api/events/* even when the `mice` add-on is disabled.
    "/api/events/": "mice",
    # NOTE: /api/mailing/ is intentionally NOT entitlement-gated.
    # Mailing is sold as credit packs and is enforced at send-time
    # by the mailing credit balance check, not by route gating.
}

# Routes that are always allowed (no module check needed)
EXEMPT_PREFIXES = [
    "/api/auth/",
    "/api/health",
    "/api/admin/",
    "/api/subscription/",
    "/api/hotel/",
    "/api/demo/",
    "/api/settings/",
    "/api/system/",
    "/api/ops/",
    "/api/rbac/",
    "/api/permissions/",
    "/api/billing/",
    "/api/docs",
    "/api/openapi",
    "/api/pms-lite/",
]


def _get_token_from_headers(headers: list) -> str | None:
    """Extract JWT token from raw ASGI headers."""
    for key, value in headers:
        if key == b"authorization":
            val = value.decode("latin-1")
            if val.startswith("Bearer "):
                return val[7:]
    return None


def _decode_tenant_from_token(token: str) -> str | None:
    """Decode tenant_id from JWT.

    Uses the SAME secret as core.security so middleware and auth layer
    cannot diverge (which would silently bypass entitlement checks).
    """
    try:
        import jwt

        from core.security import JWT_SECRET

        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        return payload.get("tenant_id")
    except Exception:
        return None


def _decode_token_payload(token: str) -> dict | None:
    """Decode the full JWT payload (used to read user_id alongside tenant_id)."""
    try:
        import jwt

        from core.security import JWT_SECRET

        return jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    except Exception:
        return None


# Lightweight in-process TTL cache for super-admin lookups in the
# entitlement middleware. Entries expire after 60 seconds so role
# revocations are reflected reasonably quickly without hitting the DB
# on every API call.
_SUPER_ADMIN_CACHE: dict[str, tuple[bool, float]] = {}
_SUPER_ADMIN_TTL_SECONDS = 60.0
_SUPER_ADMIN_CACHE_MAX = 512


def _local_evict_super_admin(user_id: str | None = None) -> None:
    """Drop super-admin lookup cache entries on THIS worker only.

    Wired into the same user-doc invalidation flow that profile/password/
    role changes already trigger (``core.security.invalidate_user_doc_cache``
    locally + the ``auth_cache_pubsub`` listener cross-worker), so a role
    change is reflected fleet-wide within milliseconds instead of waiting
    up to ``_SUPER_ADMIN_TTL_SECONDS``.

    Like the user/tenant doc evictors, this is *evict-only* and never
    re-publishes — the listener calls it on receipt, so it must not loop.
    Crucially, only eviction crosses Redis: the authoritative super_admin
    decision is always re-read from the DB by ``_is_super_admin_user`` on
    the next request (fail-closed — Redis can never assert super_admin=True).
    """
    if user_id is None:
        _SUPER_ADMIN_CACHE.clear()
    else:
        _SUPER_ADMIN_CACHE.pop(user_id, None)


async def _is_super_admin_user(user_id: str) -> bool:
    """Return True if *user_id* corresponds to a super_admin user.

    Uses a small TTL cache so the middleware does not pay a DB roundtrip
    on every authenticated request.
    """
    if not user_id:
        return False
    now = time.time()
    cached = _SUPER_ADMIN_CACHE.get(user_id)
    if cached and (now - cached[1]) < _SUPER_ADMIN_TTL_SECONDS:
        return cached[0]
    try:
        from core.tenant_db import get_system_db

        # Legacy user docs may key by "user_id" instead of "id".
        doc = await get_system_db().users.find_one(
            {"$or": [{"id": user_id}, {"user_id": user_id}]},
            {"_id": 0, "role": 1, "roles": 1},
        )
    except Exception:
        return False
    is_sa = False
    if doc:
        if (doc.get("role") or "") == "super_admin":
            is_sa = True
        else:
            roles = doc.get("roles") or []
            if isinstance(roles, list) and "super_admin" in roles:
                is_sa = True
    # Bound cache size with a simple eviction of oldest entries.
    if len(_SUPER_ADMIN_CACHE) >= _SUPER_ADMIN_CACHE_MAX:
        try:
            oldest = min(_SUPER_ADMIN_CACHE.items(), key=lambda kv: kv[1][1])[0]
            _SUPER_ADMIN_CACHE.pop(oldest, None)
        except ValueError:
            pass
    _SUPER_ADMIN_CACHE[user_id] = (is_sa, now)
    return is_sa


def _match_route_module(path: str) -> str | tuple[str, ...] | None:
    """Find the required module for a given route path."""
    for prefix, module in ROUTE_MODULE_MAP.items():
        if path.startswith(prefix):
            return module
    return None


async def check_module_access(tenant_id: str, module: str) -> bool:
    """Public re-export of `_check_module_access` for use by routes that
    bypass the path-based middleware (e.g. B2B API-key endpoints whose
    tenant is resolved from an agency record, not a JWT)."""
    return await _check_module_access(tenant_id, module)


# Everything get_tenant_modules reads: the plan name decides PMS Lite, which
# a projection without it would silently treat as the default tier.
_MODULE_FIELDS = {"_id": 0, "id": 1, "modules": 1, "subscription_tier": 1, "subscription_plan": 1, "plan": 1, DEVELOPMENT_FIELD: 1}


async def _check_module_access(tenant_id: str, module: str) -> bool:
    """Check if tenant has access to the required module.

    Access granted when EITHER:
    1. The tenant's plan includes the module (legacy `modules` map), OR
    2. There is an active marketplace subscription for the module key
       (tenant_subscriptions, status=active, end_date in the future).
    """
    try:
        tenant_doc = await db.tenants.find_one({"id": tenant_id}, _MODULE_FIELDS)
        if not tenant_doc:
            return True

        # Same decision as effective_tenant_modules, without its store query on
        # every gated request: plan + flags, then aliases and subscriptions
        # (tenant_has_module), then the Agency Extranet transition.
        from core.helpers import AGENCY_EXTRANET_MODULE, get_tenant_modules
        from core.subscriptions import tenant_has_module

        if get_tenant_modules(tenant_doc).get(module, False):
            return True
        if await tenant_has_module(tenant_id, module):
            return True
        own = tenant_doc.get("modules")
        if module == AGENCY_EXTRANET_MODULE and not (isinstance(own, dict) and module in own):
            return await _check_module_access(tenant_id, "channel_manager")
        return False
    except Exception as e:
        # Fail CLOSED on errors so a transient DB outage cannot
        # silently grant access to paid modules. The middleware only
        # reaches this code path when a route IS module-gated.
        logger.error(f"Entitlement check error for module={module}: {e}")
        return False


async def effective_tenant_modules_many(tenant_docs: list[dict]) -> list[dict[str, bool]]:
    """Module map per tenant as the server enforces it (tenant_has_module):
    plan + module flags (get_tenant_modules), store product aliases mapped
    to their canonical key (e.g. quick_id_integration -> quick_id), and Agency
    Extranet reached through a store subscription — its own, or, until set
    explicitly, the channel manager's. Menus, sessions and the module screens
    use this so they show what the server allows. One query for the list."""
    from core import subscriptions
    from core.helpers import AGENCY_EXTRANET_MODULE as AE
    from core.helpers import get_tenant_modules

    def own_flags(doc):
        own = doc.get("modules")
        return own if isinstance(own, dict) else {}

    def aliases(key):
        return subscriptions.MODULE_ALIASES.get(key, [key])

    results = [get_tenant_modules(doc) for doc in tenant_docs]
    for doc, mods in zip(tenant_docs, results):
        own = own_flags(doc)
        for canonical, names in subscriptions.MODULE_ALIASES.items():
            if not mods.get(canonical) and any(own.get(name) for name in names):
                mods[canonical] = True

    open_keys = [*subscriptions.MODULE_ALIASES, AE]
    ids = [doc["id"] for doc, mods in zip(tenant_docs, results) if doc.get("id") and any(not mods.get(key) for key in open_keys)]
    products = await subscriptions.active_products_by_tenant(ids) if ids else {}
    for doc, mods in zip(tenant_docs, results):
        bought = products.get(doc.get("id"), set())
        if not bought:
            continue
        for canonical in subscriptions.MODULE_ALIASES:
            if not mods.get(canonical) and bought & set(aliases(canonical)):
                mods[canonical] = True
        if not mods.get(AE):
            inherits = AE not in own_flags(doc)
            if bought & set(aliases(AE)) or (inherits and bought & set(aliases("channel_manager"))):
                mods[AE] = True
    return results


async def effective_tenant_modules(tenant_doc: dict) -> dict[str, bool]:
    return (await effective_tenant_modules_many([tenant_doc]))[0]


async def require_tenant_module(tenant_id: str, module: str, detail: str) -> None:
    """Endpoint-level gate for one action inside a screen several modules open
    (e.g. rates: OTA push needs the channel manager, agency sharing needs
    Agency Extranet). Same decision and 403 shape as the middleware."""
    from fastapi import HTTPException

    if not await _check_module_access(tenant_id, module):
        raise HTTPException(status_code=403, detail={
            "detail": detail, "error_code": "ENTITLEMENT_DENIED",
            "required_module": module, "upgrade_url": "/settings?tab=subscription",
        })


class EntitlementMiddleware:
    """Pure ASGI middleware for entitlement enforcement.
    1. Records API usage per tenant (metering)
    2. Enforces module-level access based on tenant plan
    3. Adds X-Tenant-ID and X-Response-Time-Ms headers
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET")

        # Skip non-API routes
        if not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return

        # Skip exempt routes
        for prefix in EXEMPT_PREFIXES:
            if path.startswith(prefix):
                await self.app(scope, receive, send)
                return

        # Skip OPTIONS
        if method == "OPTIONS":
            await self.app(scope, receive, send)
            return

        # Extract tenant + user from token
        raw_headers = scope.get("headers", [])
        token = _get_token_from_headers(raw_headers)
        tenant_id = None
        user_id = None
        if token:
            payload = _decode_token_payload(token)
            if payload:
                tenant_id = payload.get("tenant_id")
                user_id = payload.get("user_id")

        # Record API usage (fire-and-forget)
        if tenant_id:
            try:
                await record_usage(tenant_id, UsageEventType.API_CALL)
            except Exception:
                pass

        # Module enforcement (super_admin bypasses paid-module gating)
        if tenant_id:
            required_module = _match_route_module(path)
            if required_module:
                if user_id and await _is_super_admin_user(user_id):
                    allowed = True
                else:
                    candidates = required_module if isinstance(required_module, tuple) else (required_module,)
                    allowed = False
                    for candidate in candidates:
                        if await _check_module_access(tenant_id, candidate):
                            allowed = True
                            break
                if not allowed:
                    resp = JSONResponse(
                        status_code=403,
                        content={
                            "detail": f"Bu ozellik planınıza dahil degil: {' / '.join(candidates)}",
                            "error_code": "ENTITLEMENT_DENIED",
                            "required_module": candidates[0] if len(candidates) == 1 else list(candidates),
                            "upgrade_url": "/settings?tab=subscription",
                        },
                    )
                    await resp(scope, receive, send)
                    return

        # Wrap send to inject response headers
        start = time.time()

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if tenant_id:
                    headers.append("X-Tenant-ID", tenant_id)
                elapsed_ms = (time.time() - start) * 1000
                headers.append("X-Response-Time-Ms", f"{elapsed_ms:.1f}")
            await send(message)

        await self.app(scope, receive, send_with_headers)


async def check_quota(tenant_id: str, resource: str) -> dict[str, Any]:
    """Check if tenant is within quota limits.
    Uses _raw_db for cross-tenant admin queries.

    Returns: {"allowed": bool, "current": int, "limit": int|None, "resource": str}
    """
    from core.database import _raw_db
    from domains.admin.subscription_models import SUBSCRIPTION_PLANS, SubscriptionTier

    tenant = await _raw_db.tenants.find_one({"id": tenant_id}, {"_id": 0, "subscription_tier": 1, DEVELOPMENT_FIELD: 1})
    if not tenant:
        return {"allowed": True, "current": 0, "limit": None, "resource": resource}

    tier = (tenant.get("subscription_tier") or "basic").lower()
    tier_map = {"pro": "professional", "ultra": "enterprise"}
    tier = tier_map.get(tier, tier)

    # The development hotel has no plan ceiling: count as Enterprise.
    if is_development_tenant(tenant):
        tier = "enterprise"

    try:
        plan = SUBSCRIPTION_PLANS[SubscriptionTier(tier)]
    except (ValueError, KeyError):
        return {"allowed": True, "current": 0, "limit": None, "resource": resource}

    if resource == "rooms":
        current = await _raw_db.rooms.count_documents({"tenant_id": tenant_id})
        limit = plan.max_rooms
    elif resource == "users":
        current = await _raw_db.users.count_documents({"tenant_id": tenant_id})
        limit = plan.max_users
    else:
        return {"allowed": True, "current": 0, "limit": None, "resource": resource}

    return {
        "allowed": limit is None or current < limit,
        "current": current,
        "limit": limit,
        "resource": resource,
    }


async def get_tenant_entitlements(tenant_id: str) -> dict[str, Any]:
    """Get full entitlement view for a tenant.
    Uses _raw_db for cross-tenant admin queries.
    """
    from core.database import _raw_db
    from domains.admin.subscription_models import SUBSCRIPTION_PLANS, SubscriptionTier

    tenant = await _raw_db.tenants.find_one({"id": tenant_id}, {"_id": 0})
    if not tenant:
        return {"error": "Tenant not found"}

    tier = (tenant.get("subscription_tier") or "basic").lower()
    tier_map = {"pro": "professional", "ultra": "enterprise"}
    tier = tier_map.get(tier, tier)

    try:
        plan = SUBSCRIPTION_PLANS[SubscriptionTier(tier)]
    except (ValueError, KeyError):
        plan = SUBSCRIPTION_PLANS[SubscriptionTier.BASIC]

    modules = await effective_tenant_modules(tenant)

    # Quota checks
    rooms_quota = await check_quota(tenant_id, "rooms")
    users_quota = await check_quota(tenant_id, "users")

    # Subscription status
    sub_end = tenant.get("subscription_end_date")
    sub_status = tenant.get("subscription_status", "active")
    is_expired = False
    if sub_end:
        try:
            end_dt = datetime.fromisoformat(sub_end.replace("Z", "+00:00"))
            if datetime.now(UTC) > end_dt:
                is_expired = True
                sub_status = "expired"
        except Exception:
            pass

    return {
        "tenant_id": tenant_id,
        "property_name": tenant.get("property_name"),
        "tier": tier,
        "plan_name": plan.name,
        "subscription_status": sub_status,
        "is_expired": is_expired,
        "modules": modules,
        "quotas": {
            "rooms": rooms_quota,
            "users": users_quota,
        },
        "plan_limits": {
            "max_rooms": plan.max_rooms,
            "max_users": plan.max_users,
            "support_level": plan.support_level,
        },
    }
