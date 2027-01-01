"""Operational PMS/POS sources to the durable General Ledger.

Mappings are tenant-owned and disabled until explicitly enabled. Night audit
posts daily folio charges and collections; direct POS payments post at order
close. Room-charge POS orders are skipped because they are already represented
by the folio/night-audit path.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from modules.pms_core.report_money import resolve_ledger_currencies
from modules.pms_core.reporting_financials import deduplicate_report_payments, effective_collection, effective_folio_payment, is_non_cash_adjustment, report_payment_period_match
from shared_kernel.gl_posting import GLPostingError, post_journal_entry


class OperationalGLBridgeError(ValueError):
    pass


class SourceValuationRequired(OperationalGLBridgeError):
    """Expected operator workflow, not an unhandled application crash."""


DEFAULT_MAPPING = {
    "enabled": False,
    "auto_night_audit": True,
    "auto_pos": True,
    "receivable_account_code": "120",
    "revenue_account_code": "600",
    "spa_package_spa_account_code": None,
    "spa_package_dining_account_code": None,
    "tax_account_code": "391",
    "cash_account_code": "100",
    "card_account_code": "108",
    "bank_account_code": "102",
    # No silent assumption about the tenant's refundable-deposit liability.
    "security_deposit_account_code": None,
    "accommodation_tax_account_code": None,
    "adjustment_account_code": None,
    "tip_account_code": None,
    # Guest money one chain hotel holds for another (chain_transfer entries).
    "chain_receivable_account_code": "136",
    "chain_payable_account_code": "336",
}


def _minor(value: object) -> int:
    return int((Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100).to_integral_exact())


def _amount(value: int) -> float:
    return float(Decimal(value) / 100)


async def get_operational_mapping(db, tenant_id: str) -> dict:
    stored = await db.gl_operational_mappings.find_one({"tenant_id": tenant_id}, {"_id": 0})
    return {**DEFAULT_MAPPING, **(stored or {}), "tenant_id": tenant_id}


def _payment_account(mapping: dict, method: str) -> str:
    normalized = (method or "").strip().lower()
    if normalized in {"cash", "nakit"}:
        return mapping["cash_account_code"]
    if normalized in {"card", "credit_card", "debit_card", "kredi_karti", "pos"}:
        return mapping["card_account_code"]
    if normalized in {"bank", "bank_transfer", "transfer", "online", "eft", "wire", "havale"}:
        return mapping["bank_account_code"]
    raise OperationalGLBridgeError("Unmapped collection method; cannot assume a bank receipt: " + normalized)


def _signed_line(account_code, amount_minor, side, memo):
    if amount_minor < 0:
        side = "credit" if side == "debit" else "debit"
    return {"account_code": account_code, side: _amount(abs(amount_minor)), "memo": memo}


def _tip_account(mapping: dict) -> str:
    account = mapping.get("tip_account_code")
    others = {value for key, value in mapping.items()
              if key.endswith("_account_code") and key != "tip_account_code"}
    if not account or account in others:
        raise SourceValuationRequired("POS tip requires a separate explicit liability account mapping")
    return account


async def _require_try_source_rows(db, tenant_id, rows):
    """GL amounts are TRY. A receipt FX rate is NOT a revenue valuation rate.

    Resolve legacy folio/booking currency before validation. Unknown currency
    or foreign-ledger amounts must fail before posting the whole batch until
    immutable source-day TRY valuations are supported. Never add EUR to TRY,
    use today's rate, or revalue/rewrite an existing journal implicitly.
    """
    resolved = await resolve_ledger_currencies(rows, tenant_id, database=db, fallback_currency="UNKNOWN")
    unsupported = sorted({row["currency"] for row in resolved if row["currency"] not in {"TRY", "TRL"}})
    if unsupported:
        error = SourceValuationRequired if set(unsupported) <= {"USD", "EUR", "GBP", "CHF"} else OperationalGLBridgeError
        raise error("Source-day TRY valuation required before GL posting: " + ", ".join(unsupported))
    return resolved


async def post_night_audit_daily_to_gl(
    db,
    tenant_id: str,
    business_date: str,
    *,
    run_id: str,
    actor: str = "night_audit",
) -> dict:
    mapping = await get_operational_mapping(db, tenant_id)
    if not mapping["enabled"] or not mapping["auto_night_audit"]:
        # A hotel that keeps no ledger here is not warned; one that has a
        # chart of accounts but posting switched off is ("not_configured"),
        # so the day's revenue is not left out of the books unnoticed.
        keeps_ledger = await db.gl_accounts.find_one({"tenant_id": tenant_id, "active": True}, {"_id": 1}) is not None
        status = "not_configured" if keeps_ledger else "no_ledger"
        await db.night_audit_runs.update_one(
            {"tenant_id": tenant_id, "id": run_id},
            {"$set": {"gl_bridge_status": status}},
        )
        return {"status": "skipped", "reason": status}

    charges = await db.folio_charges.find(
        {
            "tenant_id": tenant_id,
            "voided": {"$ne": True},
            **report_payment_period_match(business_date, business_date, date_fields=("date", "charge_date", "posted_at", "created_at")),
        },
        {"_id": 0},
    ).to_list(None)
    payments = await db.payments.find(
        {
            "tenant_id": tenant_id,
            "voided": {"$ne": True},
            **report_payment_period_match(business_date, business_date),
        },
        {"_id": 0},
    ).to_list(None)
    # Standalone SPA sales are real receivables, but are deliberately not
    # attached to an arbitrary guest-room folio. Recognize them once in the
    # same day-end accrual batch; receipts are posted separately below.
    if hasattr(db, 'extra_charges'):
        charges.extend(await db.extra_charges.find({
            'tenant_id': tenant_id, 'source': 'spa_external', 'voided': {'$ne': True},
            **report_payment_period_match(business_date, business_date, date_fields=('date', 'posted_at')),
        }, {'_id': 0}).to_list(None))
    from modules.pms_core.settlement_instruments import exclude_direct_cheques

    payments = await exclude_direct_cheques(db, tenant_id, payments)

    # Internal debt allocation/opening balances are not new revenue. City
    # ledger, security applications, concessions and pending/void payments are
    # not cash/bank receipts. Match the operational reports' classification.
    charges = [row for row in charges if not row.get("voided") and not row.get("deleted")
               and (_minor(row.get("total", row.get("amount"))) or _minor(row.get("tax_amount")))
               and str(row.get("charge_category") or row.get("category") or "").strip().lower() not in {"split_adjustment", "opening_balance"}]
    if any(is_non_cash_adjustment(row) and effective_folio_payment(row)
           and not (row.get("mice_event_id") and row.get("gl_journal_entry_id")) for row in payments):
        raise SourceValuationRequired("Non-cash folio adjustments require the explicit source-valuation workflow")
    chain_transfers = [row for row in deduplicate_report_payments(payments)
                       if str(row.get("method") or "").lower() == "chain_transfer" and effective_folio_payment(row)]
    payments = [row for row in deduplicate_report_payments(payments)
                if effective_collection(row) and not ((row.get("mice_event_id") or row.get('source_spa_appointment_id')) and row.get("gl_journal_entry_id"))]
    if hasattr(db, "security_fund_operations") and await db.security_fund_operations.find_one({"tenant_id": tenant_id, "business_date": business_date}):
        raise OperationalGLBridgeError("Security liability movements require the explicit source-valuation workflow")
    charges = await _require_try_source_rows(db, tenant_id, charges)
    payments = await _require_try_source_rows(db, tenant_id, payments)
    chain_transfers = await _require_try_source_rows(db, tenant_id, chain_transfers)

    charge_total = sum((_minor(row.get("total", row.get("amount"))) for row in charges), 0)
    from core.integrations.operational_gl_valuation import (
        PACKAGE_REVENUE_MEMOS,
        DepartmentTaxRequired,
        OperationalValuationError,
        posted_package_accounts,
        resolve_laundry_tax_evidence,
        revenue_allocations,
        source_tax_components,
    )
    if any(row.get("charge_category") in {"spa_package", "spa_package_dining_refund"} for row in charges):
        prior = await db.gl_journal_entries.find_one(
            {"tenant_id": tenant_id, "idempotency_key": f"operational-daily:{business_date}"},
            {"_id": 0, "lines": 1, "source_manifest.mapping": 1},
        )
        if prior:
            mapping = {**mapping, **posted_package_accounts(prior)}
    try:
        charges = await resolve_laundry_tax_evidence(db, tenant_id, charges)
        components = [source_tax_components(row) for row in charges]
        revenues = {}
        for row, (tax, _) in zip(charges, components, strict=True):
            net = _minor(row.get("total", row.get("amount"))) - tax
            for account, value in revenue_allocations(row, net, mapping).items():
                revenues[account] = revenues.get(account, 0) + value
    except DepartmentTaxRequired as exc:
        raise SourceValuationRequired(str(exc)) from exc
    except OperationalValuationError as exc:
        raise OperationalGLBridgeError(str(exc)) from exc
    tax_total = sum(tax for tax, _ in components)
    accommodation_total = sum(accommodation for _, accommodation in components)
    if accommodation_total and not mapping.get("accommodation_tax_account_code"):
        raise SourceValuationRequired("An explicit accommodation-tax account is required")
    # Individual source taxes have already been validated against their signed gross.
    # Mixed sales and credits can legitimately have opposite net VAT and gross signs.
    lines: list[dict] = []
    if charge_total:
        lines.append(_signed_line(mapping["receivable_account_code"], charge_total, "debit", "Günlük folio tahakkukları"))
    memos = {mapping[key]: memo for key, memo in PACKAGE_REVENUE_MEMOS.items() if mapping.get(key)}
    for account, value in sorted(revenues.items()):
        if value:
            lines.append(_signed_line(account, value, "credit", memos.get(account, "Günlük oda/PMS geliri")))
    if tax_total or accommodation_total:
        if tax_total - accommodation_total:
            lines.append(_signed_line(mapping["tax_account_code"], tax_total - accommodation_total, "credit", "Günlük hesaplanan vergi"))
        if accommodation_total:
            lines.append(_signed_line(mapping["accommodation_tax_account_code"], accommodation_total, "credit", "Günlük konaklama vergisi"))

    payment_totals: dict[str, int] = {}
    for payment in payments:
        # Banquet settlements are already posted individually (including FX)
        # before their canonical payment row becomes visible. Never post them
        # a second time as part of the daily folio collection batch.
        if (payment.get("mice_event_id") or payment.get('source_spa_appointment_id')) and payment.get("gl_journal_entry_id"):
            continue
        method = str(payment.get("method") or payment.get("payment_method") or "").lower()
        if method not in {"cash", "nakit", "card", "credit_card", "debit_card", "kredi_karti", "pos", "bank", "bank_transfer", "transfer", "online", "eft", "wire", "havale"}:
            raise OperationalGLBridgeError("Unmapped collection method; cannot assume a bank receipt: " + method)
        account_code = _payment_account(mapping, method)
        payment_totals[account_code] = payment_totals.get(account_code, 0) + _minor(effective_collection(payment))
    payment_total = sum(payment_totals.values())
    for account_code, amount_minor in sorted(payment_totals.items()):
        if amount_minor:
            lines.append(_signed_line(account_code, amount_minor, "debit", "Günlük tahsilatlar"))
    if payment_total:
        lines.append(_signed_line(mapping["receivable_account_code"], payment_total, "credit", "Günlük folio tahsilat kapaması"))
    # Positive: a sister hotel owes us for this stay. Negative: we hold its money.
    receivable = sum(_minor(effective_folio_payment(row)) for row in chain_transfers if effective_folio_payment(row) > 0)
    payable = -sum(_minor(effective_folio_payment(row)) for row in chain_transfers if effective_folio_payment(row) < 0)
    for amount_minor, code, side, other in (
        (receivable, mapping["chain_receivable_account_code"], "debit", "credit"),
        (payable, mapping["chain_payable_account_code"], "credit", "debit"),
    ):
        if amount_minor:
            if not await db.gl_accounts.find_one({"tenant_id": tenant_id, "code": code, "active": True}, {"_id": 1}):
                raise SourceValuationRequired(f"Hesap planında tesisler arası mahsup hesabı gerekli: {code}")
            lines.append(_signed_line(code, amount_minor, side, "Tesisler arası misafir tahsilatı"))
            lines.append(_signed_line(mapping["receivable_account_code"], amount_minor, other, "Tesisler arası folio mahsubu"))
    if not lines:
        await db.night_audit_runs.update_one(
            {"tenant_id": tenant_id, "id": run_id},
            {"$set": {"gl_bridge_status": "no_activity"}},
        )
        return {"status": "skipped", "reason": "no_activity"}

    try:
        entry = await post_journal_entry(
            db,
            tenant_id,
            date=business_date,
            memo=f"{business_date} PMS/POS günlük muhasebe aktarımı",
            lines=lines,
            source="night_audit",
            source_ref=run_id,
            actor=actor,
            idempotency_key=f"operational-daily:{business_date}",
        )
    except GLPostingError as exc:
        raise OperationalGLBridgeError(str(exc)) from exc
    await db.night_audit_runs.update_one(
        {"tenant_id": tenant_id, "id": run_id},
        {"$set": {"gl_bridge_status": "posted", "gl_journal_entry_id": entry["id"], "gl_entry_no": entry.get("entry_no")}},
    )
    return {"status": "posted", "entry": entry, "charge_total": _amount(charge_total), "payment_total": _amount(payment_total)}


async def post_direct_pos_to_gl(
    db,
    tenant_id: str,
    *,
    transaction: dict,
    order: dict,
    posted_to_folio: bool,
    actor: str,
) -> dict:
    mapping = await get_operational_mapping(db, tenant_id)
    if posted_to_folio:
        if transaction.get("id") and hasattr(db, "pos_transactions"):
            await db.pos_transactions.update_one(
                {"tenant_id": tenant_id, "id": transaction["id"]},
                {"$set": {"gl_bridge_status": "folio_path"}},
            )
        return {"status": "skipped", "reason": "folio_path"}
    if not mapping["enabled"] or not mapping["auto_pos"]:
        await db.pos_transactions.update_one(
            {"tenant_id": tenant_id, "id": transaction["id"]},
            {"$set": {"gl_bridge_status": "not_configured"}},
        )
        return {"status": "skipped", "reason": "not_configured"}
    total = _minor(transaction.get("total_amount"))
    tax = _minor(transaction.get("tax_amount", order.get("tax_amount")))
    tip = _minor(transaction.get("tip_amount", order.get("tip_amount")))
    if tip < 0 or tax + tip > total:
        raise OperationalGLBridgeError("POS tip/tax values are outside the settlement total")
    tip_account = _tip_account(mapping) if tip else None
    # A fully complimentary order is a valid terminal POS transaction, but it
    # has no financial value to post.  Treat it as a successful no-op instead
    # of marking the already completed sale as a GL bridge failure.  The POS
    # transaction remains the auditable operational record of the comp.
    if total == 0 and tax == 0:
        await db.pos_transactions.update_one(
            {"tenant_id": tenant_id, "id": transaction["id"]},
            {"$set": {"gl_bridge_status": "no_activity"}},
        )
        return {"status": "skipped", "reason": "no_activity"}
    if total <= 0 or tax < 0 or tax > total:
        raise OperationalGLBridgeError("POS total/tax values are not postable")
    if str(transaction.get("currency") or order.get("currency") or "TRY").strip().upper() not in {"TRY", "TRL", "TL"}:
        raise OperationalGLBridgeError("Foreign-base POS requires a source-day TRY valuation; receipt currency is not the sales currency")
    breakdown = transaction.get("payment_breakdown") or []
    if breakdown:
        settlement_lines = [
            {
                "account_code": _payment_account(mapping, str(part.get("method") or "cash")),
                "debit": float(part.get("amount") or 0),
                "memo": f"POS {str(part.get('method') or 'tahsilat').lower()} tahsilatı",
            }
            for part in breakdown
            if float(part.get("amount") or 0) > 0
        ]
        breakdown_total = sum(_minor(line["debit"]) for line in settlement_lines)
        if breakdown_total != total:
            raise OperationalGLBridgeError("POS payment breakdown does not match transaction total")
    else:
        settlement_lines = [{
            "account_code": _payment_account(mapping, str(transaction.get("payment_method") or "cash")),
            "debit": _amount(total),
            "memo": "POS tahsilatı",
        }]
        quote = transaction.get('checkout_quote') or {}
        if quote.get('currency_code') and quote.get('currency_code') != quote.get('base_currency'):
            # Keep the actual tender/rate, including its stored rounding
            # residual, without rewriting the base-currency sales or tax.
            foreign = _minor(quote.get('amount_foreign'))
            rate = Decimal(str(quote.get('rate_used') or 0))
            converted = int((Decimal(foreign) * rate).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
            if rate <= 0 or abs(converted - total) > 1:
                raise OperationalGLBridgeError('Foreign tender rounding needs an explicit valuation before GL posting')
            settlement_lines[0].update(currency=quote['currency_code'], foreign_amount=quote['amount_foreign'], exchange_rate=str(rate))
    lines = [*settlement_lines]
    if total > tax + tip:
        lines.append({"account_code": mapping["revenue_account_code"], "credit": _amount(total - tax - tip), "memo": "POS geliri"})
    if tax:
        lines.append({"account_code": mapping["tax_account_code"], "credit": _amount(tax), "memo": "POS hesaplanan vergi"})
    if tip:
        lines.append({"account_code": tip_account, "credit": _amount(tip), "memo": "POS bahşiş yükümlülüğü"})
    try:
        entry = await post_journal_entry(
            db,
            tenant_id,
            date=transaction["transaction_date"],
            memo=f"POS sipariş {transaction.get('order_number') or transaction['order_id']}",
            lines=lines,
            source="pos_direct",
            source_ref=transaction["order_id"],
            actor=actor,
            idempotency_key=f"pos-direct:{transaction['order_id']}",
        )
    except GLPostingError as exc:
        raise OperationalGLBridgeError(str(exc)) from exc
    await db.pos_transactions.update_one(
        {"tenant_id": tenant_id, "id": transaction["id"]},
        {"$set": {"gl_bridge_status": "posted", "gl_journal_entry_id": entry["id"], "gl_entry_no": entry.get("entry_no")}},
    )
    return {"status": "posted", "entry": entry}


async def post_direct_pos_refund_to_gl(
    db,
    tenant_id: str,
    *,
    refund: dict,
    original_transaction: dict,
    order: dict,
    actor: str,
) -> dict:
    """Reverse the proportional settlement, revenue and tax for a POS refund."""
    mapping = await get_operational_mapping(db, tenant_id)
    if not mapping["enabled"] or not mapping["auto_pos"]:
        await db.pos_transactions.update_one(
            {"tenant_id": tenant_id, "id": refund["id"]},
            {"$set": {"gl_bridge_status": "not_configured"}},
        )
        return {"status": "skipped", "reason": "not_configured"}
    paid = _minor(original_transaction.get("total_amount"))
    refunded = abs(_minor(refund.get("total_amount")))
    if paid <= 0 or refunded <= 0 or refunded > paid:
        raise OperationalGLBridgeError("POS refund values are not postable")
    if str(original_transaction.get("currency") or order.get("currency") or "TRY").strip().upper() not in {"TRY", "TRL", "TL"}:
        raise OperationalGLBridgeError("Foreign-base POS refund requires the original sealed TRY valuation")
    original_tax = _minor(original_transaction.get('tax_amount', order.get('tax_amount')))
    original_tip = _minor(original_transaction.get('tip_amount', order.get('tip_amount')))
    refund_tip = 0
    if original_tip:
        tip_account = _tip_account(mapping)
        # Legacy journals may have booked tips as sales. Do not create a
        # liability reversal that the original immutable journal never held.
        original_entry = await db.gl_journal_entries.find_one({
            'tenant_id': tenant_id, 'id': original_transaction.get('gl_journal_entry_id'),
            'source': 'pos_direct', 'source_ref': original_transaction['order_id'],
        }) if original_transaction.get('gl_journal_entry_id') else None
        sealed_tip = sum(_minor(line.get('credit')) - _minor(line.get('debit'))
                         for line in (original_entry or {}).get('lines', [])
                         if line.get('account_code') == tip_account)
        if sealed_tip != original_tip:
            raise SourceValuationRequired('Original POS tip journal requires source-linked reconciliation before refund posting')
        if refund.get('tip_amount') is None or refund.get('tax_amount') is None:
            raise SourceValuationRequired('POS tip refund requires original cumulative tip/tax component snapshots')
        refund_tip = abs(_minor(refund['tip_amount']))
        if refund_tip > original_tip:
            raise OperationalGLBridgeError('POS refund tip exceeds the original tip')
    elif _minor(refund.get('tip_amount')):
        raise OperationalGLBridgeError('POS refund tip has no original tip')
    refund_tax = (abs(_minor(refund['tax_amount'])) if refund.get('tax_amount') is not None else
        int((Decimal(original_tax) * Decimal(refunded) / Decimal(paid)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)))
    if refund_tax < 0 or refund_tip + refund_tax > refunded:
        raise OperationalGLBridgeError('POS refund tip/tax values exceed the refund total')

    breakdown = original_transaction.get("payment_breakdown") or []
    settlement_lines = []
    allocated = 0
    if refund.get('payment_breakdown'):
        for part in refund['payment_breakdown']:
            value = abs(_minor(part.get('amount')))
            if value:
                settlement_lines.append({'account_code': _payment_account(mapping, part['method']),
                    'credit': _amount(value), 'memo': 'POS iade ödeme dağılımı'})
        if sum(_minor(line['credit']) for line in settlement_lines) != refunded:
            raise OperationalGLBridgeError('Refund tender snapshot does not match refund total')
    elif breakdown:
        for index, part in enumerate(breakdown):
            if index == len(breakdown) - 1:
                part_refund = refunded - allocated
            else:
                part_paid = _minor(part.get("amount"))
                part_refund = int((Decimal(refunded) * Decimal(part_paid) / Decimal(paid)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                allocated += part_refund
            if part_refund > 0:
                settlement_lines.append({
                    "account_code": _payment_account(mapping, str(part.get("method") or "cash")),
                    "credit": _amount(part_refund),
                    "memo": "POS iade tahsilat ters kaydı",
                })
    else:
        settlement_lines.append({
            "account_code": _payment_account(mapping, str(original_transaction.get("payment_method") or "cash")),
            "credit": _amount(refunded),
            "memo": "POS iade tahsilat ters kaydı",
        })
    lines = []
    if refunded > refund_tax + refund_tip:
        lines.append({"account_code": mapping["revenue_account_code"], "debit": _amount(refunded - refund_tax - refund_tip), "memo": "POS satış iadesi"})
    if refund_tax:
        lines.append({"account_code": mapping["tax_account_code"], "debit": _amount(refund_tax), "memo": "POS iade vergi ters kaydı"})
    if refund_tip:
        lines.append({"account_code": tip_account, "debit": _amount(refund_tip), "memo": "POS bahşiş iade ters kaydı"})
    lines.extend(settlement_lines)
    try:
        entry = await post_journal_entry(
            db, tenant_id, date=refund["transaction_date"], memo=f"POS iade {refund['order_id']}",
            lines=lines, source="pos_refund", source_ref=refund["id"], actor=actor,
            idempotency_key=f"pos-refund:{refund['id']}",
        )
    except GLPostingError as exc:
        raise OperationalGLBridgeError(str(exc)) from exc
    await db.pos_transactions.update_one(
        {"tenant_id": tenant_id, "id": refund["id"]},
        {"$set": {"gl_bridge_status": "posted", "gl_journal_entry_id": entry["id"], "gl_entry_no": entry.get("entry_no")}},
    )
    return {"status": "posted", "entry": entry}


async def post_chain_settlement_to_gl(db, settlement: dict, *, reference: str, date: str, actor: str) -> dict:
    """The bank transfer that closes guest money held for a sister hotel.

    The paying hotel clears its debt (336) against the bank, the receiving
    hotel its claim (136). Each hotel keeps its own books and mapping, so one
    side may post while the other still has posting switched off.
    """
    from core.tenant_db import tenant_context

    result = {}
    lines = settlement.get("currency_lines") or []
    total = sum(_minor(line.get("amount")) for line in lines if (line.get("currency") or "TRY").upper() in {"TRY", "TRL"})
    foreign = any((line.get("currency") or "TRY").upper() not in {"TRY", "TRL"} for line in lines)
    for side, other in (("source", "target"), ("target", "source")):
        tenant_id = settlement[f"{side}_property_id"]
        with tenant_context(tenant_id):
            mapping = await get_operational_mapping(db, tenant_id)
            if not mapping["enabled"]:
                result[side] = {"status": "skipped"}
                continue
            if foreign or total <= 0:
                # Never booked at an assumed exchange rate.
                result[side] = {"status": "manual", "reason": "foreign_currency" if foreign else "no_amount"}
                continue
            bank, amount = mapping["bank_account_code"], _amount(total)
            debit, credit = (mapping["chain_payable_account_code"], bank) if side == "source" else (bank, mapping["chain_receivable_account_code"])
            memo = f"{settlement.get('transfer_reference') or settlement['id']} zincir mahsubu: {settlement.get(f'{other}_property_name') or 'karşı tesis'} ({reference})"
            try:
                entry = await post_journal_entry(
                    db, tenant_id, date=date, memo=memo,
                    lines=[{"account_code": debit, "debit": amount, "memo": memo}, {"account_code": credit, "credit": amount, "memo": memo}],
                    source="chain_settlement", source_ref=settlement["id"], actor=actor,
                    idempotency_key=f"chain-settlement:{settlement['id']}:{side}",
                )
                result[side] = {"status": "posted", "entry_id": entry["id"]}
            except (GLPostingError, ValueError) as exc:
                # A closed period or missing account: the hotels did settle, so
                # the closure stands and finance sees what is left to book.
                result[side] = {"status": "failed", "reason": str(exc)[:300]}
    return result
