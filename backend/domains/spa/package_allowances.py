"""Track included services, shared beneficiaries and approved excess use."""
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.booking_atomicity import with_resource_locks
from core.business_date_service import ensure_business_date_initialized
from core.department_folio import post_source_charge
from core.integrations.inclusive_vat import inclusive_line

LIVE_RESERVATIONS = {"confirmed", "guaranteed", "checked_in", "in_house"}
SERVICE_DONE = {"completed", "done", "served"}
SERVICE_APPROVABLE = {"scheduled", "confirmed", "in_progress", "seated"}
KINDS = ("spa", "dining")


class ShareAllowance(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reservation_id: str = Field(min_length=1, max_length=128)


class ApplyAllowance(ShareAllowance):
    service: Literal["spa", "dining"]
    source_id: str = Field(min_length=1, max_length=128)
    expected_extra: Decimal = Field(ge=0, le=100000000, decimal_places=2)
    folio_id: str | None = Field(default=None, max_length=128)


async def package_record(db, tenant, package_id, session=None):
    doc = await db.spa_dining_package_bookings.find_one(
        {"tenant_id": tenant, "id": package_id}, {"_id": 0}, session=session,
    )
    if not doc:
        raise HTTPException(404, "Paket satışı bulunamadı")
    return doc


async def reservation(db, tenant, booking_id, session=None):
    doc = await db.bookings.find_one({"tenant_id": tenant, "id": booking_id}, {"_id": 0}, session=session)
    if not doc:
        raise HTTPException(404, "Rezervasyon bulunamadı")
    return doc


def parent_window(booking, day):
    return ((booking.get("check_in") or "")[:10] <= day <= (booking.get("check_out") or "")[:10]
            and booking.get("status") in LIVE_RESERVATIONS)


async def candidates(db, tenant, beneficiary_ids, session=None):
    from core.scheduled_guest_services import timezone_for

    result = []
    zone = await timezone_for(db, tenant)
    for service, collection in (("spa", db.spa_appointments), ("dining", db.pos_table_reservations)):
        async for row in collection.find(
            {"tenant_id": tenant, "status": {"$in": list(SERVICE_APPROVABLE)}, "$or": [
                {"reservation_id": {"$in": beneficiary_ids}}, {"booking_id": {"$in": beneficiary_ids}},
            ]}, {"_id": 0}, session=session,
        ).sort("created_at", -1).limit(100):
            bid = row.get("reservation_id") or row.get("booking_id")
            if bid in beneficiary_ids and not row.get("package_booking_id"):
                day = row.get("res_date") or ""
                if not day and row.get("starts_at"):
                    try:
                        instant = datetime.fromisoformat(str(row["starts_at"]))
                        day = (instant.astimezone(zone) if instant.tzinfo else instant).date().isoformat()
                    except ValueError:
                        continue
                result.append({"service": service, "source_id": row["id"], "reservation_id": bid,
                               "label": row.get("service_name") or row.get("table_number") or row["id"],
                               "date": day})
    return result


async def allowance_view(db, tenant, record, business_date, session=None, *, include_services=False):
    package_id = record["id"]
    owner_id = record.get("reservation_id")
    owner = await db.bookings.find_one({"tenant_id": tenant, "id": owner_id}, session=session) if owner_id else None
    beneficiary_ids = [bid for bid in dict.fromkeys([owner_id, *record.get("allowance_beneficiaries", [])]) if bid]
    events = await db.spa_package_usage.find({"tenant_id": tenant, "package_booking_id": package_id}, {"_id": 0},
                                              session=session).to_list(None)
    spa = await db.spa_appointments.find_one({"tenant_id": tenant, "id": record.get("spa_appointment_id")}, {"status": 1}, session=session)
    dining = await db.pos_table_reservations.find_one({"tenant_id": tenant, "id": record.get("dining_reservation_id")}, {"status": 1}, session=session)
    if not dining:
        dining = await db.table_reservations.find_one({"tenant_id": tenant, "id": record.get("dining_reservation_id")}, {"status": 1}, session=session)
    can_use = bool(owner and parent_window(owner, business_date) and record.get("status") not in {"cancelled", "refunded"})
    rows = []
    for kind, original, collection in zip(KINDS, (spa, dining), (db.spa_appointments, db.pos_table_reservations), strict=True):
        holds = [event["source_id"] for event in events if event["service"] == kind and event["included"]]
        attached = await collection.find({"tenant_id": tenant, "id": {"$in": holds}}, {"status": 1},
                                         session=session).to_list(None) if holds else []
        statuses = {(original or {}).get("status"), *(item.get("status") for item in attached)}
        used = int(bool(statuses & SERVICE_DONE))
        booked = bool(statuses & SERVICE_APPROVABLE) and not used
        cancelled = (record.get("status") in {"cancelled", "refunded"}
                     or kind == "dining" and bool(record.get("dining_cancellation")))
        total = int(not cancelled or used)
        rows.append({"service": kind, "included": total, "used": used, "unused": max(0, total - used - int(booked)),
                     "booked": booked,
                     "overage": sum(1 for event in events if event["service"] == kind and not event["included"]),
                     "state": "cancelled" if cancelled else "used" if used else "reserved" if booked else "available" if can_use else "unused"})
    tariff = record.get("package_tax") or {}
    rates = {line["department"]: line["gross"] for line in tariff.get("lines", [])
             if line.get("department") in KINDS and "gross" in line}
    result = {"package_id": package_id, "rights": rows, "can_use": can_use,
              "owner_reservation_id": owner_id, "beneficiary_ids": beneficiary_ids,
              "currency": record.get("currency"), "unit_overage_rates": rates, "usage": events}
    if include_services:
        excluded = {record.get("spa_appointment_id"), record.get("dining_reservation_id"), *(event["source_id"] for event in events)}
        result["services"] = [service for service in await candidates(db, tenant, beneficiary_ids, session)
                              if service["source_id"] not in excluded] if can_use else []
    return result


async def share_allowance(db, tenant, package_id, actor, body):
    current_day = (await ensure_business_date_initialized(db, tenant))["business_date"]

    async def commit(session):
        record = await package_record(db, tenant, package_id, session)
        snapshot = await allowance_view(db, tenant, record, current_day, session)
        if not snapshot["can_use"]:
            raise HTTPException(409, "Paylaşım için geçerli konaklamaya bağlı açık paket gerekli")
        owner = await reservation(db, tenant, record["reservation_id"], session)
        target = await reservation(db, tenant, body.reservation_id, session)
        if owner.get("property_id") != target.get("property_id") or not parent_window(target, current_day):
            raise HTTPException(409, "Yalnız aynı tesisteki geçerli rezervasyonlarla paylaşılabilir")
        if target["id"] not in snapshot["beneficiary_ids"]:
            if len(snapshot["beneficiary_ids"]) >= 12:
                raise HTTPException(409, "Bu paketin paylaşım sınırı doldu")
            await db.spa_dining_package_bookings.update_one(
                {"tenant_id": tenant, "id": package_id},
                {"$addToSet": {"allowance_beneficiaries": target["id"]},
                 "$push": {"allowance_shares": {"reservation_id": target["id"], "actor_id": actor, "date": current_day}}},
                session=session,
            )
        return {"success": True}

    return await with_resource_locks(client=db.client, db=db, tenant_id=tenant, locks_collection="spa_locks",
                                     resources=[("package", package_id)], callback=commit)


async def apply_allowance(db, tenant, package_id, actor, body):
    await ensure_business_date_initialized(db, tenant)

    async def commit(session):
        key = f"{tenant}:{body.service}:{body.source_id}"
        prior = await db.spa_package_usage.find_one({"tenant_id": tenant, "_id": key}, {"_id": 0}, session=session)
        if prior:
            if prior["package_booking_id"] != package_id or prior["reservation_id"] != body.reservation_id:
                raise HTTPException(409, "Hizmet daha önce başka bir paket hesabında işlendi")
            return {**prior, "replayed": True}
        day = (await db.tenant_settings.find_one({"tenant_id": tenant}, {"business_date": 1}, session=session))["business_date"]
        # Validate the same workday during the final commit, including covered uses.
        await db.tenant_settings.update_one({"tenant_id": tenant, "business_date": day},
                                           {"$inc": {"package_allowance_revision": 1}}, session=session)
        record = await package_record(db, tenant, package_id, session)
        snapshot = await allowance_view(db, tenant, record, day, session)
        if not snapshot["can_use"] or body.reservation_id not in snapshot["beneficiary_ids"]:
            raise HTTPException(409, "Paket bu rezervasyona açık değil")
        target = await reservation(db, tenant, body.reservation_id, session)
        owner = await reservation(db, tenant, record["reservation_id"], session)
        if not parent_window(target, day) or target.get("property_id") != owner.get("property_id"):
            raise HTTPException(409, "Rezervasyon kullanım için etkin değil")
        if body.source_id in {record.get("spa_appointment_id"), record.get("dining_reservation_id")}:
            raise HTTPException(409, "Paketin asıl hizmeti kendi kaydından otomatik izlenir")
        available = await candidates(db, tenant, [body.reservation_id], session)
        source = next((row for row in available if row["service"] == body.service and row["source_id"] == body.source_id), None)
        if not source:
            raise HTTPException(404, "Açık hizmet seçili rezervasyonda bulunamadı")
        if not source["date"] or not all(parent_window(booking, source["date"]) for booking in (owner, target)):
            raise HTTPException(409, "Hizmet tarihi her iki rezervasyonun konaklama aralığında olmalıdır")
        collection = db.spa_appointments if body.service == "spa" else db.pos_table_reservations
        service_doc = await collection.find_one({"tenant_id": tenant, "id": body.source_id}, session=session)
        if not service_doc or any(service_doc.get(field) for field in (
            "folio_charge_id", "external_charge_id", "package_folio_charge_id", "package_allowance_use_id",
        )):
            raise HTTPException(409, "Bu hizmetin mevcut mali kaydı veya paket bağlantısı var")
        right = next(row for row in snapshot["rights"] if row["service"] == body.service)
        if right["state"] == "cancelled":
            raise HTTPException(409, "İptal edilmiş paket hakkı kullanılamaz")
        included = right["unused"] > 0 and not right["booked"]
        fee = Decimal(0)
        charge_id = None
        if not included:
            line = next((row for row in (record.get("package_tax") or {}).get("lines", []) if row["department"] == body.service), None)
            if not line:
                raise HTTPException(409, "Hak aşımı için paket satışında onaylı hizmet tarifesi bulunamadı")
            fee = Decimal(str(line["gross"]))
        if fee != body.expected_extra:
            raise HTTPException(409, "Hak veya ek ücret değişti. Tutarı yeniden kontrol edin.")
        booked_amount = 0.0
        if fee:
            if not body.folio_id:
                raise HTTPException(422, "Paket aşımı için açık bir folyo seçin")
            tax = inclusive_line(body.service, fee, line["vat_rate"])["vat"]
            posted = await post_source_charge(db, tenant, {
                "kind": "spa_allowance_overage", "id": key, "booking_id": body.reservation_id,
                "description": f"{record['package_name']} · Paket hakkı aşımı",
                "category": "spa" if body.service == "spa" else "food", "gross": float(fee),
                "currency": record["currency"], "tax": tax, "folio_id": body.folio_id,
                "service_date": source["date"],
            }, actor, session=session)
            charge_id = posted["charge"]["id"]
            booked_amount = posted["charge"]["total"]
        event = {"tenant_id": tenant, "package_booking_id": package_id, "reservation_id": body.reservation_id,
                 "service": body.service, "source_id": body.source_id, "included": included,
                 "quoted_extra": float(fee), "extra_amount": booked_amount,
                 "folio_charge_id": charge_id, "business_date": day, "created_by": actor, "created_at": datetime.now(UTC).isoformat()}
        saved = await collection.update_one({"tenant_id": tenant, "id": body.source_id, "status": service_doc["status"],
                                              "package_allowance_use_id": None},
                                             {"$set": {"package_allowance_use_id": key, "package_allowance_charge_id": charge_id}},
                                             session=session)
        if saved.modified_count != 1:
            raise HTTPException(409, "Hizmet eşzamanlı değişti. Paket işlemi geri alındı.")
        await db.spa_package_usage.insert_one({"_id": key, **event}, session=session)
        return {**event, "replayed": False}

    result = await with_resource_locks(client=db.client, db=db, tenant_id=tenant, locks_collection="spa_locks",
                                       resources=[("package", package_id),
                                                  ("appointment" if body.service == "spa" else "allowance_service", body.source_id),
                                                  ("booking", body.reservation_id)], callback=commit)
    if result.get("folio_charge_id") and not result["replayed"]:
        from core.report_cache import invalidate_financial_report_caches

        invalidate_financial_report_caches(tenant)
    return result
