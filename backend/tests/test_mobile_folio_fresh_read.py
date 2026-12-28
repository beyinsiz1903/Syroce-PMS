"""Folio reads always come from the ledger; no live database, money or access changes."""
import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from starlette.requests import Request

import cache_manager
from routers.finance import folio as router


async def test_folio_read_never_serves_a_cached_balance(monkeypatch):
    """Golf, spa and POS post through the outbox; a cached folio read showed
    the old balance for minutes (7.400 TL on screen, 9.830 TL in the ledger)."""
    stale = {"folio": {"id": "F1", "status": "open", "currency": "EUR"}, "balance": 100}
    fresh = {"folio": {"id": "F1", "status": "closed", "currency": "EUR"}, "balance": 0}
    get_cached = Mock(return_value=stale)
    monkeypatch.setattr(cache_manager.cache, "enabled", True)
    monkeypatch.setattr(cache_manager.cache, "get", get_cached)
    monkeypatch.setattr(cache_manager.cache, "set", Mock())
    read = AsyncMock(return_value=fresh)
    monkeypatch.setattr(router.folio_balance_read_service, "get_folio_details", read)
    monkeypatch.setattr(router, "run_shadow_compare", AsyncMock())
    request = Request({"type": "http", "method": "GET", "path": "/api/folio/F1", "headers": []})
    user = SimpleNamespace(tenant_id="isolated-mobile-tenant", role="finance")
    assert await router.get_folio_details("F1", request, user, None) == fresh
    assert await router.get_folio_details("F1", request, user, None, _nocache=True) == fresh
    get_cached.assert_not_called()
    assert read.await_count == 2
    await asyncio.sleep(0)


def test_folio_balance_endpoints_are_not_cached():
    from domains.pms.misc import inventory_export

    for endpoint in (router.get_folio_details, router.get_booking_folios,
                     router.export_folio_excel, inventory_export.export_folio_csv):
        assert not hasattr(endpoint, "__wrapped__"), endpoint.__name__


def test_folio_read_exposes_normal_fresh_query_without_removing_read_permission():
    parameters = inspect.signature(router.get_folio_details).parameters
    assert parameters["_nocache"].default.alias == "nocache"
    assert parameters["_nocache"].default.default is False
    assert parameters["_perm"].default.dependency is not None
