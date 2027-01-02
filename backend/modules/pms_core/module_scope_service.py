"""Module-scoped authorization primitives for Syroce staff users.

This module provides one canonical module vocabulary plus a reusable FastAPI
dependency that can be attached to module routers as they are migrated to
module-scoped RBAC.

Security model:
* ``super_admin`` always has platform-wide access.
* An explicit ``module_scopes`` list is authoritative and overrides role
  defaults. This keeps module QA users restricted to exactly one module.
* Legacy users without ``module_scopes`` receive conservative role defaults.
* Unknown or malformed scopes fail closed.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from fastapi import Depends, HTTPException, Request, status

from core.security import get_current_user

MODULE_SCOPES = frozenset(
    {
        "cashier",
        "channel_manager",
        "finance",
        "frontdesk",
        "housekeeping",
        "hr",
        "invoice",
        "kitchen",
        "maintenance",
        "multi_property",
        "pos",
        "procurement",
        "reports",
        "sales",
        "spa",
        "stock",
        "tasks",
        "night_audit",
        "contact_center",
    }
)

# Used only when an older user document has no explicit module_scopes field.
# Once module_scopes is present, the explicit list is the complete authority.
ROLE_DEFAULT_MODULE_SCOPES: dict[str, frozenset[str]] = {
    "admin": MODULE_SCOPES,
    "supervisor": MODULE_SCOPES,
    "front_desk": frozenset({"frontdesk", "cashier", "night_audit", "contact_center"}),
    "housekeeping": frozenset({"housekeeping", "tasks"}),
    "sales": frozenset({"sales", "reports"}),
    # Finance consumes finalized payroll and its accounting export. HR write
    # operations remain protected independently by manage_hr.
    "finance": frozenset({"cashier", "finance", "hr", "invoice", "procurement", "reports", "night_audit"}),
    "procurement": frozenset({"procurement", "stock"}),
    "staff": frozenset(),
    "call_center_agent": frozenset({"contact_center"}),
    "maintenance_technician": frozenset({"maintenance", "tasks"}),
    "revenue_manager": frozenset({"channel_manager", "reports"}),
    "waiter": frozenset({"pos", "tasks"}),
    "kitchen": frozenset({"kitchen", "tasks"}),
    "spa_staff": frozenset({"spa", "tasks"}),
    "hr_manager": frozenset({"hr", "tasks"}),
    "night_auditor": frozenset({"frontdesk", "cashier", "night_audit", "reports", "contact_center"}),
}

_SCOPE_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


class InvalidModuleScope(ValueError):
    """Raised when code or stored data refers to an unknown module scope."""


def _value(source: Any, key: str, default: Any = None) -> Any:
    if isinstance(source, Mapping):
        return source.get(key, default)
    return getattr(source, key, default)


def _role_value(user: Any) -> str:
    role = _value(user, "role", "")
    return str(getattr(role, "value", role)).strip().lower()


def normalize_module_scope(scope: str) -> str:
    """Normalize one scope and reject values outside the canonical registry."""
    if not isinstance(scope, str):
        raise InvalidModuleScope("MODULE_SCOPE_INVALID")
    normalized = scope.strip().lower().replace("-", "_")
    if normalized.endswith(".*"):
        normalized = normalized[:-2]
    if normalized == "*":
        return normalized
    if not _SCOPE_PATTERN.fullmatch(normalized) or normalized not in MODULE_SCOPES:
        raise InvalidModuleScope("MODULE_SCOPE_UNKNOWN")
    return normalized


def explicit_module_scopes(user: Any) -> frozenset[str] | None:
    """Return explicit scopes, or ``None`` when the legacy field is absent.

    An explicitly stored empty list is meaningful: it means no module access.
    Malformed or unknown stored values are ignored individually and therefore
    fail closed rather than widening access.
    """
    raw = _value(user, "module_scopes", None)
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset()

    normalized: set[str] = set()
    for item in raw:
        try:
            normalized.add(normalize_module_scope(item))
        except InvalidModuleScope:
            continue
    return frozenset(normalized)


def effective_module_scopes(user: Any) -> frozenset[str]:
    """Resolve effective module scopes without widening malformed data."""
    role = _role_value(user)
    if role == "super_admin":
        return frozenset({"*"})

    explicit = explicit_module_scopes(user)
    if explicit is not None:
        return explicit
    return ROLE_DEFAULT_MODULE_SCOPES.get(role, frozenset())


def has_module_scope(user: Any, scope: str) -> bool:
    """Return whether *user* may enter the requested top-level module."""
    try:
        normalized = normalize_module_scope(scope)
    except InvalidModuleScope:
        return False

    granted = effective_module_scopes(user)
    return "*" in granted or normalized in granted


def _is_hr_profile_read(request: Request) -> bool:
    """Identify the read-only HR profile route handled by record-level RBAC.

    The HR router is protected as a whole at mount time.  Employees deliberately
    have no ``hr`` module scope, but ``GET /api/hr/staff/{own-user-id}/profile``
    is their self-service entry point. A linked ``staff_members`` record has a
    different id from the login user, so identity cannot be decided at this layer.
    The endpoint's tenant, user-id/e-mail and department checks remain the single
    record-level authority. Keep the routing exception exact and read-only; other
    methods and HR endpoints still require the normal module scope.
    """
    if request.method.upper() != "GET":
        return False

    prefix = "/api/hr/staff/"
    suffix = "/profile"
    path = request.url.path.rstrip("/")
    if not path.startswith(prefix) or not path.endswith(suffix):
        return False

    requested_id = path[len(prefix) : -len(suffix)]
    return bool(requested_id and "/" not in requested_id)


# Resepsiyon ve kat hizmetleri arızayı bildirebilmeli ve listeden izleyebilmeli; teknik servis modülünün
# geri kalanı (iş emri başlatma/kapatma, maliyet, varlık) maintenance yetkisinde
# kalır. Uç kendi içinde ayrıca frontdesk/housekeeping modül kontrolü yapar.
_FAULT_REPORT_PATHS = frozenset({"/api/maintenance/work-orders", "/maintenance/work-orders"})
_FAULT_REPORT_SCOPES = ("frontdesk", "housekeeping")


def _is_fault_report(request: Request, current_user: Any) -> bool:
    """Exact routing exception: report a fault (POST) or follow reported
    faults on the work-order list (GET). Status changes stay maintenance-only."""
    if request.method.upper() not in ("POST", "GET"):
        return False
    if request.url.path.rstrip("/") not in _FAULT_REPORT_PATHS:
        return False
    return any(has_module_scope(current_user, scope) for scope in _FAULT_REPORT_SCOPES)


# Stock cards and transfers keep their historical finance/POS addresses, but
# they are the stock team's daily work.
_STOCK_PATHS = (
    "/api/accounting/inventory",
    "/api/accounting/setup-kits",
    "/api/pos/mobile/stock-levels",
    "/api/pos/mobile/low-stock-alerts",
)


def _is_stock_request(request: Request, current_user: Any) -> bool:
    """Routing exception only; each endpoint still checks its own operation."""
    path = request.url.path.rstrip("/")
    if not any(path == prefix or path.startswith(prefix + "/") for prefix in _STOCK_PATHS):
        return False
    return has_module_scope(current_user, "stock")


# Kitchen and spa work is served from restaurant addresses. These teams reach
# exactly these paths; sales, payments and the rest of POS stay closed.
_KITCHEN_PATHS = ("/api/fnb/kitchen-display", "/api/fnb/kitchen-order", "/api/pos/kds")
_SPA_PATHS = ("/api/pos/spa",)


def _is_pos_neighbour(request: Request, current_user: Any) -> bool:
    path = request.url.path.rstrip("/")
    for scope, prefixes in (("kitchen", _KITCHEN_PATHS), ("spa", _SPA_PATHS)):
        if any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes) and has_module_scope(current_user, scope):
            return True
    return False


def _is_folio_report(request: Request, user: Any) -> bool:
    """Revenue totals share the folio address but belong to reporting; the
    endpoint itself asks for the financial report permission."""
    path = getattr(getattr(request, "url", None), "path", "")
    return request.method == "GET" and path.startswith("/api/folio/reports/") and has_module_scope(user, "reports")


def _is_occupancy_rule_read(request: Request, user: Any) -> bool:
    """The booking form prices adults and children by these rules."""
    path = getattr(getattr(request, "url", None), "path", "")
    return (
        request.method == "GET"
        and path == "/api/channel-manager/unified-rate-manager/pricing-settings"
        and has_module_scope(user, "frontdesk")
    )


def require_module_scope(scope: str, *, allow_hr_profile_read: bool = False):
    """Build a FastAPI dependency that enforces one module scope.

    Router migrations can use ``Depends(require_module_scope("frontdesk"))``.
    The dependency returns the already-authenticated user so handlers do not
    need a second authentication dependency.
    """
    normalized = normalize_module_scope(scope)

    async def dependency(request: Request, current_user: Any = Depends(get_current_user)) -> Any:
        if not has_module_scope(current_user, normalized):
            if allow_hr_profile_read and normalized == "hr" and _is_hr_profile_read(request):
                return current_user
            if normalized == "maintenance" and _is_fault_report(request, current_user):
                return current_user
            if normalized == "channel_manager" and _is_occupancy_rule_read(request, current_user):
                return current_user
            if normalized == "cashier" and _is_folio_report(request, current_user):
                return current_user
            if normalized in {"finance", "pos"} and _is_stock_request(request, current_user):
                return current_user
            if normalized == "pos" and _is_pos_neighbour(request, current_user):
                return current_user
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="MODULE_ACCESS_DENIED",
            )
        return current_user

    return dependency
