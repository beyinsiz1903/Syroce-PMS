"""Regressions found by pressing every button in an isolated copy (Dec 2026)."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from core.tenant_db import TenantViolationError

USER = SimpleNamespace(id="u1", name="Test", tenant_id="t1", role="admin")


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def limit(self, _):
        return self

    async def to_list(self, _):
        return [dict(row) for row in self.rows]

    async def __aiter__(self):
        for row in self.rows:
            yield dict(row)


def collection(rows=()):
    return SimpleNamespace(find=MagicMock(side_effect=lambda *a, **k: Cursor(rows)), find_one=AsyncMock(return_value=None), insert_one=AsyncMock())


@pytest.mark.asyncio
async def test_exely_grid_ignores_price_suggestions_without_channel_codes(monkeypatch):
    from domains.channel_manager import unified_rate_manager_router as grid
    from tests.unit.test_exely_automatic_allotment import calendar_row, database

    suggestion = {"tenant_id": "test", "date": "2026-11-10", "room_type": "Standard", "rate": 90}
    fake = database([suggestion, calendar_row()])
    fake.pricing_settings = SimpleNamespace(find=lambda *a, **k: Cursor([]))
    monkeypatch.setattr(grid, "db", fake)
    rendered = await grid._build_exely_grid("test", {"currency": "USD"}, "2026-11-10", "2026-11-10")
    assert rendered["grid"][0]["dates"][0]["base_availability"] == 5


@pytest.mark.asyncio
async def test_new_channel_connection_is_stored_encrypted_and_not_live(monkeypatch):
    from domains.channel_manager import operations_router as ops
    from models.schemas import ChannelConnectionCreate

    fake = SimpleNamespace(channel_connections=collection(), channel_sync_logs=collection())
    monkeypatch.setattr(ops, "db", fake)
    monkeypatch.setattr(ops, "encrypt_credential", lambda value: f"enc({len(value)})")
    monkeypatch.setattr(ops, "cache", MagicMock())
    payload = ChannelConnectionCreate(channel_type="trip_advisor", channel_name="Otel", property_id="1", api_key="gizli-anahtar", api_secret="gizli-parola")
    result = await ops.create_channel_connection(payload, current_user=USER, _perm=None)

    stored = fake.channel_connections.insert_one.await_args.args[0]
    assert stored["status"] == "inactive"
    assert stored["encrypted_credentials"] == {"api_key": "enc(13)", "api_secret": "enc(12)"}
    assert "gizli" not in json.dumps(stored, default=str)
    assert "gizli" not in result["connection"].model_dump_json()
    ops.cache.invalidate_tenant_cache.assert_called_once_with("t1", "cm_connections")


@pytest.mark.asyncio
async def test_smart_schedule_previews_by_default_and_never_duplicates_tasks(monkeypatch):
    from domains.ai.router import ops

    tasks = collection()
    fake = SimpleNamespace(
        bookings=SimpleNamespace(find=lambda query, *a: Cursor([] if query["check_out"] == "2026-12-29" else [{"room_id": "r1"}, {"room_id": None}])),
        users=collection([{"id": "s1", "name": "Ayşe", "first_name": "Ayşe"}]),
        housekeeping_tasks=tasks,
    )
    monkeypatch.setattr(ops, "db", fake)

    preview = await ops.ai_housekeeping_smart_scheduler("2026-12-29", current_user=USER, _perm=None)
    assert preview["tasks_created"] == 0
    tasks.insert_one.assert_not_awaited()

    created = await ops.ai_housekeeping_smart_scheduler("2026-12-29", create_tasks=True, current_user=USER, _perm=None)
    assert created["tasks_created"] == 1
    stored = tasks.insert_one.await_args.args[0]
    assert (stored["room_id"], stored["tenant_id"]) == ("r1", "t1")

    tasks.find.side_effect = lambda *a, **k: Cursor([stored])
    again = await ops.ai_housekeeping_smart_scheduler("2026-12-29", create_tasks=True, current_user=USER, _perm=None)
    assert again["tasks_created"] == 0
    assert tasks.insert_one.await_count == 1


@pytest.mark.asyncio
async def test_isolation_check_counts_a_blocked_probe_as_isolated():
    from ops.tenant_isolation_confirmation_service import TenantIsolationConfirmationService

    blocked = SimpleNamespace(count_documents=AsyncMock(side_effect=TenantViolationError("blocked")), find=MagicMock(side_effect=TenantViolationError("blocked")))

    class Guarded(dict):
        bookings = task_queue = blocked

        def __getitem__(self, _):
            return blocked

    service = TenantIsolationConfirmationService.__new__(TenantIsolationConfirmationService)
    service._db = Guarded()
    for test_id in ("cross_tenant_access", "queue_scope", "no_data_leakage"):
        result = await service._run_test(SimpleNamespace(tenant_id="t1"), {"id": test_id, "name": test_id, "category": "x", "critical": True})
        assert result["passed"] and "blocked" in result["details"]


@pytest.mark.asyncio
async def test_soak_test_explains_missing_tools_instead_of_failing(monkeypatch):
    import shutil
    import subprocess

    from ops import production_rollout_router as rollout

    monkeypatch.setattr(subprocess, "run", MagicMock(return_value=SimpleNamespace(stdout="")))
    popen = MagicMock()
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(HTTPException) as error:
        await rollout.start_soak_test("15m", 20, user=USER, _perm=None)
    assert error.value.status_code == 503
    popen.assert_not_called()
