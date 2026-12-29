"""Regression coverage for CSRF handling of native token authentication."""

from types import SimpleNamespace

import pytest
from fastapi.responses import JSONResponse

from security.csrf_guard import csrf_guard_middleware


class _Request:
    def __init__(self, path: str, headers: dict[str, str] | None = None):
        self.method = "POST"
        self.headers = headers or {}
        self.url = SimpleNamespace(path=path)


async def _allowed_response(_request):
    return JSONResponse(status_code=200, content={"ok": True})


@pytest.mark.asyncio
async def test_native_login_without_origin_is_allowed():
    response = await csrf_guard_middleware(
        _Request("/api/auth/login", {"X-Syroce-Client": "mobile"}),
        _allowed_response,
    )

    assert response.status_code == 200


@pytest.mark.asyncio
async def test_originless_login_without_native_marker_is_blocked(monkeypatch):
    monkeypatch.delenv("TESTING", raising=False)
    response = await csrf_guard_middleware(_Request("/api/auth/login"), _allowed_response)

    assert response.status_code == 403
    assert b"Missing Origin" in response.body


@pytest.mark.asyncio
async def test_native_marker_does_not_bypass_other_writes(monkeypatch):
    monkeypatch.delenv("TESTING", raising=False)
    response = await csrf_guard_middleware(
        _Request("/api/reservations", {"X-Syroce-Client": "mobile"}),
        _allowed_response,
    )

    assert response.status_code == 403


def test_onprem_trusts_its_own_origin_and_not_central(monkeypatch):
    from security.csrf_guard import build_allowed_origins

    monkeypatch.setenv("SYROCE_DEPLOYMENT", "onprem")
    monkeypatch.setenv("CORS_ORIGINS", "https://pms.otel.local")
    monkeypatch.setenv("PUBLIC_APP_URL", "https://otel.example.com")
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)

    allowed = build_allowed_origins()

    assert "https://pms.otel.local" in allowed
    assert "https://otel.example.com" in allowed
    assert "https://pms.syroce.com" not in allowed
    assert "http://localhost:5000" in allowed


def test_central_keeps_its_origins(monkeypatch):
    from security.csrf_guard import build_allowed_origins

    monkeypatch.delenv("SYROCE_DEPLOYMENT", raising=False)
    monkeypatch.setenv("CORS_ORIGINS", "https://other.example.com")
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)

    allowed = build_allowed_origins()

    assert "https://pms.syroce.com" in allowed
    assert "https://syroce-b2b-api.syroce.com" in allowed
    # Central behaviour is unchanged: CORS_ORIGINS alone does not widen CSRF.
    assert "https://other.example.com" not in allowed


@pytest.mark.asyncio
async def test_onprem_same_origin_login_is_allowed(monkeypatch):
    from security import csrf_guard

    monkeypatch.setenv("SYROCE_DEPLOYMENT", "onprem")
    monkeypatch.setenv("CORS_ORIGINS", "https://pms.otel.local")
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)
    monkeypatch.setattr(csrf_guard, "ALLOWED_ORIGINS", csrf_guard.build_allowed_origins())

    ok = await csrf_guard_middleware(
        _Request("/api/auth/login", {"Origin": "https://pms.otel.local"}),
        _allowed_response,
    )
    central = await csrf_guard_middleware(
        _Request("/api/auth/login", {"Origin": "https://pms.syroce.com"}),
        _allowed_response,
    )

    assert ok.status_code == 200
    assert central.status_code == 403
