"""Read-only operational forecast and snapshot-bound export."""
import hashlib
import json
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from core.business_date_service import ensure_business_date_initialized
from core.database import db
from core.helpers import require_module
from core.security import get_current_user
from core.tenant_currency import get_tenant_currency
from models.schemas import User, _ensure_hotel_context
from modules.pms_core.frontdesk_forecast import frontdesk_forecast
from modules.pms_core.frontdesk_forecast_export import forecast_columns, forecast_workbook
from modules.pms_core.frontdesk_forecast_source import load_frontdesk_forecast
from modules.pms_core.role_permission_service import require_op
from modules.pms_core.stay_night_metrics import is_physical_room
from routers.reports_pkg.occupancy_calendar import date_range

sub_router = APIRouter()


@sub_router.get("/reports/frontdesk-forecast")
async def get_frontdesk_forecast(start_date: str, end_date: str, room_type: str | None = None,
        output: Literal["json", "xlsx"] = "json", snapshot: str | None = None,
        view: Literal["availability", "movements", "occupancy", "revenue", "stay_types"] = "availability",
        basis: Literal["physical", "sellable"] = "physical",
        detail: Literal["summary", "full"] = "full",
        current_user: User = Depends(get_current_user), _module=Depends(require_module("basic_reporting")),
        _perm=Depends(require_op("view_reports"))):
    _ensure_hotel_context(current_user)
    first, last = date_range(start_date, end_date)
    tid = current_user.tenant_id
    business_day = date.fromisoformat((await ensure_business_date_initialized(db, tid))["business_date"])
    currency, _ = await get_tenant_currency(tid)
    data, room_type, rooms, bookings, closed, groups, rates, labels = await load_frontdesk_forecast(
        db, tid, first, last, business_day, currency, room_type)
    if room_type and room_type not in data["room_types"]:
        raise HTTPException(422, "Geçerli bir oda tipi seçin.")
    if labels.unknown:
        data["warnings"].append("Tesis kataloğunda bulunamayan oda tipi referansları var. Bu odalar toplamdan çıkarılmadı; eşleştirilmemiş tipler ayrıca gösteriliyor.")
    # The room-type matrix must include the SAME definite group commitments,
    # dates and capacity denominator as the daily forecast, not a second API.
    data["room_type_groups"] = []
    active_rooms = {str(row["id"]): row for row in rooms if row.get("id") and is_physical_room(row)}
    by_number = {str(row["room_number"]): key for key, row in active_rooms.items() if row.get("room_number")}
    bookings_by_type = {}
    for booking in bookings:
        room = active_rooms.get(str(booking.get("room_id") or by_number.get(str(booking.get("room_number")), "")), {})
        kind = room.get("room_type") or booking.get("room_type")
        bookings_by_type.setdefault(kind, []).append(booking)
    for kind in ([room_type] if room_type else data["room_types"]):
        # Avoid rescanning every reservation for every type on large hotels.
        typed_bookings = bookings_by_type.get(kind, [])
        typed_ids = {str(booking.get("id")) for booking in typed_bookings}
        typed = data if room_type else frontdesk_forecast(rooms, typed_bookings, closed, groups,
            [rate for rate in rates if str(rate.get("booking_id")) in typed_ids], first, last, business_day, room_type=kind, fallback_currency=currency)
        data["room_type_groups"].append({"label": kind, "physical_rooms": typed["rows"][0]["physical_rooms"] if typed["rows"] else 0,
            "rows": [{key: row.get(key) for key in ("date", "physical_rooms", "available_rooms", "total_occupied_rooms", "remaining_rooms", "occupancy_pct", "sellable_occupancy_pct", "block_rooms", "blocked_rooms")} for row in typed["rows"]]})
        if not room_type:
            data["warnings"] = sorted(set(data["warnings"]) | {f"{kind}: {warning}" for warning in typed["warnings"]})
    data["columns"] = forecast_columns()
    data["snapshot"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    if output == "json":
        return data
    if snapshot != data["snapshot"]:
        raise HTTPException(409, "Forecast verisi değişti; raporu yenileyip çıktıyı tekrar alın.")
    return StreamingResponse(forecast_workbook(data, view, basis, detail), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="forecast_{start_date}_{end_date}.xlsx"'})
