"""Verify the individual payers attached to a group member's reservation."""
from modules.pms_core.receivable_reporting import folio_snapshots
from modules.pms_core.report_money import currency_code


async def unsettled_group_windows(database, tenant_id, booking, session):
    scope = {"tenant_id": tenant_id, "booking_id": booking["id"]}
    folios = await database.folios.find({**scope, "status": "open"}, {"_id": 0}, session=session).to_list(None)
    snapshots = await folio_snapshots(
        database, tenant_id, folios, fallback_currency=currency_code(booking.get("currency")),
        session=session, include_booking_extras=True,
    )
    issues = []
    for folio_id, snap in snapshots.items():
        folio = snap["folio"]
        for currency, balance in snap["balance_by_currency"].items():
            if abs(balance) >= 0.01:
                issues.append({
                    "folio_id": folio_id, "folio_number": folio.get("folio_number"),
                    "payor_type": folio.get("payor_type") or folio.get("folio_type"),
                    "currency": currency, "balance": balance,
                })
    return issues
