"""Keep golf and HR open for hotels that already use them.

Golf and HR were reachable by every hotel before they became licensed
add-ons. A hotel that already holds golf or HR records keeps the module: the
flag is written only where the hotel has data and has no explicit flag yet,
so a module an admin switched off stays off and an unused module stays closed.
"""

from __future__ import annotations

from bootstrap.migrations.base import Migration

# Module -> collections whose records show the hotel already uses it.
EVIDENCE: dict[str, tuple[str, ...]] = {
    "golf": ("golf_courses", "golf_tee_bookings", "golf_players"),
    "hr": ("staff", "payroll_runs", "hr_departments", "hr_positions"),
}
MARK = "v014_addon_grandfather"


async def _uses(db, tenant_id: str, collections: tuple[str, ...]) -> bool:
    for name in collections:
        if await db[name].find_one({"tenant_id": tenant_id}, {"_id": 1}):
            return True
    return False


class AddonModuleGrandfatherMigration(Migration):
    version = "V014"
    description = "Grandfather golf and HR for hotels that already use them"

    async def up(self, db) -> None:
        async for tenant in db.tenants.find({}, {"_id": 0, "id": 1, "modules": 1}):
            tenant_id = tenant.get("id")
            if not tenant_id:
                continue
            modules = tenant.get("modules") if isinstance(tenant.get("modules"), dict) else {}
            granted = [
                module
                for module, collections in EVIDENCE.items()
                if module not in modules and await _uses(db, tenant_id, collections)
            ]
            if granted:
                await db.tenants.update_one(
                    {"id": tenant_id},
                    {
                        "$set": {f"modules.{module}": True for module in granted},
                        "$addToSet": {"module_grants_by_migration": {"$each": [f"{MARK}:{m}" for m in granted]}},
                    },
                )

    async def down(self, db) -> None:
        # Only the flags this migration wrote are removed.
        for module in EVIDENCE:
            tag = f"{MARK}:{module}"
            await db.tenants.update_many(
                {"module_grants_by_migration": tag},
                {"$unset": {f"modules.{module}": ""}, "$pull": {"module_grants_by_migration": tag}},
            )


MIGRATION = AddonModuleGrandfatherMigration()
