"""Muhasebe faturası -> Nilvera e-belge köprüsü testleri."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.integrations.nilvera import accounting_bridge as bridge
from core.integrations.nilvera.mapper import NilveraInvoiceMapper, SellerSnapshot
from models.schemas.invoicing import Invoice
from routers.finance.accounting import folio_charge_to_invoice_items

SELLER = SellerSnapshot(
    tax_number="2222222222", name="Otel A.Ş.", tax_office="Muratpaşa", country="Türkiye",
    city="Antalya", district="Muratpaşa", address="Sahil Cad. 1",
)


def _room_charge(amount=1000.0, vat=10.0, accommodation_tax=20.0):
    vat_amount = round(amount * vat / 100, 2)
    return {
        "description": "Oda 101 konaklama",
        "charge_category": "room",
        "amount": amount,
        "vat_rate": vat,
        "total": round(amount + vat_amount + accommodation_tax, 2),
        "tax_breakdown": {"accommodation_tax": accommodation_tax},
    }


def _acc_invoice(items, **kw):
    total = sum(i["total"] for i in items)
    doc = {
        "id": "acc1",
        "invoice_number": "INV-0001",
        "invoice_type": "sales",
        "customer_name": "Ayşe Yılmaz",
        "customer_email": "ayse@example.com",
        "customer_address": "Lara Mah.",
        "customer_city": "Antalya",
        "items": items,
        "total": round(total, 2),
    }
    doc.update(kw)
    return doc


def _build(acc, kind="E_ARCHIVE"):
    return bridge.build_edocument_invoice(
        acc, tenant_id="t1", document_kind=kind, series="SYA",
        profile="EARSIVFATURA" if kind == "E_ARCHIVE" else "TEMELFATURA",
        buyer_alias="urn:mail:defaultpk@x.com" if kind == "E_INVOICE" else None,
        issue_date=datetime(2026, 12, 28, 9, 0, tzinfo=UTC),
    )


def test_folio_room_charge_becomes_room_line_with_0059():
    items = folio_charge_to_invoice_items(_room_charge())
    assert [i["category"] for i in items] == ["room", "city_tax"]
    inv = _build(_acc_invoice(items))
    assert len(inv.items) == 1
    room = inv.items[0]
    assert room.unit_code == "DAY"
    assert room.kdv_rate == Decimal("10.0")
    assert room.kdv_amount == Decimal("100.00")
    assert room.other_taxes[0].tax_code == "0059"
    assert room.other_taxes[0].amount == Decimal("20.00")
    assert room.other_taxes[0].rate == Decimal("2.00")
    assert inv.payable_total == Decimal("1120.00")
    assert inv.invoice_type == "SATIS"
    assert inv.buyer_type == "INDIVIDUAL_CONSUMER"

    payload = NilveraInvoiceMapper.map_to_nilvera_archive(inv, SELLER, uuid.uuid4())
    assert payload.ArchiveInvoice.InvoiceLines[0].Taxes[0].TaxCode == "0059"
    assert payload.ArchiveInvoice.InvoiceInfo.PayableAmount == Decimal("1120.00")


def test_mixed_folio_with_minibar_and_fractional_quantity():
    items = folio_charge_to_invoice_items(_room_charge()) + [
        {"description": "Minibar", "category": "minibar", "quantity": 3, "unit_price": 33.33, "vat_rate": 20.0, "total": round(99.99 * 1.2, 2)},
    ]
    inv = _build(_acc_invoice(items))
    minibar = inv.items[1]
    assert minibar.unit_code == "C62"
    assert minibar.line_extension_amount == Decimal("99.99")
    assert minibar.tax_quantity * minibar.tax_unit_price == minibar.line_extension_amount
    payload = NilveraInvoiceMapper.map_to_nilvera_archive(inv, SELLER, uuid.uuid4())
    assert payload.ArchiveInvoice.InvoiceInfo.GeneralKDV20Total == Decimal("20.00")


def test_accommodation_tax_without_room_line_fails():
    acc = _acc_invoice([{"description": "Konaklama Vergisi", "category": "city_tax", "tax_type": "accommodation_tax", "quantity": 1, "unit_price": 20, "vat_rate": 0, "total": 20}])
    with pytest.raises(bridge.AccountingBridgeError, match="oda satırına"):
        _build(acc)


def test_zero_vat_line_needs_exemption_code():
    acc = _acc_invoice([{"description": "Transfer", "category": "other", "quantity": 1, "unit_price": 100, "vat_rate": 0, "total": 100}])
    with pytest.raises(bridge.AccountingBridgeError, match="istisna kodu"):
        _build(acc)
    acc["kdv_exemption_code"] = "351"
    inv = _build(acc)
    assert inv.items[0].kdv_exemption_code == "351"
    assert inv.items[0].kdv_exemption_reason == "İstisna Olmayan Diğer"
    assert inv.invoice_type == "SATIS"


def test_diplomatic_exemption_makes_istisna_invoice():
    room = {"description": "Oda", "category": "room", "quantity": 1, "unit_price": 1000, "vat_rate": 0, "total": 1000, "vat_exemption_code": "325"}
    acc = _acc_invoice([room], accommodation_tax_exemption_code="001")
    inv = _build(acc)
    assert inv.invoice_type == "ISTISNA"
    payload = NilveraInvoiceMapper.map_to_nilvera_archive(inv, SELLER, uuid.uuid4())
    reason = payload.ArchiveInvoice.InvoiceInfo.TaxExemptionReasonInfo
    assert reason.KDVExemptionReasonCode == "325"
    assert reason.AccommodationTaxExemptionReasonCode == "001"


def test_total_mismatch_with_accounting_invoice_fails():
    items = folio_charge_to_invoice_items(_room_charge())
    acc = _acc_invoice(items)
    acc["total"] = 999.0
    with pytest.raises(bridge.AccountingBridgeError, match="tutmuyor"):
        _build(acc)


def test_business_buyer_e_invoice_snapshot_round_trips_through_mongo_doc():
    items = folio_charge_to_invoice_items(_room_charge())
    acc = _acc_invoice(items, customer_tax_number="3333333333", customer_district="Lara")
    inv = _build(acc, kind="E_INVOICE")
    assert inv.buyer_type == "BUSINESS"
    doc = bridge.snapshot_document(inv, "acc1")
    assert doc["source_accounting_invoice_id"] == "acc1"
    assert isinstance(doc["payable_total"], str)
    restored = Invoice(**doc)
    assert restored.issue_date.tzinfo is not None
    payload = NilveraInvoiceMapper.map_to_nilvera(restored, SELLER, restored.buyer_alias, uuid.uuid4())
    assert payload.EInvoice.InvoiceLines[0].Taxes[0].Total == Decimal("20.00")


def test_pick_active_alias_prefers_defaultpk_and_skips_deleted():
    response = [{"TaxNumber": "3333333333", "Aliases": [
        {"Name": "urn:mail:old@x.com", "DeletionTime": "2025-01-01T00:00:00"},
        {"Name": "urn:mail:other@x.com", "DeletionTime": None},
        {"Name": "urn:mail:defaultpk@x.com", "DeletionTime": None},
    ]}]
    assert bridge.pick_active_alias(response) == "urn:mail:defaultpk@x.com"
    assert bridge.pick_active_alias([]) is None
    assert bridge.pick_active_alias([{"Aliases": None}]) is None


@pytest.mark.asyncio
async def test_queue_chooses_e_archive_for_non_registered_buyer(monkeypatch):
    items = folio_charge_to_invoice_items(_room_charge())
    acc = _acc_invoice(items)
    db = MagicMock()
    db.accounting_invoices.find_one = AsyncMock(return_value=acc)
    db.accounting_invoices.update_one = AsyncMock()
    db.invoices.replace_one = AsyncMock()
    monkeypatch.setattr("core.tenant_db.get_db_for_tenant", lambda t: db)
    monkeypatch.setattr(
        "core.integrations.nilvera.provisioner.get_nilvera_tenant_config",
        AsyncMock(return_value={"enabled": True, "api_key": "k", "seller": {
            "vkn": "2222222222", "name": "Otel", "tax_office": "M", "address": "A", "district": "D",
            "city": "Antalya", "country": "Türkiye", "e_archive_series": "SYA", "e_invoice_series": "SYE"}}),
    )
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(bridge, "lookup_e_invoice_alias", lookup)
    prepared = MagicMock(dispatch_id="d1", request_uuid=uuid.uuid4(), created=True)
    prepare = AsyncMock(return_value=prepared)
    monkeypatch.setattr("core.integrations.invoice_dispatch_service.InvoiceDispatchService.prepare_dispatch", prepare)

    result = await bridge.queue_accounting_invoice("t1", "acc1")

    assert result["document_kind"] == "E_ARCHIVE"
    lookup.assert_not_awaited()  # no tax number -> no taxpayer lookup
    stored = db.invoices.replace_one.call_args.args[1]
    assert stored["document_kind"] == "E_ARCHIVE" and stored["series"] == "SYA"
    assert prepare.call_args.kwargs["invoice_id"] == "acc-acc1"
    update = db.accounting_invoices.update_one.call_args.args[1]["$set"]
    assert update["efatura_status"] == "queued_nilvera"
    assert update["nilvera_dispatch_id"] == "d1"


@pytest.mark.asyncio
async def test_queue_chooses_e_invoice_when_alias_found_and_requires_series(monkeypatch):
    items = folio_charge_to_invoice_items(_room_charge())
    acc = _acc_invoice(items, customer_tax_number="3333333333", customer_district="Lara")
    db = MagicMock()
    db.accounting_invoices.find_one = AsyncMock(return_value=acc)
    db.accounting_invoices.update_one = AsyncMock()
    db.invoices.replace_one = AsyncMock()
    monkeypatch.setattr("core.tenant_db.get_db_for_tenant", lambda t: db)
    seller = {"vkn": "2222222222", "name": "Otel", "tax_office": "M", "address": "A", "district": "D", "city": "Antalya", "country": "Türkiye", "e_archive_series": "SYA"}
    monkeypatch.setattr("core.integrations.nilvera.provisioner.get_nilvera_tenant_config", AsyncMock(return_value={"enabled": True, "api_key": "k", "seller": seller}))
    monkeypatch.setattr(bridge, "lookup_e_invoice_alias", AsyncMock(return_value="urn:mail:defaultpk@x.com"))
    with pytest.raises(bridge.AccountingBridgeError, match="e-Fatura serisi"):
        await bridge.queue_accounting_invoice("t1", "acc1")

    seller["e_invoice_series"] = "SYE"
    prepare = AsyncMock(return_value=MagicMock(dispatch_id="d2", request_uuid=uuid.uuid4(), created=True))
    monkeypatch.setattr("core.integrations.invoice_dispatch_service.InvoiceDispatchService.prepare_dispatch", prepare)
    result = await bridge.queue_accounting_invoice("t1", "acc1")
    assert result["document_kind"] == "E_INVOICE"
    stored = db.invoices.replace_one.call_args.args[1]
    assert stored["buyer_alias"] == "urn:mail:defaultpk@x.com"
    assert stored["profile"] == "TEMELFATURA"


@pytest.mark.asyncio
async def test_queue_blocks_when_seller_district_missing(monkeypatch):
    db = MagicMock()
    db.accounting_invoices.find_one = AsyncMock(return_value=_acc_invoice(folio_charge_to_invoice_items(_room_charge())))
    monkeypatch.setattr("core.tenant_db.get_db_for_tenant", lambda t: db)
    monkeypatch.setattr(
        "core.integrations.nilvera.provisioner.get_nilvera_tenant_config",
        AsyncMock(return_value={"enabled": True, "api_key": "k", "seller": {"vkn": "2222222222", "name": "O", "tax_office": "M", "address": "A", "city": "C", "country": "TR"}}),
    )
    with pytest.raises(bridge.AccountingBridgeError, match="ilçe"):
        await bridge.queue_accounting_invoice("t1", "acc1")
