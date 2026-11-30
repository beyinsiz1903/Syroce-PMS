"""Configuration flags and simulations must never claim verified DR/telemetry."""
import asyncio
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from infra.backup_manager import BackupManager, backup_manager
from infra.cloud_observability import SentryIntegration
from infra.prelaunch_validator import PreLaunchValidator


def test_enabled_backup_with_no_evidence_is_unverified(monkeypatch, tmp_path):
    monkeypatch.setenv('BACKUP_ENABLED', 'true')
    monkeypatch.setenv('MONGO_URL', 'mongodb://127.0.0.1:27989')
    monkeypatch.setenv('BACKUP_PATH', str(tmp_path))
    row = BackupManager().get_status()
    assert row['enabled'] is True
    assert row['verification']['verified'] is False
    assert row['verification']['status'] == 'enabled_unverified'
    assert row['targets_are_measured'] is False


def test_recent_real_durable_backup_is_verified(monkeypatch, tmp_path):
    monkeypatch.setenv('BACKUP_ENABLED', 'true')
    monkeypatch.setenv('BACKUP_PATH', str(tmp_path))
    monkeypatch.setenv('MONGO_URL', 'mongodb://127.0.0.1:27989')
    monkeypatch.setenv('BACKUP_DURABLE', 'true')
    manager = BackupManager()
    manager._last_successful = {'status': 'completed', 'completed_at': datetime.now(UTC).isoformat()}
    assert manager.get_status()['verification']['verified'] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(('verified', 'expected'), [(True, 'pass'), (False, 'warning')])
async def test_prelaunch_uses_managed_backup_evidence(monkeypatch, verified, expected):
    monkeypatch.setattr(backup_manager, 'get_status', lambda: {
        'enabled': not verified,
        'retention_days': 30,
        'verification': {'source': 'digitalocean', 'verified': verified, 'retention_days': 7},
    })

    result = await PreLaunchValidator()._check_backup()

    assert result['status'] == expected
    assert result['details']['verified'] is verified
    assert result['details']['retention_days'] == 7


@pytest.mark.asyncio
async def test_simulation_is_not_successful_backup_or_restore_evidence(monkeypatch, tmp_path):
    monkeypatch.setenv('BACKUP_PATH', str(tmp_path))
    monkeypatch.setenv('ENVIRONMENT', 'development')
    async def missing_binary(*args, **kwargs):
        raise FileNotFoundError('mongodump')
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', missing_binary)
    manager = BackupManager()
    result = await manager.create_backup('test')
    assert result['status'] == 'simulated'
    assert manager.get_status()['metrics']['successful_backups'] == 0
    assert manager.get_status()['metrics']['simulated_backups'] == 1
    assert manager.get_status()['last_successful'] is None


@pytest.mark.asyncio
async def test_sentry_failure_is_distinct_from_not_configured_and_redacts_error(monkeypatch, caplog):
    import sentry_sdk
    monkeypatch.setenv('SENTRY_DSN', 'https://fixture@example.invalid/1')
    monkeypatch.setattr(sentry_sdk, 'init', Mock(side_effect=ValueError('fixture-secret-must-not-leak')))
    manager = SentryIntegration()
    await manager.initialize()
    row = manager.get_status()
    assert row['dsn_configured'] is True and row['active'] is False
    assert row['initialization_status'] == 'failed'
    assert row['initialization_error_type'] == 'ValueError'
    assert 'fixture-secret-must-not-leak' not in caplog.text
    assert 'fixture-secret-must-not-leak' not in str(row)


@pytest.mark.asyncio
async def test_sentry_no_dsn_is_not_configured(monkeypatch):
    monkeypatch.delenv('SENTRY_DSN', raising=False)
    manager = SentryIntegration()
    await manager.initialize()
    assert manager.get_status()['initialization_status'] == 'not_configured'
