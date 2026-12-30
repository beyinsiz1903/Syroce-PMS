"""Muhasebe faturasını (accounting_invoices) Nilvera e-Fatura / e-Arşiv gönderimine bağlar.

Akış:
1. Folyodan kesilen muhasebe faturası, e-belge kurallarına uygun bir ``Invoice``
   anlık görüntüsüne çevrilir (Decimal tutarlar, birim kodu, KDV, konaklama
   vergisi 0059 satır vergisi olarak oda satırına bağlanır).
2. Alıcının VKN/TCKN'si Nilvera mükellef sorgusunda e-Fatura kullanıcısı
   çıkarsa belge e-Fatura (etiketiyle), değilse e-Arşiv olarak hazırlanır.
3. Anlık görüntü ``invoices`` koleksiyonuna yazılır ve
   ``InvoiceDispatchService.prepare_dispatch`` ile gönderim kuyruğuna alınır;
   arka plandaki gönderim çalışanı belgeyi Nilvera'ya yollar.

Kurallar fail-closed: eksik satıcı serisi, bağlanamayan konaklama vergisi,
istisna kodu olmayan 0 KDV'li satır veya muhasebe toplamıyla tutmayan e-belge
toplamı gönderimi durdurur ve açık bir Türkçe hata verir.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import Enum
from typing import Any

from models.schemas.invoicing import Invoice, InvoiceItem, TaxDetail

logger = logging.getLogger(__name__)

TWO = Decimal("0.01")
ACCOMMODATION_TAX_CODE = "0059"
# GİB KDV istisna kodlarının kısa açıklamaları; yalnız belgede açıklama
# alanı boş kalmasın diye. Kod listesinin tamamı GİB'in UBL-TR kod listesindedir.
KDV_EXEMPTION_REASONS = {
    "301": "11/1-a Mal ihracatı",
    "302": "11/1-a Hizmet ihracatı",
    "325": "13/i Diplomatik organ ve misyonlara yapılan teslim ve hizmetler",
    "350": "Diğerleri",
    "351": "İstisna Olmayan Diğer",
}
UNIT_CODE_BY_CATEGORY = {"room": "DAY"}


class AccountingBridgeError(ValueError):
    """Gönderimi durduran, kullanıcıya gösterilebilir Türkçe hata."""


def _dec(value: Any, field: str) -> Decimal:
    try:
        d = Decimal(str(value if value is not None else 0))
    except (InvalidOperation, ValueError):
        raise AccountingBridgeError(f"Geçersiz tutar: {field}") from None
    if not d.is_finite():
        raise AccountingBridgeError(f"Geçersiz tutar: {field}")
    return d


def _is_accommodation_tax(item: dict[str, Any]) -> bool:
    return str(item.get("category") or "").lower() == "city_tax" or str(item.get("tax_type") or "").lower() == "accommodation_tax"


def _line_amounts(item: dict[str, Any], idx: int) -> tuple[Decimal, Decimal, Decimal]:
    """Return (tax_quantity, tax_unit_price, line_extension_amount) that satisfy q*p == line_ext exactly."""
    qty = _dec(item.get("quantity") or 1, f"satır {idx} miktar")
    price = _dec(item.get("unit_price"), f"satır {idx} birim fiyat")
    if qty <= 0 or price < 0:
        raise AccountingBridgeError(f"Satır {idx}: miktar sıfırdan büyük, fiyat negatif olmayan olmalı")
    qty_q = qty.quantize(Decimal("0.0001"))
    price_q = price.quantize(Decimal("0.000001"))
    gross = qty_q * price_q
    if qty_q == qty and price_q == price and gross == gross.quantize(TWO):
        return qty_q, price_q, gross.quantize(TWO)
    # Kesirli çarpım iki haneye inmiyorsa satır 1 adet x toplam olarak gönderilir.
    line_ext = (qty * price).quantize(TWO, rounding=ROUND_HALF_UP)
    return Decimal("1"), line_ext, line_ext


def build_edocument_invoice(
    acc: dict[str, Any],
    *,
    tenant_id: str,
    document_kind: str,
    series: str,
    profile: str,
    buyer_alias: str | None = None,
    overrides: dict[str, Any] | None = None,
    issue_date: datetime | None = None,
) -> Invoice:
    """Pure conversion of an accounting invoice document into an e-document ``Invoice`` snapshot."""
    ov = {k: v for k, v in (overrides or {}).items() if v not in (None, "")}
    raw_items = acc.get("items") or []
    if not raw_items:
        raise AccountingBridgeError("Faturada kalem yok")

    invoice_kdv_code = (ov.get("kdv_exemption_code") or acc.get("kdv_exemption_code") or "").strip() or None
    invoice_kdv_reason = (ov.get("kdv_exemption_reason") or acc.get("kdv_exemption_reason") or "").strip() or None
    accommodation_exemption = (ov.get("accommodation_tax_exemption_code") or acc.get("accommodation_tax_exemption_code") or "").strip() or None

    items: list[InvoiceItem] = []
    room_bases: dict[int, Decimal] = {}
    room_taxes: dict[int, Decimal] = {}
    last_room_idx: int | None = None

    for idx, raw in enumerate(raw_items, start=1):
        if _is_accommodation_tax(raw):
            amount = _dec(raw.get("total") if raw.get("total") is not None else raw.get("unit_price"), f"satır {idx} konaklama vergisi").quantize(TWO, rounding=ROUND_HALF_UP)
            if amount <= 0:
                continue
            if accommodation_exemption:
                raise AccountingBridgeError("Konaklama vergisi istisnası seçili ama faturada konaklama vergisi tutarı var")
            if last_room_idx is None:
                raise AccountingBridgeError("Konaklama vergisi satırı bir oda satırına bağlanamadı (önce oda satırı gelmeli)")
            room_taxes[last_room_idx] = room_taxes.get(last_room_idx, Decimal("0")) + amount
            continue

        category = str(raw.get("category") or "other").lower()
        q, p, line_ext = _line_amounts(raw, idx)
        rate = _dec(raw.get("vat_rate") if raw.get("vat_rate") is not None else 0, f"satır {idx} KDV oranı")
        if rate < 0 or rate != rate.quantize(TWO):
            raise AccountingBridgeError(f"Satır {idx}: geçersiz KDV oranı")
        kdv = (line_ext * rate / Decimal("100")).quantize(TWO, rounding=ROUND_HALF_UP)

        exemption_code = None
        exemption_reason = None
        if rate == 0:
            exemption_code = (raw.get("vat_exemption_code") or invoice_kdv_code or "").strip() or None
            if not exemption_code:
                raise AccountingBridgeError(
                    f"Satır {idx} ({raw.get('description') or 'kalem'}): KDV oranı 0, ama KDV istisna kodu yok. "
                    "İstisna kodunu (ör. 351) belirtip tekrar gönderin."
                )
            exemption_reason = (raw.get("vat_exemption_reason") or invoice_kdv_reason or KDV_EXEMPTION_REASONS.get(exemption_code) or "KDV istisnası").strip()

        item = InvoiceItem(
            description=str(raw.get("description") or "Otel hizmeti")[:250],
            quantity=float(q),
            unit_price=float(p),
            total=float(line_ext + kdv),
            unit_code=UNIT_CODE_BY_CATEGORY.get(category, "C62"),
            tax_quantity=q,
            tax_unit_price=p,
            discount_amount=Decimal("0.00"),
            line_extension_amount=line_ext,
            kdv_rate=rate,
            kdv_amount=kdv,
            other_taxes=[],
            kdv_exemption_code=exemption_code,
            kdv_exemption_reason=exemption_reason,
        )
        items.append(item)
        if category == "room":
            last_room_idx = len(items) - 1
            room_bases[last_room_idx] = line_ext

    for room_idx, tax_amount in room_taxes.items():
        base = room_bases[room_idx]
        if base <= 0:
            raise AccountingBridgeError("Konaklama vergisi, tutarı sıfır olan oda satırına bağlanamaz")
        percent = (tax_amount / base * Decimal("100")).quantize(TWO, rounding=ROUND_HALF_UP)
        items[room_idx].other_taxes = [
            TaxDetail(tax_code=ACCOMMODATION_TAX_CODE, tax_name="Konaklama Vergisi", rate=percent, taxable_amount=base, amount=tax_amount)
        ]

    if not items:
        raise AccountingBridgeError("Faturada gönderilecek mal veya hizmet satırı yok")

    line_total = sum((i.line_extension_amount for i in items), Decimal("0"))
    kdv_total = sum((i.kdv_amount for i in items), Decimal("0"))
    other_total = sum((t.amount for i in items for t in (i.other_taxes or [])), Decimal("0"))
    payable = line_total + kdv_total + other_total

    acc_total = acc.get("total")
    if acc_total is not None and abs(_dec(acc_total, "fatura toplamı") - payable) > Decimal("0.02"):
        raise AccountingBridgeError(
            f"e-Belge toplamı ({payable}) muhasebe faturası toplamıyla ({acc_total}) tutmuyor; fatura kalemlerini kontrol edin"
        )

    kdv_codes = {i.kdv_exemption_code for i in items if i.kdv_exemption_code}
    needs_istisna = bool(accommodation_exemption) or any(c != "351" for c in kdv_codes)

    tax_number = str(ov.get("buyer_tax_number") or acc.get("customer_tax_number") or acc.get("customer_tax_id") or "").strip() or None
    buyer_type = "BUSINESS" if tax_number and len(tax_number) == 10 else "INDIVIDUAL_CONSUMER"
    currency = str(acc.get("currency") or "TRY").upper()
    exchange_rate = acc.get("exchange_rate")

    return Invoice(
        id=f"acc-{acc['id']}",
        tenant_id=tenant_id,
        invoice_number=str(acc.get("invoice_number") or acc["id"]),
        booking_id=acc.get("booking_id"),
        customer_name=acc.get("customer_name"),
        customer_email=ov.get("buyer_email") or acc.get("customer_email"),
        items=items,
        subtotal=float(line_total),
        tax=float(kdv_total + other_total),
        total=float(payable),
        issue_date=issue_date or datetime.now(UTC),
        buyer_tax_number=tax_number,
        buyer_legal_name=ov.get("buyer_legal_name") or acc.get("customer_name"),
        buyer_address=ov.get("buyer_address") or acc.get("customer_address"),
        buyer_city=ov.get("buyer_city") or acc.get("customer_city"),
        buyer_district=ov.get("buyer_district") or acc.get("customer_district"),
        buyer_country_name=ov.get("buyer_country_name") or acc.get("customer_country") or "Türkiye",
        buyer_tax_office=ov.get("buyer_tax_office") or acc.get("customer_tax_office"),
        buyer_alias=buyer_alias,
        buyer_type=buyer_type,
        document_kind=document_kind,
        invoice_type="ISTISNA" if needs_istisna else "SATIS",
        profile=profile,
        series=series,
        currency=currency,
        exchange_rate=_dec(exchange_rate, "kur") if currency != "TRY" and exchange_rate is not None else None,
        discount_total=Decimal("0.00"),
        line_extension_total=line_total,
        kdv_total=kdv_total,
        other_tax_total=other_total,
        payable_total=payable,
        tax_data_complete=True,
        accommodation_tax_exemption_code=accommodation_exemption,
    )


def _mongo_safe(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _mongo_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_mongo_safe(v) for v in value]
    return value


def snapshot_document(invoice: Invoice, source_accounting_invoice_id: str) -> dict[str, Any]:
    """Mongo-safe document for the ``invoices`` collection.

    Decimal'ler metin, tarih ISO metni (saat dilimiyle) olarak saklanır; geri
    okunduğunda ``Invoice`` modeli ikisini de kayıpsız çözer ve eşleyici saat
    dilimli tarihi görür.
    """
    doc = _mongo_safe(invoice.model_dump(mode="python"))
    doc["source_accounting_invoice_id"] = source_accounting_invoice_id
    doc["status"] = "sent"
    return doc


def pick_active_alias(response: Any) -> str | None:
    """Pick an active e-Fatura alias from Nilvera's GetGlobalCustomerInfo response.

    Yanıt: [{TaxNumber, Title, Aliases: [{Name, CreationTime, DeletionTime}]}].
    Silinmemiş etiketler arasında "defaultpk" içeren tercih edilir.
    """
    entries = response if isinstance(response, list) else [response] if isinstance(response, dict) else []
    names: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for alias in entry.get("Aliases") or []:
            if isinstance(alias, dict) and alias.get("Name") and not alias.get("DeletionTime"):
                names.append(str(alias["Name"]).strip())
    if not names:
        return None
    for name in names:
        if "defaultpk" in name.lower():
            return name
    return names[0]


async def lookup_e_invoice_alias(api_key: str, tax_number: str) -> str | None:
    """Return the buyer's active e-Fatura alias, or None if they are not an e-Fatura user."""
    from core.integrations.nilvera.client import NilveraHttpClient
    from core.integrations.nilvera.config import NilveraEndpoints
    from core.integrations.nilvera.errors import NilveraApiError

    try:
        async with NilveraHttpClient(api_key=api_key) as client:
            response = await client.post(
                NilveraEndpoints.GLOBAL_CUSTOMER_ALIASES,
                json=[tax_number],  # type: ignore[arg-type]
                params={"globalUserType": "Invoice"},
                retryable=True,
                stage="TAXPAYER_ALIAS_LOOKUP",
            )
    except NilveraApiError as exc:
        if exc.http_status == 404:
            return None
        raise
    return pick_active_alias(response)


async def queue_accounting_invoice(tenant_id: str, accounting_invoice_id: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build the e-document snapshot for an accounting invoice and queue it for Nilvera dispatch."""
    from core.integrations.dispatch import can_resend
    from core.integrations.invoice_dispatch_service import InvoiceDispatchService
    from core.integrations.invoice_sync_repository import InvoiceSyncRepository
    from core.integrations.nilvera.provisioner import get_nilvera_tenant_config
    from core.tenant_db import get_db_for_tenant
    from models.schemas.invoice_sync import InvoiceDocumentKind, InvoiceProvider

    db = get_db_for_tenant(tenant_id)
    acc = await db.accounting_invoices.find_one({"id": accounting_invoice_id, "tenant_id": tenant_id}, {"_id": 0})
    if not acc:
        raise LookupError("Fatura bulunamadı")
    if str(acc.get("invoice_type") or "sales") != "sales":
        raise AccountingBridgeError("Yalnız satış faturaları e-Fatura/e-Arşiv olarak gönderilir")

    existing_dispatch = acc.get("nilvera_dispatch_id")
    if existing_dispatch:
        record = await InvoiceSyncRepository.get_by_id(tenant_id, existing_dispatch)
        if record and not can_resend(record):
            return {"dispatch_id": record.id, "document_kind": record.document_kind.value, "state": record.state.value, "created": False}

    cfg = await get_nilvera_tenant_config(tenant_id, decrypt_api_key=True)
    if not cfg.get("enabled") or not cfg.get("api_key"):
        raise AccountingBridgeError("Nilvera entegrasyonu açık değil veya API anahtarı girilmemiş")
    seller = cfg.get("seller") or {}
    missing = [label for key, label in (("vkn", "VKN"), ("name", "unvan"), ("tax_office", "vergi dairesi"), ("address", "adres"), ("district", "ilçe"), ("city", "il"), ("country", "ülke")) if not seller.get(key)]
    if missing:
        raise AccountingBridgeError("Otel (satıcı) bilgileri eksik: " + ", ".join(missing))

    ov = overrides or {}
    tax_number = str(ov.get("buyer_tax_number") or acc.get("customer_tax_number") or acc.get("customer_tax_id") or "").strip()
    alias = None
    if tax_number:
        if not tax_number.isdigit() or len(tax_number) not in (10, 11):
            raise AccountingBridgeError("Alıcı VKN 10, TCKN 11 haneli olmalı")
        alias = await lookup_e_invoice_alias(cfg["api_key"], tax_number)

    if alias:
        kind = InvoiceDocumentKind.E_INVOICE
        series = seller.get("e_invoice_series")
        profile = seller.get("e_invoice_profile") or "TEMELFATURA"
        if not series:
            raise AccountingBridgeError("e-Fatura serisi tanımlı değil (Nilvera ayarlarında 3 harfli seri girin)")
    else:
        kind = InvoiceDocumentKind.E_ARCHIVE
        series = seller.get("e_archive_series")
        profile = "EARSIVFATURA"
        if not series:
            raise AccountingBridgeError("e-Arşiv serisi tanımlı değil (Nilvera ayarlarında 3 harfli seri girin)")

    invoice = build_edocument_invoice(
        acc,
        tenant_id=tenant_id,
        document_kind=kind.value,
        series=series,
        profile=profile,
        buyer_alias=alias,
        overrides=ov,
    )
    await db.invoices.replace_one({"id": invoice.id, "tenant_id": tenant_id}, snapshot_document(invoice, accounting_invoice_id), upsert=True)

    result = await InvoiceDispatchService.prepare_dispatch(
        tenant_id=tenant_id,
        invoice_id=invoice.id,
        provider=InvoiceProvider.NILVERA,
        document_kind=kind,
    )
    created, request_uuid = result.created, str(result.request_uuid)
    if not created:
        # The failed attempt of the same document kind holds the unique record.
        record = await InvoiceSyncRepository.get_by_id(tenant_id, result.dispatch_id)
        requeued = await InvoiceSyncRepository.requeue_corrected(record) if record and can_resend(record) else None
        if requeued:
            created, request_uuid = True, requeued.request_uuid
        else:
            record = await InvoiceSyncRepository.get_by_id(tenant_id, result.dispatch_id)
            request_uuid = record.request_uuid if record else request_uuid
    await db.accounting_invoices.update_one(
        {"id": accounting_invoice_id, "tenant_id": tenant_id},
        {
            "$set": {
                "nilvera_dispatch_id": result.dispatch_id,
                "nilvera_document_kind": kind.value,
                "efatura_status": "queued_nilvera",
                "efatura_provider": "nilvera",
                "efatura_ettn": request_uuid,
                "efatura_last_error": None,
            }
        },
    )
    logger.info("Accounting invoice queued for Nilvera kind=%s created=%s", kind.value, created)
    return {"dispatch_id": result.dispatch_id, "document_kind": kind.value, "state": "PREPARED", "created": created}
