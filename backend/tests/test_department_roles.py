"""Garson, mutfak, spa, İK and gece denetçisi: what each may and may not do."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from core.spa_mice_authz import require_finance, require_spa_charge, require_spa_ops
from domains.admin.router.hotel import ROLES_BY_TIER as HOTEL_ROLES
from domains.admin.router.tenants import ROLES_BY_TIER as TENANT_ROLES
from domains.admin.router.users import _ROLE_LABELS_TR, ASSIGNABLE_ROLES_BY_TIER
from models.enums import ROLE_PERMISSIONS, Permission, UserRole
from modules.pms_core.module_scope_service import has_module_scope, require_module_scope
from modules.pms_core.role_permission_service import MODULE_ROLES, RolePermissionService
from modules.pms_core.user_access_policy import enforce_request_access

NEW = ("waiter", "kitchen", "spa_staff", "hr_manager", "night_auditor")
MONEY = {Permission.POST_PAYMENT, Permission.POST_CHARGE, Permission.VOID_CHARGE, Permission.VIEW_FOLIO,
         Permission.VIEW_BOOKINGS, Permission.VIEW_FINANCIAL_REPORTS, Permission.SYSTEM_SETTINGS, Permission.OVERRIDE_RATE}


def user(role, **extra):
    return SimpleNamespace(role=UserRole(role), tenant_id="t", email="x@y", granted_permissions=None, page_access={}, **extra)


def allowed(role, path, method="GET"):
    try:
        enforce_request_access(user(role), path, method)
        return True
    except HTTPException as exc:
        assert exc.status_code == 403
        return False


async def scope_ok(role, scope, path, method="GET"):
    request = SimpleNamespace(method=method, url=SimpleNamespace(path=path))
    try:
        await require_module_scope(scope)(request, user(role))
        return True
    except HTTPException:
        return False


@pytest.mark.parametrize("role", ["waiter", "kitchen", "spa_staff", "hr_manager"])
def test_department_staff_have_no_guest_or_money_permissions(role):
    assert not set(ROLE_PERMISSIONS[UserRole(role)]) & MONEY


def test_roles_offered_on_paid_plans_with_a_label():
    for table in (ASSIGNABLE_ROLES_BY_TIER, HOTEL_ROLES, TENANT_ROLES):
        for role in NEW:
            assert role in table["professional"] and role in table["enterprise"]
            assert role not in table["basic"]
    assert set(NEW) <= set(_ROLE_LABELS_TR)


def test_waiter_sells_but_does_not_configure():
    for path in ("/api/pos/v2/orders", "/api/pos/v2/orders/close", "/api/pos/v2/orders/o1/items", "/api/pos/reservations",
                 "/api/pos/tables/t1/status", "/api/pos/ext/shifts/open", "/api/fnb/kitchen-order"):
        assert allowed("waiter", path, "POST"), path
    for path in ("/api/pos/menu-item", "/api/pos/menu-item/1", "/api/pos/ext/currency/rates", "/api/pos/ext/coupons",
                 "/api/pos/ext/loyalty/settings", "/api/pos/ext/happy-hour/rules", "/api/fnb/recipes",
                 "/api/pos/v2/stock/adjust", "/api/pos/spa/memberships"):
        assert not allowed("waiter", path, "POST"), path
    assert not allowed("waiter", "/api/pms/guests") and not allowed("waiter", "/api/spa/appointments")
    service = RolePermissionService()
    # Void, refund and discount need post_charge plus a manager role.
    assert not service.check_permission("waiter", "post_charge")


async def test_kitchen_reaches_its_screen_only():
    assert await scope_ok("kitchen", "pos", "/api/fnb/kitchen-display")
    assert await scope_ok("kitchen", "pos", "/api/fnb/kitchen-order/1/status", "PUT")
    for path in ("/api/pos/v2/orders", "/api/pos/z-report", "/api/fnb/dashboard", "/api/fnb/kitchen-display-x", "/api/pos/spa/reservations"):
        assert not await scope_ok("kitchen", "pos", path), path
    assert allowed("kitchen", "/api/fnb/kitchen-display") and not allowed("kitchen", "/api/pos/transactions")
    assert UserRole.KITCHEN in MODULE_ROLES["kitchen"] and UserRole.KITCHEN not in MODULE_ROLES["pos"]


async def test_spa_team_runs_treatments_without_the_cash_desk():
    spa = user("spa_staff")
    require_spa_ops(spa)
    require_spa_charge(spa)
    with pytest.raises(HTTPException):
        require_finance(spa)
    assert allowed("spa_staff", "/api/spa/appointments", "POST")
    assert await scope_ok("spa_staff", "pos", "/api/pos/spa/reservations")
    assert not await scope_ok("spa_staff", "pos", "/api/pos/v2/orders", "POST")
    for role in ("front_desk", "finance", "night_auditor"):
        assert allowed(role, "/api/spa/appointments")
    assert not allowed("housekeeping", "/api/spa/appointments")


def test_hr_manager_manages_people_only():
    service = RolePermissionService()
    assert service.check_permission("hr_manager", "manage_hr") and service.check_permission("hr_manager", "view_hr_payroll")
    assert allowed("hr_manager", "/api/hr/staff")
    for path in ("/api/pms/guests", "/api/cashier/x", "/api/accounting/x", "/api/reports/x"):
        assert not allowed("hr_manager", path), path


def test_night_auditor_runs_the_night_without_price_or_void_rights():
    service = RolePermissionService()
    for operation in ("run_night_audit", "checkin", "post_payment", "view_reports"):
        assert service.check_permission("night_auditor", operation), operation
    for operation in ("override_rate", "void_charge", "void_payment", "manage_users", "manage_settings", "view_finance_reports"):
        assert not service.check_permission("night_auditor", operation), operation
    for scope in ("frontdesk", "cashier", "night_audit", "reports"):
        assert has_module_scope(user("night_auditor", module_scopes=None), scope)
    assert allowed("night_auditor", "/api/night-audit/run", "POST")


def test_supervisor_and_finance_reach_procurement():
    for role in ("supervisor", "finance", "procurement"):
        assert allowed(role, "/api/procurement/purchase-requests"), role
    assert not allowed("housekeeping", "/api/procurement/purchase-requests")
    assert has_module_scope(user("finance", module_scopes=None), "procurement")


def test_every_hotel_department_reads_the_business_date_but_outsiders_do_not():
    service = RolePermissionService()
    for role in (*NEW, "housekeeping", "staff", "procurement", "front_desk"):
        assert service.check_permission(role, "view_business_date"), role
    for role in ("guest", "agency_admin", "agency_agent"):
        assert not service.check_permission(role, "view_business_date"), role


def test_hr_grant_opens_records_without_payroll():
    service = RolePermissionService()
    assert service.check_permission("staff", "view_hr", ["view_hr"])
    assert not service.check_permission("staff", "view_hr_payroll", ["view_hr"])


def test_revenue_manager_reaches_the_rates_it_manages():
    for path in ("/api/channel-manager/unified-rate-manager/grid", "/api/pms/rooms", "/api/folio/reports/revenue-by-category"):
        assert allowed("revenue_manager", path), path
    # Connections, mappings and guest folios stay closed.
    for path in ("/api/channel-manager/connections", "/api/folio/booking/b1", "/api/pms/guests"):
        assert not allowed("revenue_manager", path), path
    for role in ("front_desk", "sales", "housekeeping", "waiter"):
        assert not allowed(role, "/api/channel-manager/unified-rate-manager/bulk-grid-update", "POST"), role


def test_reception_prices_bookings_by_the_hotels_occupancy_rules():
    path = "/api/channel-manager/unified-rate-manager/pricing-settings"
    for role in ("front_desk", "night_auditor", "supervisor", "revenue_manager"):
        assert allowed(role, path), role
    assert not allowed("front_desk", path, "PUT")
    for role in ("housekeeping", "waiter", "sales"):
        assert not allowed(role, path), role


async def test_occupancy_rules_pass_the_channel_module_for_reception_only():
    path = "/api/channel-manager/unified-rate-manager/pricing-settings"
    assert await scope_ok("front_desk", "channel_manager", path)
    assert not await scope_ok("front_desk", "channel_manager", path, "PUT")
    assert not await scope_ok("front_desk", "channel_manager", "/api/channel-manager/unified-rate-manager/grid")
    assert not await scope_ok("housekeeping", "channel_manager", path)


async def test_revenue_report_opens_with_reporting_but_folios_do_not():
    assert await scope_ok("revenue_manager", "cashier", "/api/folio/reports/revenue-by-category")
    assert not await scope_ok("revenue_manager", "cashier", "/api/folio/reports/revenue-by-category", "POST")
    assert not await scope_ok("revenue_manager", "cashier", "/api/folio/booking/b1")
    assert not await scope_ok("housekeeping", "cashier", "/api/folio/reports/revenue-by-category")


def test_reception_sees_channel_bookings_waiting_for_a_room():
    for role in ("front_desk", "night_auditor", "supervisor"):
        assert allowed(role, "/api/channel-manager/conflict-queue"), role
        assert not allowed(role, "/api/channel-manager/connections"), role
    for role in ("waiter", "housekeeping", "spa_staff"):
        assert not allowed(role, "/api/channel-manager/conflict-queue"), role
