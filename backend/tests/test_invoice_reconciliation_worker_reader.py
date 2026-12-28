"""Uzlaştırma çalışanı: doğru Nilvera ayar modülünü ve e-Arşiv uçlarını kullanır."""

from unittest.mock import AsyncMock, MagicMock

import pytest

import core.integrations.invoice_reconciliation_worker as rw

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("kind", "status_prefix", "detail_suffix"),
    [("E_ARCHIVE", "/earchive/Invoices/", "/Details"), ("E_INVOICE", "/einvoice/Sale/", "/Details")],
)
async def test_reader_uses_kind_specific_endpoints(monkeypatch, kind, status_prefix, detail_suffix):
    monkeypatch.setattr(
        "core.integrations.nilvera.provisioner.get_nilvera_tenant_config",
        AsyncMock(return_value={"enabled": True, "api_key": "k"}),
    )
    captured = {}

    async def _execute(tenant_id, record_id, expected_version, worker_id, reader):
        captured["reader"] = reader

    monkeypatch.setattr(rw.InvoiceReconciliationService, "execute_reconciliation", staticmethod(_execute))
    sysdb = MagicMock()
    sysdb.invoice_sync.update_one = AsyncMock()
    monkeypatch.setattr(rw, "get_system_db", lambda: sysdb)

    worker = rw.InvoiceReconciliationWorker()
    await worker._process_record({"id": "r1", "tenant_id": "t1", "version": 1, "document_kind": kind})

    reader = captured["reader"]
    assert reader is not None
    assert reader.status_endpoint.format(uuid="u").startswith(status_prefix)
    assert reader.detail_endpoint.format(uuid="u").endswith(detail_suffix)
