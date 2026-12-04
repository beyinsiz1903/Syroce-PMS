"""Cancel the unused meal of a posted package on the current open business day."""
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException

from core.booking_atomicity import with_resource_locks
from core.booking_payment_state import refresh_booking_payment_state
from core.department_folio import open_posting_day
from core.report_cache import invalidate_financial_report_caches
from domains.spa.package_tax import package_invoice_items
from modules.pms_core.receivable_reporting import folio_snapshots
from shared_kernel.audit_helper import audit_log


async def cancel_dining(db, user, package_id, reason):
    tid = user.tenant_id
    query = {"tenant_id": tid, "id": package_id}
    pkg = await db.spa_dining_package_bookings.find_one(query)
    if not pkg:
        raise HTTPException(404, "Paket rezervasyonu bulunamadı")
    bid = pkg.get("reservation_id")

    async def cancel(session):
        pkg = await db.spa_dining_package_bookings.find_one(query, session=session)
        if not pkg:
            raise HTTPException(404, "Paket rezervasyonu bulunamadı")
        if pkg.get("dining_cancellation"):
            return pkg["dining_cancellation"]
        if not pkg.get("charge_to_room") or not pkg.get("folio_charge_id"):
            raise HTTPException(409, "Oda hesabına işlenmiş paket gerekli")
        charge = await db.folio_charges.find_one({
            "tenant_id": tid, "id": pkg["folio_charge_id"], "booking_id": bid,
            "source_spa_package_id": package_id, "charge_category": "spa_package",
            "voided": {"$ne": True}, "deleted": {"$ne": True},
        }, session=session)
        if not charge or charge.get("is_complimentary") or charge.get("invoice_id"):
            raise HTTPException(409, "Asıl paket tahakkuku iade için uygun değil")
        if await db.invoices.find_one({"tenant_id": tid, "$or": [{"folio_id": charge["folio_id"]},
                {"folio_ids": charge["folio_id"]}, {"booking_id": bid}], "voided": {"$ne": True},
                "status": {"$nin": ["cancelled", "canceled", "void", "voided"]}}, session=session):
            raise HTTPException(409, "Faturalı satış için fatura düzeltmesi gerekli")
        meal = package_invoice_items(charge)[1]
        fid = charge["folio_id"]
        folio_query = {"tenant_id": tid, "id": fid, "booking_id": bid, "status": "open"}
        folio = await db.folios.find_one(folio_query, session=session)
        if not folio or folio.get("invoice_id") or folio.get("currency") != charge["currency"]:
            raise HTTPException(409, "Paketin özgün açık ve faturasız folyosu gerekli")
        scope = {"tenant_id": tid, "package_booking_id": package_id}
        spa = await db.spa_appointments.find_one({**scope, "id": pkg["spa_appointment_id"],
            "status": "completed", "folio_charge_id": charge["id"]}, session=session)
        if not spa:
            raise HTTPException(409, "Spa hizmetinin tamamlandığını doğrulayın")
        dining_query = {**scope, "id": pkg["dining_reservation_id"], "status": "confirmed"}
        now = datetime.now(UTC).isoformat()
        calendar = db.pos_table_reservations
        if not await calendar.find_one({**scope, "id": pkg["dining_reservation_id"]}, {"_id": 1}, session=session):
            calendar = db.table_reservations
        changed = await calendar.update_one(dining_query, {"$set": {
            "status": "cancelled", "updated_at": now, "updated_by": user.id}}, session=session)
        if changed.modified_count != 1:
            raise HTTPException(409, "Yemek rezervasyonu bekleyen durumda değil")
        day = await open_posting_day(db, tid, session)
        cid = str(uuid5(NAMESPACE_URL, f"syroce:spa-dining-credit:{tid}:{package_id}"))
        credit = {"_id": cid, "id": cid, "tenant_id": tid, "booking_id": bid, "folio_id": fid,
            "charge_type": "spa_package_dining_refund", "charge_category": "spa_package_dining_refund",
            "description": f"{pkg['package_name']} · Yemek iptali", "original_charge_id": charge["id"],
            "source_package_booking_id": package_id, "currency": charge["currency"], "quantity": 1,
            "amount": -meal["unit_price"], "subtotal": -meal["unit_price"], "total": -meal["total"],
            "vat_amount": -meal["vat_amount"], "vat_rate": meal["vat_rate"], "tax_amount": 0,
            "tax_breakdown": {"vat": -meal["vat_amount"]}, "posted_at": now, "posted_by": user.id,
            "voided": False, "business_date": day, "reason": reason}
        await db.folio_charges.insert_one(credit, session=session)
        balances = await folio_snapshots(db, tid, [folio], fallback_currency=charge["currency"], session=session)
        balance = balances[fid]["balance_by_currency"].get(charge["currency"], 0)
        await db.folios.update_one(folio_query, {"$set": {"balance": balance}}, session=session)
        await refresh_booking_payment_state(db, tid, bid, session=session, strict=True)
        receipt = {"charge_id": cid, "original_charge_id": charge["id"], "folio_id": fid,
            "gross": meal["total"], "net": meal["unit_price"], "vat": meal["vat_amount"],
            "currency": charge["currency"], "business_date": day, "at": now, "by": user.id, "reason": reason}
        await db.spa_dining_package_bookings.update_one(query, {"$set": {"dining_cancellation": receipt}}, session=session)
        await audit_log(actor_id=user.id, tenant_id=tid, entity_type="reservation", entity_id=bid,
            action="spa_package_dining_cancelled", metadata=receipt, session=session, require_chain=True)
        return receipt

    result = await with_resource_locks(client=db.client, db=db, tenant_id=tid, locks_collection="spa_locks",
        resources=[("package", package_id), ("booking", bid)], callback=cancel)
    invalidate_financial_report_caches(tid)
    return result
