"""Carry a guest's card and prepayment to a sister hotel without moving cash.

The money stays where it was collected: the collecting hotel keeps the receipt
in its cash reports, and the hotel serving the stay never shows it as its own
collection. Two non-cash folio entries (``chain_transfer``) keep both guest
accounts right: the serving hotel's folio is credited so the guest is not asked
to pay twice, and the collecting hotel's folio is closed against its debt to
the serving hotel.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from core.tenant_db import tenant_context

METHOD = "chain_transfer"
# Identity and contact only. Loyalty, blacklist, notes and consent records are
# the source hotel's own assessment and stay there.
GUEST_FIELDS = (
    "name", "first_name", "last_name", "email", "phone", "id_number", "passport_number", "nationality",
    "address", "id_type", "birth_date", "gender", "birth_place", "document_expiry_date", "document_issue_date",
)


def _payment_id(reference_id: str, side: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"chain-transfer:{reference_id}:{side}"))


async def copy_guest_to_property(db, *, source_tenant_id: str, target_tenant_id: str, guest_id: str | None, fallback: dict) -> str | None:
    """Return the guest's card id in the target hotel, creating it if needed."""
    from modules.pms_core.guest_identity import find_existing_guest_by_identity
    from security.encrypted_lookup import decrypt_guest_doc
    from security.field_encryption import get_field_encryption_service

    source = None
    if guest_id:
        source = await db.guests.find_one({"id": guest_id, "tenant_id": source_tenant_id}, {"_id": 0})
    candidate = decrypt_guest_doc(source) if source else {}
    identity = {key: candidate.get(key) or fallback.get(key) for key in GUEST_FIELDS}
    identity = {key: value for key, value in identity.items() if value not in (None, "")}
    if not identity.get("name"):
        return None
    existing = await find_existing_guest_by_identity(db.guests, target_tenant_id, identity)
    if existing:
        return existing["id"]
    from models.schemas import Guest
    from security.search_normalize import apply_collection_normalized_fields

    guest = Guest(tenant_id=target_tenant_id, **identity).model_dump()
    guest["created_at"] = guest["created_at"].isoformat()
    guest["source"] = "property_transfer"
    stored = get_field_encryption_service().encrypt_document(guest, collection="guests")
    apply_collection_normalized_fields(stored, collection="guests")
    await db.guests.insert_one(stored)
    return guest["id"]


async def _booking_folio(db, tenant_id: str, booking: dict) -> dict:
    folio = await db.folios.find_one(
        {"tenant_id": tenant_id, "booking_id": booking["id"], "status": "open", "folio_type": {"$in": ["guest", None]}}, {"_id": 0})
    if folio:
        return folio
    from core.utils import generate_folio_number

    with tenant_context(tenant_id):
        number = await generate_folio_number(tenant_id)
    folio = {
        "id": str(uuid.uuid4()), "tenant_id": tenant_id, "booking_id": booking["id"], "folio_number": number,
        "folio_type": "guest", "status": "open", "guest_id": booking.get("guest_id"), "balance": 0.0,
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.folios.insert_one({**folio})
    return folio


async def _refresh(db, tenant_id: str, folio_id: str, booking_id: str) -> None:
    from core.booking_payment_state import refresh_booking_payment_state
    from modules.pms_core.folio_hardening_service import FolioHardeningService

    with tenant_context(tenant_id):
        await FolioHardeningService()._recalculate_folio_balance(tenant_id, folio_id)
        await refresh_booking_payment_state(db, tenant_id, booking_id)


async def post_transfer_entry(
    db, *, side: str, tenant_id: str, booking: dict, amount: float, currency: str,
    reference_id: str, reference: str, counterparty: str, actor: str,
) -> dict:
    """Post one side: ``target`` credits the guest, ``source`` closes the credit."""
    from core.business_date_service import stamp_open_business_date
    from modules.pms_core.reporting_financials import stamp_reporting_values

    payment_id = _payment_id(reference_id, side)
    existing = await db.payments.find_one({"id": payment_id, "tenant_id": tenant_id}, {"_id": 0})
    if existing:
        return existing
    folio = await _booking_folio(db, tenant_id, booking)
    signed = round(float(amount), 2) if side == "target" else -round(float(amount), 2)
    payment = {
        "id": payment_id, "tenant_id": tenant_id, "folio_id": folio["id"], "booking_id": booking["id"],
        "amount": signed, "currency": currency, "method": METHOD,
        "payment_type": "prepayment" if side == "target" else "refund", "status": "paid",
        "reference": f"{reference}-{side.upper()}",
        "notes": f"{counterparty} tahsil etti ({reference})" if side == "target" else f"{counterparty} tesisine aktarıldı ({reference})",
        "processed_by": actor, "processed_at": datetime.now(UTC).isoformat(), "voided": False,
        "chain_transfer_reference_id": reference_id,
    }
    await stamp_open_business_date(db, tenant_id, payment)
    stamp_reporting_values(payment)
    await db.payments.insert_one({**payment})
    await _refresh(db, tenant_id, folio["id"], booking["id"])
    return payment


async def void_transfer_entries(db, reference_id: str, *, reason: str, actor: str) -> int:
    """Withdraw both sides when a transfer is undone."""
    voided = 0
    for side in ("target", "source"):
        payment = await db.payments.find_one({"id": _payment_id(reference_id, side), "voided": {"$ne": True}}, {"_id": 0})
        if not payment:
            continue
        now = datetime.now(UTC).isoformat()
        await db.payments.update_one(
            {"id": payment["id"], "tenant_id": payment["tenant_id"]},
            {"$set": {"voided": True, "void_reason": reason, "voided_by": actor, "voided_at": now}},
        )
        await _refresh(db, payment["tenant_id"], payment["folio_id"], payment["booking_id"])
        voided += 1
    return voided
