"""Shared restaurant reservation calendar for the POS and spa reception."""

import logging
import uuid
from datetime import UTC, date, datetime, time, timedelta

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core.booking_atomicity import with_resource_locks
from core.mice_integrity import local_instant
from core.scheduled_guest_services import timezone_for
from domains.pms.pos_extensions._idem import ensure_compound_unique
from security.encrypted_lookup import decrypt_booking_doc

logger = logging.getLogger(__name__)


async def ensure_calendar(db):
    await ensure_compound_unique(
        db.pos_table_reservations,
        [("tenant_id", 1), ("outlet_id", 1), ("table_id", 1), ("res_date", 1), ("res_time", 1)],
        partial_filter={"status": {"$in": ["confirmed", "seated"]}},
        name="pos_table_active_slot",
    )
    await db.spa_locks.create_index([("tenant_id", 1), ("kind", 1), ("resource_id", 1)], unique=True, name="uniq_spa_lock")


def legacy_restaurant_row(row, zone):
    """Translate the old package calendar into the POS display and service window."""
    start = local_instant(row["reservation_time"], str(zone)).astimezone(zone)
    return {**row, "source": "spa_package", "res_date": start.date().isoformat(), "res_time": start.strftime("%H:%M"),
            "pax": row.get("party_size", 2), "starts_at": start.isoformat()}


async def list_reservations(db, tenant_id, outlet_id=None, res_date=None):
    query = {"tenant_id": tenant_id}
    if outlet_id:
        query["outlet_id"] = outlet_id
    legacy_query = dict(query)
    if res_date:
        try:
            day = date.fromisoformat(res_date)
        except ValueError:
            raise HTTPException(422, "Geçersiz restoran rezervasyon tarihi.") from None
        query["res_date"] = day.isoformat()
        # Historic ISO timestamps use both local offsets and UTC.
        legacy_query["reservation_time"] = {"$gte": (day - timedelta(days=1)).isoformat(),
                                             "$lt": (day + timedelta(days=2)).isoformat()}
    rows = await db.pos_table_reservations.find(query, {"_id": 0}).sort([("res_date", 1), ("res_time", 1)]).to_list(100)
    zone = await timezone_for(db, tenant_id)
    legacy_count = 0
    async for old in db.table_reservations.find(legacy_query, {"_id": 0}).sort("reservation_time", 1):
        try:
            item = legacy_restaurant_row(old, zone)
        except (TypeError, ValueError, KeyError, AttributeError):
            logger.warning("Restaurant reservation without a readable service time")
            continue
        if not res_date or item["res_date"] == res_date:
            rows.append(item)
            legacy_count += 1
            if legacy_count == 100:
                break
    return sorted(rows, key=lambda row: (row.get("res_date", ""), row.get("res_time", "")))[:100]


async def reserve_table(db, tenant_id, row, zone, session):
    """Check a two-hour meal against both calendars while holding the table lock."""
    instant = row.get("starts_at") or f"{row['res_date']}T{row['res_time']}"
    try:
        start = local_instant(instant, str(zone)).astimezone(UTC)
    except (TypeError, ValueError):
        raise HTTPException(422, "Geçerli ve açık bir tesis saati seçin.") from None
    end = start + timedelta(minutes=row.get("duration_minutes", 120))
    active = {"tenant_id": tenant_id, "outlet_id": row["outlet_id"], "status": {"$in": ["confirmed", "seated"]}}
    lower_day = (start.astimezone(zone).date() - timedelta(days=1)).isoformat()
    upper_day = end.astimezone(zone).date().isoformat()
    current = {**active, "table_id": row["table_id"], "res_date": {"$gte": lower_day, "$lte": upper_day}}
    if row.get("source") != "spa_package":
        # Ordinary POS bookings retain their existing same-slot rule.
        current["source"] = "spa_package"
    async for other in db.pos_table_reservations.find(current, session=session):
        when = other.get("starts_at") or f"{other['res_date']}T{other['res_time']}"
        try:
            other_start = local_instant(when, str(zone)).astimezone(UTC)
        except (TypeError, ValueError):
            raise HTTPException(409, "Masanın mevcut rezervasyon saati doğrulanamadı.") from None
        if other_start < end and start < other_start + timedelta(minutes=other.get("duration_minutes", 120)):
            raise HTTPException(409, "Restoran Masa Çakışması: Seçilen saat aralığı dolu.")
    legacy = {**active, "table_number": row["table_number"],
              "reservation_time": {"$gte": lower_day, "$lt": (end.astimezone(zone).date() + timedelta(days=2)).isoformat()}}
    async for old in db.table_reservations.find(legacy, session=session):
        try:
            other_start = local_instant(old["reservation_time"], str(zone)).astimezone(UTC)
        except (TypeError, ValueError):
            raise HTTPException(409, "Masanın önceki rezervasyon saati doğrulanamadı.") from None
        if other_start < end and start < other_start + timedelta(hours=2):
            raise HTTPException(409, "Restoran Masa Çakışması: Seçilen saat aralığı dolu.")
    try:
        await db.pos_table_reservations.insert_one(dict(row), session=session)
    except DuplicateKeyError:
        raise HTTPException(409, "Masa bu saatte zaten rezerve.") from None
    return row


def eligible_stay_query(tenant_id, outlet, day):
    query = {"tenant_id": tenant_id, "status": {"$in": ["confirmed", "guaranteed", "checked_in", "in_house"]},
             "check_in": {"$lte": f"{day}T23:59:59"}, "check_out": {"$gte": day}}
    if outlet.get("property_id"):
        query["property_id"] = outlet["property_id"]
    return query


async def create(db, tenant_id, actor_id, *, outlet_id, table_id, guest_name, pax, res_date, res_time, notes=None, stay_id=None):
    try:
        day = date.fromisoformat(res_date).isoformat()
        hour = time.fromisoformat(res_time).strftime("%H:%M")
        if (not stay_id and not guest_name.strip()) or not 1 <= pax <= 1000:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, "Geçerli isim, tarih, saat ve kişi sayısı girin.") from None
    table = await db.table_layouts.find_one({"tenant_id": tenant_id, "outlet_id": outlet_id, "id": table_id})
    outlet = await db.pos_outlets.find_one({"tenant_id": tenant_id, "id": outlet_id, "status": {"$ne": "deleted"}})
    if not table or not outlet:
        raise HTTPException(404, "Bu satış noktasına ait masa bulunamadı.")
    await ensure_calendar(db)
    zone = await timezone_for(db, tenant_id)
    row = {
        "id": str(uuid.uuid4()), "tenant_id": tenant_id, "outlet_id": outlet_id, "table_id": table_id,
        "table_number": str(table["table_number"]), "guest_name": guest_name.strip(), "pax": pax,
        "res_date": day, "res_time": hour, "notes": notes, "status": "confirmed",
        "created_at": datetime.now(UTC).isoformat(), "created_by": actor_id,
    }

    async def reserve(session):
        if stay_id:
            stay = await db.bookings.find_one(
                {**eligible_stay_query(tenant_id, outlet, day), "id": stay_id},
                {"guest_name": 1}, session=session,
            )
            stay = decrypt_booking_doc(stay)
            if not stay or not stay.get("guest_name"):
                raise HTTPException(409, "Bu tarihte satış noktasına uygun konaklama rezervasyonu bulunamadı.")
            row.update(reservation_id=stay_id, guest_name=stay["guest_name"])
        return await reserve_table(db, tenant_id, row, zone, session)

    resources = [("table", f"{outlet_id}:{row['table_number']}")]
    if stay_id:
        resources.append(("booking", stay_id))
    return await with_resource_locks(
        client=db.client, db=db, tenant_id=tenant_id, locks_collection="spa_locks",
        resources=resources, callback=reserve,
    )
