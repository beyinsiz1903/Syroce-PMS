"""Read-only provider evidence refresh is super-admin only and fail-closed."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from infra import atlas_backup_check, backup_manager
from routers.infra_hardening import refresh_backup_evidence
from scripts import verify_atlas_backup


@pytest.mark.asyncio
@pytest.mark.parametrize('role', ['admin', 'front_desk', 'guest', 'housekeeping'])
async def test_hotel_roles_cannot_use_global_provider_credentials(monkeypatch, role):
    query = Mock(side_effect=AssertionError('Provider must not be queried'))
    monkeypatch.setattr(atlas_backup_check, 'get_atlas_backup_status', query)
    with pytest.raises(HTTPException) as error:
        await refresh_backup_evidence(SimpleNamespace(role=role))
    assert error.value.status_code == 403
    query.assert_not_called()


@pytest.mark.asyncio
async def test_missing_keys_is_visible_and_makes_no_provider_call(monkeypatch):
    monkeypatch.setattr(atlas_backup_check, 'get_atlas_backup_status', lambda: {'atlas_managed': True})
    monkeypatch.setattr(verify_atlas_backup, '_has_atlas_keys', lambda: False)
    query = Mock(side_effect=AssertionError('No configured credentials'))
    monkeypatch.setattr(verify_atlas_backup, 'main', query)
    with pytest.raises(HTTPException) as error:
        await refresh_backup_evidence(SimpleNamespace(role='super_admin'))
    assert error.value.status_code == 409
    query.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('exit_code,old_verified', [(0, True), (2, True), (1, False), (0, False)])
async def test_fresh_attempt_not_confused_with_previous_evidence(monkeypatch, tmp_path, exit_code, old_verified):
    destination = tmp_path / 'atlas_backup_verified.json'
    monkeypatch.setenv('ATLAS_BACKUP_SIDECAR', str(destination))
    monkeypatch.setattr(atlas_backup_check, 'get_atlas_backup_status', lambda: {'atlas_managed': True})
    monkeypatch.setattr(verify_atlas_backup, '_has_atlas_keys', lambda: True)
    run = Mock(return_value=exit_code)
    monkeypatch.setattr(verify_atlas_backup, 'main', run)
    monkeypatch.setattr(backup_manager.backup_manager, 'get_status', lambda: {'verification': {'verified': old_verified}})
    row = await refresh_backup_evidence(SimpleNamespace(role='super_admin'))
    assert row['attempt_verified'] is (exit_code == 0 and old_verified)
    assert row['status'] == ('verified' if exit_code == 0 and old_verified else 'unverified')
    run.assert_called_once_with(['--require-keys', '--quiet', '--sidecar', str(destination)])


@pytest.mark.asyncio
async def test_misconfigured_sidecar_cannot_overwrite_application_file(monkeypatch, tmp_path):
    target = tmp_path / '.env'
    target.write_text('unchanged')
    monkeypatch.setenv('ATLAS_BACKUP_SIDECAR', str(target))
    monkeypatch.setattr(atlas_backup_check, 'get_atlas_backup_status', lambda: {'atlas_managed': True})
    monkeypatch.setattr(verify_atlas_backup, '_has_atlas_keys', lambda: True)
    query = Mock(side_effect=AssertionError('Unsafe metadata destination'))
    monkeypatch.setattr(verify_atlas_backup, 'main', query)
    with pytest.raises(HTTPException) as error:
        await refresh_backup_evidence(SimpleNamespace(role='super_admin'))
    assert error.value.status_code == 409 and target.read_text() == 'unchanged'
    query.assert_not_called()
