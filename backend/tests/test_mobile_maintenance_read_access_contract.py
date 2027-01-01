import inspect

from domains.pms.mobile_router import maintenance


def test_mobile_maintenance_reads_require_maintenance_access():
    """Asset history, inventory cost and task images must not be login-only."""
    # Changing response-time targets stays with managers; technicians read them.
    assert 'require_module_role("maintenance")' in inspect.getsource(maintenance)
    # Field reads are open to the maintenance technician as well as managers.
    handlers = (
        maintenance.get_pm_schedule_mobile,
        maintenance.get_task_photos_mobile,
        maintenance.get_spare_parts_mobile,
        maintenance.get_asset_history_mobile,
        maintenance.get_planned_maintenance_mobile,
        maintenance.get_filtered_tasks_mobile,
        maintenance.get_sla_configurations,
    )

    for handler in handlers:
        assert 'require_module_role("maintenance_field")' in inspect.getsource(handler)
