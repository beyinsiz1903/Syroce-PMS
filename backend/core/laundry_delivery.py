"""One atomic delivery -> canonical folio charge + legacy ledger projection."""
import uuid
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException

from core.audit_chain import append_audit_log
from core.laundry_money import laundry_currency, laundry_delivery_money
from core.laundry_service_date import validate_laundry_stay_day
from core.laundry_tax import laundry_delivery_tax
from core.tenant_db import tenant_context


async def deliver_laundry(db, tenant_id, order_id, actor):
    async def transaction(session):
        kw = {"session": session}
        settings = await db.tenant_settings.find_one({"tenant_id": tenant_id}, **kw)
        order = next((row for row in (settings or {}).get("laundry_orders", []) if row.get("id") == order_id), None)
        if not order:
            raise HTTPException(404, "Sipariş bulunamadı")
        booking_id, folio_id = order.get("booking_id"), order.get("folio_id")
        booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tenant_id}, **kw)
        folio = await db.folios.find_one({"id": folio_id, "booking_id": booking_id, "tenant_id": tenant_id}, **kw)
        charge_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"syroce:laundry:{tenant_id}:{order_id}"))
        previous = await db.folio_charges.find_one({"id": charge_id, "tenant_id": tenant_id}, **kw)
        if order.get("financial_voided") or previous and previous.get("voided"):
            raise HTTPException(409, "Bu hizmetin ücreti iptal edildi; tekrar teslim mali kaydı oluşturmaz")
        if previous and order.get("folio_charged"):
            return {"id": order_id, "status": "delivered", "folio_charge": {"charged": True, "amount": previous["total"], "entry_id": order.get("folio_entry_id"), "replayed": True, "is_complimentary": bool(previous.get("is_complimentary"))}}
        if not booking or not folio or folio.get("status") != "open" or booking.get("status") not in {"checked_in", "in_house"}:
            raise HTTPException(409, "Teslim için aynı rezervasyona bağlı açık folyo ve içeride misafir gereklidir")
        if order.get("status") not in {"pending", "in_progress", "ready"}:
            raise HTTPException(409, "İptal veya tamamlanmış sipariş tekrar teslim edilemez")
        service = ({"service_date": validate_laundry_stay_day(order["service_date"], booking)}
                   if "service_date" in order else {})
        room = await db.rooms.find_one({"tenant_id": tenant_id, "room_number": order.get("room_number")}, **kw)
        if not room or (booking.get("room_id") and booking["room_id"] != room.get("id")) or (not booking.get("room_id") and booking.get("room_number") != order.get("room_number")):
            raise HTTPException(409, "Sipariş odası ve güncel konaklama eşleşmiyor; kaynak incelemesi gereklidir")
        try:
            amount = Decimal(str(order.get("total")))
            if not amount.is_finite() or amount <= 0 or amount > Decimal("1e9") or amount != amount.quantize(Decimal("0.01")):
                raise ValueError
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(422, "Çamaşırhane tutarı geçersiz") from exc
        if not folio.get("currency"):
            raise HTTPException(409, "Hedef folyo para birimi doğrulanamadı")
        currency = laundry_currency(folio["currency"])
        if currency != laundry_currency(booking.get("currency") or None, currency):
            raise HTTPException(409, "Folyo ve konaklama para birimleri değişmiş; kaynak incelemesi gerekir")
        pricing_order = order
        if not order.get("currency"):
            hotel = await db.hotel_settings.find_one({"tenant_id": tenant_id}, **kw) or {}
            pricing_order = {**order, "currency": laundry_currency(hotel.get("currency") or None)}
        snapshot = laundry_delivery_money(pricing_order, currency)
        tax = laundry_delivery_tax(order, snapshot)
        amount = Decimal(str(snapshot["folio_total"]))
        # A concurrent comp-policy update writes the booking too. Touch it in
        # this transaction so Mongo retries with the new policy rather than
        # committing a stale priced delivery after full comp was applied.
        await db.bookings.update_one({"id": booking_id, "tenant_id": tenant_id},
            {"$inc": {"laundry_post_revision": 1}}, **kw)
        full_comp = bool(booking.get("is_complimentary") and booking.get("complimentary_scope") == "full")
        concession = {"is_complimentary": full_comp}
        if full_comp:
            concession.update(complimentary_scope="full", complimentary_original_amount=float(amount),
                complimentary_original_tax_snapshot=tax)
            amount = Decimal("0")
            tax = {"net_amount": 0.0, "vat_amount": 0.0, "tax_amount": 0.0,
                "tax_inclusive": True, "tax_evidence_status": "verified",
                "tax_snapshot": {"version": 1, "inclusive": True, "status": "verified", "currency": currency,
                    "gross": 0.0, "net": 0.0, "vat": 0.0, "basis": "booking_full_comp"}}
        entered = {key: snapshot[key] for key in ("entered_total", "entered_currency", "exchange_rate")}
        day = (settings or {}).get("business_date")
        if not day:
            raise HTTPException(409, "Açık iş günü doğrulanamadı")
        closed = await db.night_audit_runs.find_one({"tenant_id": tenant_id, "business_date": day, "status": {"$in": ["completed", "completed_with_exceptions"]}}, **kw)
        if closed:
            raise HTTPException(409, "Kapanmış iş gününe çamaşırhane ücreti işlenemez")
        from modules.pms_core.automatic_folio_routing import route_new_charge

        routing = {"folio_id": folio_id, "booking_id": booking_id, "currency": currency,
            "charge_category": "laundry", "business_date": day, "total": float(amount)}
        folio = await route_new_charge(db, tenant_id, routing, session=session) or folio
        folio_id = folio["id"]
        # Serialize sequence allocation for two different deliveries on one folio.
        await db.folios.update_one({"id": folio_id, "tenant_id": tenant_id}, {"$inc": {"laundry_post_revision": 1}}, **kw)
        key = f"laundry:{order_id}"
        ledger = await db.folio_ledger.find_one({"tenant_id": tenant_id, "folio_id": folio_id, "idempotency_key": key}, **kw)
        now = datetime.now(UTC).isoformat()
        description = "Çamaşırhane - Oda " + str(order.get("room_number") or "-") + " (" + ", ".join(f"{i.get('name', '?')} x{i.get('quantity', 1)}" for i in order.get("items", [])) + ")"
        if ledger:
            if service and ledger.get("service_date") != service["service_date"]:
                raise HTTPException(409, "Önceki çamaşırhane hizmet günü kaynakla uyuşmuyor")
            if ledger.get("business_date") != day or ledger.get("currency") != currency or ledger.get("is_voided") or Decimal(str(ledger.get("amount"))) != amount:
                raise HTTPException(409, "Önceki çamaşırhane mali kaydı güncel siparişle uyuşmuyor; kaynak incelemesi gereklidir")
        else:
            last = await db.folio_ledger.find_one({"tenant_id": tenant_id, "folio_id": folio_id}, sort=[("sequence_number", -1)], **kw)
            ledger = {"id": str(uuid.uuid4()), "tenant_id": tenant_id, "folio_id": folio_id, "booking_id": booking_id,
                "sequence_number": (last or {}).get("sequence_number", 0) + 1, "entry_type": "charge", "amount": float(amount),
                "currency": currency, "description": description, "charge_code": "LAUNDRY", **tax, **concession,
                "idempotency_key": key, "posted_at": now, "posted_by": actor.email, "business_date": day, "is_voided": False,
                "metadata": {"laundry_order_id": order_id, **entered}, **service}
            await db.folio_ledger.insert_one({**ledger}, **kw)
        charge = {"id": charge_id, "tenant_id": tenant_id, "folio_id": folio_id, "booking_id": booking_id,
            "source_ledger_entry_id": ledger["id"], "source_laundry_order_id": order_id,
            "description": ledger["description"], "charge_type": "laundry", "charge_category": "laundry",
            "quantity": 1, "amount": ledger.get("net_amount") if ledger.get("net_amount") is not None else float(amount), "unit_price": float(amount), "total": float(amount),
            "currency": currency, **concession, **{key: ledger[key] for key in ("tax_amount", "vat_amount", "net_amount", "tax_inclusive", "tax_evidence_status", "tax_snapshot") if key in ledger},
            "business_date": day, "posted_at": ledger["posted_at"], "posted_by": ledger["posted_by"], "voided": False}
        charge.update({key: value for key, value in routing.items() if key.startswith("routing_")})
        charge.update(entered)
        charge.update(service)
        await db.folio_charges.update_one({"id": charge_id, "tenant_id": tenant_id}, {"$setOnInsert": charge}, upsert=True, **kw)
        await db.tenant_settings.update_one({"tenant_id": tenant_id, "laundry_orders.id": order_id}, {"$set": {
            "laundry_orders.$.status": "delivered", "laundry_orders.$.folio_charged": True,
            "laundry_orders.$.folio_entry_id": ledger["id"], "laundry_orders.$.folio_charge_id": charge_id,
            "laundry_orders.$.folio_financial_total": float(amount),
            **{f"laundry_orders.$.{key}": value for key, value in concession.items()},
            "laundry_orders.$.updated_at": now}}, **kw)
        if charge.get("routing_rule_id") or full_comp:
            from core.booking_payment_state import refresh_booking_payment_state
            from modules.pms_core.receivable_reporting import folio_snapshots

            snap = (await folio_snapshots(db, tenant_id, [folio], fallback_currency=currency,
                include_booking_extras=True, session=session))[folio_id]
            await db.folios.update_one({"tenant_id": tenant_id, "id": folio_id},
                {"$set": {"balance": snap["balance_by_currency"].get(currency, 0)}}, **kw)
            await refresh_booking_payment_state(db, tenant_id, booking_id, session=session, strict=True)
        if not previous:
            await append_audit_log(db, {"id": str(uuid.uuid4()), "tenant_id": tenant_id, "user_id": actor.id,
                "action": "laundry_delivered", "entity_type": "laundry_order", "entity_id": order_id,
                "timestamp": now, "metadata": {"folio_id": folio_id, "charge_id": charge_id, "amount": float(amount), "currency": currency, **concession, **entered}}, session=session, require_chain=True)
        return {"id": order_id, "status": "delivered", "folio_charge": {"charged": True, "amount": float(amount), "entry_id": ledger["id"], "replayed": False, "is_complimentary": full_comp}}

    with tenant_context(tenant_id):
        async with await db.client.start_session() as session:
            result = await session.with_transaction(transaction)
    return result
