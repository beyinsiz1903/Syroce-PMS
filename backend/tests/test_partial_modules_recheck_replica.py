"""Regression tests for the partly working modules re-check.

Each test pins one problem that was reproduced on a local install before the
fix: login with ``.local`` mail, the silent 50-room limit, surname search,
rooms stuck in maintenance, fault reports from other teams, the bulk
housekeeping action, the inactive accommodation tax, calendar room moves, the
second night-audit engine, stayover rooms after the night audit, the missing
housekeeping staff panel, deposit/e-invoice permissions and the POS index.
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.dependencies.utils import get_dependant

from tests.test_pos_final_consistency_replica import db as db  # noqa: F401  (fixture)


@pytest.fixture
def no_hk_cache(monkeypatch):
    monkeypatch.setattr("routers.housekeeping._invalidate_hk_caches", lambda *_: None)


# ── login with a .local / .lan address ────────────────────────────────


@pytest.mark.parametrize("email", ["resepsiyon@otel.local", "kat@hotel.lan", "info@syroce.com"])
def test_local_hotel_mail_domains_are_valid_login_addresses(email):
    from models.schemas import UserLogin

    assert UserLogin(email=email, password="x").email == email


# ── room limit ────────────────────────────────────────────────────────


@pytest.mark.parametrize("tenant,expected", [({}, None), ({"total_rooms": None}, None), ({"total_rooms": 0}, None), ({"total_rooms": "60"}, 60)])
def test_room_limit_only_applies_when_the_package_sets_one(tenant, expected):
    from routers.pms_rooms import _room_limit

    assert _room_limit(tenant) == expected


def test_room_capacity_check_counts_the_rooms_being_added():
    from routers.pms_rooms import _ensure_room_capacity

    _ensure_room_capacity(None, 500, 50)
    _ensure_room_capacity(60, 50, 10)
    with pytest.raises(HTTPException) as exc:
        _ensure_room_capacity(60, 55, 10)
    assert exc.value.status_code == 400


# ── reservation search by surname / room number ─────────────────────


@pytest.mark.asyncio
async def test_booking_search_finds_guest_surname_and_room_number(db, monkeypatch):
    import routers.pms_bookings as bookings
    import routers.pms_guests as guests

    monkeypatch.setattr(bookings, "db", db)
    await db.rooms.insert_one({"id": "room-101", "tenant_id": "t", "room_number": "101"})

    async def fake_matches(tenant_id, term, limit):
        assert tenant_id == "t"
        return [{"id": "guest-1"}] if term.casefold() == "yılmaz" else []

    monkeypatch.setattr(guests, "_find_guest_matches", fake_matches)
    by_surname = await bookings._booking_search_extra_conditions("t", "Yılmaz")
    assert {"guest_id": {"$in": ["guest-1"]}} in by_surname
    by_room = await bookings._booking_search_extra_conditions("t", "101")
    assert {"room_id": {"$in": ["room-101"]}} in by_room
    assert await bookings._booking_search_extra_conditions("t", "  ") == []


# ── maintenance → clean releases the room only without open work ────


@pytest.mark.asyncio
async def test_room_leaves_maintenance_only_when_no_open_work_order(db, monkeypatch, no_hk_cache):
    import domains.pms.maintenance_room_release as release

    monkeypatch.setattr(release, "db", db)
    await db.rooms.insert_one({"id": "r1", "tenant_id": "t", "status": "maintenance", "housekeeping_status": "clean", "current_booking_id": None})
    await db.maintenance_work_orders.insert_one({"id": "w1", "tenant_id": "t", "room_id": "r1", "status": "in_progress"})

    room = await db.rooms.find_one({"id": "r1"})
    assert await release.maintenance_hold_reason(room, "t")
    assert await release.release_room_after_maintenance("t", "r1") is False
    assert (await db.rooms.find_one({"id": "r1"}))["status"] == "maintenance"

    await db.maintenance_work_orders.update_one({"id": "w1"}, {"$set": {"status": "completed"}})
    assert await release.release_room_after_maintenance("t", "r1") is True
    assert (await db.rooms.find_one({"id": "r1"}))["status"] == "available"


@pytest.mark.asyncio
async def test_fault_from_mobile_is_mirrored_and_closed_with_its_work_order(db, monkeypatch, no_hk_cache):
    import domains.pms.maintenance_room_release as release

    monkeypatch.setattr(release, "db", db)
    room = {"id": "r2", "room_number": "105", "tenant_id": "t"}
    await db.tasks.insert_one({"id": "task-1", "tenant_id": "t", "department": "maintenance", "status": "open", "room_id": "r2"})
    await release.mirror_fault_to_work_order(
        "t", room, room_id="r2", issue_type="plumbing", priority="high", description="Musluk akıyor",
        source="mobile", reported_by_user_id="u1", reported_by_role="housekeeping", link={"mobile_task_id": "task-1"},
    )
    order = await db.maintenance_work_orders.find_one({"tenant_id": "t", "mobile_task_id": "task-1"})
    assert order and order["status"] == "open" and order["room_id"] == "r2"

    await release.close_linked_fault_records("t", order, "completed")
    assert (await db.tasks.find_one({"id": "task-1"}))["status"] == "completed"


# ── maintenance page shared with reception and housekeeping ─────────


def test_work_order_list_and_report_are_shared_but_board_changes_are_not(monkeypatch):
    import modules.pms_core.module_scope_service as scope

    monkeypatch.setattr(scope, "has_module_scope", lambda user, name: name in user.scopes)
    reception = SimpleNamespace(scopes={"frontdesk"})
    staff = SimpleNamespace(scopes=set())

    def request(method, path):
        return SimpleNamespace(method=method, url=SimpleNamespace(path=path))

    assert scope._is_fault_report(request("POST", "/api/maintenance/work-orders"), reception)
    assert scope._is_fault_report(request("GET", "/api/maintenance/work-orders"), reception)
    assert not scope._is_fault_report(request("PATCH", "/api/maintenance/work-orders/w1"), reception)
    assert not scope._is_fault_report(request("POST", "/api/maintenance/work-orders"), staff)


def test_only_maintenance_managers_can_change_work_orders():
    from domains.pms.maintenance_router import _can_manage_work_orders

    reception = SimpleNamespace(role="front_desk", module_scopes=["frontdesk"], is_super_admin=False)
    housekeeping = SimpleNamespace(role="housekeeping", module_scopes=["housekeeping"], is_super_admin=False)
    assert not _can_manage_work_orders(reception)
    assert not _can_manage_work_orders(housekeeping)


# ── bulk housekeeping action reads the rooms the screen sends ──────


def test_bulk_status_reads_room_ids_from_the_query_string():
    from routers.hotel_services_pkg.housekeeping_settings import bulk_update_room_status

    dependant = get_dependant(path="/housekeeping/rooms/bulk-status", call=bulk_update_room_status)
    assert "room_ids" in {param.name for param in dependant.query_params}
    assert not dependant.body_params


# ── accommodation tax switched off ──────────────────────────────────


@pytest.mark.asyncio
async def test_inactive_accommodation_tax_rate_is_zero(db, monkeypatch):
    import routers.finance.konaklama_vergisi_core as tax

    monkeypatch.setattr(tax, "db", db)
    await db.city_tax_rules.insert_one({"tenant_id": "t", "active": False, "rate_percent": 2})
    assert await tax.get_accommodation_tax_rate("t", "2026-12-27") == 0.0


# ── calendar move must not free another guest's room ───────────────


@pytest.mark.asyncio
async def test_room_release_only_frees_the_moving_booking(db, monkeypatch):
    import modules.reservations.repository as repo_module

    monkeypatch.setattr(repo_module, "db", db)
    await db.rooms.insert_many([
        {"id": "102", "tenant_id": "t", "status": "occupied", "current_booking_id": "in-house"},
        {"id": "103", "tenant_id": "t", "status": "occupied", "current_booking_id": "moving"},
    ])
    repo = repo_module.ReservationsRepository()
    assert await repo.release_room_if_held_by("t", "102", "moving", "available") is False
    assert (await db.rooms.find_one({"id": "102"}))["current_booking_id"] == "in-house"
    assert await repo.release_room_if_held_by("t", "103", "moving", "dirty") is True
    moved_from = await db.rooms.find_one({"id": "103"})
    assert moved_from["status"] == "dirty" and moved_from["current_booking_id"] is None


# ── second night-audit engine is closed ─────────────────────────────


@pytest.mark.asyncio
async def test_old_night_audit_engines_refuse_to_roll_the_business_date(monkeypatch):
    import routers.pms_hardening as hardening
    from routers.reports_pkg import night_audit as reports

    monkeypatch.setattr(hardening.perm_svc, "enforce_user_permission", lambda *_: None)
    user = SimpleNamespace(tenant_id="t", role="admin")
    with pytest.raises(HTTPException) as first:
        await hardening.api_run_night_audit(hardening.NightAuditRequest(business_date="2027-03-15"), user)
    with pytest.raises(HTTPException) as second:
        await reports.run_night_audit("2027-03-15", user, None)
    assert first.value.status_code == second.value.status_code == 410
    assert first.value.detail["path"] == "/night-audit"


# ── night audit marks stayover rooms dirty ──────────────────────────


@pytest.mark.asyncio
async def test_night_audit_marks_only_in_house_rooms_dirty(db, monkeypatch, no_hk_cache):
    import core.night_audit_hardened as audit

    monkeypatch.setattr(audit, "db", db)
    await db.bookings.insert_many([
        {"id": "b-in", "tenant_id": "t", "status": "checked_in"},
        {"id": "b-out", "tenant_id": "t", "status": "checked_out"},
    ])
    await db.rooms.insert_many([
        {"id": "r-stay", "tenant_id": "t", "status": "occupied", "current_booking_id": "b-in", "housekeeping_status": "clean"},
        {"id": "r-stale", "tenant_id": "t", "status": "occupied", "current_booking_id": "b-out", "housekeeping_status": "clean"},
        {"id": "r-vacant", "tenant_id": "t", "status": "available", "current_booking_id": None, "housekeeping_status": "clean"},
        {"id": "r-other", "tenant_id": "x", "status": "occupied", "current_booking_id": "b-in", "housekeeping_status": "clean"},
    ])
    assert await audit.mark_stayover_rooms_dirty("t", "run-1") == 1
    states = {room["id"]: room for room in await db.rooms.find({}).to_list(10)}
    assert states["r-stay"]["housekeeping_status"] == "dirty" and states["r-stay"]["status"] == "occupied"
    assert states["r-stay"]["current_booking_id"] == "b-in"
    assert all(states[key]["housekeeping_status"] == "clean" for key in ("r-stale", "r-vacant", "r-other"))
    assert await audit.mark_stayover_rooms_dirty("t", "run-2") == 0

    await db.tenant_settings.update_one({"tenant_id": "t"}, {"$set": {"night_audit_mark_stayovers_dirty": False}})
    await db.rooms.update_one({"id": "r-stay"}, {"$set": {"housekeeping_status": "clean"}})
    assert await audit.mark_stayover_rooms_dirty("t", "run-3") == 0


# ── housekeeping staff panel ────────────────────────────────────────


@pytest.mark.asyncio
async def test_housekeeping_staff_panel_lists_real_staff_and_open_rooms(db, monkeypatch):
    import domains.pms.housekeeping_router as hk
    import security.encrypted_lookup as lookup

    monkeypatch.setattr(hk, "db", db)
    monkeypatch.setattr(lookup, "decrypt_user_doc", lambda doc: doc)
    await db.users.insert_many([
        {"id": "u1", "tenant_id": "t", "name": "Ayşe", "email": "ayse@otel.local", "role": "housekeeping", "is_active": True},
        {"id": "u2", "tenant_id": "t", "name": "Şef", "email": "sef@otel.local", "role": "supervisor", "is_active": True},
        {"id": "u3", "tenant_id": "t", "name": "Resepsiyon", "role": "front_desk", "is_active": True},
        {"id": "u4", "tenant_id": "t", "name": "Eski", "role": "housekeeping", "is_active": False},
    ])
    await db.housekeeping_tasks.insert_many([
        {"id": "h1", "tenant_id": "t", "assigned_to_user_id": "u1", "room_id": "101", "status": "pending", "created_at": "2099-01-01"},
        {"id": "h2", "tenant_id": "t", "assigned_to": "Ayşe", "room_id": "102", "status": "completed", "created_at": "2099-01-01"},
    ])
    result = await hk.get_housekeeping_staff(30, SimpleNamespace(tenant_id="t"))
    names = [row["name"] for row in result["staff"]]
    assert names == ["Şef", "Ayşe"]
    ayse = result["staff"][1]
    assert ayse["assigned_rooms"] == 1 and ayse["tasks_completed"] == 1 and ayse["efficiency"] == 50
    assert result["staff"][0]["efficiency"] is None
    assert result["total_rooms_assigned"] == 1 and result["avg_efficiency"] == 50


# ── permissions on deposit and e-invoice reads ─────────────────────


@pytest.mark.parametrize("module,function", [
    ("routers.reservation_detail", "list_all_deposits"),
    ("routers.reservation_detail", "get_deposits"),
    ("routers.finance.accounting", "get_efatura_settings"),
    ("routers.finance.accounting", "get_efatura_invoices"),
])
def test_payment_reads_require_an_operation_permission(module, function):
    import importlib

    handler = getattr(importlib.import_module(module), function)
    dependant = get_dependant(path="/x/{booking_id}", call=handler)
    assert any(dep.name == "_perm" for dep in dependant.dependencies)


@pytest.mark.asyncio
async def test_efatura_settings_show_no_fake_tax_number(monkeypatch):
    import core.integrations.nilvera.provisioner as provisioner
    import routers.finance.accounting as accounting

    async def config(_tenant_id):
        return {"enabled": False, "api_key_set": False, "seller": {}}

    class _Settings:
        async def find_one(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr(provisioner, "get_nilvera_tenant_config", config)
    monkeypatch.setattr(accounting, "db", SimpleNamespace(efatura_settings=_Settings()))
    result = await accounting.get_efatura_settings(SimpleNamespace(tenant_id="t"), None)
    assert result["vkn"] is None and result["enabled"] is False


# ── POS index can actually be created ───────────────────────────────


@pytest.mark.asyncio
async def test_pos_sale_guard_index_is_accepted_by_mongo(db):
    from bootstrap.phases import perf_indexes

    source = open(perf_indexes.__file__, encoding="utf-8").read()
    assert '"payment_type": {"$exists": False}' not in source
    await db.pos_transactions.create_index(
        [("tenant_id", 1), ("order_id", 1)],
        name="ux_pos_sale_per_order",
        unique=True,
        partialFilterExpression={"status": "completed", "payment_type": None, "order_id": {"$type": "string"}},
    )
    await db.pos_transactions.insert_many([
        {"tenant_id": "t", "status": "completed", "order_id": None},
        {"tenant_id": "t", "status": "completed", "order_id": None},
        {"tenant_id": "t", "status": "completed", "order_id": "o1"},
    ])
    with pytest.raises(Exception):
        await db.pos_transactions.insert_one({"tenant_id": "t", "status": "completed", "order_id": "o1"})
