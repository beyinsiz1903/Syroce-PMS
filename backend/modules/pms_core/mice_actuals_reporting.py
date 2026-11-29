"""Shared read-only event actuals for MICE and the report centre."""

from decimal import Decimal

from modules.pms_core.report_money import money, rounded


async def event_financial_actuals(db, tenant_id, event):
    actuals = event.get("actuals")
    total_cost = rounded(sum((money(rounded(money(line["quantity"]) * money(line["unit_cost"]))) for line in [*((actuals or {}).get("costs") or []), *(event.get("generated_costs") or [])]), Decimal(0)))
    totals = event.get("totals") or {}
    quoted_net = rounded(money(totals.get("grand_total", 0)) - money(totals.get("tax_total", 0)))
    event_id = event["id"]
    posted_net = None
    revenue_source = None
    charges = await db.folio_charges.find({"tenant_id": tenant_id, "mice_event_id": event_id, "voided": {"$ne": True}}, {"_id": 0}).to_list(None)
    if charges and all(row.get("currency") == event.get("currency") for row in charges):
        from modules.pms_core.revenue_report import charge_breakdown
        components = [charge_breakdown({**row, "report_source": "folio"}) for row in charges]
        if all(row["net"] is not None and not row["issues"] for row in components):
            posted_net = rounded(sum((row["net"] for row in components), Decimal(0)))
            revenue_source = "folio_charges"
        else:
            revenue_source = "folio_charges_missing_or_conflicting_tax_evidence"
    if event.get("gl_journal_entry_id"):
        if charges:
            posted_net, revenue_source = None, "duplicate_source_conflict"
        journal = await db.gl_journal_entries.find_one({"tenant_id": tenant_id, "id": event["gl_journal_entry_id"], "source": "mice", "source_ref": event_id, "status": "posted", "reversal_status": {"$ne": "reversed"}}, {"_id": 0})
        if journal and not charges:
            lines = [line for line in journal.get("lines") or [] if line.get("account_code") == "600"]
            if lines and (event.get("currency") == "TRY" or all(line.get("currency") == event.get("currency") and line.get("foreign_amount") is not None for line in lines)):
                posted_net = round(sum((float(line.get("credit", 0)) - float(line.get("debit", 0))) if event.get("currency") == "TRY" else float(line["foreign_amount"]) * (1 if line.get("credit", 0) else -1) for line in lines), 2)
                revenue_source = "gl_journal"
    return {
        "quoted_net_revenue": quoted_net if event.get("totals") else None,
        "actual_cost": total_cost if actuals is not None else None,
        "posted_net_revenue": posted_net,
        "revenue_source": revenue_source,
        "posted_revenue_less_recorded_cost": round(posted_net - total_cost, 2)
        if posted_net is not None and (actuals or {}).get("costs_complete") else None,
        "budget_cost": (actuals or {}).get("budget_cost"),
        "quote_based_contribution": round(quoted_net - total_cost, 2)
        if (actuals or {}).get("costs_complete") else None,
    }
