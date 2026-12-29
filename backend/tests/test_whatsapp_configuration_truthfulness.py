"""Contracts for the WhatsApp setup surface.

These checks keep operator-visible setup state truthful while ensuring that
saved Meta credentials never travel back to a browser.
"""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from domains.ai.router import whatsapp


class _Tenants:
    def __init__(self, tenant):
        self.tenant = tenant

    async def find_one(self, query):
        return self.tenant if query["id"] == self.tenant["id"] else None

    async def update_one(self, query, update):
        self.tenant.update(update["$set"])


def _run(coro):
    return asyncio.run(coro)


def test_get_config_never_returns_saved_credentials(monkeypatch):
    tenant = {
        "id": "tenant-1",
        "whatsapp_config": {"phone_number_id": "sender-1", "access_token": "secret-token", "verify_token": "secret-verify"},
    }
    monkeypatch.setattr(whatsapp, "db", SimpleNamespace(tenants=_Tenants(tenant)))

    result = _run(whatsapp.get_whatsapp_config(SimpleNamespace(tenant_id="tenant-1")))

    assert result["config"]["configured"] is True
    assert result["config"]["phone_number_id"] == "sender-1"
    assert "access_token" not in result["config"]
    assert "verify_token" not in result["config"]


def test_partial_save_preserves_existing_credentials(monkeypatch):
    tenant = {
        "id": "tenant-1",
        "whatsapp_config": {"phone_number_id": "sender-1", "access_token": "secret-token", "verify_token": "secret-verify"},
    }
    monkeypatch.setattr(whatsapp, "db", SimpleNamespace(tenants=_Tenants(tenant)))

    _run(
        whatsapp.save_whatsapp_config(
            whatsapp.WhatsAppConfig(phone_number_id="sender-2"), SimpleNamespace(tenant_id="tenant-1")
        )
    )

    assert tenant["whatsapp_config"] == {
        "phone_number_id": "sender-2",
        "access_token": "secret-token",
        "verify_token": "secret-verify",
    }


def test_oauth_without_server_credentials_fails_closed(monkeypatch):
    monkeypatch.delenv("FACEBOOK_APP_ID", raising=False)
    monkeypatch.delenv("FACEBOOK_APP_SECRET", raising=False)

    with pytest.raises(HTTPException) as exc_info:
        _run(
            whatsapp.whatsapp_oauth_exchange(
                whatsapp.WhatsAppOAuthRequest(access_token="browser-token"), SimpleNamespace(tenant_id="tenant-1")
            )
        )

    assert exc_info.value.status_code == 503


def test_oauth_config_hides_fast_setup_without_server_credentials(monkeypatch):
    monkeypatch.setenv("FACEBOOK_APP_ID", "123456")
    monkeypatch.delenv("FACEBOOK_APP_SECRET", raising=False)

    result = _run(whatsapp.whatsapp_oauth_config(SimpleNamespace(tenant_id="tenant-1")))

    assert result == {"available": False, "app_id": None}


def test_oauth_config_offers_fast_setup_with_public_app_id_only(monkeypatch):
    monkeypatch.setenv("FACEBOOK_APP_ID", "123456")
    monkeypatch.setenv("FACEBOOK_APP_SECRET", "server-only-secret")

    result = _run(whatsapp.whatsapp_oauth_config(SimpleNamespace(tenant_id="tenant-1")))

    assert result == {"available": True, "app_id": "123456"}
    assert "server-only-secret" not in str(result)


def test_setup_routes_live_under_api_where_the_screen_asks():
    # The screen calls /api/whatsapp/oauth-config and /api/whatsapp/oauth, and
    # the hotel proxy forwards only /api/* to the backend.
    paths = {route.path for route in whatsapp.router.routes}
    assert "/api/whatsapp/oauth-config" in paths
    assert "/api/whatsapp/oauth" in paths
    assert "/api/whatsapp/config" in paths
    assert not any(path.startswith("/whatsapp/") for path in paths)


def test_mounted_app_serves_oauth_config_at_the_screen_path():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from domains.ai.router import router as ai_router

    app = FastAPI()
    app.include_router(ai_router)
    app.dependency_overrides[whatsapp.get_current_user] = lambda: SimpleNamespace(tenant_id="t1")
    response = TestClient(app).get("/api/whatsapp/oauth-config")
    assert response.status_code == 200
    assert set(response.json()) == {"available", "app_id"}
