"""Idempotent demo user seeder.

Ensures the credentials shown on the login screen
(hotel_id=100001, username=demo, password=demo123) always work,
even if the database is recreated or the user is accidentally removed.

Safe to run multiple times — only inserts when missing, never overwrites
an existing user's password. In production it does nothing unless
ALLOW_DEMO_SEED=1 or DEMO_MODE=1 is set (see demo_user_allowed).
"""

import logging
import os
import uuid
from datetime import UTC, datetime

from motor.motor_asyncio import AsyncIOMotorDatabase

logger = logging.getLogger(__name__)

DEMO_HOTEL_ID = "100001"
DEMO_USERNAME = "demo"
DEMO_PASSWORD = "demo123"


def demo_user_allowed() -> bool:
    """The demo account has a public password and the super_admin role.

    Outside production it is always seeded (local dev, CI, stress suites).
    In production it is created only when the operator opts in with
    ALLOW_DEMO_SEED=1 or DEMO_MODE=1 (same flags as seed_pilot_demo_hotel),
    so a live hotel never gets a super-admin anyone can sign in to.
    """
    from infra.production_config import is_production_env

    if not is_production_env():
        return True
    return os.environ.get("ALLOW_DEMO_SEED") == "1" or os.environ.get("DEMO_MODE") == "1"


async def ensure_demo_user(db: AsyncIOMotorDatabase) -> None:
    if not demo_user_allowed():
        logger.info("ensure_demo_user: skipped in production (set ALLOW_DEMO_SEED=1 to enable)")
        return
    try:
        # v42 Bug BH: bootstrap script runs without tenant context. Use the
        # raw system DB so STRICT_TENANT_MODE=true does not block the lookup.
        from core.tenant_db import get_system_db

        sys_db = get_system_db()
        tenant = await sys_db.tenants.find_one({"hotel_id": DEMO_HOTEL_ID})
        if not tenant:
            logger.info("ensure_demo_user: no tenant with hotel_id=%s, skipping", DEMO_HOTEL_ID)
            return

        tenant_id = tenant.get("id") or tenant.get("tenant_id") or str(tenant.get("_id"))
        existing = await sys_db.users.find_one({"tenant_id": tenant_id, "username": DEMO_USERNAME})
        if existing:
            return

        from core.security import hash_password

        now = datetime.now(UTC).isoformat()
        await sys_db.users.insert_one(
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tenant_id,
                "agency_id": None,
                "email": "demo@syroce.com",
                "name": "Demo Kullanıcı",
                "role": "super_admin",
                "phone": "+905555555555",
                "is_active": True,
                "email_verified": True,
                "email_verified_at": now,
                "hashed_password": hash_password(DEMO_PASSWORD),
                "created_at": now,
                "username": DEMO_USERNAME,
            }
        )
        logger.info("ensure_demo_user: created demo user (tenant=%s, hotel_id=%s)", tenant_id, DEMO_HOTEL_ID)
    except Exception as exc:
        logger.warning("ensure_demo_user skipped: %s", exc)
