"""Match an independently entered supplier invoice against its PO and goods receipts."""
from collections import defaultdict
from decimal import Decimal

from fastapi import HTTPException
from pydantic import BaseModel, Field


class SupplierInvoiceLine(BaseModel):
    po_line_idx: int = Field(ge=0)
    quantity: Decimal = Field(gt=0, max_digits=16, decimal_places=6)
    unit_cost: Decimal = Field(ge=0, max_digits=16, decimal_places=6)


def as_decimal(value):
    return Decimal(str(value))


def invoice_line_snapshot(lines):
    return [{"po_line_idx": line.po_line_idx, "quantity": format(line.quantity.normalize(), "f"),
             "unit_cost": format(line.unit_cost.normalize(), "f")}
            for line in sorted(lines, key=lambda item: item.po_line_idx)]


async def verify_invoice(database, tenant, po, invoice, existing_id=None):
    scope = {"tenant_id": tenant, "po_id": po["id"]}
    if po.get("status") != "received" or po.get("supplier_id") != invoice.supplier_id or po["currency"] != invoice.currency.upper():
        raise HTTPException(409, "Teslim durumu, tedarikçi ve para birimi siparişle eşleşmeli")
    if po.get("gl_journal_entry_id") or await database.gl_journal_entries.find_one(
            {"tenant_id": tenant, "source": "procurement", "source_ref": po["id"], "status": "posted"}, {"id": 1}):
        raise HTTPException(409, "Bu sipariş için önceden yevmiye oluşturulmuş")
    other_invoices = {**scope, "status": {"$ne": "void"}}
    if existing_id:
        other_invoices["id"] = {"$ne": existing_id}
    if await database.ap_invoices.find_one(other_invoices, {"id": 1}):
        raise HTTPException(409, "Siparişe bağlı bir tedarikçi faturası zaten var")
    ordered = po.get("lines") or []
    numbers = [line.po_line_idx for line in invoice.lines]
    if not ordered or sorted(numbers) != list(range(len(ordered))):
        raise HTTPException(422, "Faturada her sipariş kalemi bir kez yer almalı")
    received = defaultdict(Decimal)
    references = []
    async for grn in database.proc_goods_receipts.find(scope, {"_id": 0, "id": 1, "lines": 1, "supplier_id": 1}):
        if grn.get("supplier_id") != po["supplier_id"]:
            raise HTTPException(409, "Mal kabulündeki tedarikçi siparişten farklı")
        references.append(grn["id"])
        for row in grn["lines"]:
            if row.get("qc_status") != "rejected":
                received[row["po_line_idx"]] += as_decimal(row["received_qty"])
    net = Decimal(0)
    stock = Decimal(0)
    for line in invoice.lines:
        item = ordered[line.po_line_idx]
        if (line.quantity != as_decimal(item["quantity"]) or line.quantity != received[line.po_line_idx]
                or line.unit_cost != as_decimal(item["unit_cost"])):
            raise HTTPException(409, f"{item['item_name']} miktarı veya birim fiyatı sipariş ve mal kabulüyle eşleşmiyor")
        net += line.quantity * line.unit_cost
        if item.get("inventory_item_id"):
            stock += line.quantity * line.unit_cost
    if (net.quantize(Decimal(".01")) != as_decimal(invoice.subtotal) or
            as_decimal(po["subtotal"]) != as_decimal(invoice.subtotal) or as_decimal(po["tax_total"]) != as_decimal(invoice.tax)):
        raise HTTPException(409, "Fatura matrahı veya vergisi sipariş ve fatura kalemleriyle eşleşmiyor")
    return {"inventory_subtotal": float(stock.quantize(Decimal(".01"))), "po_id": po["id"], "receipt_ids": sorted(references), "lines": invoice_line_snapshot(invoice.lines)}
