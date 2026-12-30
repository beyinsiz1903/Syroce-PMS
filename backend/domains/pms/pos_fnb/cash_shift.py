"""POS cash belongs to the cashier's own open drawer for that outlet.

The front desk keeps hotel cash in ``cashier_shifts``; restaurants count theirs
in ``pos_shifts`` (one open drawer per outlet and cashier). A cash sale taken
with no open drawer never appears in any count, so it is refused up front.
"""

CASH_SHIFT_REQUIRED = "POS_CASH_SHIFT_REQUIRED"
CASH_SHIFT_MESSAGE = (
    "Bu satış noktasında açık POS vardiyanız yok. Nakit almadan önce vardiyanızı açın; "
    "nakit, ön büro kasasına değil bu vardiyaya yazılır."
)


def takes_cash(payment_method, payment_breakdown, total, *, post_to_folio=False):
    if post_to_folio or total <= 0:
        return False
    if payment_breakdown:
        return any(part["method"] == "cash" for part in payment_breakdown)
    return str(payment_method or "").strip().lower() == "cash"


async def open_cash_shift_id(database, tenant_id, outlet_id, cashier_id):
    shift = await database.pos_shifts.find_one(
        {"tenant_id": tenant_id, "outlet_id": outlet_id, "cashier_id": cashier_id, "status": "open"},
        {"_id": 0, "id": 1},
    )
    return shift["id"] if shift else None
