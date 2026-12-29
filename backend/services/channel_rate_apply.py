"""Apply an accepted RMS price to the hotel's real sales calendar.

Price recommendations are made per PMS room type and date. The prices that
reach OTAs live in the channel manager calendar, which is keyed by the
provider's room and rate plan codes. This module resolves one PMS room type to
the single provider room/rate pair it is sold under and hands the price to the
same canonical bulk update the rate manager grid uses, so every safety check
(module entitlement, HotelRunner pricing attestation, Exely occupancy rules,
explicit OTA targeting) still applies.

It never guesses: a room type that is unmapped, or sold under more than one
rate plan, is reported back and nothing is written.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from core.database import db
from services.cm_provider import _detect_active_provider

APPLIED_STATES = {"queued", "saved_locally", "saved_not_sent"}


def _detail_message(detail: Any) -> str:
    if isinstance(detail, dict):
        return str(detail.get("message") or detail.get("error_code") or "Kanal yöneticisi fiyatı kabul etmedi.")
    return str(detail or "Kanal yöneticisi fiyatı kabul etmedi.")


async def provider_pairs_for_room_type(tenant_id: str, detection: dict, pms_room_type: str) -> list[tuple[str, str]]:
    """Writable (provider room code, rate plan code) pairs for one PMS room type."""
    provider = detection.get("provider")
    if provider == "exely":
        mappings = await db.exely_room_mappings.find(
            {"tenant_id": tenant_id, "pms_room_type": pms_room_type},
            {"_id": 0, "exely_room_code": 1, "exely_rate_plan_code": 1, "sync_price": 1},
        ).to_list(50)
        return sorted({
            (str(row["exely_room_code"]), str(row["exely_rate_plan_code"]))
            for row in mappings
            if row.get("exely_room_code") and row.get("exely_rate_plan_code") and row.get("sync_price", True)
        })
    if provider == "hotelrunner":
        mappings = await db.hotelrunner_room_mappings.find(
            {"tenant_id": tenant_id, "pms_room_type": pms_room_type},
            {"_id": 0, "hr_inv_code": 1},
        ).to_list(50)
        inv_codes = {str(row["hr_inv_code"]) for row in mappings if row.get("hr_inv_code")}
        cached_rooms = (detection.get("connection") or {}).get("cached_rooms") or []
        return sorted({
            (str(room["inv_code"]), str(room["rate_plan_id"]))
            for room in cached_rooms
            if str(room.get("inv_code") or "") in inv_codes and str(room.get("rate_plan_id") or "")
        })
    return []


async def apply_rate_to_channel(
    current_user,
    pms_room_type: str,
    date: str,
    rate: float,
    channel_codes: list[str] | None = None,
) -> dict:
    """Write one room type's price for one date through the rate manager.

    Returns a result with ``state``:
    - ``queued``: saved to the channel calendar and sent to the provider queue
    - ``saved_locally``: saved to the HotelRunner calendar; no OTA was chosen
    - ``saved_not_sent``: saved to the channel calendar, provider send not started
    - ``no_channel_manager`` / ``not_mapped`` / ``multiple_rate_plans`` /
      ``blocked``: nothing was written
    """
    from domains.channel_manager.unified_rate_manager_router import (
        RoomTypeSelection,
        UnifiedBulkUpdateRequest,
        _apply_unified_bulk_update,
    )

    tenant_id = current_user.tenant_id
    base = {"room_type": pms_room_type, "date": date, "rate": rate}
    detection = await _detect_active_provider(tenant_id)
    provider = detection.get("provider")
    if provider not in ("exely", "hotelrunner"):
        return {**base, "state": "no_channel_manager",
                "message": "Kanal yöneticisi bağlı değil; fiyat kanallara gönderilmedi."}

    pairs = await provider_pairs_for_room_type(tenant_id, detection, pms_room_type)
    if not pairs:
        return {**base, "state": "not_mapped", "provider": provider,
                "message": f"{pms_room_type} oda tipi kanal yöneticisindeki bir odayla eşleşmemiş."}
    if len(pairs) > 1:
        return {**base, "state": "multiple_rate_plans", "provider": provider,
                "message": f"{pms_room_type} birden fazla fiyat planıyla satılıyor; önerinin hangi plana uygulanacağı Fiyat Yöneticisi'nden seçilmeli."}

    room_code, rate_plan_code = pairs[0]
    request = UnifiedBulkUpdateRequest(
        selections=[RoomTypeSelection(room_type_code=room_code, rate_plan_codes=[rate_plan_code])],
        start_date=date,
        end_date=date,
        rate=rate,
        update_fields=["rate"],
        channel_codes=list(channel_codes) if channel_codes else None,
    )
    try:
        result = await _apply_unified_bulk_update(request, current_user)
    except HTTPException as exc:
        return {**base, "state": "blocked", "provider": provider, "message": _detail_message(exc.detail)}

    if provider == "hotelrunner" and not result.get("selected_channel_codes"):
        state, message = "saved_locally", "HotelRunner takvimine yazıldı; OTA seçilmediği için kanallara gönderilmedi."
    elif result.get("channel_push_count"):
        state, message = "queued", "Kanal yöneticisine gönderim kuyruğa alındı."
    else:
        state, message = "saved_not_sent", "Fiyat kanal takvimine kaydedildi ama kanal yöneticisine gönderim başlatılamadı."
    return {
        **base,
        "state": state,
        "provider": provider,
        "room_type_code": room_code,
        "rate_plan_code": rate_plan_code,
        "provider_delivery_state": result.get("provider_delivery_state"),
        "message": message,
    }


def summarize(results: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for item in results:
        counts[item["state"]] = counts.get(item["state"], 0) + 1
    return counts
