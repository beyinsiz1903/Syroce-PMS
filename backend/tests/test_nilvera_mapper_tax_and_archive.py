"""Konaklama vergisi (0059), KDV istisnası ve e-Arşiv eşlemesi testleri."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from core.integrations.nilvera.errors import NilveraBusinessRuleError
from core.integrations.nilvera.mapper import NilveraInvoiceMapper, NilveraOKCInfo, SellerSnapshot
from models.schemas.invoicing import Invoice, InvoiceItem, TaxDetail


def _seller() -> SellerSnapshot:
    return SellerSnapshot(
        tax_number="2222222222",
        name="Otel A.Ş.",
        tax_office="Muratpaşa",
        country="Türkiye",
        city="Antalya",
        district="Muratpaşa",
        address="Sahil Cad. 1",
    )


def _room_item(kdv_rate="10", kdv="100.00", accommodation_tax="20.00", exemption=None) -> InvoiceItem:
    other = []
    if accommodation_tax is not None:
        other = [TaxDetail(tax_code="0059", tax_name="Konaklama Vergisi", rate=Decimal("2"), taxable_amount=Decimal("1000.00"), amount=Decimal(accommodation_tax))]
    return InvoiceItem(
        description="Konaklama",
        quantity=1,
        unit_price=1000,
        total=1000,
        unit_code="DAY",
        tax_quantity=Decimal("1"),
        tax_unit_price=Decimal("1000.00"),
        discount_amount=Decimal("0.00"),
        line_extension_amount=Decimal("1000.00"),
        kdv_rate=Decimal(kdv_rate),
        kdv_amount=Decimal(kdv),
        other_taxes=other,
        kdv_exemption_code=exemption,
    )


def _invoice(kind="E_ARCHIVE", item=None, invoice_type="SATIS", **kw) -> Invoice:
    item = item or _room_item()
    other = sum((t.amount for t in item.other_taxes or []), Decimal("0"))
    base = {
        "tenant_id": "t1",
        "invoice_number": "F-1",
        "customer_name": "Ayşe Yılmaz",
        "customer_email": "ayse@example.com",
        "document_kind": kind,
        "invoice_type": invoice_type,
        "profile": "EARSIVFATURA" if kind == "E_ARCHIVE" else "TICARIFATURA",
        "series": "SYR",
        "issue_date": datetime(2026, 12, 28, 10, 0, tzinfo=UTC),
        "buyer_country_name": "Türkiye",
        "buyer_city": "Antalya",
        "buyer_address": "Lara",
        "currency": "TRY",
        "line_extension_total": Decimal("1000.00"),
        "kdv_total": item.kdv_amount,
        "other_tax_total": other,
        "payable_total": Decimal("1000.00") + item.kdv_amount + other,
        "items": [item],
    }
    base.update(kw)
    return Invoice(**base)


def test_archive_room_line_carries_accommodation_tax_0059():
    payload = NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(), _seller(), uuid.uuid4())
    line = payload.ArchiveInvoice.InvoiceLines[0]
    assert line.Taxes is not None and line.Taxes[0].TaxCode == "0059"
    assert line.Taxes[0].Total == Decimal("20.00")
    assert line.Taxes[0].Percent == Decimal("2")
    info = payload.ArchiveInvoice.InvoiceInfo
    assert info.GeneralKDV10Total == Decimal("100.00")
    assert info.PayableAmount == Decimal("1120.00")
    assert info.SendType == "ELEKTRONIK"
    assert info.SalesPlatform == "NORMAL"
    dump = payload.model_dump(by_alias=True, exclude_none=True)
    assert "CustomerAlias" not in dump
    assert set(dump) == {"ArchiveInvoice"}


def test_archive_unknown_consumer_uses_generic_tckn():
    payload = NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(), _seller(), uuid.uuid4())
    assert payload.ArchiveInvoice.CustomerInfo.TaxNumber == "11111111111"
    assert payload.ArchiveInvoice.CustomerInfo.Name == "Ayşe Yılmaz"


def test_archive_business_without_tax_number_rejected():
    with pytest.raises(NilveraBusinessRuleError) as exc:
        NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(buyer_type="BUSINESS"), _seller(), uuid.uuid4())
    assert exc.value.provider_code == "E_ARCHIVE_BUYER_TAX_NUMBER_REQUIRED"


def test_archive_without_mail_is_paper_delivery_and_electronic_needs_mail():
    payload = NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(customer_email=None), _seller(), uuid.uuid4())
    assert payload.ArchiveInvoice.InvoiceInfo.SendType == "KAGIT"
    with pytest.raises(NilveraBusinessRuleError) as exc:
        NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(customer_email=None, send_type="ELEKTRONIK"), _seller(), uuid.uuid4())
    assert exc.value.provider_code == "E_ARCHIVE_BUYER_MAIL_REQUIRED"


def test_archive_internet_sale_fails_closed():
    with pytest.raises(NilveraBusinessRuleError) as exc:
        NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(sales_platform="INTERNET"), _seller(), uuid.uuid4())
    assert exc.value.provider_code == "E_ARCHIVE_INTERNET_SALE_UNSUPPORTED"


def test_archive_rejects_e_invoice_kind_and_e_invoice_rejects_archive():
    with pytest.raises(NilveraBusinessRuleError):
        NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(kind="E_INVOICE"), _seller(), uuid.uuid4())
    with pytest.raises(NilveraBusinessRuleError):
        NilveraInvoiceMapper.map_to_nilvera(_invoice(), _seller(), "urn:mail:a@b.com", uuid.uuid4())


def test_e_invoice_room_line_carries_0059():
    inv = _invoice(kind="E_INVOICE", buyer_tax_number="3333333333", buyer_legal_name="Acente Ltd", buyer_district="Lara")
    payload = NilveraInvoiceMapper.map_to_nilvera(inv, _seller(), "urn:mail:defaultpk@acente.com", uuid.uuid4())
    assert payload.EInvoice.InvoiceLines[0].Taxes[0].TaxCode == "0059"
    assert payload.EInvoice.InvoiceInfo.TaxExemptionReasonInfo is None


def test_kdv_exemption_requires_istisna_type():
    item = _room_item(kdv_rate="0", kdv="0.00", exemption="350")
    with pytest.raises(NilveraBusinessRuleError) as exc:
        NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(item=item), _seller(), uuid.uuid4())
    assert exc.value.provider_code == "E_ARCHIVE_EXEMPTION_TYPE_MISMATCH"

    payload = NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(item=item, invoice_type="ISTISNA"), _seller(), uuid.uuid4())
    assert payload.ArchiveInvoice.InvoiceInfo.TaxExemptionReasonInfo.KDVExemptionReasonCode == "350"
    assert payload.ArchiveInvoice.InvoiceInfo.InvoiceType == "ISTISNA"


def test_kdv_351_allowed_on_satis():
    item = _room_item(kdv_rate="0", kdv="0.00", exemption="351")
    payload = NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(item=item), _seller(), uuid.uuid4())
    assert payload.ArchiveInvoice.InvoiceInfo.TaxExemptionReasonInfo.KDVExemptionReasonCode == "351"


def test_exemption_code_on_non_zero_kdv_rejected():
    item = _room_item(exemption="350")
    with pytest.raises(NilveraBusinessRuleError) as exc:
        NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(item=item), _seller(), uuid.uuid4())
    assert exc.value.provider_code == "E_ARCHIVE_KDV_EXEMPTION_INVALID"


def test_mixed_kdv_exemption_codes_rejected():
    a = _room_item(kdv_rate="0", kdv="0.00", exemption="350", accommodation_tax=None)
    b = _room_item(kdv_rate="0", kdv="0.00", exemption="301", accommodation_tax=None)
    inv = _invoice(item=a, invoice_type="ISTISNA")
    inv.items = [a, b]
    inv.line_extension_total = Decimal("2000.00")
    inv.payable_total = Decimal("2000.00")
    with pytest.raises(NilveraBusinessRuleError) as exc:
        NilveraInvoiceMapper.map_to_nilvera_archive(inv, _seller(), uuid.uuid4())
    assert exc.value.provider_code == "E_ARCHIVE_KDV_EXEMPTION_MIXED"


def test_diplomatic_accommodation_tax_exemption():
    item = _room_item(accommodation_tax=None)
    inv = _invoice(item=item, invoice_type="ISTISNA", accommodation_tax_exemption_code="001")
    payload = NilveraInvoiceMapper.map_to_nilvera_archive(inv, _seller(), uuid.uuid4())
    reason = payload.ArchiveInvoice.InvoiceInfo.TaxExemptionReasonInfo
    assert reason.AccommodationTaxExemptionReasonCode == "001"
    assert reason.KDVExemptionReasonCode is None
    assert payload.ArchiveInvoice.InvoiceLines[0].Taxes is None


def test_accommodation_exemption_conflicts_with_charged_tax():
    inv = _invoice(invoice_type="ISTISNA", accommodation_tax_exemption_code="001")
    with pytest.raises(NilveraBusinessRuleError) as exc:
        NilveraInvoiceMapper.map_to_nilvera_archive(inv, _seller(), uuid.uuid4())
    assert exc.value.provider_code == "E_ARCHIVE_ACCOMMODATION_EXEMPTION_CONFLICT"


def test_istisna_without_reason_rejected():
    with pytest.raises(NilveraBusinessRuleError) as exc:
        NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(invoice_type="ISTISNA"), _seller(), uuid.uuid4())
    assert exc.value.provider_code == "E_ARCHIVE_EXEMPTION_REQUIRED"


def test_archive_okc_info_passed_through():
    okc = NilveraOKCInfo(ID="0001", IssueDate=datetime(2026, 12, 28, tzinfo=UTC), Time="10:00:00", ZNo="12", EndPointID="AB123")
    payload = NilveraInvoiceMapper.map_to_nilvera_archive(_invoice(), _seller(), uuid.uuid4(), okc_info=okc)
    assert payload.ArchiveInvoice.InvoiceInfo.OKCInfo.EndPointID == "AB123"
