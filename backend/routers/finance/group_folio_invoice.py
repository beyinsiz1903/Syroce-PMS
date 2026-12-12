"""Invoice the posted group master account in its own currency."""

import hashlib
import json
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import uuid4

from fastapi import HTTPException

from core.booking_atomicity import with_resource_locks


def cents(amount):
    return Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def banquet_items(charge):
    net, tax, gross = (cents(charge[key]) for key in ("amount", "tax_amount", "total"))
    taxable = cents(charge.get("vat_base", net))
    if net + tax != gross or not 0 <= taxable <= net or tax < 0 or (not taxable and tax):
        raise HTTPException(409, "Banket emrinin vergi ve folyo tutarları uyuşmuyor")
    rate = charge.get("vat_rate")
    if rate is None:
        # Historical postings have the actual net and tax even without the rate.
        rate = float(tax * 100 / taxable) if taxable else 0
    description = charge.get("description") or "Banket"
    version = charge.get("mice_document_number")
    item = {
        "description": f"{description} · BEO v{version}" if version else description,
        "quantity": 1,
        "category": "banquet",
        "vat_rate": float(rate),
        "vat_amount": float(tax),
        "unit_price": float(taxable),
        "total": float(taxable + tax),
    }
    result = [item]
    if taxable < net:
        service = float(net - taxable)
        result.append({**item, "description": f"{item['description']} · servis", "vat_rate": 0, "vat_amount": 0, "unit_price": service, "total": service})
    return result


async def generate_group_invoice(db, request, user):
    from routers.finance.accounting import ACCOMMODATION_VAT_RATE, _validate_invoice_customer_name, folio_charge_to_invoice_items

    tid, fid = user.tenant_id, request.folio_id

    async def issue(session):
        scope = {"tenant_id": tid}
        folio = await db.folios.find_one({**scope, "id": fid, "folio_type": "group_master"}, session=session)
        group = await db.group_blocks.find_one({**scope, "master_folio_id": fid}, session=session)
        if not folio or not group or not str(group.get("organization") or "").strip():
            raise HTTPException(409, "Grup faturası için alıcı kuruluş belirtilmelidir")
        customer = _validate_invoice_customer_name(group["organization"])
        currency = folio.get("currency") or group.get("currency")
        if not currency or request.invoice_currency != currency or (group.get("currency") or currency) != currency:
            raise HTTPException(409, "Fatura, grup ana folyosunun para biriminde düzenlenmelidir")
        settings = await db.hotel_settings.find_one(scope, {"default_accommodation_vat_rate": 1}, session=session) or {}
        charges = await db.folio_charges.find({**scope, "folio_id": fid, "voided": {"$ne": True}}, session=session).sort("_id", 1).to_list(None)
        if not charges:
            raise HTTPException(409, "Grup ana folyosunda faturalanacak masraf yok")
        items, sources, banquet_sources = [], [], []
        for charge in charges:
            if (charge.get("currency") or currency) != currency:
                raise HTTPException(409, "Grup masraflarının dövizlerini mutabık hale getirin")
            if charge.get("mice_event_id") and charge.get("tax_amount") is not None:
                lines = banquet_items(charge)
                if charge.get("mice_document_id"):
                    banquet_sources.append({"event_id": charge["mice_event_id"], "document_id": charge["mice_document_id"],
                                            "document_number": charge["mice_document_number"]})
            else:
                lines = folio_charge_to_invoice_items(charge, settings.get("default_accommodation_vat_rate", ACCOMMODATION_VAT_RATE))
            gross = sum(cents(line["total"]) for line in lines)
            if gross != cents(charge.get("total", charge.get("amount", 0))):
                raise HTTPException(409, "Grup folyosu ile fatura kalemlerinin toplamı uyuşmuyor")
            items.extend(lines)
            sources.append(str(charge.get("id") or charge["_id"]))
        net = sum(cents(line["unit_price"] * line["quantity"]) for line in items)
        total = sum(cents(line["total"]) for line in items)
        tax = total - net
        if (
            (request.expected_total is not None and cents(request.expected_total) != total)
            or (request.expected_customer is not None and request.expected_customer != customer)
            or (request.expected_charge_ids is not None and sorted(request.expected_charge_ids) != sorted(sources))
        ):
            raise HTTPException(409, "Grup ana folyosu değişti. Güncel kalemleri ve alıcıyı tekrar kontrol edin")
        signature = hashlib.sha256(json.dumps([customer, currency, sources, items], sort_keys=True).encode()).hexdigest()
        if folio.get("invoice_id"):
            doc = await db.accounting_invoices.find_one({**scope, "id": folio["invoice_id"], "folio_id": fid}, {"_id": 0}, session=session)
            if not doc or doc.get("source_fingerprint") != signature:
                raise HTTPException(409, "Bu folyo için fatura mevcut. Değişen kalemleri mevcut fatura üzerinden kontrol edin")
            if request.include_efatura and not doc.get("efatura_status"):
                raise HTTPException(409, "E-belge işlemini mevcut grup faturasından başlatın")
            return doc, True

        now = datetime.now(UTC)
        invoice_id = str(uuid4())
        number = f"INV-{now:%Y%m%d}-{invoice_id[:8].upper()}"
        doc = {
            "id": invoice_id,
            **scope,
            "invoice_number": number,
            "folio_id": fid,
            "group_block_id": group["id"],
            "booking_id": None,
            "customer_name": customer,
            "customer_email": group.get("contact_email") or "",
            "customer_address": group.get("billing_address") or "",
            "items": items,
            **({"banquet_sources": banquet_sources} if banquet_sources else {}),
            "currency": currency,
            "subtotal": float(net),
            "total_vat": float(tax),
            "total": float(total),
            "total_foreign_currency": float(total),
            "issue_date": now.date().isoformat(),
            "due_date": now.date().isoformat(),
            "status": "pending",
            "source": "pms_folio",
            "source_fingerprint": signature,
            "invoice_type": "sales",
            "efatura_status": "pending" if request.include_efatura else None,
            "created_at": now.isoformat(),
            "created_by": user.id,
        }
        if currency == "TRY":
            doc.update(exchange_rate=1, subtotal_try=float(net), total_vat_try=float(tax), total_try=float(total))
        await db.accounting_invoices.insert_one(dict(doc), session=session)
        linked = await db.folios.update_one({**scope, "id": fid, "invoice_id": None}, {"$set": {"invoice_id": invoice_id, "invoice_number": number}}, session=session)
        if linked.modified_count != 1:
            raise HTTPException(409, "Grup folyosu eşzamanlı olarak faturalandı")
        return doc, False

    invoice, replay = await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection="mice_locks", resources=[("group_invoice", fid)], callback=issue)
    return {"invoice": invoice, "replayed": replay, "efatura_generated": False, "efatura_status": invoice.get("efatura_status")}
