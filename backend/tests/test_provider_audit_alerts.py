from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from channel_manager.connectors.hotelrunner_v2.errors import HRv2ConfigurationError
from channel_manager.connectors.hotelrunner_v2.router import verify_transaction
from channel_manager.connectors.hotelrunner_v2.service import HotelRunnerV2Service
from core.tenant_db import tenant_context
from security.classification_router import _audit_tenant


def test_audit_uses_authenticated_tenant():
    user = SimpleNamespace(tenant_id="hotel-a")
    with tenant_context("hotel-a"):
        assert _audit_tenant(None, user) == "hotel-a"
        with pytest.raises(HTTPException) as exc:
            _audit_tenant("hotel-b", user)
        assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_verify_explains_missing_configuration():
    with patch.object(HotelRunnerV2Service, "create", new_callable=AsyncMock, side_effect=HRv2ConfigurationError("missing")):
        with pytest.raises(HTTPException) as exc:
            await verify_transaction("tx", "hotel-a", "default")
    assert exc.value.status_code == 409
    assert "HotelRunner bağlantı bilgilerini" in exc.value.detail
