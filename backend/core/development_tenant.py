"""The platform's development hotel: every module open, always.

The super-admin of the central platform has no real hotel. Its account lives
in an artificial hotel used to build and try the product, so nothing there may
look closed because of a plan, a store product or a switch.

The hotel is marked explicitly with ``is_development: true`` on its tenant
record. It is never guessed from "has a super-admin": an installation in a
real hotel creates its own super-admin inside that real hotel, whose plan and
add-ons must keep working normally. Only migration V015 and
``scripts/bootstrap_superadmin.py`` write the marker; no API accepts it.

A module added later needs no change here: the gates open any key for this
hotel. ``all_module_keys`` only decides which keys are listed in the module
map that screens read.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

DEVELOPMENT_FIELD = "is_development"


def is_development_tenant(tenant_doc: Any) -> bool:
    return isinstance(tenant_doc, dict) and tenant_doc.get(DEVELOPMENT_FIELD) is True


@lru_cache(maxsize=1)
def all_module_keys() -> frozenset[str]:
    """Every module key the server knows: plans, sub-modules, paid add-ons,
    gated routes, editions and store aliases."""
    from core.entitlement import ROUTE_MODULE_MAP
    from core.entitlements.registry import ENTITLEMENT_REGISTRY
    from core.helpers import AGENCY_EXTRANET_MODULE, MODULE_DEFAULTS
    from core.subscriptions import MODULE_ALIASES
    from domains.admin.subscription_models import ALL_SUBMODULE_KEYS, get_all_module_keys, get_plan_default_modules

    keys = {AGENCY_EXTRANET_MODULE, "parking", *MODULE_DEFAULTS, *ALL_SUBMODULE_KEYS, *get_all_module_keys(),
            *get_plan_default_modules("enterprise"), *ENTITLEMENT_REGISTRY, *MODULE_ALIASES}
    for module in ROUTE_MODULE_MAP.values():
        keys.update((module,) if isinstance(module, str) else module)
    return frozenset(keys)


def development_modules(tenant_doc: dict[str, Any]) -> dict[str, bool]:
    stored = tenant_doc.get("modules")
    return dict.fromkeys([*sorted(all_module_keys()), *(stored if isinstance(stored, dict) else ())], True)


async def prepare_development_accounting(db, tenant_id: str, *, actor: str) -> bool:
    """Standard chart of accounts plus the operational ledger link, which spa,
    POS and night-audit collections need. Same result as the accounting
    screen's set-up; existing accounts and a mapping someone already saved (on
    or off) stay as they are. Returns whether the link was switched on here."""
    from core.integrations.operational_gl_bridge import DEFAULT_MAPPING
    from domains.accounting.default_chart import DEFAULT_CHART_OF_ACCOUNTS, DEFAULT_MONETARY_ACCOUNTS, DEFAULT_PAYROLL_MAPPING
    from shared_kernel.gl_posting import normal_balance

    now = datetime.now(UTC).isoformat()
    for code, name, account_type, *balance in DEFAULT_CHART_OF_ACCOUNTS:
        await db.gl_accounts.update_one(
            {"tenant_id": tenant_id, "code": code},
            {"$setOnInsert": {
                "id": str(uuid.uuid4()), "tenant_id": tenant_id, "code": code, "name": name, "type": account_type,
                "normal_balance": balance[0] if balance else normal_balance(account_type),
                "parent_code": None, "active": True, "monetary": code in DEFAULT_MONETARY_ACCOUNTS,
                "created_at": now, "updated_at": now, "created_by": actor,
            }},
            upsert=True,
        )
    await db.payroll_gl_mapping.update_one(
        {"tenant_id": tenant_id},
        {"$setOnInsert": {"tenant_id": tenant_id, **DEFAULT_PAYROLL_MAPPING, "updated_at": now, "updated_by": actor}},
        upsert=True,
    )
    if await db.gl_operational_mappings.find_one({"tenant_id": tenant_id}, {"_id": 1}) is not None:
        return False
    await db.gl_operational_mappings.update_one(
        {"tenant_id": tenant_id},
        {"$setOnInsert": {**DEFAULT_MAPPING, "enabled": True, "tenant_id": tenant_id,
                          "created_at": now, "updated_at": now, "updated_by": actor}},
        upsert=True,
    )
    return True
