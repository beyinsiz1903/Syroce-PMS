"""Save a front-desk stay edit, its agreed nightly prices and room inventory together."""

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from core.atomic_booking import _find_overlapping_active_booking, _night_dates
from core.reservation_mutability import reservation_is_historical


def parse_stay_rates(payload, user):
    from routers.reservation_detail import DailyRateUpdate, _enforce_perm, _ensure_hotel_context

    _ensure_hotel_context(user)
    _enforce_perm(user, "override_rate")
    if set(payload) - {"check_in", "check_out", "total_amount", "stay_rates"} or not ({"check_in", "check_out"} & set(payload) and "total_amount" in payload):
        raise HTTPException(422, "Konaklama tarihlerini ve günlük fiyatları birlikte gönderin")
    try:
        total = Decimal(str(payload["total_amount"]))
        if not total.is_finite() or total < 0 or total != total.quantize(Decimal("0.01")):
            raise ValueError("invalid total")
        return DailyRateUpdate(rates=payload["stay_rates"]).model_dump()["rates"]
    except (ValidationError, ValueError, InvalidOperation) as exc:
        raise HTTPException(422, "Günlük fiyat planı geçersiz") from exc


async def _verified_prior_room_comp(db, booking, charge, arrival, session):
    """Verify the exact settled pre-arrival item; never move it to a new night."""
    from routers.reservation_detail import _money_cents, _reservation_calendar_date

    dates = [_reservation_calendar_date(charge[key]) for key in ("date", "business_date", "night_audit_date") if charge.get(key)]
    if not dates or any(day is None or day >= arrival for day in dates):
        return False
    charge_id, folio_id = charge.get("id"), charge.get("folio_id")
    gross = _money_cents(charge.get("total", charge.get("amount", 0)))
    if not charge_id or not folio_id or gross <= 0 or charge.get("invoice_id"):
        return False
    scope = {"tenant_id": booking["tenant_id"], "booking_id": booking["id"], "folio_id": folio_id}
    concessions = await db.billing_concessions.find({
        **scope, "status": "applied", "kind": {"$in": ["room_comp", "selected_services_comp"]},
        "charge_ids": [charge_id], "amount_minor": gross,
    }, session=session).to_list(2)
    if len(concessions) != 1:
        return False
    comp = concessions[0]
    if not comp.get("id") or not comp.get("payment_id"):
        return False
    allocation = comp.get("allocated_charge_minor")
    if allocation is not None and allocation != {charge_id: gross}:
        return False
    currency = charge.get("currency") or booking.get("currency")
    if not currency or currency != comp.get("currency"):
        return False
    payments = await db.payments.find({
        **scope, "charge_ids": [charge_id], "method": "discount", "payment_type": "comp_adjustment",
        "status": "paid", "voided": {"$ne": True},
    }, session=session).to_list(2)
    return (len(payments) == 1 and payments[0].get("id") == comp["payment_id"]
            and payments[0].get("concession_id") == comp["id"] and payments[0].get("currency") == currency
            and _money_cents(payments[0].get("amount", 0)) == gross)


async def update_priced_stay(db, original, changes, entries, actor):
    from routers.reservation_detail import (
        _complete_daily_rates_for_stay,
        _money_cents,
        _reservation_calendar_date,
        _room_charge_rate_mismatches,
        is_base_room_charge,
    )

    tid, bid = original["tenant_id"], original["id"]
    scope = {"tenant_id": tid, "booking_id": bid}
    check_in = str(changes.get("check_in", original["check_in"]))
    check_out = str(changes.get("check_out", original["check_out"]))
    nights = _night_dates(check_in, check_out)
    rates = {r["date"]: _money_cents(r["rate"]) for r in entries}
    if set(rates) != set(nights) or len(rates) != len(entries):
        raise HTTPException(422, "Konaklamanın her gecesi için tek bir fiyat girin")
    if any((value != 0 if original.get("is_complimentary") else value <= 0) for value in rates.values()):
        raise HTTPException(422, "Gecelik tutarı ve ücretsiz konaklama durumunu kontrol edin")
    total = changes.get("total_amount", original.get("total_amount"))
    if sum(rates.values()) != _money_cents(total):
        raise HTTPException(422, "Gecelik fiyatların toplamı konaklama tutarıyla eşleşmiyor")

    async def save(session):
        version_filter = {key: original.get(key) for key in ("_version", "room_id", "status", "check_in", "check_out", "total_amount")}
        booking = await db.bookings.find_one({"tenant_id": tid, "id": bid, **version_filter}, session=session)
        if not booking:
            raise HTTPException(409, "Rezervasyon değişmiş. Güncel kaydı açın")
        settings = await db.tenant_settings.find_one({"tenant_id": tid}, {"business_date": 1}, session=session)
        business_day = str((settings or {}).get("business_date") or "")[:10]
        if not _reservation_calendar_date(business_day) or reservation_is_historical(booking, business_day):
            raise HTTPException(409, "İş günü veya konaklama durumu değişti")
        stored = await db.daily_rates.find(scope, session=session).to_list(None)
        stored_by_day = {}
        for row in stored:
            date = _reservation_calendar_date(row.get("date"))
            if not date or date.isoformat() in stored_by_day:
                raise HTTPException(409, "Mevcut günlük fiyat kayıtlarını mutabık hale getirin")
            stored_by_day[date.isoformat()] = row
        original_rates = {str(row["date"])[:10]: _money_cents(row["rate"]) for row in _complete_daily_rates_for_stay(stored, booking)}
        for day in set(original_rates) | set(rates):
            if day < business_day or (day in original_rates and day in rates):
                if rates.get(day) != original_rates.get(day):
                    raise HTTPException(409, f"{day} için mevcut gecelik fiyat korunmalıdır")

        charges = await db.folio_charges.find({**scope, "voided": {"$ne": True}, "$or": [{"charge_category": "room"}, {"charge_type": "room_charge"}]}, session=session).to_list(None)
        submitted = {day: cents / 100 for day, cents in rates.items()}
        mismatch = "İşlenmiş oda tahakkukları ile konaklama planı uyuşmuyor"
        if _room_charge_rate_mismatches(charges, submitted):
            raise HTTPException(409, mismatch)
        arrival = _reservation_calendar_date(booking["check_in"])
        extension = (booking["status"] == "checked_in" and arrival == _reservation_calendar_date(check_in)
                     and _reservation_calendar_date(check_out) > _reservation_calendar_date(booking["check_out"]))
        for row in charges:
            if is_base_room_charge(row) and str(row.get("date"))[:10] not in rates:
                if not extension or not await _verified_prior_room_comp(db, booking, row, arrival, session):
                    raise HTTPException(409, mismatch)
        folios = await db.folios.find(scope, {"id": 1}, session=session).to_list(None)
        invoice_filter = {"tenant_id": tid, "folio_id": {"$in": [row["id"] for row in folios]}, "status": {"$nin": ["draft", "cancelled", "voided"]}}
        if changes and folios and (await db.invoices.find_one(invoice_filter, session=session) or await db.accounting_invoices.find_one(invoice_filter, session=session)):
            raise HTTPException(409, "Faturalanmış konaklamanın tarih ve tutarı için fatura düzeltmesi gerekir")

        room_id = booking.get("room_id")
        now = datetime.now(UTC).isoformat()
        if room_id:
            overlap = await _find_overlapping_active_booking(tenant_id=tid, room_id=room_id, check_in=check_in, check_out=check_out, exclude_booking_id=bid, session=session)
            if overlap:
                raise HTTPException(409, "Oda seçilen tarihlerde başka bir rezervasyona ayrılmış")
            for day in nights:
                key = {"tenant_id": tid, "room_id": room_id, "night_date": day}
                owner = await db.room_night_locks.find_one(key, {"booking_id": 1}, session=session)
                if owner and owner.get("booking_id") != bid:
                    raise HTTPException(409, f"Oda {day} gecesi için müsait değil")
                if not owner:
                    await db.room_night_locks.insert_one({**key, "booking_id": bid, "lock_type": "booking", "created_at": now}, session=session)
            await db.room_night_locks.delete_many({**scope, "room_id": room_id, "night_date": {"$nin": nights}}, session=session)

        for day, rate in submitted.items():
            saved = stored_by_day.get(day)
            if saved and _money_cents(saved.get("rate")) == rates[day]:
                continue
            await db.daily_rates.update_one(
                {**scope, "date": saved["date"] if saved else day},
                {
                    "$set": {
                        "date": day,
                        "rate": rate,
                        "daily_rate_key": f"{bid}:{day}",
                        "updated_by": actor,
                        "updated_at": now,
                    }
                },
                upsert=True,
                session=session,
            )
        removed_ids = [row["_id"] for day, row in stored_by_day.items() if day not in rates]
        if removed_ids:
            await db.daily_rates.delete_many({**scope, "_id": {"$in": removed_ids}}, session=session)
        update = {"$set": {**changes, "_version": (booking.get("_version") or 0) + 1}}
        result = await db.bookings.update_one({"tenant_id": tid, "id": bid, **version_filter}, update, session=session)
        if result.matched_count != 1:
            raise HTTPException(409, "Rezervasyon aynı anda güncellendi")

    try:
        async with await db.client.start_session() as session:
            await session.with_transaction(save)
    except DuplicateKeyError as exc:
        raise HTTPException(409, "Oda veya günlük fiyat aynı anda değişti. Güncel kaydı açın") from exc
