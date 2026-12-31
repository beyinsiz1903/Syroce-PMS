"""
Cache Warmer - Pre-warm critical endpoints for instant response
Runs on startup and periodically refreshes cache
"""

import logging

logger = logging.getLogger(__name__)
import asyncio
from datetime import UTC, datetime, timedelta


class CacheWarmer:
    """Pre-warm cache for instant response"""

    def __init__(self, db):
        self.db = db
        self.cache = {}
        self.last_refresh = {}

    async def warm_all_caches(self, tenant_id: str):
        """Warm all critical caches"""
        logger.info(f"🔥 Warming caches for tenant: {tenant_id}")

        # Run all warming tasks in parallel
        await asyncio.gather(
            self.warm_rooms_cache(tenant_id),
            self.warm_dashboard_cache(tenant_id),
            self.warm_housekeeping_endpoints(tenant_id),
            self.warm_frontdesk_endpoints(tenant_id),
            return_exceptions=True,
        )

        logger.info(f"✅ Cache warming complete for tenant: {tenant_id}")

    def invalidate(self, *cache_keys: str) -> int:
        """Drop cache entries by key. Returns number of entries removed.

        Use after a mutation that would make a warmed entry stale (e.g.
        renaming a guest → ``invalidate(f"rooms:{tenant_id}")``).
        Safe to call with keys that aren't present.
        """
        removed = 0
        for k in cache_keys:
            if k in self.cache:
                del self.cache[k]
                removed += 1
        return removed

    async def warm_housekeeping_endpoints(self, tenant_id: str):
        """Pre-call housekeeping endpoints so their @cached results are hot.
        First user click on the Housekeeping tab returns from cache instantly."""
        try:
            # Lightweight user shim — cached() only reads .tenant_id from current_user
            fake_user = type("CacheWarmUser", (), {"tenant_id": tenant_id, "role": "admin"})()

            # Lazy imports to avoid circular dependencies at module load
            from routers.housekeeping import (
                get_arrival_rooms,
                get_due_out_rooms,
                get_housekeeping_tasks,
                get_room_blocks,
                get_room_status_board,
                get_stayover_rooms,
            )

            await asyncio.gather(
                get_housekeeping_tasks(status=None, current_user=fake_user),
                get_room_status_board(current_user=fake_user),
                get_due_out_rooms(current_user=fake_user),
                get_stayover_rooms(current_user=fake_user),
                get_arrival_rooms(current_user=fake_user),
                get_room_blocks(room_id=None, status="active", from_date=None, to_date=None, current_user=fake_user),
                return_exceptions=True,
            )
            logger.info("  ✅ Housekeeping endpoints pre-warmed")
        except Exception as e:
            logger.info(f"  ❌ Housekeeping warming failed: {e}")

    async def warm_frontdesk_endpoints(self, tenant_id: str):
        """Pre-call front desk endpoints (arrivals, departures, inhouse)."""
        try:
            fake_user = type(
                "CacheWarmUser",
                (),
                {
                    "tenant_id": tenant_id,
                    "role": "admin",
                    "id": "cache-warmer",
                    "email": "",
                    "property_id": None,
                },
            )()

            from domains.pms.frontdesk_router import (
                get_arrivals,
                get_departures,
                get_inhouse_guests,
            )

            await asyncio.gather(
                get_arrivals(date=None, current_user=fake_user),
                get_departures(date=None, current_user=fake_user),
                get_inhouse_guests(current_user=fake_user),
                return_exceptions=True,
            )
            logger.info("  ✅ Front desk endpoints pre-warmed")
        except Exception as e:
            logger.info(f"  ❌ Front desk warming failed: {e}")

    async def warm_rooms_cache(self, tenant_id: str):
        """Cache only a proven-complete active, nonvirtual tenant room list."""
        cache_key = f"rooms:{tenant_id}"
        try:
            projection = {"_id": 0, "id": 1, "room_number": 1, "room_type": 1, "status": 1, "room_status": 1, "housekeeping_status": 1, "hk_status": 1, "dnd": 1, "floor": 1, "capacity": 1, "base_price": 1, "max_occupancy": 1, "tenant_id": 1, "is_virtual": 1}
            query = {
                "tenant_id": tenant_id,
                "$and": [
                    {"$or": [{"is_active": True}, {"is_active": {"$exists": False}}]},
                    {"$or": [{"is_virtual": False}, {"is_virtual": {"$exists": False}}]},
                ],
            }
            # Read one past the cache bound. A capped list is never cached as
            # if it were complete, and ordering matches paginated GET /rooms.
            rooms = (
                await self.db.rooms.find(query, projection)
                .sort("_id", 1)
                .limit(2001)
                .to_list(2001)
            )
            if len(rooms) > 2000:
                self.invalidate(cache_key)
                logger.info("Rooms cache bypassed for tenant %s: list exceeds 2000 rooms", tenant_id[:8])
                return
            self.cache[cache_key] = {
                "data": rooms,
                "complete": True,
                "expires_at": datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=20),
            }
            logger.info("Rooms cache warmed for tenant %s: %s rooms", tenant_id[:8], len(rooms))
        except Exception as e:
            logger.info(f"  ❌ Rooms cache warming failed: {e}")

    async def warm_dashboard_cache(self, tenant_id: str):
        """Pre-warm GET /pms/dashboard with the endpoint's own snapshot.

        Read-only by contract: a cache pass never writes operational data.
        ``rooms.status`` belongs to check-in, check-out, room moves and
        housekeeping. Deriving it here from reservations released rooms that
        still had guests in them, so repairs stay an explicit super-admin
        action (POST /admin/maintenance/sync-room-status).
        """
        cache_key = f"dashboard:{tenant_id}"
        try:
            # Lazy imports to avoid circular dependencies at module load
            from core.tenant_currency import get_tenant_currency
            from modules.pms_core.operational_snapshot_service import build_operational_snapshot

            settings = await self.db.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "business_date": 1})
            business_date = (settings or {}).get("business_date")
            if not business_date:
                # Opening the PMS day is a write; leave it to the first real request.
                self.invalidate(cache_key)
                return

            snapshot = await build_operational_snapshot(tenant_id, business_date=business_date, database=self.db)
            currency_code, currency_symbol = await get_tenant_currency(tenant_id)
            self.cache[cache_key] = {
                "data": {**snapshot, "currency": currency_code, "currency_symbol": currency_symbol},
                "expires_at": datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=20),  # Aggressive refresh
            }
            logger.info("  ✅ Dashboard cache warmed")
        except Exception as e:
            logger.info(f"  ❌ Dashboard cache warming failed: {e}")

    # Not: warm_kpi_cache KALDIRILDI. Eskiden `kpi:{tenant}` anahtarini UYDURMA
    # degerlerle (sabit gelir=15000/ADR=150/RevPAR=112.5/NPS=85/nakit=150000) ve
    # /executive/kpi-snapshot'in gercek `kpis`/`summary` semasindan farkli bir
    # sekille isitiyordu. Endpoint artik gercek kaynaktan hesaplar ve performans
    # icin kendi `@cached` decorator'ini kullanir; orphan kalan bu sahte isitma
    # kaldirildi (doktrin: no fake-green).

    def get_cached(self, cache_key: str, *, require_complete: bool = False):
        """Get data from warmed cache"""
        if cache_key in self.cache:
            entry = self.cache[cache_key]
            if datetime.now(UTC).replace(tzinfo=None) < entry["expires_at"]:
                if require_complete and entry.get("complete") is not True:
                    return None
                return entry["data"]
            else:
                del self.cache[cache_key]
        return None

    async def background_refresh(self, tenant_id: str):
        """Background cache refresh.

        Önceden 15s idi: her tenant icin saniyede 6 cache pass uretiyordu
        (housekeeping/frontdesk/booking/room/dashboard/kpi) → log spam'i ve
        gereksiz DB yuku. Artik 120s + her 5 turdan birinde tam refresh,
        diger turlarda sadece KPI dashboard.
        """
        import os

        interval = int(os.getenv("CACHE_WARMER_INTERVAL_SEC", "120"))
        full_every = int(os.getenv("CACHE_WARMER_FULL_EVERY_N", "5"))
        cycle = 0
        while True:
            try:
                await asyncio.sleep(interval)
                cycle += 1
                if cycle % full_every == 0:
                    await self.warm_all_caches(tenant_id)
                else:
                    await self.warm_dashboard_cache(tenant_id)
            except Exception as e:
                logger.info(f"Background cache refresh error: {e}")


# Global cache warmer
cache_warmer = None
# Single background-refresh task per process. initialize_cache_warmer is
# called from BOTH the d_perf and g_channels bootstrap phases; without this
# guard each call replaced the global warmer and spawned ANOTHER
# background_refresh loop via create_task — the prior loop was never
# cancelled, so duplicate warmer loops accumulated in the one uvicorn event
# loop, each doing cross-tenant scans + a synchronous pass over up to 5000
# bookings every 120s. On the combined deployment a single uvicorn worker
# serves BOTH the API and the static SPA chunks, so those piled-up loops
# starve the event loop: the edge proxy can't reach the worker and the SPA
# entry chunk 502s -> production white screen. Keep exactly one loop.
_cache_warmer_task = None


async def initialize_cache_warmer(db, tenant_id: str = None):
    """Initialize and start cache warmer (idempotent across bootstrap phases)."""
    global cache_warmer, _cache_warmer_task

    # If a background refresh loop is already running in this process, reuse
    # it instead of replacing the warmer and spawning a duplicate loop.
    if _cache_warmer_task is not None and not _cache_warmer_task.done():
        return cache_warmer

    cache_warmer = CacheWarmer(db)

    # Get first tenant if not specified
    if not tenant_id:
        tenant = await db.users.find_one({})
        if tenant:
            tenant_id = tenant.get("tenant_id")

    if tenant_id:
        # Warm caches immediately
        await cache_warmer.warm_all_caches(tenant_id)

        # Start the single background refresh loop
        _cache_warmer_task = asyncio.create_task(cache_warmer.background_refresh(tenant_id))

    return cache_warmer
