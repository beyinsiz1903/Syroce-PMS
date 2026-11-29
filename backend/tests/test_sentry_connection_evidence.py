from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from infra import cloud_observability
from infra.provider_test_connection import ConnectionTestResult, ProviderTestConnectionService


@pytest.mark.asyncio
@pytest.mark.parametrize('active', [False, True])
async def test_sentry_configuration_and_sdk_init_do_not_prove_delivery(monkeypatch, active):
    monkeypatch.setenv('SENTRY_DSN', 'https://synthetic-key@example.com/1')
    monkeypatch.setattr(cloud_observability, 'sentry_integration', SimpleNamespace(
        get_status=Mock(return_value={
            'active': active, 'initialization_status': 'initialized' if active else 'failed',
            'initialization_error_type': None if active else 'ValueError',
            'environment': 'test', 'events_sent': 7, 'delivery_verified': False,
        }),
    ))
    result = ConnectionTestResult('sentry')
    await ProviderTestConnectionService()._test_sentry(result)
    assert result.status == 'degraded'
    assert result.network_reachable is False
    assert result.credential_valid is False
    assert result.details['delivery_verified'] is False
    assert result.details['verification_scope'] == 'local_sdk_configuration'
    assert result.details['initialization_status'] == ('initialized' if active else 'failed')
    assert 'synthetic-key' not in str(result.to_dict())


@pytest.mark.asyncio
async def test_sentry_missing_configuration_stays_not_configured(monkeypatch):
    monkeypatch.delenv('SENTRY_DSN', raising=False)
    result = ConnectionTestResult('sentry')
    await ProviderTestConnectionService()._test_sentry(result)
    assert result.status == 'not_configured'
    assert not result.network_reachable
    assert not result.credential_valid
