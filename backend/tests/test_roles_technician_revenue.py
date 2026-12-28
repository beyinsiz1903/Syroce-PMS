"""Teknisyen and gelir müdürü roles: what each may and may not do."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from domains.admin.router.hotel import ROLES_BY_TIER as HOTEL_ROLES
from domains.admin.router.tenants import ROLES_BY_TIER as TENANT_ROLES
from domains.admin.router.users import ASSIGNABLE_ROLES_BY_TIER
from domains.pms.maintenance_router import _can_manage_work_orders
from models.enums import ROLE_PERMISSIONS, Permission, UserRole
from modules.pms_core.module_scope_service import has_module_scope
from modules.pms_core.role_permission_service import MODULE_ROLES, RolePermissionService

TECH = UserRole.MAINTENANCE_TECHNICIAN
REV = UserRole.REVENUE_MANAGER


def test_technician_has_no_booking_money_or_rate_rights():
    perms = set(ROLE_PERMISSIONS[TECH])
    assert Permission.VIEW_HK_BOARD in perms
    for denied in (Permission.VIEW_BOOKINGS, Permission.POST_PAYMENT, Permission.POST_CHARGE,
                   Permission.OVERRIDE_RATE, Permission.VIEW_FOLIO, Permission.SYSTEM_SETTINGS):
        assert denied not in perms


def test_revenue_manager_sets_rates_but_does_not_touch_money_or_settings():
    service = RolePermissionService()
    service.enforce_permission(REV.value, "manage_rates")
    service.enforce_permission(REV.value, "manage_pricing")
    service.enforce_permission(REV.value, "view_executive_reports")
    for operation in ("manage_approvals",):
        with pytest.raises(HTTPException):
            service.enforce_permission(REV.value, operation)
    perms = set(ROLE_PERMISSIONS[REV])
    for denied in (Permission.POST_PAYMENT, Permission.POST_CHARGE, Permission.VOID_CHARGE, Permission.SYSTEM_SETTINGS):
        assert denied not in perms


def test_technician_reaches_field_work_but_not_manager_settings():
    assert TECH in MODULE_ROLES["maintenance_field"]
    assert TECH not in MODULE_ROLES["maintenance"]  # SLA and schedule settings stay with managers
    assert TECH not in MODULE_ROLES["housekeeping"]
    assert MODULE_ROLES["maintenance"] <= MODULE_ROLES["maintenance_field"]


def test_default_module_scopes():
    tech = {"role": "maintenance_technician"}
    rev = {"role": "revenue_manager"}
    assert has_module_scope(tech, "maintenance") and has_module_scope(tech, "tasks")
    assert not has_module_scope(tech, "frontdesk") and not has_module_scope(tech, "cashier")
    assert has_module_scope(rev, "channel_manager") and has_module_scope(rev, "reports")
    assert not has_module_scope(rev, "cashier") and not has_module_scope(rev, "finance")


def test_technician_can_run_work_orders_front_desk_cannot():
    assert _can_manage_work_orders(SimpleNamespace(role="maintenance_technician", tenant_id="t", email="x@y"))
    assert not _can_manage_work_orders(SimpleNamespace(role="front_desk", tenant_id="t", email="x@y"))


def test_roles_offered_on_paid_plans():
    for table in (ASSIGNABLE_ROLES_BY_TIER, HOTEL_ROLES, TENANT_ROLES):
        assert "maintenance_technician" in table["professional"]
        assert {"maintenance_technician", "revenue_manager"} <= set(table["enterprise"])
        assert "revenue_manager" not in table["basic"]
