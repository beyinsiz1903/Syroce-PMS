"""Ops views need the platform owner; guest identity needs a matching role."""

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from controlplane import dashboard_router, timeline_router
from core.security import get_current_user
from domains.pms.misc import complaints
from models.schemas import User
from modules.pms_core.user_access_policy import enforce_request_access
from routers import kbs, reservation_detail

OPS_ROUTERS = (timeline_router.router, dashboard_router.router)


def user(role, **kwargs):
    return User(id="actor", tenant_id="hotel-a", email="test@example.com", name="Test", role=role, **kwargs)


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def app_with(*routers, current=None):
    app = FastAPI()
    for router in routers:
        app.include_router(router)
    if current is not None:
        app.dependency_overrides[get_current_user] = lambda: current
    return app


def ops_requests():
    for router in OPS_ROUTERS:
        for route in router.routes:
            for method in route.methods:
                yield method, route.path.replace("{", "").replace("}", "")


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path"), sorted(ops_requests()))
async def test_every_ops_route_rejects_anonymous_and_hotel_admin(method, path):
    async with client(app_with(*OPS_ROUTERS)) as http:
        assert (await http.request(method, path)).status_code in (401, 403)
    async with client(app_with(*OPS_ROUTERS, current=user("admin"))) as http:
        assert (await http.request(method, path)).status_code == 403


@pytest.mark.asyncio
async def test_platform_owner_still_reads_ops_views(monkeypatch):
    class Reader:
        async def search(self, **_filters):
            return {"events": []}

    monkeypatch.setattr(timeline_router, "get_timeline_reader", lambda: Reader())
    async with client(app_with(*OPS_ROUTERS, current=user("super_admin"))) as http:
        assert (await http.get("/api/ops/timeline/search")).status_code == 200


@pytest.mark.asyncio
async def test_deploy_event_needs_the_configured_token(monkeypatch):
    from controlplane import deploy_tracker

    recorded = []

    async def record(event):
        recorded.append(event)
        return {"ok": True}

    monkeypatch.setattr(deploy_tracker, "record_deploy_event", record)
    async with client(app_with(dashboard_router.deploy_router)) as http:
        monkeypatch.delenv("DEPLOY_EVENT_TOKEN", raising=False)
        for headers in ({}, {"X-Deploy-Token": ""}, {"X-Deploy-Token": "guess"}):
            assert (await http.post("/api/ops/deploys", json={}, headers=headers)).status_code == 401
        monkeypatch.setenv("DEPLOY_EVENT_TOKEN", "expected")
        assert (await http.post("/api/ops/deploys", json={}, headers={"X-Deploy-Token": "wrong"})).status_code == 401
        assert not recorded
        assert (await http.post("/api/ops/deploys", json={}, headers={"X-Deploy-Token": "expected"})).status_code == 200
    assert len(recorded) == 1


GUEST_PATHS = (
    "/api/pms/reservations/b1/full-detail",
    "/api/reservations/b1/full-detail",
    "/api/reservations/b1/details-enhanced",
    "/api/reservations/search",
)


@pytest.mark.parametrize("path", GUEST_PATHS)
def test_reservation_data_follows_the_booking_workspaces(path):
    for role in ("housekeeping", "staff", "maintenance_technician", "procurement"):
        with pytest.raises(HTTPException) as denied:
            enforce_request_access(user(role), path, "GET")
        assert denied.value.status_code == 403
    for role in ("front_desk", "supervisor", "finance", "sales", "revenue_manager", "admin"):
        enforce_request_access(user(role), path, "GET")


def test_call_center_can_search_but_not_open_the_account():
    enforce_request_access(user("call_center_agent"), "/api/reservations/search", "GET")
    with pytest.raises(HTTPException):
        enforce_request_access(user("call_center_agent"), "/api/pms/reservations/b1/full-detail", "GET")


def test_identity_is_hidden_from_viewers_without_folio_access():
    guest = {"name": "Örnek", "id_number": "10000000146", "birth_date": "1990-01-01", "passport_number": "U1"}
    booking = {"id": "b1", "total_amount": 100, "guest": dict(guest)}

    def seen(role, **kwargs):
        return reservation_detail._hide_identity_without_folio_access(user(role, **kwargs), [booking, None, guest])

    for role in ("sales", "revenue_manager"):
        shown_booking, missing, shown = seen(role)
        assert missing is None
        assert (shown["name"], shown["id_number"], shown["birth_date"], shown["passport_number"]) == ("Örnek", None, None, None)
        assert shown_booking["total_amount"] == 100
        assert shown_booking["guest"]["id_number"] is None
    for role in ("front_desk", "finance", "supervisor", "admin"):
        assert seen(role) == [booking, None, guest]
    assert seen("sales", guest_data_visibility={"identity": "full"})[2]["id_number"] == "10000000146"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/kbs/guests", "/api/kbs/reports", "/api/kbs/reports/r1"])
@pytest.mark.parametrize("role", ["housekeeping", "staff", "maintenance_technician", "procurement", "sales", "revenue_manager"])
async def test_kbs_identity_lists_are_for_arrivals_staff(path, role):
    async with client(app_with(kbs.router, current=user(role))) as http:
        assert (await http.get(path)).status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/service/complaints-guests", "/service/complaints-bookings"])
async def test_complaint_lookups_reject_general_staff(path):
    for role in ("housekeeping", "staff", "maintenance_technician"):
        async with client(app_with(complaints.sub_router, current=user(role))) as http:
            assert (await http.get(path)).status_code == 403
