import inspect

from domains.pms import maintenance_router


def test_sensitive_maintenance_reads_are_not_login_only():
    """Costs, staff activity and asset health must use their write-side permission."""
    expected_permissions = {
        # Shared with reception for fault follow-up; costs are hidden below.
        maintenance_router.get_maintenance_work_orders: 'require_any_module("housekeeping", "frontdesk", "maintenance_field")',
        maintenance_router.get_repeat_issues: 'require_any_module("housekeeping", "maintenance_field")',
        maintenance_router.get_maintenance_sla: 'require_any_module("housekeeping", "maintenance_field")',
        maintenance_router.get_maintenance_tasks: 'require_any_module("housekeeping", "maintenance_field")',
        maintenance_router.get_maintenance_parts_inventory: 'require_op("manage_sales")',
        maintenance_router.list_maintenance_assets: 'require_module_role("maintenance_field")',
        maintenance_router.list_preventive_plans: 'require_module_role("maintenance_field")',
        maintenance_router.get_room_devices: 'require_op("view_system_diagnostics")',
        maintenance_router.get_energy_consumption: 'require_op("view_system_diagnostics")',
    }

    for handler, permission in expected_permissions.items():
        assert permission in inspect.getsource(handler)


def test_shared_work_order_list_hides_costs_from_non_managers():
    source = inspect.getsource(maintenance_router.get_maintenance_work_orders)

    assert "_can_manage_work_orders(current_user)" in source
    assert '"cost_total_minor_by_currency": 0' in source


def test_work_order_reporting_allows_front_desk_without_exposing_the_board():
    source = inspect.getsource(maintenance_router.create_maintenance_work_order)

    assert 'require_any_module("housekeeping", "frontdesk", "maintenance_field")' in source


def test_iot_commands_are_tenant_owned_and_traceable():
    source = inspect.getsource(maintenance_router.control_smart_device)

    assert '"tenant_id": current_user.tenant_id' in source
    assert '"executed_by": current_user.id' in source
    assert '"id": device_id, "tenant_id": current_user.tenant_id' in source
