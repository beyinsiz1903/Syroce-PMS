"""Report projections over recorded movements and posted accounting entries."""

import asyncio
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from core.integrations.operational_gl_bridge import get_operational_mapping
from modules.pms_core.property_reporting_currency import load_historical_rates, source_day
from modules.pms_core.report_funds import advance_receipts, money_detail
from modules.pms_core.report_money import money, resolve_ledger_currencies, rounded
from modules.pms_core.reporting_dates import date_period_match
from modules.pms_core.reporting_financials import (
    deduplicate_report_payments,
    effective_collection,
    effective_revenue_adjustment,
    report_payment_period_match,
)
from modules.pms_core.reporting_ledger import posted_revenue_rows
from modules.pms_core.revenue_categories import revenue_department
from modules.pms_core.revenue_report import charge_breakdown
from shared_kernel.gl_periods import report_date_filter
from shared_kernel.gl_posting import verify_journal_entry_hash


def totals_of(rows, fields):
    return {
        field: None if any(row.get(field) is None for row in rows)
        else rounded(sum((money(row[field]) for row in rows), Decimal(0)))
        for field in fields
    }


def source_columns(row):
    return {
        "day": source_day(row) or None,
        "source_id": row.get("id"),
        "booking_id": row.get("booking_id"),
        "folio_id": row.get("folio_id"),
        "gl_id": row.get("gl_journal_entry_id") or row.get("journal_entry_id"),
    }


async def payments_for(database, tenant_id, first, last, native):
    rows = await database.payments.find(
        {"tenant_id": tenant_id, **report_payment_period_match(str(first), str(last))},
        {"_id": 0},
    ).to_list(None)
    return deduplicate_report_payments(
        await resolve_ledger_currencies(rows, tenant_id, database=database, fallback_currency=native)
    )


async def fund_movements(database, tenant_id, first, last, native):
    payments, security = await asyncio.gather(
        payments_for(database, tenant_id, first, last, native),
        database.security_fund_operations.find(
            {"tenant_id": tenant_id, "business_date": {"$gte": str(first), "$lte": str(last)}}
        ).to_list(None),
    )
    receipts = advance_receipts(payments)
    by_id = {row["id"]: row for row in receipts if row.get("id")}
    advance_ids = {id(row) for row in receipts}
    # General refunds may point to a prepayment issued before the report period.
    parents = {
        row.get("original_payment_id") or row.get("refund_of_payment_id") or row.get("refund_of")
        for row in payments if effective_collection(row) < 0
    } - {None, ""}
    if parents - by_id.keys():
        originals = await database.payments.find(
            {"tenant_id": tenant_id, "id": {"$in": sorted(parents - by_id.keys())}}, {"_id": 0}
        ).to_list(None)
        by_id.update({row["id"]: row for row in advance_receipts(originals)})
    rates = await load_historical_rates(database, tenant_id, first, last, base_currency=native,
        currencies={row.get("currency") for row in payments + security})
    rows, issues = [], []
    for p in payments:
        amount = effective_collection(p)
        parent = p.get("original_payment_id") or p.get("refund_of_payment_id") or p.get("refund_of")
        if amount > 0 and id(p) in advance_ids:
            action = "Alındı"
        elif amount < 0 and (p.get("deposit_id") or parent in by_id) and (p.get("booking_id") or p.get("deposit_id")) and not p.get("mice_event_id"):
            action = "İade"
        else:
            continue
        rows.append({
            **source_columns(p), **money_detail(amount, p, rates), "fund_type": "Rezervasyon avansı",
            "action": action, "method": p.get("method") or p.get("payment_method"), "fund_id": p.get("deposit_id"),
        })
    actions = {"received": "Alındı", "refund": "İade", "apply": "Mahsup"}
    for movement in security:
        action = movement.get("action")
        minor = movement.get("amount_minor")
        if action not in actions or type(minor) is not int or minor <= 0:
            issues.append("Tutarı veya işlem türü doğrulanamayan güvence hareketi var.")
            continue
        amount = minor / 100 if action == "received" else -minor / 100
        source = {**movement, "id": str(movement["_id"])}
        rows.append({
            **source_columns(source), **money_detail(amount, source, rates), "fund_type": "İade edilebilir güvence",
            "action": actions[action], "method": (movement.get("result") or {}).get("method"),
            "fund_id": movement.get("fund_id"),
        })
    totals = []
    for fund, action in sorted({(row["fund_type"], row["action"]) for row in rows}):
        matching = [row for row in rows if (row["fund_type"], row["action"]) == (fund, action)]
        totals.append({"label": f"{fund} · {action}", "amount": totals_of(matching, ["amount"])["amount"]})
    if any(row["amount"] is None for row in rows):
        issues.append("Kayıtlı işlem kuru bulunamayan hareketler var.")
    return rows, totals, issues


def _tax_row(row, rates):
    values = charge_breakdown(row)
    quote = money_detail(rounded(values["total"]), row, rates)
    amounts = {}
    unknown = values["tax_unknown"] or bool(values["issues"])
    for key in ("subtotal", "discount", "net", "vat", "city_tax", "other_tax"):
        value = values[key]
        if value is None or (unknown and key in {"net", "vat", "city_tax", "other_tax"}):
            amounts[key] = None
        elif value == 0:
            amounts[key] = 0
        else:
            amounts[key] = rounded(value * money(quote["rate"])) if quote["rate"] else None
    # Preserve the cent identity for a fully evidenced converted posting.
    if all(amounts[key] is not None for key in ("vat", "city_tax", "other_tax")) and quote["amount"] is not None:
        amounts["net"] = rounded(money(quote["amount"]) - sum(money(amounts[key]) for key in ("vat", "city_tax", "other_tax")))
        if amounts["discount"] is not None and amounts["subtotal"] is not None:
            amounts["subtotal"] = rounded(money(amounts["net"]) + money(amounts["discount"]))
    return {
        **source_columns(row), **quote, **amounts, "source": row.get("report_source"),
        "posting_date": str(row.get("posted_at") or row.get("created_at") or "")[:10] or None,
        "service_date": str(row.get("service_date") or row.get("night_audit_date") or "")[:10] or None,
        "category": values["category"], "department": revenue_department(values["category"]),
        "label": row.get("charge_name") or row.get("description"),
        "action": "Ters hareket" if values["total"] < 0 else "Kayıt",
        "tax_rate": row.get("tax_rate"), "tax_basis": (
            "Dahil" if row.get("tax_inclusive") is True else "Hariç" if row.get("tax_inclusive") is False else None
        ),
        "status": "; ".join(values["issues"]) or ("Vergi dayanağı eksik" if values["tax_unknown"]
            else "Vergi türü ayrımı eksik" if any(values[key] is None for key in ("vat", "city_tax", "other_tax"))
            else "Kur eksik" if quote["amount"] is None else "Kaynakla uyumlu"),
    }


async def tax_detail(database, tenant_id, first, last, native):
    postings = await posted_revenue_rows(tenant_id, first, last, database=database, fallback_currency=native)
    rates = await load_historical_rates(database, tenant_id, first, last, base_currency=native,
        currencies={row.get("currency") for row in postings})
    rows = [_tax_row(row, rates) for row in postings]
    columns = {"net": "Matrah", "vat": "KDV", "city_tax": "Konaklama vergisi", "other_tax": "Diğer vergi", "amount": "Vergi dahil toplam"}
    totals = [{"label": columns[key], "amount": value} for key, value in totals_of(rows, columns).items()]
    issues = ["Eksik kur veya vergi dayanağı bulunan toplamlar boş gösterilir."] if any(
        row["status"] != "Kaynakla uyumlu" for row in rows) else []
    return rows, totals, issues


async def control_exceptions(database, tenant_id, first, last, native):
    postings, payments, voids, cancelled, rate_changes = await asyncio.gather(
        posted_revenue_rows(tenant_id, first, last, database=database, fallback_currency=native),
        payments_for(database, tenant_id, first, last, native),
        asyncio.gather(*[
            database[name].find({
                "tenant_id": tenant_id, "voided": True,
                **report_payment_period_match(str(first), str(last), date_fields=("voided_at",), use_business_date=False),
            }, {"_id": 0}).to_list(None)
            for name in ("folio_charges", "extra_charges", "payments")
        ]),
        database.bookings.find({
            "tenant_id": tenant_id, "status": {"$in": ["cancelled", "canceled"]},
            **report_payment_period_match(str(first), str(last), date_fields=("cancelled_at", "canceled_at"), use_business_date=False),
        }, {"_id": 0, "id": 1, "cancelled_at": 1, "canceled_at": 1, "cancelled_by": 1, "cancellation_reason": 1}).to_list(None),
        database.rate_override_logs.find({"tenant_id": tenant_id, **date_period_match("timestamp", first, last)}, {"_id": 0}).to_list(None),
    )
    rates = await load_historical_rates(database, tenant_id, first, last, base_currency=native,
        currencies={row.get("currency") for row in postings + payments})
    rows = []
    for row in postings:
        breakdown = charge_breakdown(row)
        if row.get("is_complimentary") or breakdown["discount"] or breakdown["total"] < 0:
            action = "İkram" if row.get("is_complimentary") else "Gelir ters hareketi" if breakdown["total"] < 0 else "Satır indirimi"
            rows.append({**_tax_row(row, rates), "action": action,
                "reason": row.get("complimentary_reason") or row.get("reason"), "actor": row.get("posted_by"),
                "approver": row.get("approved_by")})
    for row in payments:
        collection = effective_collection(row)
        adjustment = effective_revenue_adjustment(row)
        if collection >= 0 and not adjustment:
            continue
        value = collection if collection < 0 else -adjustment
        rows.append({**source_columns(row), **money_detail(value, row, rates), "source": "payment",
            "action": "Tahsilat iadesi" if collection < 0 else "Folyo fiyat düzeltmesi",
            "reason": row.get("reason") or row.get("notes"), "actor": row.get("processed_by"), "approver": row.get("approved_by")})
    for name, records in zip(("folio", "extra", "payment"), voids, strict=True):
        for row in records:
            rows.append({**source_columns(row), "day": str(row["voided_at"])[:10], "source": name, "action": "Kayıt iptali",
                "reason": row.get("void_reason"), "actor": row.get("voided_by"), "approver": row.get("approved_by"),
                "original_amount": row.get("total") if row.get("total") is not None else row.get("amount"),
                "original_currency": row.get("currency")})
    rows.extend({
        "day": str(row.get("cancelled_at") or row.get("canceled_at"))[:10], "source_id": row.get("id"),
        "booking_id": row.get("id"), "source": "booking", "action": "Rezervasyon iptali",
        "reason": row.get("cancellation_reason"), "actor": row.get("cancelled_by"),
    } for row in cancelled)
    for change in rate_changes:
        rows.append({**source_columns(change), "day": str(change["timestamp"])[:10], "source": "rate_override_logs",
            "action": "Rezervasyon fiyat değişikliği", "reason": change.get("override_reason"),
            "actor": change.get("user_name") or change.get("user_id"), "approver": change.get("authorized_by"),
            "old_price": change.get("original_rate"), "new_price": change.get("new_rate"),
            "original_currency": change.get("currency"), "status": "Rezervasyon fiyat kaydı"})
    totals = [{"label": action, "count": sum(row["action"] == action for row in rows)}
              for action in sorted({row["action"] for row in rows})]
    return rows, totals, []


async def closing_ledger(database, tenant_id, first, last, native):
    """Reproduce journal positions recorded by the two closing cutoffs."""
    mapping, opening, closing = await asyncio.gather(
        get_operational_mapping(database, tenant_id),
        _completed_audit(database, tenant_id, first - timedelta(days=1)),
        _completed_audit(database, tenant_id, last),
    )
    issues, notes = [], []
    if not opening or not closing:
        return [], [], ["Bu dönem için iki gerçekleşmiş gün sonu kaydı bulunamadı."]
    accounts = {
        mapping["receivable_account_code"]: "Alacak kontrol hesabı",
        mapping.get("security_deposit_account_code"): "İade edilebilir güvence kontrol hesabı",
    }
    accounts.pop(None, None)
    start_cutoff, end_cutoff = timestamp(opening["completed_at"]), timestamp(closing["completed_at"])
    if not start_cutoff or not end_cutoff:
        return [], [], ["Kapanış zaman damgası doğrulanamadı."]
    for summary in (opening, closing):
        if summary.get("gl_bridge_status") not in {"posted", "no_activity"}:
            issues.append("Gün sonu muhasebe aktarımının tamamlandığı doğrulanamadı.")
    rows, by_account = [], defaultdict(lambda: [0, 0, 0])
    end_filter = report_date_filter(end=str(last))
    async for entry in database.gl_journal_entries.find({
        "tenant_id": tenant_id, "status": "posted", "date": end_filter,
        "lines.account_code": {"$in": list(accounts)},
    }, {"_id": 0}):
        booked = str(entry.get("date") or "")[:10]
        created = timestamp(entry.get("created_at"))
        entry_id = entry.get("id")
        opening_bridge = entry_id and entry_id == opening.get("gl_journal_entry_id")
        closing_bridge = entry_id and entry_id == closing.get("gl_journal_entry_id")
        if created and created > end_cutoff and not (opening_bridge or closing_bridge):
            notes.append("Bu döneme sonradan işlenen fişler ilk kapanış bakiyesinden çıkarıldı.")
            continue
        if not created or not verify_journal_entry_hash(entry):
            issues.append("Mührü veya kayıt zamanı doğrulanamayan muhasebe fişi var.")
            continue
        for line in entry["lines"]:
            code = line.get("account_code")
            if code not in accounts:
                continue
            debit, credit = line.get("debit_minor"), line.get("credit_minor")
            if type(debit) is not int or type(credit) is not int:
                issues.append("Kuruş tutarı doğrulanamayan muhasebe fişi var.")
                continue
            value = debit - credit
            if booked < str(first) and (opening_bridge or created <= start_cutoff):
                by_account[code][0] += value
            else:
                by_account[code][1] += debit
                by_account[code][2] += credit
                rows.append({"day": booked, "source_id": entry.get("id"), "account": code, "label": accounts[code],
                    "debit": debit / 100, "credit": credit / 100,
                    "source": entry.get("source"), "source_ref": entry.get("source_ref"),
                    "posting_date": created.date().isoformat(), "late_posting": booked < str(first)})
    totals = []
    for code, label in sorted(accounts.items()):
        before, debit, credit = by_account[code]
        totals.append({"label": f"{code} · {label}", "opening": None if issues else before / 100,
            "debit": None if issues else debit / 100, "credit": None if issues else credit / 100,
            "closing": None if issues else (before + debit - credit) / 100})
    return rows, totals, sorted(set(issues + notes))


async def _completed_audit(database, tenant_id, day: date):
    return await database.night_audit_runs.find_one({
        "tenant_id": tenant_id, "business_date": str(day), "status": "completed",
        "dry_run": {"$ne": True}, "is_dry_run": {"$ne": True}, "completed_at": {"$type": "string", "$ne": ""},
    }, {"_id": 0, "completed_at": 1, "gl_bridge_status": 1, "gl_journal_entry_id": 1}, sort=[("completed_at", 1)])


def timestamp(value):
    try:
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        return stamp.astimezone(UTC) if stamp.tzinfo else stamp.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None
