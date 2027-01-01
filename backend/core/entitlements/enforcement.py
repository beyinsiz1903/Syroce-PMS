import logging
from datetime import UTC, datetime
from typing import Callable

from fastapi import Depends, HTTPException
from starlette.requests import Request

from core.database import db
from core.development_tenant import DEVELOPMENT_FIELD, is_development_tenant
from core.entitlements.registry import get_module_definition
from core.security import get_current_user
from core.subscriptions import tenant_has_module
from models.schemas import User

logger = logging.getLogger(__name__)

# Kurumsal is sold with every module included; these come in full, not as the
# base edition other plans or a Basic SKU give.
ENTERPRISE_FULL_MODULES = frozenset({"hr", "pos_fnb", "spa", "mice"})


async def _module_enabled(tenant_id: str, module_key: str) -> bool:
    """Plan defaults + module flags + store subscription: the same decision
    as the central check and the menu. tenant_has_module alone sees only
    explicit flags and subscriptions, so a module that comes with the plan
    would be refused once enforcement is switched on. Says nothing about
    the edition (see get_tenant_active_editions)."""
    if await tenant_has_module(tenant_id, module_key):
        return True
    return await _plan_includes(tenant_id, module_key)


async def _plan_includes(tenant_id: str, module_key: str) -> bool:
    from core import subscriptions
    from core.entitlement import _MODULE_FIELDS, effective_tenant_modules

    # Same raw database handle as tenant_has_module (one seam for tests).
    tenant = await subscriptions._db().tenants.find_one({"id": tenant_id}, _MODULE_FIELDS)
    return bool(tenant) and bool((await effective_tenant_modules({"id": tenant_id, **tenant})).get(module_key))


async def _is_development(tenant_id: str) -> bool:
    from core import subscriptions

    return is_development_tenant(await subscriptions._db().tenants.find_one({"id": tenant_id}, {"_id": 0, DEVELOPMENT_FIELD: 1}))


async def _is_enterprise(tenant_id: str) -> bool:
    from core import subscriptions
    from core.helpers import tenant_plan_tier

    tenant = await subscriptions._db().tenants.find_one({"id": tenant_id}, {"_id": 0, "subscription_tier": 1, "subscription_plan": 1, "plan": 1})
    return bool(tenant) and tenant_plan_tier(tenant) == "enterprise"


async def get_tenant_active_editions(tenant_id: str, module_key: str) -> list[str]:
    """
    Returns the list of active edition keys (e.g. ['basic', 'pro'])
    a tenant has for a given module.
    It checks both the legacy tenant 'modules' field (if we migrate it, it would act as basic or pro)
    and the `tenant_subscriptions` collection.
    """
    now = datetime.now(UTC)
    subs = await db.tenant_subscriptions.find(
        {
            "tenant_id": tenant_id,
            "status": "active",
            "$or": [
                {"end_date": None},
                {"end_date": {"$gt": now.isoformat()}},
            ],
            "product_key": {"$regex": f"^{module_key}(?:_|$)"},
        },
        {"_id": 0, "product_key": 1},
    ).to_list(100)

    editions = []
    for sub in subs:
        pk = sub.get("product_key", "")
        # e.g. pos_fnb_pro -> edition is 'pro'
        if pk == module_key:
            # Legacy full-module subscriptions keep their Pro access even
            # when a newer onboarding Basic flag is also present.
            editions.append("pro")
        elif pk.startswith(f"{module_key}_"):
            editions.append(pk[len(module_key) + 1 :])

    # The development hotel tries every feature: always the full edition.
    if "pro" not in editions and await _is_development(tenant_id):
        editions.append("pro")

    if "pro" not in editions and module_key in ENTERPRISE_FULL_MODULES and await _is_enterprise(tenant_id) \
            and await _module_enabled(tenant_id, module_key):
        editions.append("pro")

    # No edition subscription. Using the module is not owning Pro:
    if not editions:
        if await tenant_has_module(tenant_id, module_key):
            if module_key == "pos_fnb":
                tenant = await db.tenants.find_one({"id": tenant_id}, {"_id": 0, "modules": 1})
                flags = (tenant or {}).get("modules")
                if isinstance(flags, dict) and flags.get("pos_fnb_basic") and not (flags.get("pos_fnb") or flags.get("pos_fnb_pro")):
                    # The creation wizard explicitly grants the Basic SKU.
                    # It opens POS, but not KDS/inventory or the Pro quotas.
                    return ["basic"]
            # An explicit module flag or legacy subscription: kept as 'pro' so
            # existing hotels are not downgraded (unchanged behaviour).
            editions.append("pro")
        elif await _plan_includes(tenant_id, module_key):
            # Access that only comes with the plan is the base edition: no Pro
            # features, base quotas.
            editions.append("basic")

    return editions


async def tenant_has_feature(tenant_id: str, module_key: str, feature_key: str) -> bool:
    """Check if the tenant has a specific feature for the given module."""
    editions = await get_tenant_active_editions(tenant_id, module_key)
    if not editions:
        return False

    module_def = get_module_definition(module_key)
    if not module_def:
        # If no definition is found, we fall back to strict rejection.
        return False

    for ed in editions:
        edition_def = module_def.editions.get(ed)
        if edition_def and feature_key in edition_def.features:
            return True

    return False


async def get_tenant_limit(tenant_id: str, module_key: str, limit_key: str) -> int | None:
    """
    Get the highest limit for a given limit_key across all active editions
    the tenant has for the module.
    """
    editions = await get_tenant_active_editions(tenant_id, module_key)
    if not editions:
        return 0

    module_def = get_module_definition(module_key)
    if not module_def:
        return 0

    max_limit = -1
    for ed in editions:
        edition_def = module_def.editions.get(ed)
        if edition_def and limit_key in edition_def.limits:
            limit_val = edition_def.limits[limit_key]
            # None or 0 means unlimited in some contexts, but let's assume integers
            if limit_val > max_limit:
                max_limit = limit_val

    return max_limit if max_limit >= 0 else 0


import os

# ─── FASTAPI DEPENDENCIES ───


def require_module(module_key: str) -> Callable:
    async def _require_module(request: Request, current_user: User = Depends(get_current_user)):
        has_access = await _module_enabled(current_user.tenant_id, module_key)
        if not has_access:
            mode = os.environ.get("ENTITLEMENT_ENFORCEMENT_MODE", "observe")
            if mode == "observe":
                logger.warning(f"[ENTITLEMENT_OBSERVE] Tenant {current_user.tenant_id} blocked for {module_key} but allowed due to observe mode.")
                return
            raise HTTPException(
                status_code=403,
                detail=f"Bu islem icin {module_key} modulu gereklidir.",
            )

    return _require_module


def require_feature(module_key: str, feature_key: str) -> Callable:
    async def _require_feature(request: Request, current_user: User = Depends(get_current_user)):
        has_feature = await tenant_has_feature(current_user.tenant_id, module_key, feature_key)
        if not has_feature:
            mode = os.environ.get("ENTITLEMENT_ENFORCEMENT_MODE", "observe")
            if mode == "observe":
                logger.warning(f"[ENTITLEMENT_OBSERVE] Tenant {current_user.tenant_id} blocked for feature {feature_key} but allowed due to observe mode.")
                return
            raise HTTPException(
                status_code=403,
                detail=f"Bu islem icin {module_key} ({feature_key}) ozelligi gereklidir. Lutfen planinizi yukseltin.",
            )

    return _require_feature


def require_limit(module_key: str, limit_key: str, current_count_resolver: Callable) -> Callable:
    """
    To use this, pass a callable that takes the current FastAPI dependencies (like `request`, `current_user`)
    and returns the current usage count.
    Currently, we will just provide the limit getter, and let the endpoint check it manually to avoid
    complex dynamic dependencies.
    """
    # Alternative: it's often easier to check limits inside the router logic
    # instead of a Depends, because counting usage might require DB queries.
    pass
