"""An operation name missing from the table silently locks out every hotel role."""

import re
from pathlib import Path

import pytest

from modules.pms_core.role_permission_service import MODULE_ROLES, OPERATION_PERMISSIONS, RolePermissionService

BACKEND = Path(__file__).resolve().parents[1]
SOURCES = [path for folder in ("routers", "domains", "modules", "core") for path in (BACKEND / folder).rglob("*.py")]


def test_every_required_operation_is_defined():
    missing = {}
    for path in SOURCES:
        for name in re.findall(r'(?:require_op\(|enforce_user_permission\(\s*\w+,)\s*"([a-z_]+)"', path.read_text(encoding="utf-8")):
            if name not in OPERATION_PERMISSIONS:
                missing.setdefault(name, set()).add(str(path.relative_to(BACKEND)))
    assert missing == {}


def test_every_required_role_group_is_defined():
    used = {name for path in SOURCES for name in re.findall(r'require_module_role\(\s*"([a-z_]+)"', path.read_text(encoding="utf-8"))}
    assert used - set(MODULE_ROLES) == set()


@pytest.mark.parametrize("operation", ["view_room_status", "update_booking"])
def test_reception_can_use_room_map_and_walk_in(operation):
    service = RolePermissionService()
    assert service.check_permission("front_desk", operation)
    assert service.check_permission("supervisor", operation)
    assert not service.check_permission("housekeeping", operation)
    assert not service.check_permission("staff", operation)


@pytest.mark.parametrize("operation", ["manage_rooms", "manage_settings", "manage_system_settings", "view_security", "manage_security"])
def test_administrator_operations_stay_with_administrators(operation):
    service = RolePermissionService()
    assert service.check_permission("admin", operation)
    for role in ("supervisor", "front_desk", "housekeeping", "sales", "finance", "staff"):
        assert not service.check_permission(role, operation)
