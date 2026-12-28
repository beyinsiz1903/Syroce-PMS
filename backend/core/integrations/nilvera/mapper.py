from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from core.integrations.nilvera.errors import NilveraBusinessRuleError
from models.schemas.invoicing import Invoice, validate_invoice_tax_snapshot


class NilveraConfiguredModel(BaseModel):
    model_config = ConfigDict(
        populate_by_name=True,
        extra="forbid",
        strict=True,
    )


class NilveraTaxExemptionReasonInfo(NilveraConfiguredModel):
    KDVExemptionReasonCode: str | None = None
    AccommodationTaxExemptionReasonCode: str | None = None


class NilveraOKCInfo(NilveraConfiguredModel):
    ID: str
    IssueDate: datetime
    Time: str
    ZNo: str
    EndPointID: str
    DocumentDescription: str | None = None


class NilveraInvoiceInfo(NilveraConfiguredModel):
    UUID: str
    IssueDate: datetime
    InvoiceType: str
    InvoiceProfile: str
    InvoiceSerieOrNumber: str
    CurrencyCode: str
    ExchangeRate: Decimal | None = None
    TaxExemptionReasonInfo: NilveraTaxExemptionReasonInfo | None = None
    LineExtensionAmount: Decimal
    GeneralKDV1Total: Decimal
    GeneralKDV8Total: Decimal
    GeneralKDV10Total: Decimal
    GeneralKDV18Total: Decimal
    GeneralKDV20Total: Decimal
    GeneralAllowanceTotal: Decimal
    PayableAmount: Decimal
    KdvTotal: Decimal


class NilveraArchiveInvoiceInfo(NilveraConfiguredModel):
    UUID: str
    IssueDate: datetime
    InvoiceType: str
    InvoiceSerieOrNumber: str
    CurrencyCode: str
    ExchangeRate: Decimal | None = None
    SalesPlatform: str
    SendType: str
    TaxExemptionReasonInfo: NilveraTaxExemptionReasonInfo | None = None
    OKCInfo: NilveraOKCInfo | None = None
    LineExtensionAmount: Decimal
    GeneralKDV1Total: Decimal
    GeneralKDV8Total: Decimal
    GeneralKDV10Total: Decimal
    GeneralKDV18Total: Decimal
    GeneralKDV20Total: Decimal
    GeneralAllowanceTotal: Decimal
    PayableAmount: Decimal
    KdvTotal: Decimal


class NilveraCompanyInfo(NilveraConfiguredModel):
    TaxNumber: str
    Name: str
    TaxOffice: str
    Country: str
    City: str
    District: str
    Address: str


class NilveraCustomerInfo(NilveraConfiguredModel):
    TaxNumber: str
    Name: str
    Country: str
    City: str
    District: str
    Address: str
    TaxOffice: str | None = None


class NilveraArchiveCustomerInfo(NilveraConfiguredModel):
    TaxNumber: str
    Name: str
    Country: str
    City: str
    Address: str
    District: str | None = None
    TaxOffice: str | None = None
    Mail: str | None = None


class NilveraLineTax(NilveraConfiguredModel):
    TaxCode: str
    Total: Decimal
    Percent: Decimal


class NilveraInvoiceLine(NilveraConfiguredModel):
    Index: str | None = None
    Name: str
    Quantity: Decimal
    UnitType: str
    Price: Decimal
    AllowanceTotal: Decimal
    KDVPercent: Decimal
    KDVTotal: Decimal
    Taxes: list[NilveraLineTax] | None = None


class NilveraEInvoiceModel(NilveraConfiguredModel):
    InvoiceInfo: NilveraInvoiceInfo
    CompanyInfo: NilveraCompanyInfo
    CustomerInfo: NilveraCustomerInfo
    InvoiceLines: list[NilveraInvoiceLine]


class NilveraEInvoicePayload(NilveraConfiguredModel):
    EInvoice: NilveraEInvoiceModel
    CustomerAlias: str


class NilveraArchiveInvoiceModel(NilveraConfiguredModel):
    InvoiceInfo: NilveraArchiveInvoiceInfo
    CompanyInfo: NilveraCompanyInfo
    CustomerInfo: NilveraArchiveCustomerInfo
    InvoiceLines: list[NilveraInvoiceLine]
    Notes: list[str] | None = None


class NilveraEArchivePayload(NilveraConfiguredModel):
    ArchiveInvoice: NilveraArchiveInvoiceModel


# Faturada satır vergisi olarak gönderilebilen diğer vergiler. 0059 GİB'in
# Konaklama Vergisi vergi türü kodudur (GİB duyurusu, 28.12.2022).
SUPPORTED_OTHER_TAX_CODES = frozenset({"0059"})
ACCOMMODATION_TAX_CODE = "0059"
# GİB "351 - İstisna Olmayan Diğer" kodu SATIS tipli faturada 0 KDV için
# kullanılır; diğer KDV istisna kodları ISTISNA tipli fatura ister.
KDV_NON_EXEMPT_OTHER_CODE = "351"
# Kimlik numarası bilinmeyen nihai tüketici için GİB'in genel TCKN değeri.
UNKNOWN_CONSUMER_TCKN = "11111111111"


class SellerSnapshot(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
    )
    tax_number: str | None = None
    name: str | None = None
    tax_office: str | None = None
    country: str | None = None
    city: str | None = None
    district: str | None = None
    address: str | None = None


def _validate_text(value: str | None, err_msg: str, provider_code: str) -> str:
    if value is None or not value.strip():
        raise NilveraBusinessRuleError(err_msg, provider_code=provider_code)
    return value.strip()


_KDV_TOTAL_RATES = (Decimal("1"), Decimal("8"), Decimal("10"), Decimal("18"), Decimal("20"))


class _MappedLines(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    lines: list[NilveraInvoiceLine]
    kdv_totals_by_rate: dict[Decimal, Decimal]
    exemption: NilveraTaxExemptionReasonInfo | None


def _seller_company(seller: SellerSnapshot, p: str) -> NilveraCompanyInfo:
    seller_tax_clean = _validate_text(seller.tax_number, "Seller tax number is missing", f"{p}_SELLER_TAX_NUMBER_REQUIRED")
    if not seller_tax_clean.isdigit() or len(seller_tax_clean) not in (10, 11):
        raise NilveraBusinessRuleError("Seller tax number is invalid", provider_code=f"{p}_SELLER_TAX_NUMBER_INVALID")
    return NilveraCompanyInfo(
        TaxNumber=seller_tax_clean,
        Name=_validate_text(seller.name, "Seller name is missing", f"{p}_SELLER_NAME_REQUIRED"),
        TaxOffice=_validate_text(seller.tax_office, "Seller tax office is missing", f"{p}_SELLER_TAX_OFFICE_REQUIRED"),
        Country=_validate_text(seller.country, "Seller country is missing", f"{p}_SELLER_COUNTRY_REQUIRED"),
        City=_validate_text(seller.city, "Seller city is missing", f"{p}_SELLER_CITY_REQUIRED"),
        District=_validate_text(seller.district, "Seller district is missing", f"{p}_SELLER_DISTRICT_REQUIRED"),
        Address=_validate_text(seller.address, "Seller address is missing", f"{p}_SELLER_ADDRESS_REQUIRED"),
    )


def _validate_common(invoice: Invoice, request_uuid: UUID, p: str) -> None:
    if not isinstance(request_uuid, UUID):
        raise NilveraBusinessRuleError("Invalid request UUID type", provider_code=f"{p}_UUID_INVALID")
    if not invoice.items:
        raise NilveraBusinessRuleError("Invoice has no items", provider_code=f"{p}_ITEMS_EMPTY")
    try:
        validate_invoice_tax_snapshot(invoice)
    except ValueError:
        raise NilveraBusinessRuleError(
            "E-document domain snapshot validation failed.",
            provider_code=f"{p}_DOMAIN_VALIDATION_FAILED",
        ) from None


def _series(invoice: Invoice, p: str) -> str:
    if invoice.series is None or not invoice.series.strip():
        raise NilveraBusinessRuleError("Invoice series is missing", provider_code=f"{p}_SERIES_REQUIRED")
    if invoice.series != invoice.series.strip() or not invoice.series.isprintable():
        raise NilveraBusinessRuleError("Invalid series format", provider_code=f"{p}_SERIES_FORMAT_INVALID")
    if len(invoice.series) not in (3, 16):
        raise NilveraBusinessRuleError("Invalid series length", provider_code=f"{p}_SERIES_FORMAT_INVALID")
    return invoice.series


def _currency(invoice: Invoice, p: str) -> tuple[str, Decimal | None]:
    if invoice.currency is None or not invoice.currency.strip():
        raise NilveraBusinessRuleError("Currency is missing", provider_code=f"{p}_CURRENCY_REQUIRED")
    if len(invoice.currency) != 3 or not invoice.currency.isupper() or not invoice.currency.isalpha() or not invoice.currency.isascii():
        raise NilveraBusinessRuleError("Invalid currency format", provider_code=f"{p}_CURRENCY_INVALID")
    exchange_rate = None
    if invoice.currency != "TRY":
        if invoice.exchange_rate is None or not invoice.exchange_rate.is_finite() or invoice.exchange_rate <= Decimal("0"):
            raise NilveraBusinessRuleError("Valid exchange rate is required for non-TRY currencies", provider_code=f"{p}_EXCHANGE_RATE_REQUIRED")
        exchange_rate = invoice.exchange_rate
    return invoice.currency, exchange_rate


def _issue_date(invoice: Invoice, p: str) -> datetime:
    if invoice.issue_date is None or invoice.issue_date.tzinfo is None or invoice.issue_date.utcoffset() is None:
        raise NilveraBusinessRuleError("Issue date must be timezone-aware", provider_code=f"{p}_NAIVE_DATETIME")
    return invoice.issue_date


def _map_lines(invoice: Invoice, invoice_type: str, p: str) -> _MappedLines:
    """Map items to Nilvera lines with KDV, Konaklama Vergisi (0059) and exemption rules.

    GİB kuralları (fail-closed):
    - 0 KDV'li satır, KDV istisna kodu olmadan gönderilmez.
    - Bir faturada tek bir KDV istisna kodu olabilir (Nilvera belge düzeyinde taşır).
    - 351 dışındaki istisna kodları ve konaklama vergisi istisnası ISTISNA tipli fatura ister;
      ISTISNA tipli fatura da en az bir istisna sebebi ister.
    - Konaklama vergisi istisnası varken satırda 0059 tutarı olamaz.
    """
    lines: list[NilveraInvoiceLine] = []
    kdv_totals = {rate: Decimal("0") for rate in _KDV_TOTAL_RATES}
    kdv_exemption_codes: set[str] = set()
    accommodation_exemption = (invoice.accommodation_tax_exemption_code or "").strip() or None
    has_accommodation_tax = False

    for index, item in enumerate(invoice.items, start=1):
        taxes: list[NilveraLineTax] = []
        for other in item.other_taxes or []:
            code = other.tax_code.strip()
            if code not in SUPPORTED_OTHER_TAX_CODES:
                raise NilveraBusinessRuleError("Other tax code is not supported", provider_code=f"{p}_OTHER_TAX_UNSUPPORTED")
            if code == ACCOMMODATION_TAX_CODE and other.amount > Decimal("0"):
                has_accommodation_tax = True
            taxes.append(NilveraLineTax(TaxCode=code, Total=other.amount, Percent=other.rate))

        if item.kdv_rate == Decimal("0"):
            if item.kdv_amount != Decimal("0"):
                raise NilveraBusinessRuleError("KDV amount must be zero for a zero KDV rate", provider_code=f"{p}_KDV_AMOUNT_INVALID")
            code = (item.kdv_exemption_code or "").strip()
            if not code:
                raise NilveraBusinessRuleError("KDV exemption reason code is required for zero KDV", provider_code=f"{p}_KDV_EXEMPTION_REQUIRED")
            if not code.isdigit() or len(code) != 3:
                raise NilveraBusinessRuleError("KDV exemption reason code is invalid", provider_code=f"{p}_KDV_EXEMPTION_INVALID")
            kdv_exemption_codes.add(code)
        elif item.kdv_exemption_code:
            raise NilveraBusinessRuleError("KDV exemption code is only allowed on zero KDV lines", provider_code=f"{p}_KDV_EXEMPTION_INVALID")

        lines.append(
            NilveraInvoiceLine(
                Index=str(index),
                Name=item.description,
                Quantity=item.tax_quantity,
                UnitType=item.unit_code,
                Price=item.tax_unit_price,
                AllowanceTotal=item.discount_amount,
                KDVPercent=item.kdv_rate,
                KDVTotal=item.kdv_amount,
                Taxes=taxes or None,
            )
        )
        if item.kdv_rate in kdv_totals:
            kdv_totals[item.kdv_rate] += item.kdv_amount

    if len(kdv_exemption_codes) > 1:
        raise NilveraBusinessRuleError("Only one KDV exemption code is allowed per invoice", provider_code=f"{p}_KDV_EXEMPTION_MIXED")
    kdv_exemption = next(iter(kdv_exemption_codes), None)

    if accommodation_exemption:
        if not accommodation_exemption.isdigit() or len(accommodation_exemption) != 3:
            raise NilveraBusinessRuleError("Accommodation tax exemption code is invalid", provider_code=f"{p}_ACCOMMODATION_EXEMPTION_INVALID")
        if has_accommodation_tax:
            raise NilveraBusinessRuleError("Accommodation tax cannot be charged on an exempt invoice", provider_code=f"{p}_ACCOMMODATION_EXEMPTION_CONFLICT")

    needs_istisna = bool(accommodation_exemption) or (kdv_exemption is not None and kdv_exemption != KDV_NON_EXEMPT_OTHER_CODE)
    if needs_istisna and invoice_type != "ISTISNA":
        raise NilveraBusinessRuleError("Exempt invoices must use invoice type ISTISNA", provider_code=f"{p}_EXEMPTION_TYPE_MISMATCH")
    if invoice_type == "ISTISNA" and not (kdv_exemption or accommodation_exemption):
        raise NilveraBusinessRuleError("ISTISNA invoices need an exemption reason", provider_code=f"{p}_EXEMPTION_REQUIRED")

    exemption = None
    if kdv_exemption or accommodation_exemption:
        exemption = NilveraTaxExemptionReasonInfo(
            KDVExemptionReasonCode=kdv_exemption,
            AccommodationTaxExemptionReasonCode=accommodation_exemption,
        )
    return _MappedLines(lines=lines, kdv_totals_by_rate=kdv_totals, exemption=exemption)


_SUPPORTED_SEND_TYPES = frozenset({"SATIS", "ISTISNA"})


class NilveraInvoiceMapper:
    """Pure transformation layer for mapping Syroce Invoice domain to Nilvera e-Fatura / e-Arşiv models."""

    @staticmethod
    def map_to_nilvera(
        invoice: Invoice,
        seller: SellerSnapshot,
        customer_alias: str | None,
        request_uuid: UUID,
    ) -> NilveraEInvoicePayload:
        """
        Map a validated Syroce Invoice snapshot to a Nilvera e-Invoice payload.
        Fail-closed: raises NilveraBusinessRuleError if any required field is missing or invalid.
        """
        p = "E_INVOICE"
        if invoice.document_kind != "E_INVOICE":
            raise NilveraBusinessRuleError("Unsupported document kind", provider_code="E_INVOICE_DOCUMENT_KIND_INVALID")
        _validate_common(invoice, request_uuid, p)
        comp = _seller_company(seller, p)

        buyer_tax_clean = _validate_text(invoice.buyer_tax_number, "Buyer tax number is missing", "E_INVOICE_BUYER_TAX_NUMBER_REQUIRED")
        if not buyer_tax_clean.isdigit() or len(buyer_tax_clean) not in (10, 11):
            raise NilveraBusinessRuleError("Buyer tax number is invalid", provider_code="E_INVOICE_BUYER_TAX_NUMBER_INVALID")
        cust = NilveraCustomerInfo(
            TaxNumber=buyer_tax_clean,
            Name=_validate_text(invoice.buyer_legal_name, "Buyer legal name is missing", "E_INVOICE_BUYER_NAME_REQUIRED"),
            Country=_validate_text(invoice.buyer_country_name, "Buyer country is missing", "E_INVOICE_BUYER_COUNTRY_REQUIRED"),
            City=_validate_text(invoice.buyer_city, "Buyer city is missing", "E_INVOICE_BUYER_CITY_REQUIRED"),
            District=_validate_text(invoice.buyer_district, "Buyer district is missing", "E_INVOICE_BUYER_DISTRICT_REQUIRED"),
            Address=_validate_text(invoice.buyer_address, "Buyer address is missing", "E_INVOICE_BUYER_ADDRESS_REQUIRED"),
            TaxOffice=invoice.buyer_tax_office.strip() if invoice.buyer_tax_office and invoice.buyer_tax_office.strip() else None,
        )

        alias_clean = _validate_text(customer_alias, "Customer alias is required", "E_INVOICE_CUSTOMER_ALIAS_REQUIRED")

        invoice_type_clean = _validate_text(invoice.invoice_type, "Invoice type is missing", "E_INVOICE_TYPE_REQUIRED")
        if invoice_type_clean not in _SUPPORTED_SEND_TYPES:
            raise NilveraBusinessRuleError("Unsupported invoice type", provider_code="E_INVOICE_TYPE_UNSUPPORTED")
        profile_clean = _validate_text(invoice.profile, "Invoice profile is missing", "E_INVOICE_PROFILE_REQUIRED")
        series_clean = _series(invoice, p)
        currency_clean, exchange_rate = _currency(invoice, p)
        issue_date = _issue_date(invoice, p)
        mapped = _map_lines(invoice, invoice_type_clean, p)
        totals = mapped.kdv_totals_by_rate

        info = NilveraInvoiceInfo(
            UUID=str(request_uuid),
            IssueDate=issue_date,
            InvoiceType=invoice_type_clean,
            InvoiceProfile=profile_clean,
            InvoiceSerieOrNumber=series_clean,
            CurrencyCode=currency_clean,
            ExchangeRate=exchange_rate,
            TaxExemptionReasonInfo=mapped.exemption,
            LineExtensionAmount=invoice.line_extension_total,
            GeneralKDV1Total=totals[Decimal("1")],
            GeneralKDV8Total=totals[Decimal("8")],
            GeneralKDV10Total=totals[Decimal("10")],
            GeneralKDV18Total=totals[Decimal("18")],
            GeneralKDV20Total=totals[Decimal("20")],
            GeneralAllowanceTotal=invoice.discount_total or Decimal("0"),
            PayableAmount=invoice.payable_total,
            KdvTotal=invoice.kdv_total,
        )
        return NilveraEInvoicePayload(
            EInvoice=NilveraEInvoiceModel(InvoiceInfo=info, CompanyInfo=comp, CustomerInfo=cust, InvoiceLines=mapped.lines),
            CustomerAlias=alias_clean,
        )

    @staticmethod
    def map_to_nilvera_archive(
        invoice: Invoice,
        seller: SellerSnapshot,
        request_uuid: UUID,
        okc_info: NilveraOKCInfo | None = None,
    ) -> NilveraEArchivePayload:
        """Map a validated Syroce Invoice snapshot to a Nilvera e-Arşiv payload.

        e-Arşiv, alıcısı e-Fatura mükellefi olmayan satışlar içindir (ör. bireysel
        misafir). Kimlik numarası bilinmeyen nihai tüketicide GİB'in genel TCKN
        değeri (11111111111) kullanılır; kurumsal alıcıda VKN zorunludur.
        """
        p = "E_ARCHIVE"
        if invoice.document_kind != "E_ARCHIVE":
            raise NilveraBusinessRuleError("Unsupported document kind", provider_code="E_ARCHIVE_DOCUMENT_KIND_INVALID")
        _validate_common(invoice, request_uuid, p)
        comp = _seller_company(seller, p)

        raw_tax = (invoice.buyer_tax_number or "").strip()
        if not raw_tax:
            if invoice.buyer_type == "BUSINESS":
                raise NilveraBusinessRuleError("Buyer tax number is missing", provider_code="E_ARCHIVE_BUYER_TAX_NUMBER_REQUIRED")
            raw_tax = UNKNOWN_CONSUMER_TCKN
        if not raw_tax.isdigit() or len(raw_tax) not in (10, 11):
            raise NilveraBusinessRuleError("Buyer tax number is invalid", provider_code="E_ARCHIVE_BUYER_TAX_NUMBER_INVALID")

        buyer_name = invoice.buyer_legal_name or invoice.customer_name
        mail = (invoice.customer_email or "").strip() or None
        cust = NilveraArchiveCustomerInfo(
            TaxNumber=raw_tax,
            Name=_validate_text(buyer_name, "Buyer name is missing", "E_ARCHIVE_BUYER_NAME_REQUIRED"),
            Country=_validate_text(invoice.buyer_country_name, "Buyer country is missing", "E_ARCHIVE_BUYER_COUNTRY_REQUIRED"),
            City=_validate_text(invoice.buyer_city, "Buyer city is missing", "E_ARCHIVE_BUYER_CITY_REQUIRED"),
            Address=_validate_text(invoice.buyer_address, "Buyer address is missing", "E_ARCHIVE_BUYER_ADDRESS_REQUIRED"),
            District=(invoice.buyer_district or "").strip() or None,
            TaxOffice=(invoice.buyer_tax_office or "").strip() or None,
            Mail=mail,
        )

        invoice_type_clean = _validate_text(invoice.invoice_type, "Invoice type is missing", "E_ARCHIVE_TYPE_REQUIRED")
        if invoice_type_clean not in _SUPPORTED_SEND_TYPES:
            raise NilveraBusinessRuleError("Unsupported invoice type", provider_code="E_ARCHIVE_TYPE_UNSUPPORTED")

        sales_platform = invoice.sales_platform or "NORMAL"
        send_type = invoice.send_type or ("ELEKTRONIK" if mail else "KAGIT")
        if sales_platform == "INTERNET":
            # Nilvera: internet satışında teslim ELEKTRONIK olmalı ve InternetInfo
            # (web sitesi, ödeme yöntemi, ödeme tarihi) zorunludur. Bu bilgiler
            # henüz domain modelinde yok; eksik belge göndermek yerine dur.
            raise NilveraBusinessRuleError("Internet sales e-Arşiv is not supported yet", provider_code="E_ARCHIVE_INTERNET_SALE_UNSUPPORTED")
        if send_type == "ELEKTRONIK" and not mail:
            raise NilveraBusinessRuleError("Buyer e-mail is required for electronic delivery", provider_code="E_ARCHIVE_BUYER_MAIL_REQUIRED")

        series_clean = _series(invoice, p)
        currency_clean, exchange_rate = _currency(invoice, p)
        issue_date = _issue_date(invoice, p)
        mapped = _map_lines(invoice, invoice_type_clean, p)
        totals = mapped.kdv_totals_by_rate

        info = NilveraArchiveInvoiceInfo(
            UUID=str(request_uuid),
            IssueDate=issue_date,
            InvoiceType=invoice_type_clean,
            InvoiceSerieOrNumber=series_clean,
            CurrencyCode=currency_clean,
            ExchangeRate=exchange_rate,
            SalesPlatform=sales_platform,
            SendType=send_type,
            TaxExemptionReasonInfo=mapped.exemption,
            OKCInfo=okc_info,
            LineExtensionAmount=invoice.line_extension_total,
            GeneralKDV1Total=totals[Decimal("1")],
            GeneralKDV8Total=totals[Decimal("8")],
            GeneralKDV10Total=totals[Decimal("10")],
            GeneralKDV18Total=totals[Decimal("18")],
            GeneralKDV20Total=totals[Decimal("20")],
            GeneralAllowanceTotal=invoice.discount_total or Decimal("0"),
            PayableAmount=invoice.payable_total,
            KdvTotal=invoice.kdv_total,
        )
        notes = [invoice.notes.strip()[:500]] if invoice.notes and invoice.notes.strip() else None
        return NilveraEArchivePayload(
            ArchiveInvoice=NilveraArchiveInvoiceModel(
                InvoiceInfo=info,
                CompanyInfo=comp,
                CustomerInfo=cust,
                InvoiceLines=mapped.lines,
                Notes=notes,
            )
        )
