"""The public demo super-admin (demo / demo123) must not appear in production by default."""

import asyncio

import pytest

from scripts import ensure_demo_user as mod


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in ("APP_ENV", "ENVIRONMENT", "NODE_ENV", "ALLOW_DEMO_SEED", "DEMO_MODE"):
        monkeypatch.delenv(key, raising=False)


def test_allowed_outside_production():
    assert mod.demo_user_allowed() is True


def test_blocked_in_production_by_default(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    assert mod.demo_user_allowed() is False


@pytest.mark.parametrize("flag", ["ALLOW_DEMO_SEED", "DEMO_MODE"])
def test_production_opt_in(monkeypatch, flag):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(flag, "1")
    assert mod.demo_user_allowed() is True


def test_production_skips_before_touching_the_database(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")

    def _forbidden():
        raise AssertionError("database must not be touched")

    monkeypatch.setattr("core.tenant_db.get_system_db", _forbidden)
    asyncio.run(mod.ensure_demo_user(None))
