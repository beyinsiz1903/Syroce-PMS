"""A failed Nilvera invoice can be corrected and sent again, exactly once."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from core.integrations.dispatch import can_resend, generate_idempotency_key
from core.integrations.invoice_sync_repository import InvoiceSyncRepository
from core.integrations.nilvera import accounting_bridge as bridge
from models.schemas.invoice_sync import InvoiceSync
from tests.test_pos_final_consistency_replica import db as db

SELLER = {"vkn": "2222222222", "name": "Otel", "tax_office": "M", "address": "A", "district": "D", "city": "Antalya",
          "country": "Türkiye", "e_archive_series": "SYA", "e_invoice_series": "SYE"}
NOW = datetime(2026, 12, 30, tzinfo=UTC)


def _record(state, **extra):
    return InvoiceSync(
        id="d1", tenant_id="t", invoice_id="acc-a1", provider="NILVERA", document_kind="E_ARCHIVE",
        idempotency_key=generate_idempotency_key("t", "acc-a1", *_kind()), request_uuid="11111111-1111-4111-8111-111111111111",
        state=state, prepared_at=NOW, created_at=NOW, updated_at=NOW, **extra)


def _kind():
    from models.schemas.invoice_sync import InvoiceDocumentKind, InvoiceProvider

    return InvoiceProvider.NILVERA, InvoiceDocumentKind.E_ARCHIVE


@pytest.mark.parametrize("state,extra,expected", [
    ("REJECTED", {}, True),
    ("PERMANENT_ERROR", {"last_error_category": "VALIDATION"}, True),
    ("CONFIGURATION_ERROR", {"last_error_category": "AUTHENTICATION"}, True),
    ("RETRYABLE_ERROR", {"last_error_category": "AUTHENTICATION"}, True),
    # The document may exist at the provider: never send a second one.
    ("RETRYABLE_ERROR", {}, False),
    ("PERMANENT_ERROR", {"last_error_category": "INVALID_PROVIDER_RESPONSE"}, False),
    ("CONFIGURATION_ERROR", {"reconciliation_required": True}, False),
    ("RECONCILIATION_REQUIRED", {"reconciliation_required": True}, False),
    ("MANUAL_REVIEW_REQUIRED", {}, False),
    ("PREPARED", {}, False), ("SENDING", {}, False), ("SUBMITTED", {}, False), ("ACCEPTED", {}, False), ("CANCELLED", {}, False),
])
def test_only_a_certain_failure_can_be_resent(state, extra, expected):
    assert can_resend(_record(state, **extra)) is expected


@pytest.fixture
async def failed(db, monkeypatch):
    for module in ("core.tenant_db", "core.integrations.invoice_sync_repository", "core.integrations.invoice_dispatch_service"):
        monkeypatch.setattr(f"{module}.get_db_for_tenant", lambda _t: db)
    monkeypatch.setattr("core.integrations.nilvera.provisioner.get_nilvera_tenant_config",
                        AsyncMock(return_value={"enabled": True, "api_key": "k", "seller": SELLER}))
    monkeypatch.setattr(bridge, "lookup_e_invoice_alias", AsyncMock(return_value=None))
    await db.invoice_sync.create_index([("tenant_id", 1), ("invoice_id", 1), ("provider", 1), ("document_kind", 1)], unique=True)
    record = _record("REJECTED", provider_document_id="old", attempt_count=2, last_error_message="VKN hatalı",
                     last_error_category="VALIDATION", version=5)
    await db.invoice_sync.insert_one(record.model_dump(exclude_none=True))
    await db.accounting_invoices.insert_one({
        "id": "a1", "tenant_id": "t", "invoice_type": "sales", "invoice_number": "INV-1", "customer_name": "Ayşe Yılmaz",
        "currency": "TRY", "total": 120.0, "nilvera_dispatch_id": "d1", "efatura_status": "queued_nilvera",
        "items": [{"description": "Hizmet", "category": "other", "quantity": 1, "unit_price": 100, "vat_rate": 20, "vat_amount": 20, "total": 120}],
    })
    return db


@pytest.mark.asyncio
async def test_corrected_invoice_is_queued_again_with_a_new_document_id(failed):
    result = await bridge.queue_accounting_invoice("t", "a1", {"buyer_tax_number": "10000000146", "buyer_city": "İzmir"})
    assert result["created"] is True and result["dispatch_id"] == "d1"
    row = await failed.invoice_sync.find_one({"id": "d1"})
    assert row["state"] == "PREPARED" and row["version"] == 6 and row["attempt_count"] == 0
    assert row["request_uuid"] != "11111111-1111-4111-8111-111111111111"
    assert row["provider_document_id"] is None and row["last_error_message"] is None
    assert row["previous_attempts"][0]["state"] == "REJECTED" and row["previous_attempts"][0]["error"] == "VKN hatalı"
    snapshot = await failed.invoices.find_one({"id": "acc-a1"})
    assert snapshot["buyer_tax_number"] == "10000000146" and snapshot["buyer_city"] == "İzmir"
    assert (await failed.accounting_invoices.find_one({"id": "a1"}))["efatura_ettn"] == row["request_uuid"]

    # A second click while the new dispatch is queued changes nothing.
    again = await bridge.queue_accounting_invoice("t", "a1")
    assert again["created"] is False
    assert (await failed.invoice_sync.find_one({"id": "d1"}))["request_uuid"] == row["request_uuid"]


@pytest.mark.asyncio
async def test_only_one_of_two_simultaneous_resends_wins(failed):
    record = await InvoiceSyncRepository.get_by_id("t", "d1")
    assert await InvoiceSyncRepository.requeue_corrected(record)
    assert await InvoiceSyncRepository.requeue_corrected(record) is None


@pytest.mark.asyncio
async def test_dispatch_list_reports_the_failure_for_this_hotel_only(failed, monkeypatch):
    from types import SimpleNamespace

    from routers.finance import accounting

    monkeypatch.setattr(accounting, "db", failed)
    rows = (await accounting.list_nilvera_dispatch_states(SimpleNamespace(tenant_id="t"), None))["dispatches"]
    assert rows["a1"]["state"] == "REJECTED" and rows["a1"]["can_resend"] and rows["a1"]["error"] == "VKN hatalı"
    assert (await accounting.list_nilvera_dispatch_states(SimpleNamespace(tenant_id="x"), None))["dispatches"] == {}
