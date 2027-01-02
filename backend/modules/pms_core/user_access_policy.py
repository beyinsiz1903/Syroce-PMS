"""Tenant-user workspace policy; never replaces operation/object/plan guards."""

import json
from pathlib import Path

from fastapi import HTTPException

from common.deployment import is_onprem
from models.enums import UserRole

CATALOG = json.loads(Path(__file__).with_name("user_access_catalog.json").read_text())
PAGES = {page["key"]: page for page in CATALOG["pages"]}
# Administrative powers and destructive accounting operations cannot be delegated
# via a page toggle. They retain their dedicated role/operation guards.
DELEGABLE_PERMISSIONS = frozenset(
    {
        "view_bookings",
        "create_booking",
        "edit_booking",
        "checkin",
        "checkout",
        "view_folio",
        "post_charge",
        "post_payment",
        "view_companies",
        "view_hk_board",
        "update_room_status",
        "assign_task",
        "view_reports",
        "view_financial_reports",
        "run_night_audit",
        "view_hr",
        "view_procurement",
        "view_contact_center",
        "manage_contact_center",
        "send_urgent_message",
        "view_audit_log",
    }
)


def effective_permissions(user):
    from modules.pms_core.role_permission_service import RolePermissionService

    role = getattr(user.role, "value", user.role)
    return sorted(set(RolePermissionService().get_user_permissions(role)) | set(getattr(user, "granted_permissions", None) or []))


def can_access_page(user, key):
    from modules.pms_core.module_scope_service import has_module_scope

    if user.role == UserRole.SUPER_ADMIN:
        return True
    page = PAGES.get(key)
    if not page or not has_module_scope(user, page["module"]):
        return False
    if getattr(user, "page_access", {}).get(key) is False:
        return False
    # A visibility grant is never an operation-permission bypass.
    permissions = set(effective_permissions(user))
    return set(page["permissions"]).issubset(permissions) and (not page.get("any_permissions") or bool(permissions.intersection(page["any_permissions"])))


# What the floor and kitchen teams may change. Everything else under the
# restaurant addresses (menu prices, exchange rates, coupons, loyalty rules,
# printers, recipes) is configuration and stays with management. New write
# endpoints are therefore closed to them until listed here.
_RESTAURANT_WRITES = {
    "waiter": (
        "/api/pos/v2/orders",
        "/api/pos/v2/checkout",
        "/api/pos/v2/tables",
        "/api/pos/v2/tabs",
        "/api/pos/tables",
        "/api/pos/transaction",
        "/api/pos/check-split",
        "/api/pos/transfer-table",
        "/api/pos/create-order",
        "/api/pos/validate-room-charge",
        "/api/pos/reservations",
        "/api/pos/mobile/quick-order",
        "/api/pos/mobile/order",
        "/api/pos/kds",
        "/api/pos/ext/shifts",
        "/api/pos/ext/coupons/validate",
        "/api/pos/ext/coupons/redeem",
        "/api/pos/ext/loyalty/earn",
        "/api/pos/ext/loyalty/redeem",
        "/api/pos/ext/print/jobs",
        "/api/fnb/kitchen-order",
    ),
    "kitchen": ("/api/fnb/kitchen-order", "/api/pos/kds"),
}


# Guests and agency users are not hotel staff. Anyone can open a guest account,
# and hundreds of endpoints only ask for "a signed-in user", so these accounts
# reach what is listed here and nothing else. New endpoints are closed to them.
_OUTSIDER_PATHS = {
    "guest": (
        "/api/auth",
        "/api/2fa",
        "/api/guest",
        "/api/checkin/online",
        "/api/upsell/accept",
        "/api/upsell/products",
        "/api/notifications/push/register",
        "/api/notifications/push/unregister",
    ),
    "agency_admin": ("/api/auth", "/api/2fa", "/api/agency-portal"),
    "agency_agent": ("/api/auth", "/api/2fa", "/api/agency-portal"),
}
_GUEST_CLOSED = ("/api/guest/staff",)
# Deployment, infrastructure and platform diagnostics: no department works there.
_PLATFORM_PATHS = (
    "/api/data-pipeline",
    "/api/deploy",
    "/api/event-bus",
    "/api/incidents",
    "/api/infra",
    "/api/lockdown",
    "/api/pilot",
    "/api/production",
    "/api/production-golive",
    "/api/runtime",
    "/api/system",
    "/api/system-health",
    "/api/tenant-isolation",
    "/api/validation",
    "/api/wire-status",
    "/api/workers",
)


def _under(path, prefixes):
    return any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)


def enforce_identity_boundary(user, path, method):
    """Rules that hold for the kind of account, whatever the endpoint checks."""
    role = getattr(user.role, "value", user.role)
    if role == UserRole.SUPER_ADMIN.value:
        return
    path = path.rstrip("/")
    allowed = _OUTSIDER_PATHS.get(role)
    if allowed is not None:
        if not _under(path, allowed) or (role == "guest" and _under(path, _GUEST_CLOSED)):
            raise HTTPException(403, "Bu hesap bu işleme açık değil")
        if role == "guest" and _under(path, ("/api/guest",)) and not user.tenant_id and not getattr(user, "email_verified", False):
            # Stays are matched by e-mail: an unproven address could be anyone's.
            raise HTTPException(403, "Rezervasyonlarınızı görmek için e-posta adresinizi doğrulayın")
        return
    if _under(path, _PLATFORM_PATHS) and not (role == UserRole.ADMIN.value and is_onprem()):
        # Any visitor can sign up as the administrator of a new hotel; only a
        # hotel running its own server administers the platform too.
        raise HTTPException(403, "Bu ekran platform yöneticisine açıktır")
    _enforce_restaurant_writes(user, path, method)


def _enforce_restaurant_writes(user, path, method):
    allowed = _RESTAURANT_WRITES.get(getattr(user.role, "value", user.role))
    if allowed is None or method.upper() in ("GET", "HEAD", "OPTIONS"):
        return
    if not path.startswith(("/api/pos/", "/api/fnb/")):
        return
    if not any(path == prefix or path.startswith(prefix + "/") for prefix in allowed):
        raise HTTPException(403, "Bu işlem için yönetici yetkisi gerekir")


def enforce_request_access(user, path, method):
    """Apply resource policy to authenticated requests (including cached routes).

    Public/provider callbacks do not use get_current_user, so this guard does
    not interfere with integrations. Shared PMS resources are available to any
    authorised consuming page, rather than trusting a client-supplied page name.
    """
    if user.role == UserRole.SUPER_ADMIN:
        return
    path = path.rstrip("/")
    enforce_identity_boundary(user, path, method)
    if path in {"/api/night-audit/business-date", "/api/pms-core/night-audit/business-date"}:
        return  # Existing VIEW_BOOKINGS check is the authority for this metadata.
    if method == "GET" and path.startswith("/api/hr/staff/") and path.endswith("/profile"):
        return  # Existing object-level self-service/department guard.
    if path == "/api/maintenance/work-orders" and method.upper() in ("GET", "POST"):
        # Arıza bildirimi ve bildirilen arızaları izleme resepsiyon/kat
        # hizmetleri ekranlarından da yapılır; durum değişikliği ve diğer
        # teknik servis uçları aşağıdaki normal sayfa kuralına tabidir.
        if any(can_access_page(user, key) for key in ("maintenance", "frontdesk", "housekeeping")):
            return
        raise HTTPException(403, "PAGE_ACCESS_DENIED")
    if method.upper() == "GET" and path == "/api/channel-manager/unified-rate-manager/pricing-settings":
        # The booking form prices adults and children by these rules. Without
        # them reception quoted the base rate for every party size.
        if any(can_access_page(user, key) for key in ("rate_manager", "bookings", "calendar", "frontdesk")):
            return
        raise HTTPException(403, "PAGE_ACCESS_DENIED")
    shared = {
        # Pricing works on the hotel's room types, read from the same list.
        "/api/pms/rooms": ("rooms", "calendar", "bookings", "frontdesk", "housekeeping", "rate_manager"),
        "/api/pms/room-blocks": ("rooms", "calendar", "housekeeping"),
        "/api/pms/bookings": ("bookings", "calendar", "frontdesk", "cashier", "reports"),
        # Reservation detail and search carry guest identity, contact and folio
        # data: the same workspaces as the booking list, never housekeeping,
        # maintenance or general staff accounts.
        "/api/pms/reservations": ("bookings", "calendar", "frontdesk", "cashier", "reports"),
        "/api/reservations": ("bookings", "calendar", "frontdesk", "cashier", "reports"),
        "/api/reservations/search": ("bookings", "calendar", "frontdesk", "cashier", "reports", "contact_center"),
        "/api/pms/guests": ("guests", "bookings", "calendar", "frontdesk"),
        "/api/pms/calendar/rates": ("calendar",),
        # Moving a guest to a sister hotel starts from the reservation; each
        # hotel's finance team follows its own settlements. The endpoints keep
        # their own role and chain-membership checks.
        "/api/platform/multi-property/search-availability": ("bookings", "calendar", "frontdesk"),
        "/api/platform/multi-property/transfer-reservation": ("bookings", "calendar", "frontdesk"),
        "/api/platform/multi-property/transfers": ("finance", "frontdesk", "multi_property"),
        "/api/platform/multi-property/transfer-settlements": ("finance", "multi_property"),
        # Read-only room board; the reception mobile screen shows it too.
        "/api/housekeeping/mobile/room-tasks": ("housekeeping", "frontdesk", "rooms"),
        "/api/housekeeping/room-status": ("housekeeping", "frontdesk", "rooms"),
        # Stock cards live under the accounting address; the stock team works
        # on them as well as finance.
        "/api/accounting/inventory": ("stock", "finance"),
        "/api/accounting/setup-kits": ("stock", "finance"),
        "/api/pos/mobile/stock-levels": ("stock", "pos"),
        "/api/pos/mobile/low-stock-alerts": ("stock", "pos"),
        "/api/fnb/kitchen-display": ("kitchen", "pos"),
        "/api/fnb/kitchen-order": ("kitchen", "pos"),
        "/api/pos/kds": ("kitchen", "pos"),
        "/api/pos/spa": ("spa", "pos"),
        # Spa treatments carry guest names and charge the room: the spa team,
        # reception, cashier and finance, not every signed-in account.
        "/api/spa": ("spa", "frontdesk", "cashier", "finance"),
        # Channel bookings waiting for a room are assigned by reception; each
        # endpoint asks for the edit-booking permission.
        "/api/channel-manager/conflict-queue": ("channel_manager", "calendar", "bookings", "frontdesk"),
        "/api/folio": ("cashier", "invoice"),
        # Totals only; the endpoint asks for the financial report permission.
        "/api/folio/reports": ("cashier", "invoice", "reports"),
        "/api/folios": ("cashier", "invoice"),
        "/api/pms/folios": ("cashier", "invoice"),
    }
    for prefix, pages in sorted(shared.items(), key=lambda pair: -len(pair[0])):
        if path == prefix or path.startswith(prefix + "/"):
            if not any(can_access_page(user, key) for key in pages):
                raise HTTPException(403, "PAGE_ACCESS_DENIED")
            return
    matches = [(prefix, page["key"]) for page in PAGES.values() for prefix in page["api_prefixes"] if path == prefix or path.startswith(prefix + "/")]
    if matches and not can_access_page(user, max(matches, key=lambda match: len(match[0]))[1]):
        raise HTTPException(403, "PAGE_ACCESS_DENIED")


def role_access_matrix():
    from modules.pms_core.module_scope_service import ROLE_DEFAULT_MODULE_SCOPES
    from modules.pms_core.role_permission_service import RolePermissionService

    return [
        {
            "role": role.value,
            "modules": ["*"] if role == UserRole.SUPER_ADMIN else sorted(ROLE_DEFAULT_MODULE_SCOPES.get(role.value, [])),
            "permissions": sorted(RolePermissionService().get_user_permissions(role.value)),
        }
        for role in UserRole
    ]
