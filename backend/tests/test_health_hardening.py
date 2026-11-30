from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI, status
from fastapi.testclient import TestClient

from core import database
from core.secrets.config import reset_config_cache
from core.security import get_current_user
from core.tenant_db import TenantAwareDBProxy
from domains.contact_center.voice_router import public_router
from health_check import health_router
from models.enums import UserRole
from models.schemas import User


@pytest.fixture
def test_app():
    app = FastAPI()
    app.include_router(health_router)
    app.include_router(public_router)
    yield app
    app.dependency_overrides.clear()


@pytest.fixture
def client(test_app):
    with TestClient(test_app) as test_client:
        yield test_client


def test_health_check_dynamic_commit_sha(monkeypatch, client):
    monkeypatch.setenv("COMMIT_SHA", "dynamic_sha_12345")
    response = client.get("/api/health/")
    assert response.status_code == 200
    data = response.json()
    assert data["commit"] == "dynamic_sha_12345"


def test_health_check_without_trailing_slash_is_canonical(client):
    """Keep probes on HTTPS instead of redirecting them through a proxy."""
    response = client.get("/api/health", follow_redirects=False)

    assert response.status_code == 200
    assert response.headers.get("location") is None
    assert response.json()["status"] == "healthy"


def test_health_check_commit_sha_unknown(monkeypatch, client):
    monkeypatch.delenv("COMMIT_SHA", raising=False)
    response = client.get("/api/health/")
    assert response.status_code == 200
    data = response.json()
    assert data["commit"] == "unknown"


def test_public_deep_health_reads_live_queues_with_strict_tenant_mode(monkeypatch, test_app, client):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setattr("core.tenant_db.STRICT_TENANT_MODE", True)
    raw = SimpleNamespace(
        command=AsyncMock(),
        client=SimpleNamespace(admin=SimpleNamespace(
            command=AsyncMock(return_value={"members": [{"stateStr": "PRIMARY"}]}),
        )),
        outbox_events=SimpleNamespace(count_documents=AsyncMock(return_value=5), find_one=AsyncMock(return_value=None)),
        imported_reservations=SimpleNamespace(count_documents=AsyncMock(return_value=0), find_one=AsyncMock(return_value=None)),
    )
    test_app.state.db = TenantAwareDBProxy(raw)
    test_app.state.cache_manager = SimpleNamespace(
        backend="redis",
        client=SimpleNamespace(ping=Mock(return_value=True), info=Mock(return_value={})),
    )
    monkeypatch.setattr(database, "_raw_db", raw)
    monkeypatch.setattr("core.night_audit_hardened.get_health_metrics", AsyncMock(return_value={}))
    monkeypatch.setattr("security.field_encryption.get_hash_index_health", lambda: {"verified": True, "ok": True})

    response = client.get("/api/health/deep")

    assert response.status_code == 200
    assert response.json()["outbox"] == {"status": "ok"}
    assert response.json()["import_bridge"] == {"status": "ok"}
    scope = raw.outbox_events.find_one.await_args.args[0]
    assert scope["max_attempts"] == {"$exists": True}

    raw.imported_reservations.count_documents.return_value = 50
    response = client.get("/api/health/deep")

    assert response.status_code == 503
    assert response.json()["import_bridge"] == {"status": "critical"}


def test_debug_config_inaccessible_anonymously(test_app, client):
    test_app.dependency_overrides.clear()
    response = client.get("/api/voice/debug-config")
    # should return 401 unauthorized
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_debug_config_returns_404_in_production(monkeypatch, test_app, client):
    # Emulate production env
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRETS_PROVIDER", "env")
    reset_config_cache()

    async def mock_super_admin():
        return User(
            id="admin_id",
            tenant_id="tenant_id",
            email="admin@test.com",
            name="Super Admin",
            role=UserRole.SUPER_ADMIN,
        )

    test_app.dependency_overrides[get_current_user] = mock_super_admin

    try:
        response = client.get("/api/voice/debug-config")
        assert response.status_code == 404
    finally:
        test_app.dependency_overrides.clear()
        reset_config_cache()


def test_debug_config_returns_403_for_non_super_admin(monkeypatch, test_app, client):
    # Emulate development env
    monkeypatch.setenv("APP_ENV", "development")
    reset_config_cache()

    async def mock_regular_user():
        return User(
            id="user_id",
            tenant_id="tenant_id",
            email="user@test.com",
            name="Regular User",
            role=UserRole.ADMIN,
        )

    test_app.dependency_overrides[get_current_user] = mock_regular_user

    try:
        response = client.get("/api/voice/debug-config")
        assert response.status_code == 403
    finally:
        test_app.dependency_overrides.clear()
        reset_config_cache()


def test_debug_config_returns_config_for_super_admin_in_dev(monkeypatch, test_app, client):
    # Emulate development env
    monkeypatch.setenv("APP_ENV", "development")
    reset_config_cache()

    async def mock_super_admin():
        return User(
            id="admin_id",
            tenant_id="tenant_id",
            email="admin@test.com",
            name="Super Admin",
            role=UserRole.SUPER_ADMIN,
        )

    test_app.dependency_overrides[get_current_user] = mock_super_admin

    try:
        response = client.get("/api/voice/debug-config")
        assert response.status_code == 200
        data = response.json()
        assert "has_account_sid" in data
        assert "has_auth_token" in data
    finally:
        test_app.dependency_overrides.clear()
        reset_config_cache()
