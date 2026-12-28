"""Gift voucher balance changes that follow a SPA appointment's status."""

from datetime import UTC, datetime

from fastapi import HTTPException

from core.department_folio import money


async def release_for_appointment(db, tenant_id: str, appt: dict, *, session, reason: str) -> None:
    """Give the reserved amount back when the appointment is cancelled or a no-show."""
    used = appt.get("gift_voucher")
    if not used:
        return
    voucher = await db.spa_gift_vouchers.find_one({"tenant_id": tenant_id, "id": used["voucher_id"]}, session=session)
    if not voucher:
        raise HTTPException(409, "Randevudaki hediye çeki kaydı bulunamadı")
    row = next((r for r in voucher.get("redemptions", []) if r["id"] == used["redemption_id"]), None)
    if not row or row.get("status") != "reserved":
        return
    balance = money(voucher["balance"]) + money(row["amount"])
    changed = await db.spa_gift_vouchers.update_one(
        {"tenant_id": tenant_id, "id": voucher["id"], "balance": voucher["balance"], "redemptions.id": row["id"]},
        {"$set": {"balance": str(balance), "redemptions.$.status": "released", "redemptions.$.released_reason": reason,
                  "redemptions.$.released_at": datetime.now(UTC).isoformat()}}, session=session)
    if changed.modified_count != 1:
        raise HTTPException(409, "Hediye çeki eşzamanlı değişti; randevu durumu geri alındı")


async def settle_for_appointment(db, tenant_id: str, appt: dict, charge_id: str, *, session) -> None:
    used = appt.get("gift_voucher")
    if not used:
        return
    changed = await db.spa_gift_vouchers.update_one(
        {"tenant_id": tenant_id, "id": used["voucher_id"], "redemptions": {"$elemMatch": {"id": used["redemption_id"], "status": "reserved"}}},
        {"$set": {"redemptions.$.status": "settled", "redemptions.$.charge_id": charge_id,
                  "redemptions.$.settled_at": datetime.now(UTC).isoformat()}}, session=session)
    if changed.modified_count != 1:
        raise HTTPException(409, "Hediye çeki kullanımı doğrulanamadı; satış kaydı geri alındı")
