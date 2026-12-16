"""
Folio Detail Service - Timeline view, running balance, split folio visibility,
tax breakdown per line, city ledger history, invoice association, audit trail,
supervisor override and void reason visibility.
"""

import re
from datetime import date, datetime

from core.database import db
from modules.pms_core.report_money import money
from modules.pms_core.reporting_financials import (
    INSTRUMENT_SETTLEMENT_METHODS,
    NON_CASH_PAYMENT_METHODS,
    effective_collection,
    effective_folio_payment,
    is_valid_payment,
)

_FX_RECEIPT_RE = re.compile(
    r"\[Döviz Çevirici\]\s*[\d.,]+\s+[A-Z]{3}\s*=\s*([\d.,]+)\s+([A-Z]{3}).*?Kur:\s*1\s+[A-Z]{3}\s*=\s*([\d.,]+)",
    re.IGNORECASE,
)
_LEGACY_RECEIPT_ONLY_RE = re.compile(
    r"\[Döviz Çevirici\]\s*([\d.,]+)\s+([A-Z]{2,3})\s+tahsil edildi\.\s*Kur:\s*([\d.,]+)",
    re.IGNORECASE,
)


def _normalize_currency(value, fallback="TRY") -> str:
    code = str(value or fallback).upper()
    return "TRY" if code in {"TL", "TRL"} else code


def _enrich_payment_currency(payment: dict, ledger_currency: str) -> dict:
    enriched = {**payment, "currency": _normalize_currency(payment.get("currency"), ledger_currency)}
    if str(payment.get("payment_method") or payment.get("method") or "").lower() in NON_CASH_PAYMENT_METHODS:
        # A folio offset is not evidence of physically received money.
        return enriched
    if enriched.get("received_currency") and enriched.get("received_amount") is not None:
        enriched["received_currency"] = _normalize_currency(enriched["received_currency"])
        enriched["exchange_rate"] = float(enriched.get("exchange_rate") or 1)
        return enriched
    match = _FX_RECEIPT_RE.search(str(enriched.get("notes") or ""))
    if match:
        try:
            enriched["received_amount"] = float(match.group(1).replace(",", "."))
            enriched["received_currency"] = _normalize_currency(match.group(2))
            enriched["exchange_rate"] = float(match.group(3).replace(",", "."))
            return enriched
        except ValueError:
            pass
    legacy_match = _LEGACY_RECEIPT_ONLY_RE.search(str(enriched.get("notes") or ""))
    if legacy_match:
        try:
            enriched["received_amount"] = float(legacy_match.group(1).replace(",", "."))
            enriched["received_currency"] = _normalize_currency(legacy_match.group(2))
            enriched["exchange_rate"] = float(legacy_match.group(3).replace(",", "."))
            enriched["legacy_received_only"] = True
            return enriched
        except ValueError:
            pass
    enriched["received_amount"] = float(enriched.get("amount") or 0)
    enriched["received_currency"] = enriched["currency"]
    enriched["exchange_rate"] = float(enriched.get("exchange_rate") or 1)
    return enriched


def _ts_sort_key(value) -> str:
    """Type-safe sort key for heterogeneous timestamp values.

    Folio charges/payments may persist date/processed_at/voided_at as BSON
    datetimes, ISO strings, or be missing entirely (especially on folios touched
    by void/split/refund/room-move flows). Python 3 raises TypeError when sorting
    a mix of datetime and str, which previously surfaced as a 500 on
    /folio/detail. Coerce every value to a comparable ISO string so the sort is
    always total and chronologically correct (ISO strings sort lexically).
    """
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


class FolioDetailService:
    """Comprehensive folio detail operations for the Folio Detail View."""

    async def get_folio_detail(self, tenant_id: str, folio_id: str) -> dict:
        """Get complete folio detail with timeline, running balance, split view, tax breakdown."""
        folio_id = str(folio_id).strip()
        if re.fullmatch(r"F-\d{4}-\d{1,12}", folio_id):
            matches = await db.folios.find(
                {"tenant_id": tenant_id, "folio_number": folio_id}, {"_id": 0, "id": 1},
            ).limit(2).to_list(2)
            if len(matches) != 1 or not matches[0].get("id"):
                return {"success": False, "error": "Folio not found or number is ambiguous"}
            # Every downstream ledger lookup and action uses the canonical ID.
            folio_id = matches[0]["id"]
        folio = await db.folios.find_one({"id": folio_id, "tenant_id": tenant_id}, {"_id": 0})
        if not folio:
            return {"success": False, "error": "Folio not found"}

        booking = await db.bookings.find_one(
            {"id": folio.get("booking_id"), "tenant_id": tenant_id},
            {"_id": 0, "currency": 1},
        )

        # Get all charges (including voided for visibility)
        charges = await db.folio_charges.find({"folio_id": folio_id, "tenant_id": tenant_id}, {"_id": 0}).sort("date", 1).to_list(1000)

        # Get all payments (including voided)
        payments = await db.payments.find({"folio_id": folio_id, "tenant_id": tenant_id}, {"_id": 0}).sort("processed_at", 1).to_list(1000)

        ledger_currency = _normalize_currency(
            (booking or {}).get("currency")
            or folio.get("currency")
            or next((charge.get("currency") for charge in charges if charge.get("currency")), None)
        )
        folio = {**folio, "currency": ledger_currency}
        charges = [{**charge, "currency": _normalize_currency(charge.get("currency"), ledger_currency)} for charge in charges]
        payments = [_enrich_payment_currency(payment, ledger_currency) for payment in payments]

        # Build timeline with running balance
        timeline = self._build_timeline(charges, payments)

        # Split folio info
        split_info = await self._get_split_folio_info(tenant_id, folio_id)

        # Tax breakdown per line
        tax_breakdown = self._calculate_line_tax_breakdown(charges)

        # City ledger transfer history
        city_ledger_history = await self._get_city_ledger_history(tenant_id, folio_id)

        # Invoice association
        invoices = await self._get_associated_invoices(tenant_id, folio_id, folio.get("booking_id"))

        # Audit trail. Financial mutations are audited against either the folio
        # itself or a child charge/payment. Include both legacy PMS audit rows
        # and the tamper-evident core chain so the folio view does not hide a
        # successful void/refund merely because its immutable target is the
        # payment row.
        financial_entity_ids = [folio_id]
        financial_entity_ids.extend(c.get("id") for c in charges if c.get("id"))
        financial_entity_ids.extend(p.get("id") for p in payments if p.get("id"))
        audit_filter = {
            "tenant_id": tenant_id,
            "$or": [
                {"entity_id": {"$in": financial_entity_ids}},
                {"metadata.folio_id": folio_id},
                {"after_snapshot.payment_id": {"$in": [p["id"] for p in payments if p.get("id")]}},
            ],
        }
        legacy_audit = await db.pms_audit_trail.find(audit_filter, {"_id": 0}).sort("timestamp", -1).to_list(100)
        chained_audit = await db.audit_logs.find(audit_filter, {"_id": 0}).sort("timestamp", -1).to_list(100)
        audit_trail = self._merge_audit_trails(legacy_audit, chained_audit)

        # Supervisor overrides and void details
        void_details = self._extract_void_details(charges, payments)

        # Summary
        active_charges = [c for c in charges if not c.get("voided")]
        active_payments = [p for p in payments if is_valid_payment(p)]
        total_charges = float(sum((money(c.get("total", c.get("amount", 0)) or 0) for c in active_charges), money(0)))
        total_payments = float(sum((money(effective_folio_payment(p)) for p in payments), money(0)))
        cash_collection_total = float(sum((money(effective_collection(p)) for p in payments), money(0)))
        instrument_total = float(sum((money(effective_folio_payment(p)) for p in payments
            if str(p.get("payment_method") or p.get("method") or "").lower() in INSTRUMENT_SETTLEMENT_METHODS), money(0)))
        balance = float(money(total_charges) - money(total_payments))

        return {
            "success": True,
            "folio": folio,
            "summary": {
                "total_charges": total_charges,
                "total_payments": total_payments,
                "cash_collection_total": cash_collection_total,
                "non_cash_settlement_total": float(money(total_payments) - money(cash_collection_total)),
                "instrument_settlement_total": instrument_total,
                "balance": balance,
                "currency": ledger_currency,
                "charge_count": len(active_charges),
                "payment_count": len(active_payments),
                "voided_charges": len([c for c in charges if c.get("voided")]),
                "voided_payments": len([p for p in payments if p.get("voided")]),
            },
            "timeline": timeline,
            "charges": charges,
            "payments": payments,
            "tax_breakdown": tax_breakdown,
            "split_folio_info": split_info,
            "city_ledger_history": city_ledger_history,
            "invoices": invoices,
            "audit_trail": audit_trail,
            "void_details": void_details,
        }

    @staticmethod
    def _merge_audit_trails(legacy_entries: list[dict], chained_entries: list[dict]) -> list[dict]:
        """Normalize and de-duplicate folio audit records newest-first."""
        merged: dict[tuple, dict] = {}
        for entry in [*legacy_entries, *chained_entries]:
            normalized = {
                **entry,
                "action": entry.get("action") or entry.get("operation_name"),
                "performed_by": entry.get("performed_by") or entry.get("actor_id") or entry.get("user_id"),
                "timestamp": _ts_sort_key(entry.get("timestamp")),
            }
            key = (
                normalized.get("id"),
                normalized.get("action"),
                normalized.get("entity_id") or normalized.get("target_id"),
                normalized.get("timestamp"),
            )
            if normalized["action"] in {"concession_applied", "concession_rejected"}:
                request_id = (entry.get("metadata") or {}).get("request_id")
                if request_id:
                    # Domain and central audit copies describe one concession,
                    # even though one targets the folio and one the reservation.
                    key = ("concession", request_id, normalized["action"])
            merged[key] = normalized
        return sorted(
            merged.values(),
            key=lambda entry: entry.get("timestamp", ""),
            reverse=True,
        )[:100]

    def _build_timeline(self, charges: list[dict], payments: list[dict]) -> list[dict]:
        """Build a chronological timeline of all folio events with running balance."""
        events = []

        for c in charges:
            ts = c.get("date") or c.get("posted_at") or ""
            amount = c.get("total", c.get("amount", 0))
            events.append(
                {
                    "id": c.get("id"),
                    "type": "charge",
                    "timestamp": ts,
                    "description": c.get("description", ""),
                    "category": c.get("charge_category", "other"),
                    "amount": amount,
                    "balance_effect": 0 if c.get("voided") else float(money(amount or 0)),
                    "currency": _normalize_currency(c.get("currency")),
                    "tax_amount": c.get("tax_amount", 0),
                    "voided": c.get("voided", False),
                    "void_reason": c.get("void_reason"),
                    "voided_by": c.get("voided_by"),
                    "department": c.get("department"),
                }
            )

        from modules.pms_core.payment_cashier_snapshot import cash_refundable_minor

        for p in payments:
            refundable_minor = cash_refundable_minor(p)
            ts = p.get("processed_at") or ""
            method = str(p.get("payment_method") or p.get("method") or "cash").strip().lower()
            refund = str(p.get("payment_type") or "").lower() == "refund" or effective_folio_payment(p) < 0
            protected = str(p.get("payment_type") or "").lower() == "deposit" or any(p.get(field) for field in ("deposit_id", "billing_settlement_id", "security_fund_id", "concession_id", "provider_ref", "mice_event_id"))
            events.append(
                {
                    "id": p.get("id"),
                    "type": "refund" if refund else "payment",
                    "timestamp": ts,
                    "description": f"{p.get('method', 'cash').upper()} - {p.get('notes', '')}".strip(" -"),
                    "category": method,
                    "method": method,
                    "payment_type": p.get("payment_type"),
                    "status": p.get("status", "paid"),
                    "balance_effect": -effective_folio_payment(p),
                    "is_non_cash_settlement": method in NON_CASH_PAYMENT_METHODS,
                    "can_void": refundable_minor != 0 and is_valid_payment(p) and effective_folio_payment(p) > 0 and not refund and not protected and method not in NON_CASH_PAYMENT_METHODS,
                    "cash_refundable_minor": refundable_minor,
                    "billing_settlement_id": p.get("billing_settlement_id"),
                    "original_payment_id": p.get("original_payment_id"),
                    "amount": p.get("amount", 0),
                    "currency": _normalize_currency(p.get("currency")),
                    "received_amount": p.get("received_amount"),
                    "received_currency": _normalize_currency(p.get("received_currency"), p.get("currency")),
                    "exchange_rate": p.get("exchange_rate"),
                    "display_amount": p.get("received_amount") if p.get("legacy_received_only") else p.get("amount", 0),
                    "display_currency": p.get("received_currency") if p.get("legacy_received_only") else _normalize_currency(p.get("currency")),
                    "voided": p.get("voided", False),
                    "void_reason": p.get("void_reason"),
                    "voided_by": p.get("voided_by"),
                    "reference": p.get("reference"),
                }
            )

        # Sort by timestamp (type-safe: events may carry datetime or str ts)
        events.sort(key=lambda e: _ts_sort_key(e.get("timestamp")))

        # Calculate running balance
        running = money(0)
        for e in events:
            running += money(e["balance_effect"])
            e["running_balance"] = float(running)

        return events

    async def _get_split_folio_info(self, tenant_id: str, folio_id: str) -> dict:
        """Get split folio operations related to this folio."""
        # Folios split FROM this folio
        split_from = await db.folio_operations.find({"tenant_id": tenant_id, "from_folio_id": folio_id, "operation_type": "split"}, {"_id": 0}).to_list(50)

        # Folios split TO this folio
        split_to = await db.folio_operations.find({"tenant_id": tenant_id, "to_folio_id": folio_id, "operation_type": "split"}, {"_id": 0}).to_list(50)

        # Related folios
        related_folio_ids = set()
        for op in split_from:
            related_folio_ids.add(op.get("to_folio_id"))
        for op in split_to:
            related_folio_ids.add(op.get("from_folio_id"))

        related_folios = []
        for fid in related_folio_ids:
            f = await db.folios.find_one({"id": fid, "tenant_id": tenant_id}, {"_id": 0, "id": 1, "folio_number": 1, "folio_type": 1, "status": 1, "balance": 1})
            if f:
                related_folios.append(f)

        return {
            "has_splits": len(split_from) > 0 or len(split_to) > 0,
            "split_from_operations": split_from,
            "split_to_operations": split_to,
            "related_folios": related_folios,
        }

    def _calculate_line_tax_breakdown(self, charges: list[dict]) -> dict:
        """Calculate line-level tax breakdown."""
        lines = []
        by_rate = {}
        total_net = money(0)
        total_tax = money(0)
        total_gross = money(0)

        for c in charges:
            if c.get("voided"):
                continue
            net = money(c.get("amount"))
            tax = money(c.get("tax_amount"))
            breakdown = c.get("tax_breakdown")
            if isinstance(breakdown, dict) and breakdown:
                # POS/SPA store VAT separately; night audit may store the
                # same components in aggregate tax_amount. Count the sealed
                # components once, never apply today's tax rate to old sales.
                tax = sum((money(value) for value in breakdown.values()), money(0))
            elif c.get("vat_amount") is not None:
                tax += money(c["vat_amount"])
            gross = money(c.get("total", net + tax))
            # Department snapshots use fractional rates or omit them. The
            # effective percentage comes from the recorded net/tax amounts.
            rate = float(round(tax / net * 100, 2)) if net else 0

            lines.append(
                {
                    "charge_id": c.get("id"),
                    "description": c.get("description"),
                    "category": c.get("charge_category"),
                    "net_amount": float(round(net, 2)),
                    "tax_rate": rate,
                    "tax_amount": float(round(tax, 2)),
                    "gross_amount": float(round(gross, 2)),
                    "currency": c.get("currency"),
                }
            )

            rate_key = f"{rate:g}%"
            if rate_key not in by_rate:
                by_rate[rate_key] = {"rate": rate, "net": 0, "tax": 0, "gross": 0, "count": 0}
            by_rate[rate_key]["net"] += net
            by_rate[rate_key]["tax"] += tax
            by_rate[rate_key]["gross"] += gross
            by_rate[rate_key]["count"] += 1

            total_net += net
            total_tax += tax
            total_gross += gross

        # Round summaries
        for k in by_rate:
            for field in ["net", "tax", "gross"]:
                by_rate[k][field] = float(round(by_rate[k][field], 2))

        return {
            "lines": lines,
            "by_tax_rate": by_rate,
            "totals": {
                "net": float(round(total_net, 2)),
                "tax": float(round(total_tax, 2)),
                "gross": float(round(total_gross, 2)),
            },
        }

    async def _get_city_ledger_history(self, tenant_id: str, folio_id: str) -> list[dict]:
        """Get city ledger transfer history for this folio."""
        folio = await db.folios.find_one({"id": folio_id, "tenant_id": tenant_id}, {"_id": 0})
        if not folio:
            return []

        booking_id = folio.get("booking_id")
        transfers = await db.city_ledger_transactions.find({"tenant_id": tenant_id, "booking_id": booking_id}, {"_id": 0}).sort("transaction_date", -1).to_list(50)
        return transfers

    async def _get_associated_invoices(self, tenant_id: str, folio_id: str, booking_id: str = None) -> list[dict]:
        """Get invoices associated with this folio or booking."""
        query = {"tenant_id": tenant_id, "$or": [{"folio_id": folio_id}]}
        if booking_id:
            query["$or"].append({"booking_id": booking_id})

        invoices = await db.invoices.find(query, {"_id": 0}).sort("created_at", -1).to_list(50)
        return invoices

    def _extract_void_details(self, charges: list[dict], payments: list[dict]) -> list[dict]:
        """Extract all void/reversal details with supervisor override visibility."""
        voids = []

        for c in charges:
            if c.get("voided"):
                voids.append(
                    {
                        "type": "charge_void",
                        "item_id": c.get("id"),
                        "description": c.get("description"),
                        "original_amount": c.get("total", c.get("amount", 0)),
                        "void_reason": c.get("void_reason", ""),
                        "voided_by": c.get("voided_by"),
                        "voided_at": c.get("voided_at"),
                        "is_supervisor_override": bool(c.get("supervisor_override")),
                    }
                )

        for p in payments:
            if p.get("voided"):
                voids.append(
                    {
                        "type": "payment_void",
                        "item_id": p.get("id"),
                        "description": f"{p.get('method', '')} payment",
                        "original_amount": p.get("amount", 0),
                        "void_reason": p.get("void_reason", ""),
                        "voided_by": p.get("voided_by"),
                        "voided_at": p.get("voided_at"),
                        "is_supervisor_override": bool(p.get("supervisor_override")),
                    }
                )

        voids.sort(key=lambda v: _ts_sort_key(v.get("voided_at")), reverse=True)
        return voids
