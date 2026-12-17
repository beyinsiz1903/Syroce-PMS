"""Persist report evidence only during the ordinary business-date close."""

import asyncio
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

from core.tenant_currency import get_tenant_currency
from modules.pms_core.cari_receivable_reporting import load_account_positions
from modules.pms_core.frontdesk_forecast_source import load_frontdesk_forecast
from modules.pms_core.property_financial_summary import folio_carrying_values
from modules.pms_core.property_position_values import property_position_value
from modules.pms_core.property_reporting_currency import load_historical_rates, source_day
from modules.pms_core.receivable_reporting import folio_snapshots
from modules.pms_core.report_funds import money_detail
from modules.pms_core.report_money import money, rounded
from modules.pms_core.stay_night_metrics import as_date


async def subledger_positions(database, tenant_id, day, currency):
    folios, deposits, security, (receivables, invalid, _) = await asyncio.gather(
        database.folios.find({"tenant_id": tenant_id, "status": "open"}, {"_id": 0}).to_list(None),
        database.deposits.find({"tenant_id": tenant_id, "voided": {"$ne": True}, "deleted": {"$ne": True},
            "status": {"$nin": ["applied", "refunded", "void", "voided", "cancelled", "canceled", "failed", "pending", "processing"]}},
            {"_id": 0}).to_list(None),
        database.security_funds.find({"tenant_id": tenant_id, "status": "held", "voided": {"$ne": True},
            "deleted": {"$ne": True}}, {"_id": 0}).to_list(None),
        load_account_positions(database, tenant_id, fallback_currency=currency, today=day),
    )
    snapshots = await folio_snapshots(database, tenant_id, folios, fallback_currency=currency, include_booking_extras=True)
    sources = deposits + security
    source_days = [
        source_day({"business_date": snap["folio"].get("opening_balance_date")})
        for snap in snapshots.values()
    ]
    for snap in snapshots.values():
        sources.extend(snap["charges"] + snap["payments"])
    for row in receivables:
        records = [part["source"] for part in row.get("valuation_parts") or []] + (row.get("valuation_candidates") or [])
        sources.extend({**rec, "date": rec.get("transaction_date") or rec.get("date")} for rec in records)
    source_days.extend(source_day(row) for row in sources)
    first = date.fromisoformat(min([str(day), *filter(None, source_days)]))
    rates = await load_historical_rates(database, tenant_id, first, day, base_currency=currency,
        currencies={row.get("currency") for row in sources + folios + receivables})
    carrying, _ = folio_carrying_values(snapshots, rates)
    positions = []
    for folio_id, snap in snapshots.items():
        for code, balance in snap["balance_by_currency"].items():
            if balance:
                positions.append({"source_id": str(folio_id), "fund_type": "Misafir folyosu",
                    "amount": carrying.get((str(folio_id), code)), "original_amount": balance, "original_currency": code})
    for row in deposits:
        remaining = money(row["amount"]) - money(row.get("applied_amount")) - money(row.get("refunded_amount"))
        if remaining:
            detail = money_detail(rounded(remaining), row, rates)
            if remaining < 0:
                detail["amount"] = None
            positions.append({"source_id": row.get("id"), "fund_type": "Rezervasyon avansı", **detail})
    for row in security:
        remaining = row.get("remaining_minor")
        amounts = [row.get(key) for key in ("received_minor", "refunded_minor", "applied_minor", "remaining_minor")]
        valid = all(type(value) is int and value >= 0 for value in amounts) and amounts[0] - amounts[1] - amounts[2] == amounts[3] > 0
        detail = money_detail(remaining / 100 if valid else None, row, rates)
        positions.append({"source_id": row.get("id"), "fund_type": "İade edilebilir güvence", **detail})

    for row in receivables:
        positions.append({"source_id": row["account_key"], "fund_type": "Cari hesap",
            "amount": None if row["account_key"] in invalid else property_position_value(row, rates, carrying, []),
            "original_amount": row["balance"], "original_currency": row["currency"]})
    incomplete = {row["fund_type"] for row in positions if row["amount"] is None or not row["source_id"]}
    if invalid:
        incomplete.add("Cari hesap")
    return {"rows": positions, "complete": not incomplete, "incomplete_types": sorted(incomplete), "open_folios": len(folios)}


def position_type_complete(snapshot, kind):
    if not snapshot:
        return False
    if "incomplete_types" in snapshot:
        return kind not in snapshot["incomplete_types"]
    # Older archives do not identify the affected balance independently.
    return bool(snapshot.get("complete"))


async def capture_close_reports(database, tenant_id, business_day, run_id):
    day = date.fromisoformat(business_day)
    currency, _ = await get_tenant_currency(tenant_id)
    snapshot_key = f"{tenant_id}:{run_id}"
    if await database.report_close_snapshots.find_one({"_id": snapshot_key}, {"_id": 1}):
        return
    # Capture bookings before rolling the date so later modifications never
    # become a fictional past pace position. An older close with no document
    # remains explicitly unavailable.
    now = datetime.now(UTC).isoformat()
    positions, forecast_result = await asyncio.gather(
        subledger_positions(database, tenant_id, day, currency),
        load_frontdesk_forecast(database, tenant_id, day, day + timedelta(days=90), day, currency, include_pace_refs=True),
        return_exceptions=True,
    )
    if isinstance(positions, Exception) and isinstance(forecast_result, Exception):
        raise RuntimeError("Rapor kapanış kaynakları okunamadı.")
    document = {"tenant_id": tenant_id, "run_id": run_id, "business_date": business_day,
        "observed_at": now, "currency": currency, "version": 1}
    if not isinstance(positions, Exception):
        document["positions"] = positions
    if not isinstance(forecast_result, Exception):
        forecast = forecast_result[0]
        document["capacity"] = next((
            {key: row.get(key) for key in ("date", "physical_rooms", "available_rooms")}
            for row in forecast["rows"] if row["date"] == business_day
        ), None)
        document["otb"] = [
            {key: row.get(key) for key in ("date", "booked_rooms", "block_rooms", "total_occupied_rooms",
                "available_rooms", "room_revenue_by_currency", "inventory_incomplete", "booking_ids")}
            for row in forecast["rows"] if row["date"] > business_day
        ]
    await database.report_close_snapshots.update_one({"_id": snapshot_key},
        {"$setOnInsert": document}, upsert=True)


async def closed_snapshot(database, tenant_id, day):
    audits = await database.night_audit_runs.find({
        "tenant_id": tenant_id, "business_date": str(day), "status": "completed",
        "dry_run": {"$ne": True}, "is_dry_run": {"$ne": True},
    }, {"_id": 0, "id": 1}).to_list(None)
    ids = [row["id"] for row in audits if row.get("id")]
    return await database.report_close_snapshots.find_one(
        {"tenant_id": tenant_id, "business_date": str(day), "run_id": {"$in": ids}},
        {"_id": 0}, sort=[("observed_at", 1)],
    )


async def subledger_history(database, tenant_id, first, last, native):
    before, after = await asyncio.gather(
        closed_snapshot(database, tenant_id, first - timedelta(days=1)), closed_snapshot(database, tenant_id, last))
    if not before or not after or "positions" not in before or "positions" not in after:
        return [], [], ["Bu dönemin açılış veya kapanış defteri arşivde yok."]
    if before["currency"] != native or after["currency"] != native:
        return [], [], ["Arşiv kayıtlarının para birimi şimdi kullanılan tesis para biriminden farklı."]
    groups = defaultdict(lambda: [[], []])
    for index, snap in enumerate((before, after)):
        for row in snap["positions"]["rows"]:
            groups[(row["fund_type"], row["source_id"], row["original_currency"])][index].append(row)
    rows = []
    for (kind, identifier, code), (opening, closing) in groups.items():
        amounts = [None if any(row["amount"] is None for row in side) else rounded(sum(money(row["amount"]) for row in side))
            for side in (opening, closing)]
        rows.append({"source_id": identifier, "fund_type": kind,
            "opening": amounts[0], "closing": amounts[1], "amount": None if None in amounts else rounded(money(amounts[1]) - money(amounts[0])),
            "original_currency": code})
    issues = [] if before["positions"]["complete"] and after["positions"]["complete"] else [
        "Kaynak veya kur doğrulaması eksik. Etkilenen bakiye toplamları boş gösterilir."
    ]
    kinds = {row["fund_type"] for row in rows}
    for snapshot in (before, after):
        kinds.update(snapshot["positions"].get("incomplete_types", ()))
    totals = []
    for kind in sorted(kinds):
        selected = [row for row in rows if row["fund_type"] == kind]
        opening_complete = position_type_complete(before["positions"], kind)
        closing_complete = position_type_complete(after["positions"], kind)
        if not opening_complete or not closing_complete:
            for row in selected:
                if not opening_complete:
                    row["opening"] = None
                if not closing_complete:
                    row["closing"] = None
                row["amount"] = None
        validity = {"opening": opening_complete, "closing": closing_complete, "amount": opening_complete and closing_complete}
        totals.append({"label": kind, **{key: rounded(sum(money(row[key]) for row in selected)) if complete else None
            for key, complete in validity.items()}})
    return rows, totals, issues


async def booking_pace(database, tenant_id, first, last, native):
    settings = await database.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "business_date": 1})
    current_day = as_date((settings or {}).get("business_date"))
    if not current_day:
        return [], [], ["Tesisin iş günü bulunamadı."]
    anchor = min(current_day, first) - timedelta(days=1)
    windows = [0, 1, 3, 7, 30]
    snapshots = await asyncio.gather(*(closed_snapshot(database, tenant_id, anchor - timedelta(days=offset)) for offset in windows))
    try:
        previous_anchor = anchor.replace(year=anchor.year - 1)
    except ValueError:
        previous_anchor = anchor.replace(year=anchor.year - 1, day=28)
    prior = await closed_snapshot(database, tenant_id, previous_anchor)
    if not snapshots[0] or "otb" not in snapshots[0]:
        return [], [], ["Son kapanış için rezervasyon durumu arşivi yok. Yeni kayıtlar normal gün sonuyla birikir."]
    by_window = [{row["date"]: row for row in (snapshot or {}).get("otb", [])} for snapshot in snapshots]
    earlier = {row["date"]: row["total_occupied_rooms"] for row in (prior or {}).get("otb", [])}
    rows = []
    for item in snapshots[0]["otb"]:
        stay_day = item["date"]
        if not str(first) <= stay_day <= str(last):
            continue
        comparable = item["total_occupied_rooms"]
        sellable = item.get("available_rooms")
        remaining = sellable - comparable if sellable is not None and comparable is not None else None
        row = {"day": stay_day, "as_of": str(anchor), "booked": item["booked_rooms"], "block_rooms": item["block_rooms"],
            "otb": comparable, "available": sellable,
            "remaining_rooms": max(0, remaining) if remaining is not None else None,
            "overbooked_rooms": max(0, -remaining) if remaining is not None else None,
            "prior_year_otb": earlier.get(str(previous_anchor + (date.fromisoformat(stay_day) - anchor)))}
        for index, offset in enumerate(windows[1:], start=1):
            previous = by_window[index].get(stay_day, {}).get("total_occupied_rooms")
            row[f"pickup_{offset}"] = comparable - previous if comparable is not None and previous is not None else None
        earlier_day = by_window[1].get(stay_day, {})
        old_ids, new_ids = earlier_day.get("booking_ids"), item.get("booking_ids")
        if old_ids is not None and new_ids is not None:
            row["added_bookings"] = len(set(new_ids) - set(old_ids))
            row["removed_bookings"] = len(set(old_ids) - set(new_ids))
        rows.append(row)
    issues = []
    if not prior or "otb" not in prior:
        issues.append("Geçen yılın aynı rezervasyon sırasındaki arşivi yok.")
    if any(not snapshot or "otb" not in snapshot for snapshot in snapshots):
        issues.append("Bazı karşılaştırma günleri arşivde yok.")
    if any(row["remaining_rooms"] is None for row in rows):
        issues.append("Arşiv verisi eksik olan gecelerde kalan oda ve kapasite aşımı boş gösterilir.")
    if len(rows) != (last - first).days + 1:
        issues.append("Seçili gecelerin bir kısmı arşivin 90 gecelik ileri dönem sınırı dışında.")
    return rows, [], issues
