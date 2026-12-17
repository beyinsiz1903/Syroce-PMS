"""Management and department reports over the operational source ledgers."""

import asyncio
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from common.legacy_data_normalization import normalize_dimension_label
from modules.pms_core.frontdesk_forecast import _group_units
from modules.pms_core.frontdesk_forecast_source import load_frontdesk_forecast
from modules.pms_core.mice_actuals_reporting import event_financial_actuals
from modules.pms_core.property_reporting_currency import load_historical_rates, source_day
from modules.pms_core.report_controls import totals_of
from modules.pms_core.report_funds import money_detail
from modules.pms_core.report_money import currency_code, money, rounded
from modules.pms_core.reporting_dates import date_period_match
from modules.pms_core.reporting_ledger import posted_revenue_rows
from modules.pms_core.revenue_categories import FNB_CATEGORIES, LABELS, charge_category, revenue_department
from modules.pms_core.revenue_report import charge_breakdown
from modules.pms_core.stay_night_metrics import as_date, booking_occupies_night, room_block_overlap_match
from shared_kernel.gl_posting import verify_journal_entry_hash


def days(first, last):
    return (first + timedelta(days=offset) for offset in range((last - first).days + 1))


def prior_year(day):
    # Compare through February 28 when the reference year has no leap day.
    try:
        return day.replace(year=day.year - 1)
    except ValueError:
        return day.replace(year=day.year - 1, day=28)


async def open_day(database, tenant_id):
    settings = await database.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "business_date": 1})
    return as_date((settings or {}).get("business_date"))


async def revenue_details(database, tenant_id, first, last, native):
    posts = await posted_revenue_rows(tenant_id, first, last, database=database, fallback_currency=native)
    rates = await load_historical_rates(database, tenant_id, first, last, base_currency=native,
        currencies={row.get("currency") for row in posts})
    rows = []
    for post in posts:
        parts = charge_breakdown(post)
        rows.append({
            "day": source_day(post), "source": post.get("report_source"), "source_id": post.get("id"),
            "booking_id": post.get("booking_id"), "category": charge_category(post),
            "department": revenue_department(charge_category(post)),
            **money_detail(float(parts["net"]) if parts["net"] is not None and not parts["issues"] else None, post, rates),
        })
    return rows


def report_channel(booking):
    for key in ("ota_channel", "source_channel", "channel", "source", "booking_source"):
        label = normalize_dimension_label(booking.get(key), default="")
        if label:
            return label
    return "Kaynağı belirsiz"


async def channel_margin(database, tenant_id, first, last, native):
    revenue, statements = await asyncio.gather(
        revenue_details(database, tenant_id, first, last, native),
        database.agency_statements.find({"tenant_id": tenant_id, "period_start": {"$lte": str(last)},
            "period_end": {"$gte": str(first)}, "status": {"$in": ["agreed", "settled"]}}, {"_id": 0}).to_list(None),
    )
    rooms = [row for row in revenue if row["category"] == "room"]
    ids = {row["booking_id"] for row in rooms if row["booking_id"]}
    bookings = await database.bookings.find({"tenant_id": tenant_id, "id": {"$in": sorted(ids)}},
        {"_id": 0, "id": 1, "source": 1, "ota_channel": 1, "source_channel": 1, "channel": 1, "booking_source": 1,
            "agency_id": 1, "commission_pct": 1, "created_at": 1, "check_in": 1, "status": 1}).to_list(None)
    by_id = {row["id"]: row for row in bookings}
    rows, issues = [], set()
    for row in rooms:
        booking = by_id.get(row["booking_id"], {})
        rate = booking.get("commission_pct")
        estimate = None
        if type(rate) in (int, float) and 0 <= rate <= 100 and row["amount"] is not None:
            estimate = rounded(money(max(row["amount"], 0)) * money(rate) / 100)
        created, arrival = as_date(booking.get("created_at")), as_date(booking.get("check_in"))
        lead = (arrival - created).days if created and arrival and arrival >= created else None
        rows.append({**row, "lead_days": lead, "status": booking.get("status"), "channel": report_channel(booking), "agency": booking.get("agency_id"), "action": "İşlenen oda geliri",
            "estimated_fee": estimate, "net_estimate": rounded(money(row["amount"]) - money(estimate)) if estimate is not None else None})
        if row["amount"] is None:
            issues.add("Matrahı veya kuru doğrulanamayan oda hareketi var.")

    # Cancellations follow their event date and never reduce posted revenue here.
    cancellations = await database.bookings.find({"tenant_id": tenant_id, "status": {"$in": ["cancelled", "canceled"]},
        **date_period_match("cancelled_at", first, last)}, {"_id": 0, "id": 1, "source": 1, "ota_channel": 1, "source_channel": 1, "channel": 1,
        "booking_source": 1, "cancelled_at": 1, "agency_id": 1}).to_list(None)
    for booking in cancellations:
        rows.append({"day": str(booking["cancelled_at"])[:10], "booking_id": booking.get("id"), "source_id": booking.get("id"),
            "channel": report_channel(booking),
            "agency": booking.get("agency_id"), "source": "booking", "action": "Rezervasyon iptali"})
    # An agreed statement reconciles its own amounts. Report the entire booked
    # amount on its statement line's stay/check-in basis, apart from posted revenue.
    seen = set()
    for statement in sorted(statements, key=lambda item: str(item.get("id", ""))):
        agreements, revision = statement.get("agreements"), statement.get("revision") or 1
        if isinstance(agreements, dict) and any(agreements.get(side) != revision for side in ("hotel", "agency")):
            continue
        if not (str(first) <= statement["period_start"] <= statement["period_end"] <= str(last)):
            issues.add("Seçili döneme kısmen giren anlaşılmış ekstre var. Ekstre tutarları günlere tahminle dağıtılmadı.")
            continue
        for line in statement.get("lines") or []:
            identifier = (statement.get("agency_id"), line.get("booking_id"))
            if not identifier[1] or identifier in seen:
                issues.add("Yinelenen veya kimliği eksik ekstre satırı var. Onaylı ücret toplamı sunulmadı.")
            seen.add(identifier)
            # Confirmed in its own currency. A statement supplies no posting-day
            # rate for its multiple stays, so foreign amounts stay in evidence.
            def confirmed(name):
                return line.get(name) if currency_code(statement.get("currency"), "") == native else None
            rows.append({
                "day": statement["period_end"], "source_id": statement.get("id"), "source": "agency_statement",
                "booking_id": line.get("booking_id"), "channel": "Acente ekstresi", "agency": statement.get("agency_name") or statement.get("agency_id"),
                "action": "İki taraf onaylı ekstre", "amount": confirmed("gross"), "fee": confirmed("commission"),
                "platform_fee": confirmed("platform_fee"), "net": confirmed("net_to_hotel"),
                "original_amount": line.get("gross"), "original_currency": statement.get("currency"),
                "original_fee": line.get("commission"), "original_platform_fee": line.get("platform_fee"),
            })
            if currency_code(statement.get("currency"), "") != native:
                issues.add("Dövizli ekstre tutarı özgün para biriminde kaynak ayrıntısında korunur. Onaylı işlem kuru olmadan tesis para birimine çevrilmedi.")
    totals = []
    for channel in sorted({row["channel"] for row in rows if row["source"] != "agency_statement"}):
        items = [row for row in rows if row["channel"] == channel and row["action"] == "İşlenen oda geliri"]
        cancellations = sum(row["channel"] == channel and row["action"] == "Rezervasyon iptali" for row in rows)
        totals.append({"label": channel, "count": len(items), "cancelled_count": cancellations,
            **totals_of(items, ("amount", "estimated_fee", "net_estimate"))})
    return rows, totals, list(issues)


async def management_results(database, tenant_id, first, last, native):
    today = await open_day(database, tenant_id)
    if not today:
        return [], [], ["Tesisin iş günü bulunamadı."]
    end = min(last, today)
    month, year = end.replace(day=1), end.replace(month=1, day=1)
    if first > end:
        return [], [], ["Seçilen dönem henüz açık iş gününe ulaşmadı."]
    compare_from, compare_last = prior_year(min(year, first)), prior_year(end)
    start_key, end_key = str(min(year, first))[:7], str(end)[:7]
    current, earlier, budgets, journals = await asyncio.gather(
        revenue_details(database, tenant_id, min(year, first), end, native),
        revenue_details(database, tenant_id, compare_from, compare_last, native),
        database.finance_budgets.find({"tenant_id": tenant_id, "period": {"$gte": start_key, "$lte": end_key},
            "kind": "revenue"}, {"_id": 0}).to_list(None),
        database.gl_journal_entries.find({"tenant_id": tenant_id, "status": "posted", "date": {
            "$gte": str(min(year, first)), "$lte": str(end)}, "lines.account_code": {"$regex": "^6[01]"}},
            {"_id": 0}).to_list(None) if native == "TRY" else asyncio.sleep(0, result=[]),
    )
    # Use actual posted net revenue including all operating departments.
    # Standalone city tax is not an earned revenue component.
    def actual(rows, low, high):
        return totals_of([row for row in rows if str(low) <= row["day"] <= str(high)
            and row["category"] != "city_tax"], ["amount"])["amount"]

    issues = {
        "Bütçe karşılaştırması tam aylar ve tesis para birimiyle kaydedilmiş bütçeler için gösterilir.",
        "Tahmin, fiyatı kanıtlanan açık gece rezervasyonlarının oda tutarıdır. İşlenmiş gelirle birleştirilmez.",
    }

    def budget_comparison(low, high):
        if low.day != 1 or (high + timedelta(days=1)).day != 1:
            return None, None
        month_keys = {str(day)[:7] for day in days(low, high)}
        by_month = defaultdict(dict)
        for row in budgets:
            if row["period"] not in month_keys:
                continue
            if currency_code(row.get("currency"), "") != native or row.get("budget_amount") is None:
                return None, None
            category = charge_category({"category": row.get("category") or "unmapped_budget"}, preserve_unknown=True)
            if category not in LABELS or category == "city_tax":
                issues.add("Gelir kategorisi doğrulanamayan bütçe satırı nedeniyle karşılaştırma boş gösterilir.")
                return None, None
            month = by_month[row["period"]]
            if category in month:
                issues.add("Aynı aya ait çakışan bütçe kategorileri nedeniyle karşılaştırma boş gösterilir.")
                return None, None
            try:
                amount = money(row["budget_amount"])
                if amount < 0:
                    raise ValueError("Negative revenue budget")
            except (ArithmeticError, ValueError, TypeError):
                issues.add("Tutarı doğrulanamayan bütçe satırı nedeniyle karşılaştırma boş gösterilir.")
                return None, None
            month[category] = amount
        if any(not by_month[key] for key in month_keys):
            return None, None
        if any("fnb" in month and len(FNB_CATEGORIES & month.keys()) > 1 for month in by_month.values()):
            issues.add("Genel yiyecek-içecek bütçesiyle çakışan alt kategori bütçeleri nedeniyle karşılaştırma boş gösterilir.")
            return None, None
        categories = {
            key: FNB_CATEGORIES | month.keys() if "fnb" in month else month.keys()
            for key, month in by_month.items()
        }
        posted = [row for row in current if str(low) <= row["day"] <= str(high)
            and row["category"] in categories[row["day"][:7]]]
        budget = rounded(sum(amount for month in by_month.values() for amount in month.values()))
        return budget, totals_of(posted, ["amount"])["amount"]

    def gl_actual(low):
        if native != "TRY":
            return None
        included = [entry for entry in journals if str(low) <= entry["date"] <= str(end)]
        if not included or any(not verify_journal_entry_hash(entry) for entry in included):
            return None
        values = [line for entry in included for line in entry["lines"] if str(line["account_code"]).startswith(("60", "61"))]
        if any(type(line.get(key)) is not int for line in values for key in ("credit_minor", "debit_minor")):
            return None
        return rounded(Decimal(sum(line["credit_minor"] - line["debit_minor"] for line in values)) / 100)

    summaries = []
    for label, low in (("Gün", end), ("Ay başından", month), ("Yıl başından", year), ("Seçilen dönem", first)):
        realized = actual(current, low, end)
        previous = actual(earlier, prior_year(low), compare_last)
        budget, budgeted_actual = budget_comparison(low, end)
        summaries.append({"label": label, "period_start": str(low), "day": str(end), "amount": realized,
            "gl_amount": gl_actual(low),
            "prior_year": previous, "budget": budget, "budgeted_actual": budgeted_actual,
            "variance": rounded(money(budgeted_actual) - money(budget)) if budgeted_actual is not None and budget is not None else None})
    forecast_first = today + timedelta(days=1)
    if last >= forecast_first:
        forecast, *_ = await load_frontdesk_forecast(database, tenant_id, max(first, forecast_first), last, today, native)
        for day in forecast["rows"]:
            amounts = day["room_revenue_by_currency"]
            forecasts = amounts.get(native, 0) if isinstance(amounts, dict) and not (amounts.keys() - {native}) else None
            current.append({"day": day["date"], "source": "frontdesk_forecast", "category": "room",
                "forecast": forecasts, "status": "Öngörü" if forecasts is not None else "Tesis para biriminde doğrulanamadı"})
    if any(row["gl_amount"] is None for row in summaries):
        issues.add("Mühürlü TRY muhasebe fişi bulunmadığında genel muhasebe sütunu boş gösterilir.")
    if any(row["amount"] is None for row in summaries):
        issues.add("Matrahı veya kayıtlı kuru eksik kaynaklar nedeniyle bazı gerçekleşen tutarlar hesaplanamadı.")
    return [row for row in current if str(first) <= row["day"] <= str(last) and row["category"] != "city_tax"], summaries, sorted(issues)


def booking_groups(booking):
    ids = {str(booking[key]) for key in ("group_block_id", "group_id", "group_booking_id") if booking.get(key)}
    if booking.get("block_id"):
        ids.add(f"block:{booking['block_id']}")
    return ids


async def group_events(database, tenant_id, first, last, native):
    today = await open_day(database, tenant_id)
    if not today:
        return [], [], ["Tesisin iş günü bulunamadı."]
    forecast, events, revenue = await asyncio.gather(
        load_frontdesk_forecast(database, tenant_id, first, last, today, native),
        database.mice_events.find({"tenant_id": tenant_id, "start_date": {"$lte": str(last)},
            "end_date": {"$gte": str(first)}}, {"_id": 0}).to_list(None),
        revenue_details(database, tenant_id, first, last, native),
    )
    _, _, _, bookings, _, groups, _, _ = forecast
    by_group = defaultdict(list)
    group_ids = {str(group.get("id") or group.get("_id")) for group in groups}
    ambiguous = set()
    for booking in bookings:
        identifiers = sorted(booking_groups(booking) & group_ids)
        if len(identifiers) == 1:
            by_group[identifiers[0]].append({**booking, "check_in": booking.get("check_in") or booking.get("check_in_date"),
                "check_out": booking.get("check_out") or booking.get("check_out_date")})
        elif identifiers:
            ambiguous.update(identifiers)
    rows = []
    group_revenue = defaultdict(list)
    for row in revenue:
        if row["booking_id"]:
            group_revenue[row["booking_id"]].append(row)
    for block in groups:
        identifier = str(block.get("id") or block.get("_id"))
        arrival, departure = as_date(block.get("check_in")), as_date(block.get("check_out"))
        units = _group_units(block, None)
        if not arrival or not departure:
            continue
        for day in days(max(first, arrival), min(last, departure - timedelta(days=1))):
            selected = by_group[identifier]
            picked = sum(booking_occupies_night(booking, day, actual_only=day < today) for booking in selected)
            posted = [row for booking in selected for row in group_revenue.get(booking["id"], []) if row["day"] == str(day)]
            rows.append({"day": str(day), "source_id": identifier, "source": "group_block", "status": block.get("status"),
                "cutoff": str(block.get("cutoff_date") or block.get("release_date") or "")[:10] or None,
                "block_rooms": units, "booked": None if identifier in ambiguous else picked,
                "available": units - picked if units is not None and identifier not in ambiguous else None,
                "amount": totals_of(posted, ["amount"])["amount"] if identifier not in ambiguous and day <= today else None})
    # Query event financial actuals through the same computation as MICE.
    for event in events:
        actuals = await event_financial_actuals(database, tenant_id, event)
        same_currency = event.get("currency") == native
        rows.append({"day": event["start_date"], "source_id": event.get("id"), "source": "mice_event",
            "status": event.get("status"), "source_ref": actuals["revenue_source"], "original_currency": event.get("currency"),
            "original_amount": actuals["posted_net_revenue"], "original_cost": actuals["actual_cost"],
            "amount": actuals["posted_net_revenue"] if same_currency else None,
            "event_quote": actuals["quoted_net_revenue"] if same_currency else None,
            "event_cost": actuals["actual_cost"] if same_currency else None,
            "event_contribution": actuals["posted_revenue_less_recorded_cost"] if same_currency else None})
    issues = ["Grup satırlarında seçilen iş gününün geliri, etkinlik satırlarında etkinliğin tamamının geliri gösterilir.",
        "Dövizli etkinliğin döneme dağılmış gerçekleşeni ve maliyeti yalnız özgün tutar olarak gösterilir."]
    if ambiguous:
        issues.append("Birden fazla bloğa bağlanan rezervasyonların blok kullanımı hesaplanmadı.")
    return rows, [], issues


async def operations_productivity(database, tenant_id, first, last, native):
    from routers.departments.housekeeping import _task_duration_minutes

    today = await open_day(database, tenant_id)
    tasks, maintenance, blocks = await asyncio.gather(
        database.housekeeping_tasks.find({"tenant_id": tenant_id, "status": "completed",
            **date_period_match("completed_at", first, last)}, {"_id": 0}).to_list(None),
        database.maintenance_tasks.find({"tenant_id": tenant_id, "status": "completed",
            **date_period_match("completed_at", first, last)}, {"_id": 0}).to_list(None),
        database.room_blocks.find({"tenant_id": tenant_id, **room_block_overlap_match(first, last)},
            {"_id": 0}).to_list(None),
    )
    rows, durations = [], defaultdict(list)
    for kind, records in (("Kat hizmetleri", tasks), ("Bakım", maintenance)):
        for task in records:
            minutes = _task_duration_minutes(task)
            owner = task.get("assigned_to_name") or task.get("assigned_name") or task.get("assigned_to") or task.get("assigned_id") or "Atanmamış"
            durations[(kind, owner)].append(minutes)
            rows.append({"day": str(task["completed_at"])[:10], "source_id": task.get("id"), "source": kind,
                "category": task.get("task_type"), "actor": owner, "room": task.get("room_number"), "minutes": minutes})
    for block in blocks:
        start, stop = as_date(block.get("start_date")), as_date(block.get("end_date"))
        if start and stop:
            rows.append({"day": str(start), "period_end": str(stop), "source": "Oda satış bloğu",
                "source_id": block.get("id"), "room": block.get("room_number") or block.get("room_id"),
                "status": block.get("status"), "reason": block.get("reason"), "allow_sell": block.get("allow_sell")})
    issues = []
    if today and first <= today:
        end = min(today, last)
        stored = await database.report_close_snapshots.find({"tenant_id": tenant_id,
            "business_date": {"$gte": str(first), "$lt": str(today), "$lte": str(end)}, "capacity": {"$exists": True}}, {"_id": 0}).to_list(None)
        completed = await database.night_audit_runs.find({"tenant_id": tenant_id, "status": "completed",
            "business_date": {"$gte": str(first), "$lt": str(today), "$lte": str(end)},
            "dry_run": {"$ne": True}, "is_dry_run": {"$ne": True}}, {"_id": 0, "id": 1}).to_list(None)
        accepted = {item.get("id") for item in completed if item.get("id")}
        capacity = {item["business_date"]: item["capacity"] for item in sorted(stored, key=lambda item: item["observed_at"], reverse=True)
            if item.get("run_id") in accepted and item.get("capacity")}
        if end == today:
            forecast, *_ = await load_frontdesk_forecast(database, tenant_id, today, today, today, native)
            forecast_row = next(iter(forecast["rows"]), None)
            if forecast_row:
                capacity[str(today)] = forecast_row
        for day in days(first, end):
            row = capacity.get(str(day), {})
            physical, available = row.get("physical_rooms"), row.get("available_rooms")
            rows.append({"day": str(day), "source": "Oda envanteri", "physical_rooms": physical,
                "available": available, "out_of_order": physical - available if physical is not None and available is not None else None,
                "status": "Güncel" if row and day == today else "Kapanış arşivi" if row else "Arşiv yok"})
        if len(capacity) != (end - first).days + 1:
            issues.append("Bazı geçmiş günlerde satılabilir oda arşivi yok. Güncel oda durumu geçmişe taşınmadı.")
    totals = []
    for (kind, owner), items in sorted(durations.items()):
        recorded = [value for value in items if value is not None]
        totals.append({"label": f"{kind} · {owner}", "count": len(items), "timed_count": len(recorded),
            "minutes": round(sum(recorded) / len(recorded), 1) if recorded else None})
    if any("minutes" in item and item["minutes"] is None for item in rows):
        issues.append("Süre ortalamasına yalnız başlangıç/bitiş veya kayıtlı süre kanıtı olan işler girdi.")
    return rows, totals, issues


async def closing_packet(database, tenant_id, first, last, native):
    runs = await database.night_audit_runs.find({"tenant_id": tenant_id, "status": "completed",
        "business_date": {"$gte": str(first), "$lte": str(last)},
        "dry_run": {"$ne": True}, "is_dry_run": {"$ne": True}}, {"_id": 0}).sort("completed_at", 1).to_list(None)
    by_day = {}
    for run in runs:
        by_day.setdefault(run["business_date"], run)
    snapshot_rows = await database.report_close_snapshots.find({"tenant_id": tenant_id,
        "run_id": {"$in": [item["id"] for item in by_day.values() if item.get("id")]}},
        {"_id": 0, "business_date": 1, "positions.complete": 1, "otb.date": 1, "capacity.date": 1}).to_list(None)
    snapshots = {row["business_date"]: row for row in snapshot_rows}
    rows, issues = [], []
    for day in days(first, last):
        snap = snapshots.get(str(day))
        run = by_day.get(str(day), {})
        rows.append({"day": str(day), "source_id": run.get("id"), "source": "Gerçekleşen gün sonu",
            "status": "Kapandı" if run else "Kapanış kaydı yok", "count": run.get("processed_count"),
            "completed_at": run.get("completed_at"), "source_ref": run.get("gl_journal_entry_id"),
            "gl_status": run.get("gl_bridge_status"),
            "archive": bool(snap and (snap.get("positions") or {}).get("complete")), "inventory_archive": bool(snap and "capacity" in snap),
            "pace_archive": bool(snap and "otb" in snap)})
    if not runs:
        issues.append("Seçili dönemde gerçekleşen gün sonu kaydı bulunamadı.")
    if any(row["archive"] is False for row in rows):
        issues.append("Bazı günlerin açılış/kapanış defteri pakete alınamadı.")
    return rows, [], issues
