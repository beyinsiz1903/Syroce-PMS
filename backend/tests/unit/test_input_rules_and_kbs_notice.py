"""Input rules, error codes, platform-only metrics and the KBS check-in notice."""

import inspect
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from core import kbs_readiness
from models.enums import UserRole
from models.schemas import RoomCreate
from models.schemas.loyalty import LoyaltyProgramCreate
from models.schemas.requests import CreateGroupReservationRequest
from modules.pms_core.guest_identity import ensure_valid_national_id
from modules.pms_core.stay_dates import ensure_stay_range
from routers.pms_rooms import RoomBulkRangeRequest, RoomBulkTemplateRequest

VALID_TCKN = "10000000146"  # Published check-digit example, not a person.


def _user(role=UserRole.ADMIN):
    return SimpleNamespace(id="u1", tenant_id="t1", role=role, roles=[], name="Test", username="test", granted_permissions=None)


# ── Turkish identity number ──


@pytest.mark.parametrize("id_type", ["tc_kimlik", "national_id", "TC"])
def test_mistyped_national_id_is_refused(id_type):
    with pytest.raises(HTTPException) as error:
        ensure_valid_national_id({"id_number": "12345678901", "id_type": id_type, "nationality": "TR"})
    assert error.value.status_code == 422


@pytest.mark.parametrize(
    "candidate",
    [
        {"id_number": VALID_TCKN, "id_type": "tc_kimlik", "nationality": "TR"},
        {"id_number": "", "id_type": "tc_kimlik"},
        {"id_type": "tc_kimlik"},
        {"id_number": "U1234567", "id_type": "passport", "nationality": "TR"},
        {"id_number": "12345678901", "id_type": "foreign_identity_card", "nationality": "DE"},
        {"id_number": "12345678901", "nationality": "PL"},
        {"id_number": "AB-99"},
    ],
)
def test_other_documents_are_not_checked(candidate):
    ensure_valid_national_id(candidate)


def test_number_already_on_file_does_not_block_an_edit():
    stored = {"id_number": "12345678901", "id_type": "tc_kimlik", "nationality": "TR"}
    ensure_valid_national_id({"id_number": "12345678901", "phone": "1"}, stored)
    with pytest.raises(HTTPException):
        ensure_valid_national_id({"id_number": "12345678902"}, stored)


# ── Rooms, groups, loyalty ──


@pytest.mark.parametrize("bad", [{"capacity": 0}, {"capacity": -2}, {"base_price": -1}, {"base_price": float("nan")}])
def test_room_bounds(bad):
    room = {"room_number": "101", "room_type": "Std", "floor": 1, "capacity": 2, "base_price": 100}
    RoomCreate(**room)
    with pytest.raises(ValidationError):
        RoomCreate(**{**room, **bad})
    bulk = {"start_number": 1, "end_number": 2, "count": 2, "floor": 1, "room_type": "Std"}
    for model in (RoomBulkRangeRequest, RoomBulkTemplateRequest):
        model(**bulk)
        with pytest.raises(ValidationError):
            model(**bulk, **bad)


@pytest.mark.parametrize(
    ("check_in", "check_out"),
    [("2026-05-03", "2026-05-01"), ("2026-05-01", "2026-05-01"), ("yarın", "2026-05-01"), (None, None)],
)
def test_stay_range_is_refused(check_in, check_out):
    with pytest.raises(HTTPException) as error:
        ensure_stay_range(check_in, check_out)
    assert error.value.status_code == 422


def test_stay_range_is_accepted():
    ensure_stay_range("2026-05-01T14:00:00Z", "2026-05-02")
    ensure_stay_range("2026-05-01", "2026-05-01", allow_same_day=True)


def test_group_and_loyalty_numbers():
    group = {
        "group_name": "G", "group_type": "tour", "contact_person": "A", "contact_email": "a@example.com",
        "contact_phone": "1", "check_in_date": "2026-05-01", "check_out_date": "2026-05-02",
    }
    CreateGroupReservationRequest(**group, total_rooms=1)
    with pytest.raises(ValidationError):
        CreateGroupReservationRequest(**group, total_rooms=0)
    with pytest.raises(ValidationError):
        LoyaltyProgramCreate(guest_id="g1", points=-5)


# ── Leave requests and shifts ──


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "approved"])
async def test_overlapping_leave_is_refused(monkeypatch, status):
    from domains.hr import router as hr

    leaves = SimpleNamespace(
        find_one=AsyncMock(return_value={"start_date": "2026-05-01", "end_date": "2026-05-05", "status": status}),
        insert_one=AsyncMock(),
    )
    monkeypatch.setattr(hr, "db", SimpleNamespace(leave_requests=leaves))
    monkeypatch.setattr(hr, "_verify_staff_in_tenant", AsyncMock(return_value={"name": "Ada"}))
    payload = hr.LeaveRequestPayload(staff_id="u1", leave_type="annual", start_date="2026-05-04", end_date="2026-05-06")
    with pytest.raises(HTTPException) as error:
        await hr.create_leave_request(payload, current_user=_user())
    assert error.value.status_code == 409
    leaves.insert_one.assert_not_awaited()
    query = leaves.find_one.await_args.args[0]
    assert query["start_date"] == {"$lte": "2026-05-06"} and query["end_date"] == {"$gte": "2026-05-04"}
    assert "rejected" not in query["status"]["$in"]


@pytest.mark.asyncio
async def test_open_leave_only_warns_the_planner(monkeypatch):
    from domains.hr import router as hr

    find_one = AsyncMock(side_effect=[{"start_date": "2026-05-01", "end_date": "2026-05-05"}, None])
    monkeypatch.setattr(hr, "db", SimpleNamespace(leave_requests=SimpleNamespace(find_one=find_one)))
    assert "Ada" in await hr._open_leave_warning("t1", "s1", "Ada", "2026-05-02", "2026-05-02")
    assert await hr._open_leave_warning("t1", "s1", "Ada", "2026-06-02", "2026-06-02") is None


# ── Spa ──


def test_spa_appointment_cannot_start_in_the_past():
    from domains.spa.router import _ensure_not_past

    now = datetime.now(UTC)
    _ensure_not_past(now - timedelta(minutes=30))  # Walk-in recorded after it began.
    _ensure_not_past(now + timedelta(days=1))
    with pytest.raises(HTTPException) as error:
        _ensure_not_past(now - timedelta(hours=3))
    assert error.value.status_code == 422


# ── Error codes ──


@pytest.mark.asyncio
async def test_missing_language_model_is_reported_as_unavailable(monkeypatch):
    from domains.ai import endpoints

    service = SimpleNamespace(categorize_expense=AsyncMock(side_effect=RuntimeError("LLM backend not available")))
    monkeypatch.setattr(endpoints, "get_ai_service", lambda: service)
    with pytest.raises(HTTPException) as error:
        await endpoints.categorize_expense("Elektrik", 10, current_user=_user())
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_unknown_guest_stays_not_found(monkeypatch):
    from domains.ai import endpoints

    monkeypatch.setattr(endpoints, "db", SimpleNamespace(guests=SimpleNamespace(find_one=AsyncMock(return_value=None))))
    with pytest.raises(HTTPException) as error:
        await endpoints.predict_churn_risk("missing", current_user=_user())
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_consolidated_report_refuses_invalid_dates():
    from domains.accounting import gl_router

    with pytest.raises(HTTPException) as error:
        await gl_router.chain_consolidated_finance(start="2026-13-01", end="2026-01-31", as_of="2026-01-31", current_user=_user())
    assert error.value.status_code == 422


# ── Platform metrics ──


def _platform_only(routes, path):
    from security.ops_guard import require_platform_ops_access

    route = next(route for route in routes if route.path == path)
    return require_platform_ops_access in {dependency.call for dependency in route.dependant.dependencies}


def test_server_wide_metrics_need_the_platform_owner():
    from domains.admin.router import system
    from routers import observability

    assert all(_platform_only(observability.router.routes, route.path) for route in observability.router.routes)
    for path in ("/api/system/performance", "/api/system/db-stats"):
        assert _platform_only(system.router.routes, path)


@pytest.mark.asyncio
async def test_hotel_admin_is_not_the_platform_owner():
    from security.ops_guard import require_platform_ops_access

    with pytest.raises(HTTPException) as error:
        await require_platform_ops_access(_user())
    assert error.value.status_code == 403
    owner = _user(UserRole.SUPER_ADMIN)
    assert await require_platform_ops_access(owner) is owner


# ── KBS notice after check-in ──


def _tenant(country):
    return SimpleNamespace(tenants=SimpleNamespace(find_one=AsyncMock(return_value={"country": country})))


@pytest.mark.asyncio
@pytest.mark.parametrize("country", [None, "TR", "Türkiye", "Turkey"])
async def test_checkin_reports_missing_identity_without_names(monkeypatch, country):
    readiness = {
        "guests": [{"guest_name": "Ada Lovelace", "missing_fields": ["id_number"]}, {"guest_name": "B", "missing_fields": ["id_number", "gender"]}],
        "unregistered_occupants": 1,
    }
    monkeypatch.setattr(kbs_readiness, "booking_readiness", AsyncMock(return_value=readiness))
    notice = await kbs_readiness.checkin_notice(_tenant(country), "t1", "b1")
    assert notice == {"kbs_missing_fields": ["gender", "id_number"], "kbs_unregistered_occupants": 1}


@pytest.mark.asyncio
async def test_checkin_notice_never_fails_the_checkin(monkeypatch):
    monkeypatch.setattr(kbs_readiness, "booking_readiness", AsyncMock(side_effect=RuntimeError("db")))
    empty = {"kbs_missing_fields": [], "kbs_unregistered_occupants": 0}
    assert await kbs_readiness.checkin_notice(_tenant("TR"), "t1", "b1") == empty
    # KBS is a Turkish notification; a hotel abroad must not be warned.
    kbs_readiness.booking_readiness.side_effect = AssertionError
    assert await kbs_readiness.checkin_notice(_tenant("Germany"), "t1", "b1") == empty


def test_checkin_paths_carry_the_notice():
    from core import atomic_checkin_checkout
    from domains.pms import frontdesk_service

    assert "checkin_notice" in inspect.getsource(atomic_checkin_checkout.check_in_booking_atomic)
    assert "checkin_notice" in inspect.getsource(frontdesk_service.FrontdeskService.checkin)


# ── Quick walk-in form ──


@pytest.mark.parametrize(
    "change",
    [
        {"guest_name": " "},
        {"room_type": ""},
        {"check_out": "2026-05-01"},
        {"adults": "iki"},
        {"adults": -1},
        {"guest_id_number": "12345678901", "guest_id_type": "tc_kimlik", "guest_nationality": "TR"},
    ],
)
def test_walk_in_form_is_checked_before_writing(change):
    from routers.departments.bookings import _walk_in_request

    form = {"guest_name": "Ada", "room_type": "Std", "check_in": "2026-05-01", "check_out": "2026-05-02"}
    assert _walk_in_request(form)["guest_phone"] == ""  # Phone is optional.
    with pytest.raises(HTTPException) as error:
        _walk_in_request({**form, **change})
    assert error.value.status_code == 422
