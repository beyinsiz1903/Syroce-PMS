"""Otel kullanıcısı süperadmin açamaz, kimseyi süperadmin yapamaz ve
yetkisi yüksek bir hesabı devralamaz."""

import importlib
import pkgutil
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

import domains.admin.router as admin_router_pkg
import domains.admin.router.hotel as hotel
import domains.admin.router.users as users_router
import domains.hr.router as hr
from domains.admin.schemas import CreateTeamMemberRequest, UpdateTeamMemberRoleRequest
from models.enums import UserRole
from routers.platform_scaling import CHAIN_TEAM_ROLES

HOTEL_ADMIN = SimpleNamespace(id="admin-1", name="Yönetici", tenant_id="hotel-a", role=UserRole.ADMIN, roles=[])
TIERS = ["mini", "basic", "pro", "professional", "ultra", "enterprise"]


def _fake_db(tier, target=None):
    users = SimpleNamespace(
        find_one=AsyncMock(return_value=target),
        insert_one=AsyncMock(),
        update_one=AsyncMock(return_value=SimpleNamespace(matched_count=1, modified_count=1)),
        count_documents=AsyncMock(return_value=1),
    )
    tenants = SimpleNamespace(find_one=AsyncMock(return_value={"id": "hotel-a", "subscription_tier": tier}))
    return SimpleNamespace(users=users, tenants=tenants)


def test_no_plan_offers_super_admin():
    checked = 0
    for info in pkgutil.iter_modules(admin_router_pkg.__path__):
        module = importlib.import_module(f"{admin_router_pkg.__name__}.{info.name}")
        for table_name in ("ROLES_BY_TIER", "ASSIGNABLE_ROLES_BY_TIER"):
            for tier, roles in getattr(module, table_name, {}).items():
                assert "super_admin" not in roles, f"{info.name}.{table_name}[{tier}]"
                checked += 1
    assert checked
    assert UserRole.SUPER_ADMIN not in CHAIN_TEAM_ROLES


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", TIERS)
async def test_hotel_admin_cannot_create_super_admin(monkeypatch, tier):
    db = _fake_db(tier)
    monkeypatch.setattr(hotel, "db", db)
    payload = CreateTeamMemberRequest(email="x@example.com", password="password-123", name="X", role="super_admin")

    with pytest.raises(HTTPException) as exc:
        await hotel.add_team_member(payload, HOTEL_ADMIN)

    assert exc.value.status_code == 400
    db.users.insert_one.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", TIERS)
async def test_hotel_admin_cannot_promote_to_super_admin(monkeypatch, tier):
    db = _fake_db(tier, {"id": "u1", "tenant_id": "hotel-a", "role": "front_desk"})
    monkeypatch.setattr(hotel, "db", db)

    with pytest.raises(HTTPException) as exc:
        await hotel.update_team_member_role("u1", UpdateTeamMemberRoleRequest(role="super_admin"), HOTEL_ADMIN)

    assert exc.value.status_code == 400
    db.users.update_one.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", TIERS)
async def test_provisioning_rejects_super_admin(monkeypatch, tier):
    db = _fake_db(tier)
    monkeypatch.setattr(users_router, "db", db)
    payload = users_router.ProvisionUserRequest(name="X", email="x@example.com", role="super_admin", mode="temp")

    with pytest.raises(HTTPException) as exc:
        await users_router.provision_user(payload, HOTEL_ADMIN)

    assert exc.value.status_code == 400
    db.users.insert_one.assert_not_awaited()


# ── İK ekranından giriş e-postası değiştirerek hesap devralma ──

SUPERVISOR = SimpleNamespace(id="sup-1", name="Süpervizör", tenant_id="hotel-a", role=UserRole.SUPERVISOR, roles=[])


@pytest.fixture
def hr_db(monkeypatch):
    db = _fake_db("enterprise", {"id": "admin-1", "email": "SYR1:ciphertext"})
    db.staff_members = SimpleNamespace(find_one=AsyncMock(return_value=None))
    monkeypatch.setattr(hr, "db", db)
    monkeypatch.setattr(hr, "decrypt_user_doc", lambda row: {**row, "email": "Admin@Hotel.com"})
    return db


@pytest.mark.asyncio
async def test_hr_cannot_change_login_email(hr_db):
    with pytest.raises(HTTPException) as exc:
        await hr.update_staff_member("admin-1", hr.StaffUpdatePayload(email="attacker@example.com"), SUPERVISOR, None)

    assert exc.value.status_code == 403
    hr_db.users.update_one.assert_not_awaited()


@pytest.mark.asyncio
async def test_hr_can_still_update_name_and_phone(hr_db):
    # Eski ekran sürümü değişmemiş e-postayı da gönderir; bu kaydı engellememeli.
    payload = hr.StaffUpdatePayload(name="Yeni Ad", phone="+90555", email="admin@hotel.com")
    result = await hr.update_staff_member("admin-1", payload, SUPERVISOR, None)

    assert result["success"] is True
    written = hr_db.users.update_one.await_args.args[1]["$set"]
    assert written["name"] == "Yeni Ad" and written["phone"] == "+90555"
    assert "email" not in written


@pytest.mark.asyncio
async def test_hr_email_change_blocked_when_current_email_unreadable(hr_db, monkeypatch):
    monkeypatch.setattr(hr, "decrypt_user_doc", lambda row: row)
    with pytest.raises(HTTPException) as exc:
        await hr.update_staff_member("admin-1", hr.StaffUpdatePayload(email="attacker@example.com"), SUPERVISOR, None)

    assert exc.value.status_code == 403


# ── İşten ayrılışla yetkili hesabı kapatma ──

SUPER_ADMIN = SimpleNamespace(id="root", name="Süperadmin", tenant_id="hotel-a", role=UserRole.SUPER_ADMIN, roles=[])


def _offboarding_db(monkeypatch, target_role, linked, roles=None):
    """linked: İK kaydına bağlı hesap; değilse personel doğrudan kullanıcı kaydından gelir."""
    target = {"id": "target-1", "name": "Hedef", "role": target_role, "roles": roles or []}
    db = _fake_db("enterprise", target)
    staff = {"id": "staff-1", "user_id": "target-1", "name": "Hedef", "active": False, "hire_date": "2024-01-01"}
    ok = SimpleNamespace(matched_count=1 if linked else 0)
    db.staff_members = SimpleNamespace(
        find_one=AsyncMock(return_value=dict(staff) if linked else None), update_one=AsyncMock(return_value=ok)
    )
    cursor = SimpleNamespace(to_list=AsyncMock(return_value=[]))
    cursor.sort = lambda *_a: cursor
    db.staff_equipment = SimpleNamespace(find=lambda *_a, **_k: cursor)
    db.tenant_settings = SimpleNamespace(find_one=AsyncMock(return_value=None))
    db.staff_terminations = SimpleNamespace(insert_one=AsyncMock())
    monkeypatch.setattr(hr, "db", db)
    monkeypatch.setattr(hr, "_audit", AsyncMock())
    monkeypatch.setattr(hr, "release_quota", AsyncMock())
    return db


async def _offboard(action, linked, actor):
    staff_id = "staff-1" if linked else "target-1"
    if action == "delete":
        return await hr.delete_staff_member(staff_id, actor, None)
    payload = hr.TerminationPayload(reason="resign", last_day="2026-06-30")
    return await hr.terminate_staff(staff_id, payload, False, actor, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("action", ["delete", "terminate"])
@pytest.mark.parametrize(
    ("actor", "target_role", "roles", "allowed"),
    [
        (SUPERVISOR, "super_admin", [], False),
        (SUPERVISOR, "admin", [], False),
        (SUPERVISOR, "supervisor", [], False),
        (SUPERVISOR, "staff", ["super_admin"], False),
        (SUPERVISOR, "front_desk", [], True),
        (HOTEL_ADMIN, "super_admin", [], False),
        (HOTEL_ADMIN, "supervisor", [], True),
        (HOTEL_ADMIN, "admin", [], True),
        (SUPER_ADMIN, "admin", [], True),
    ],
)
async def test_offboarding_cannot_close_higher_login(monkeypatch, linked, action, actor, target_role, roles, allowed):
    db = _offboarding_db(monkeypatch, target_role, linked, roles)

    if allowed:
        assert (await _offboard(action, linked, actor))["success"] is True
        assert db.users.update_one.await_args.args[1]["$set"]["is_active"] is False
        return

    with pytest.raises(HTTPException) as exc:
        await _offboard(action, linked, actor)
    assert exc.value.status_code == 403
    db.users.update_one.assert_not_awaited()
    db.staff_members.update_one.assert_not_awaited()
    db.staff_terminations.insert_one.assert_not_awaited()
