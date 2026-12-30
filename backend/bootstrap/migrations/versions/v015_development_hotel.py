"""Mark the platform's own hotel ("Syroce Yönetim") as the development hotel.

The central super-admin lives in an artificial hotel. Its plan and switches
made paid add-ons (Spa, HR...) look closed. The marker opens every module
there, see ``core.development_tenant``.

Runs on every database, also on installations in real hotels, so it is
deliberately narrow: only a tenant with exactly this name that holds a
super-admin account, and only when there is exactly one. Anything else is left
untouched; ``scripts/bootstrap_superadmin.py development-hotel`` marks a hotel
by hand.
"""

from __future__ import annotations

import logging

from bootstrap.migrations.base import Migration

logger = logging.getLogger(__name__)

PLATFORM_HOTEL_NAME = "Syroce Yönetim"
MARK = "v015_development_hotel"


async def _platform_hotel(db) -> str | None:
    names = {"$or": [{"property_name": PLATFORM_HOTEL_NAME}, {"name": PLATFORM_HOTEL_NAME}]}
    found = []
    async for tenant in db.tenants.find(names, {"_id": 0, "id": 1, "is_development": 1}):
        tenant_id = tenant.get("id")
        if not tenant_id or "is_development" in tenant:
            continue
        if await db.users.find_one({"tenant_id": tenant_id, "$or": [{"role": "super_admin"}, {"roles": "super_admin"}]}, {"_id": 1}):
            found.append(tenant_id)
    return found[0] if len(found) == 1 else None


class DevelopmentHotelMigration(Migration):
    version = "V015"
    description = "Mark the platform's own hotel as the development hotel"

    async def up(self, db) -> None:
        tenant_id = await _platform_hotel(db)
        if not tenant_id:
            return
        await db.tenants.update_one({"id": tenant_id}, {"$set": {"is_development": True, "development_marked_by": MARK}})
        # A convenience on top of the marker: the accounting screen offers the
        # same set-up, so a failure here must not stop the server from starting.
        try:
            from core.development_tenant import prepare_development_accounting

            await prepare_development_accounting(db, tenant_id, actor=MARK)
        except Exception:
            logger.warning("Development hotel is marked, but its accounting could not be prepared", exc_info=True)

    async def down(self, db) -> None:
        # Accounting records stay: journal entries may already use them.
        await db.tenants.update_many(
            {"development_marked_by": MARK},
            {"$unset": {"is_development": "", "development_marked_by": ""}},
        )


MIGRATION = DevelopmentHotelMigration()
