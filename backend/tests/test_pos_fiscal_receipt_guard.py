"""Fiscal receipts: simulator fails closed, amount must match the order."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from domains.pms.pos_extensions import pos_fiscal

USER = SimpleNamespace(tenant_id="t", id="u")
ORDER = {"id": "o1", "tenant_id": "t", "grand_total": 480.0}


def _clear_env(monkeypatch):
    for key in ("APP_ENV", "ENVIRONMENT", "SENTRY_ENVIRONMENT", "ALLOW_POS_FISCAL_SIMULATOR", "POS_FISCAL_DRIVER"):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize(
    "env",
    [
        {"APP_ENV": "production"},  # on-prem hotel bundle sets only APP_ENV
        {"ENVIRONMENT": "production"},
        {"APP_ENV": "staging"},
        {},  # unknown environment: fail closed
        {"APP_ENV": "production", "ENVIRONMENT": "development"},
    ],
)
def test_simulator_refused_outside_explicit_test_env(monkeypatch, env):
    _clear_env(monkeypatch)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(HTTPException) as caught:
        pos_fiscal._resolve_driver()
    assert caught.value.status_code == 503


@pytest.mark.parametrize("env", [{"APP_ENV": "development"}, {"ENVIRONMENT": "test"}, {"APP_ENV": "production", "ALLOW_POS_FISCAL_SIMULATOR": "true"}])
def test_simulator_allowed_only_when_explicit(monkeypatch, env):
    _clear_env(monkeypatch)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert pos_fiscal._resolve_driver() == "simulator"


@pytest.mark.asyncio
async def test_readiness_in_onprem_production_cannot_simulate(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")
    result = await pos_fiscal.readiness(USER)
    assert result["can_simulate"] is False and result["certified"] is False


def _db(monkeypatch, order=ORDER):
    jobs = SimpleNamespace(find_one=AsyncMock(), update_one=AsyncMock())
    fake = SimpleNamespace(pos_orders=SimpleNamespace(find_one=AsyncMock(return_value=order)), fiscal_jobs=jobs)
    monkeypatch.setattr(pos_fiscal, "db", fake)
    monkeypatch.setattr(pos_fiscal, "idempotent_insert", AsyncMock(side_effect=lambda coll, tid, key, job: (job, False)))
    return fake


@pytest.mark.asyncio
async def test_receipt_below_order_total_rejected(monkeypatch):
    _db(monkeypatch)
    body = pos_fiscal.FiscalJobCreate(order_id="o1", total=400, items=[{"name": "Menü", "quantity": 1, "unit_price": 400}])
    with pytest.raises(HTTPException, match="eşleşmiyor") as caught:
        await pos_fiscal.enqueue(body, USER)
    assert caught.value.status_code == 409
    pos_fiscal.idempotent_insert.assert_not_awaited()


@pytest.mark.asyncio
async def test_receipt_lines_must_add_up(monkeypatch):
    _db(monkeypatch)
    body = pos_fiscal.FiscalJobCreate(order_id="o1", total=480, items=[{"name": "Menü", "quantity": 2, "unit_price": 200}])
    with pytest.raises(HTTPException, match="kalemlerinin") as caught:
        await pos_fiscal.enqueue(body, USER)
    assert caught.value.status_code == 422


@pytest.mark.asyncio
async def test_matching_receipt_queued(monkeypatch):
    _db(monkeypatch)
    body = pos_fiscal.FiscalJobCreate(order_id="o1", total=480, items=[{"name": "Menü", "quantity": 2, "unit_price": 240}])
    result = await pos_fiscal.enqueue(body, USER)
    assert result["success"] and result["job"]["total"] == 480


@pytest.mark.asyncio
async def test_order_total_falls_back_to_repricing(monkeypatch):
    order = {"id": "o1", "tenant_id": "t", "order_items": [{"unit_price": 100, "quantity": 2, "tax_rate": 0.2}]}
    _db(monkeypatch, order=order)
    ok = pos_fiscal.FiscalJobCreate(order_id="o1", total=240, items=[{"name": "Çay", "quantity": 2, "unit_price": 120}])
    assert (await pos_fiscal.enqueue(ok, USER))["success"]
    bad = pos_fiscal.FiscalJobCreate(order_id="o1", total=200, items=[{"name": "Çay", "quantity": 2, "unit_price": 100}])
    with pytest.raises(HTTPException):
        await pos_fiscal.enqueue(bad, USER)


@pytest.mark.asyncio
async def test_submit_rechecks_changed_order(monkeypatch):
    fake = _db(monkeypatch, order={**ORDER, "grand_total": 600.0})
    monkeypatch.setenv("APP_ENV", "test")
    fake.fiscal_jobs.find_one.return_value = {"id": "job-1", "order_id": "o1", "status": "pending", "total": 480.0, "items": [{"quantity": 1, "unit_price": 480.0}]}
    with pytest.raises(HTTPException, match="eşleşmiyor"):
        await pos_fiscal.submit_job("job-1", USER)
    fake.fiscal_jobs.update_one.assert_not_awaited()
