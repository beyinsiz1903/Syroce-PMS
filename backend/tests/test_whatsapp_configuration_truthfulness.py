"""Contracts for the WhatsApp setup surface.

These checks keep operator-visible setup state truthful while ensuring that
saved Meta credentials never travel back to a browser.
"""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from domains.ai.router import whatsapp


def _run(coro):
    return asyncio.run(coro)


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


def _client(role):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.security import get_current_user
    from domains.ai.router import router as ai_router

    app = FastAPI()
    app.include_router(ai_router)
    if role:
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id="u1", tenant_id="tenant-1", role=role, granted_permissions=None
        )
    return TestClient(app)


def test_only_fast_setup_is_exposed():
    # Anything under /api is reachable from the internet. An unsigned inbound
    # webhook or a plaintext credential store must not come back here.
    routes = {(route.path, method) for route in whatsapp.router.routes for method in route.methods}
    assert routes == {("/api/whatsapp/oauth-config", "GET"), ("/api/whatsapp/oauth", "POST")}


def test_unsigned_inbound_and_plaintext_settings_are_gone():
    client = _client("admin")
    payload = {"entry": [{"changes": [{"value": {"messages": [{"from": "905550000000", "text": {"body": "hi"}}]}}]}]}
    assert client.post("/api/whatsapp/tenant-1/webhook", json=payload).status_code == 404
    assert client.get("/api/whatsapp/tenant-1/webhook", params={"hub.mode": "subscribe"}).status_code == 404
    assert client.get("/api/whatsapp/config").status_code == 404
    assert client.post("/api/whatsapp/config", json={"access_token": "x"}).status_code == 404


def test_fast_setup_is_for_admins_only(monkeypatch):
    monkeypatch.delenv("FACEBOOK_APP_ID", raising=False)
    monkeypatch.delenv("FACEBOOK_APP_SECRET", raising=False)

    for role in ("front_desk", "housekeeping"):
        client = _client(role)
        assert client.get("/api/whatsapp/oauth-config").status_code == 403
        assert client.post("/api/whatsapp/oauth", json={"access_token": "x"}).status_code == 403

    admin = _client("admin")
    response = admin.get("/api/whatsapp/oauth-config")
    assert response.status_code == 200
    assert response.json() == {"available": False, "app_id": None}
    assert admin.post("/api/whatsapp/oauth", json={"access_token": "x"}).status_code == 503


def test_fast_setup_needs_a_session():
    assert _client(None).get("/api/whatsapp/oauth-config").status_code in (401, 403)
