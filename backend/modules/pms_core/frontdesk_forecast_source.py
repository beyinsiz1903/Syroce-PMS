"""Shared data source for on-screen and archived front desk forecasts."""

import asyncio
from datetime import UTC, date, datetime, timedelta

from modules.pms_core.frontdesk_forecast import frontdesk_forecast
from modules.pms_core.report_room_types import load_room_type_labels
from modules.pms_core.stay_night_metrics import room_block_overlap_match, stay_overlap_match, with_checkin_business_date_evidence


async def load_frontdesk_forecast(database, tid, first, last, business_day, currency, room_type=None, *, include_pace_refs=False):
    previous = max(first, date.min + timedelta(days=1)) - timedelta(days=1)
    after = last + timedelta(days=1)
    overlaps = stay_overlap_match(previous, last)
    legacy_overlaps = {"$or": [{"check_in_date" if key == "check_in" else "check_out_date": value for key, value in clause.items()} for clause in overlaps["$or"]]}
    rooms, bookings, closed, groups, rates, allotments = await asyncio.gather(
        database.rooms.find({"tenant_id": tid}, {"_id": 0, "id": 1, "room_number": 1, "room_type": 1, "room_type_id": 1, "is_active": 1, "is_virtual": 1}).to_list(None),
        database.bookings.find({"tenant_id": tid, "$or": [overlaps, legacy_overlaps]}, {"_id": 0, "id": 1, "room_id": 1,
            "room_number": 1, "room_type": 1, "room_type_id": 1, "status": 1, "check_in": 1, "check_out": 1, "checked_in_at": 1, "checked_in_business_date": 1, "checked_out_at": 1, "checked_out_business_date": 1,
            "adults": 1, "children": 1, "children_ages": 1, "is_complimentary": 1, "booking_type": 1, "is_house_use": 1,
            "group_block_id": 1, "group_booking_id": 1, "group_id": 1, "block_id": 1, "check_in_date": 1, "check_out_date": 1, "total_amount": 1, "currency": 1}).to_list(None),
        database.room_blocks.find({"tenant_id": tid, **room_block_overlap_match(first, last)}, {"_id": 0, "room_id": 1,
            "start_date": 1, "end_date": 1, "status": 1, "allow_sell": 1}).to_list(None),
        database.group_blocks.find({"tenant_id": tid, **stay_overlap_match(first, last)}, {"id": 1, "check_in": 1, "check_out": 1,
            "room_type": 1, "room_breakdown": 1, "total_rooms": 1, "rooms_blocked": 1, "status": 1, "cutoff_date": 1, "release_date": 1}).to_list(None),
        database.daily_rates.find({"tenant_id": tid, "$or": [{"date": {"$gte": first.isoformat(), "$lt": after.isoformat()}},
            {"date": {"$gte": datetime.combine(first, datetime.min.time(), UTC), "$lt": datetime.combine(after, datetime.min.time(), UTC)}}]},
            {"_id": 0, "booking_id": 1, "date": 1, "rate": 1, "currency": 1, "is_complimentary": 1}).to_list(None),
        database.block_reservations.find({"tenant_id": tid, **room_block_overlap_match(first, last)}, {"id": 1, "room_type": 1,
            "start_date": 1, "end_date": 1, "total_rooms": 1, "status": 1, "cutoff_date": 1, "release_date": 1}).to_list(None),
    )
    groups.extend({**block, "id": f"block:{block.get('id') or block.get('_id')}" if block.get('id') or block.get('_id') else None,
        "check_in": block.get("start_date"), "check_out": block.get("end_date")} for block in allotments)
    labels = await load_room_type_labels(database, tid, rooms)
    bookings = await with_checkin_business_date_evidence(database, tid, bookings)
    rooms, bookings = labels.normalize(rooms), labels.normalize(bookings)
    groups = [{**row, "room_type": labels(row["room_type"]) if row.get("room_type") else None,
        "room_breakdown": _normalized_breakdown(row.get("room_breakdown"), labels)} for row in groups]
    room_type = labels(room_type) if room_type else None
    data = frontdesk_forecast(rooms, bookings, closed, groups, rates, first, last, business_day, room_type=room_type, fallback_currency=currency, include_pace_refs=include_pace_refs)
    return data, room_type, rooms, bookings, closed, groups, rates, labels


def _normalized_breakdown(breakdown, labels):
    if not isinstance(breakdown, dict):
        return breakdown
    result = {}
    for key, value in breakdown.items():
        label = labels(key)
        if label in result:
            return {"ambiguous": None}
        result[label] = value
    return result
