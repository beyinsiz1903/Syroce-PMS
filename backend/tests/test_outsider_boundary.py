"""Guest and agency accounts reach their own addresses and nothing else."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from common.request_context import clear_request_context, set_request_target
from models.enums import UserRole
from modules.pms_core import user_access_policy as policy


def account(role, tenant_id=None, verified=False):
    return SimpleNamespace(role=UserRole(role), tenant_id=tenant_id, email_verified=verified, email="x@y", page_access={},
                           granted_permissions=None, module_scopes=None)


def refused(user, path, method="GET"):
    try:
        policy.enforce_request_access(user, path, method)
        return False
    except HTTPException as exc:
        assert exc.status_code == 403
        return True


@pytest.mark.parametrize("path", [
    "/api/pms/bookings", "/api/deploy/pipelines", "/api/infra/summary", "/api/wire-status/failures", "/api/properties/quick-list",
    "/api/admin/roles", "/api/guest-journey/guest-request", "/api/guest/staff/room-service-orders", "/api/notifications/send",
    "/api/some-endpoint-added-tomorrow", "/api/guestbook",
])
@pytest.mark.parametrize("role", ["guest", "agency_admin", "agency_agent"])
def test_outsiders_are_refused_by_default(role, path):
    assert refused(account(role, "h1", True), path)
    assert refused(account(role, "h1", True), path, "POST")


def test_guest_keeps_the_portal_once_the_address_is_proven():
    for path in ("/api/guest/bookings", "/api/guest/digital-key/b1", "/api/guest/hotels"):
        assert refused(account("guest"), path)
        assert not refused(account("guest", None, True), path)
        assert not refused(account("guest", "h1"), path)
    assert not refused(account("guest"), "/api/auth/me")


def test_agency_keeps_its_portal():
    for path in ("/api/agency-portal/availability", "/api/auth/logout"):
        assert not refused(account("agency_agent", "h1"), path)


def test_platform_screens_belong_to_the_platform(monkeypatch):
    for role in ("admin", "supervisor", "front_desk", "finance"):
        for path in ("/api/deploy/rollback/evaluate", "/api/event-bus/publish"):
            assert refused(account(role, "h1"), path, "POST"), (role, path)
    assert not refused(account("super_admin", "h1"), "/api/deploy/rollback/evaluate")
    monkeypatch.setattr(policy, "is_onprem", lambda: True)
    assert not refused(account("admin", "h1"), "/api/system/performance")
    assert refused(account("front_desk", "h1"), "/api/system/performance")


async def test_boundary_holds_when_an_endpoint_resolves_the_user_by_hand(monkeypatch):
    """get_current_user(credentials) carries no Request."""
    import sys

    import core.security  # noqa: F401
    from common.request_context import get_request_target

    security = sys.modules["core.security"]  # the package also exports a name `security`

    token = security.create_token("u1", None)
    monkeypatch.setattr(security, "_user_doc_cache_get", lambda _key: {
        "id": "u1", "tenant_id": None, "email": "x@y.com", "name": "Misafir", "role": "guest", "email_verified": True})

    async def active(*_a, **_k):
        return False

    monkeypatch.setattr(security, "is_jti_revoked", active)
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    try:
        set_request_target("/api/frontdesk/arrivals", "GET")
        with pytest.raises(HTTPException) as closed:
            await security.get_current_user(credentials)
        assert closed.value.status_code == 403
        set_request_target("/api/guest/bookings", "GET")
        assert (await security.get_current_user(credentials)).id == "u1"
    finally:
        clear_request_context()
    assert get_request_target() is None
