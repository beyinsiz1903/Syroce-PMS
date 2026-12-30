"""Marketplace subscription helpers.

A tenant has access to a module/integration when EITHER:
1. The module key exists in the tenant's plan-included modules, OR
2. There is an active (status=active, end_date > now) entry in
   the `tenant_subscriptions` collection.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from core.development_tenant import DEVELOPMENT_FIELD, is_development_tenant

logger = logging.getLogger(__name__)


def _db():
    """Raw, non-tenant-scoped DB. tenant_subscriptions stores tenant_id
    explicitly and we always filter on it manually."""
    from core.database import _raw_db

    return _raw_db


async def get_active_subscriptions(tenant_id: str) -> list[dict[str, Any]]:
    db = _db()
    now = datetime.now(UTC)
    cur = db.tenant_subscriptions.find(
        {
            "tenant_id": tenant_id,
            "$or": [
                {"status": "active", "end_date": None},
                {"status": "active", "end_date": {"$gt": now.isoformat()}},
                {"status": "past_due", "grace_until": {"$gt": now.isoformat()}},
            ],
        },
        {"_id": 0},
    )
    return [doc async for doc in cur]


# Canonical entitlement key → list of accepted marketplace product keys.
# Allows route-level checks (e.g. "mailing") to be satisfied by ANY of the
# matching marketplace SKUs (e.g. "mailing_starter" credit pack).
MODULE_ALIASES: dict[str, list[str]] = {
    "mailing": ["mailing", "mailing_starter", "mailing_pro"],
    "quick_id": ["quick_id", "quick_id_integration"],
    "af_sadakat": ["af_sadakat", "af_sadakat_loyalty"],
    "pos_fnb": ["pos_fnb", "pos_fnb_basic", "pos_fnb_pro"],
    "invoices": ["invoices", "general_accounting"],
}


async def active_products_by_tenant(tenant_ids: list[str]) -> dict[str, set[str]]:
    """Active store product keys per tenant (same status rule as
    tenant_has_module), one query for a whole list."""
    if not tenant_ids:
        return {}
    now = datetime.now(UTC).isoformat()
    cur = _db().tenant_subscriptions.find(
        {
            "tenant_id": {"$in": list(tenant_ids)},
            "$or": [
                {"status": "active", "end_date": None},
                {"status": "active", "end_date": {"$gt": now}},
                {"status": "past_due", "grace_until": {"$gt": now}},
            ],
        },
        {"_id": 0, "tenant_id": 1, "product_key": 1},
    )
    products: dict[str, set[str]] = {}
    async for doc in cur:
        products.setdefault(doc["tenant_id"], set()).add(doc.get("product_key"))
    return products


async def subscribed_tenant_ids(tenant_ids: list[str], module_key: str) -> set[str]:
    """Which of these tenants hold an active subscription for the module
    (any aliased SKU): one query for a whole list, same rule as
    tenant_has_module's subscription branch."""
    if not tenant_ids:
        return set()
    now = datetime.now(UTC).isoformat()
    cur = _db().tenant_subscriptions.find(
        {
            "tenant_id": {"$in": list(tenant_ids)},
            "product_key": {"$in": MODULE_ALIASES.get(module_key, [module_key])},
            "$or": [
                {"status": "active", "end_date": None},
                {"status": "active", "end_date": {"$gt": now}},
                {"status": "past_due", "grace_until": {"$gt": now}},
            ],
        },
        {"_id": 0, "tenant_id": 1},
    )
    return {doc["tenant_id"] async for doc in cur}


async def tenant_has_module(tenant_id: str, module_key: str) -> bool:
    """Return True if tenant has access to a module either via plan or
    an active marketplace subscription (any aliased SKU counts)."""
    db = _db()
    accepted_keys = MODULE_ALIASES.get(module_key, [module_key])

    tenant = await db.tenants.find_one(
        {"id": tenant_id},
        {"_id": 0, "modules": 1, DEVELOPMENT_FIELD: 1},
    )
    if is_development_tenant(tenant):
        return True
    if tenant:
        modules = tenant.get("modules") or {}
        if isinstance(modules, dict):
            for k in accepted_keys:
                if modules.get(k):
                    return True
        elif isinstance(modules, list):
            if any(k in modules for k in accepted_keys):
                return True

    now = datetime.now(UTC)
    sub = await db.tenant_subscriptions.find_one(
        {
            "tenant_id": tenant_id,
            "product_key": {"$in": accepted_keys},
            "$or": [
                {"status": "active", "end_date": None},
                {"status": "active", "end_date": {"$gt": now.isoformat()}},
                {"status": "past_due", "grace_until": {"$gt": now.isoformat()}},
            ],
        }
    )
    return sub is not None


async def ensure_indexes() -> None:
    db = _db()
    try:
        await db.marketplace_products.create_index("key", unique=True, name="uniq_product_key")
        await db.tenant_subscriptions.create_index(
            [("tenant_id", 1), ("product_key", 1)],
            name="idx_sub_tenant_product",
        )
        # Enforce single ACTIVE subscription per (tenant, product). Lookup
        # for trial idempotency and prevents concurrent double-grants.
        # Partial filter restricts uniqueness to active rows only — historic
        # cancelled/expired subs may coexist.
        await db.tenant_subscriptions.create_index(
            [("tenant_id", 1), ("product_key", 1)],
            unique=True,
            partialFilterExpression={"status": "active"},
            name="uniq_active_sub_per_tenant_product",
        )
        await db.tenant_subscriptions.create_index("status", name="idx_sub_status")
        await db.marketplace_orders.create_index("order_id", unique=True, name="uniq_order_id")
        # One subscription record per paid order — protects against
        # double-grant on callback replay.
        await db.tenant_subscriptions.create_index(
            "order_id",
            unique=True,
            sparse=True,
            name="uniq_sub_order_id",
        )
        await db.marketplace_orders.create_index("tenant_id", name="idx_order_tenant")
        await db.marketplace_quote_requests.create_index(
            [("tenant_id", 1), ("created_at", -1)], name="idx_quote_request_tenant_created"
        )
        await db.marketplace_quote_requests.create_index(
            [("status", 1), ("created_at", -1)], name="idx_quote_request_status_created"
        )
        await db.marketplace_quote_requests.create_index(
            [("follow_up_at", 1), ("status", 1)], name="idx_quote_request_follow_up"
        )
        await db.marketplace_quote_request_history.create_index(
            [("request_id", 1), ("changed_at", -1)], name="idx_quote_request_history"
        )
        await db.marketplace_quote_request_reads.create_index(
            [("user_id", 1), ("request_id", 1)], unique=True, name="idx_quote_read_user_request"
        )
        await db.marketplace_price_history.create_index([("product_key", 1), ("changed_at", -1)], name="idx_marketplace_price_history")
        await db.marketplace_provisioning.create_index("subscription_id", unique=True, name="uniq_marketplace_provisioning_subscription")
        await db.marketplace_setup_tasks.create_index([("tenant_id", 1), ("product_key", 1), ("status", 1)], name="idx_marketplace_setup_tasks")
        await db.marketplace_payment_methods.create_index([("tenant_id", 1), ("is_default", 1)], name="idx_marketplace_payment_default")
        await db.marketplace_renewal_attempts.create_index("attempt_key", unique=True, name="uniq_marketplace_renewal_attempt")
        await db.marketplace_refund_requests.create_index("order_id", unique=True, name="uniq_marketplace_refund_order")
        await db.marketplace_refund_requests.create_index([("status", 1), ("created_at", -1)], name="idx_marketplace_refund_status")
        await db.marketplace_credit_grants.create_index("order_id", unique=True, name="uniq_marketplace_credit_grant_order")
        # Atomic activation marker: any callback (paid OR trial) inserts
        # one row per order_id. Unique index makes concurrent/replayed
        # callbacks fail-fast on the second insert, preventing duplicate
        # entitlement grants in the "extend existing sub" branch where
        # tenant_subscriptions.order_id is not always written.
        await db.tenant_subscription_activations.create_index("order_id", unique=True, name="uniq_activation_order_id")
        # Outbound folio-charge idempotency: enforce uniqueness on the
        # caller-supplied external_ref scoped per (tenant, source).
        # Sparse so charges without external_ref are not constrained.
        await db.folio_charges.create_index(
            [("tenant_id", 1), ("source", 1), ("external_ref", 1)],
            unique=True,
            partialFilterExpression={"external_ref": {"$type": "string"}},
            name="uniq_folio_charge_external_ref",
        )

        # Entitlement Quota Deduplication & Index
        from core.entitlements.indexes import ensure_entitlement_indexes

        await ensure_entitlement_indexes(db)

    except Exception:
        logger.exception("[STARTUP] Entitlement quota index initialization failed")
        raise
