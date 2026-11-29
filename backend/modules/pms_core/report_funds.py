"""Reservation advances and refundable security are independent source streams."""

from modules.pms_core.property_reporting_currency import PropertyAccumulator, source_day
from modules.pms_core.report_money import currency_code, money, rounded
from modules.pms_core.reporting_financials import deduplicate_report_payments, effective_collection

ADVANCE_TYPES = {"prepayment", "deposit"}


def advance_receipts(payments):
    """Recognize an advance only where the receipt itself says it is one."""
    return [
        row for row in deduplicate_report_payments(payments)
        if (str(row.get("payment_type") or "").lower() in ADVANCE_TYPES or row.get("deposit_id"))
        and effective_collection(row) > 0
        and not row.get("mice_event_id")
        and (row.get("booking_id") or row.get("deposit_id"))
    ]


def advance_received_in_property_currency(payments, rates):
    accumulator = PropertyAccumulator(rates)
    for row in advance_receipts(payments):
        accumulator.add("advance_received", effective_collection(row), row)
    return accumulator.total("advance_received")


def money_detail(amount, row, rates):
    """Attach the conversion to the individual source shown in the report."""
    code = currency_code(row.get("currency"), "")
    day = source_day(row)
    quote = rates.quote(code, day, row) if amount is not None else None
    return {
        "amount": rounded(money(amount) * quote[0]) if quote is not None else (0 if amount == 0 else None),
        "original_amount": amount,
        "original_currency": code or None,
        "rate": str(quote[0]) if quote else None,
        "rate_date": quote[1].get("date") if quote else None,
        "rate_source": quote[1].get("kind") if quote else None,
        "rate_evidence": quote[1].get("id") if quote else None,
    }
