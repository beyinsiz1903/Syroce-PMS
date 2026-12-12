"""
reservations.py

Restaurant table management and reservation endpoints.
"""

from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from core.database import db
from core.security import get_current_user, security
from domains.pms.pos_fnb.reservation_store import eligible_stay_query, legacy_restaurant_row, list_reservations
from models.schemas import User
from modules.pms_core.role_permission_service import require_module_role
from security.encrypted_lookup import decrypt_booking_doc

router = APIRouter(prefix='/api', tags=["pos_reservations"])


class ReservationCreateRequest(BaseModel):
    outlet_id: str
    table_id: str
    guest_name: str
    pax: int
    res_date: str  # YYYY-MM-DD
    res_time: str  # HH:MM
    notes: str | None = None
    stay_id: str | None = Field(default=None, min_length=1, max_length=128)


@router.get("/pos/reservations")
async def get_reservations(
    outlet_id: str | None = None,
    res_date: str | None = None,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),
):
    """Get upcoming table reservations for the POS staff."""
    return await list_reservations(db, current_user.tenant_id, outlet_id, res_date)


@router.get("/pos/reservations/stays")
async def list_reservation_stays(
    outlet_id: str,
    res_date: date,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),
):
    tenant = current_user.tenant_id
    outlet = await db.pos_outlets.find_one({"tenant_id": tenant, "id": outlet_id, "status": {"$ne": "deleted"}})
    if not outlet:
        raise HTTPException(404, "Satış noktası bulunamadı.")
    stays = await db.bookings.find(
        eligible_stay_query(tenant, outlet, res_date.isoformat()), {"_id": 0, "id": 1, "room_number": 1, "guest_name": 1},
    ).sort("room_number", 1).limit(100).to_list(None)
    return {"stays": [decrypt_booking_doc(stay) for stay in stays]}


@router.post("/pos/reservations")
async def create_reservation(
    req: ReservationCreateRequest, credentials: HTTPAuthorizationCredentials = Depends(security), current_user: User = Depends(get_current_user), _perm=Depends(require_module_role("pos"))
):
    from domains.pms.pos_fnb.reservation_store import create
    return await create(db, current_user.tenant_id, current_user.id, **req.model_dump())


@router.put("/pos/reservations/{reservation_id}/status")
async def update_reservation_status(
    reservation_id: str,
    status: str,  # 'seated', 'cancelled', 'completed'
    credentials: HTTPAuthorizationCredentials = Depends(security),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),
):
    valid_statuses = ["confirmed", "seated", "completed", "cancelled"]
    if status not in valid_statuses:
        raise HTTPException(status_code=400, detail="Geçersiz rezervasyon durumu")

    query = {"tenant_id": current_user.tenant_id, "id": reservation_id}
    collection = db.pos_table_reservations
    reservation = await collection.find_one(query, {"_id": 0})
    if not reservation:
        collection = db.table_reservations
        reservation = await collection.find_one(query, {"_id": 0})
    if not reservation:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")

    if reservation.get("reservation_time") and not reservation.get("res_date"):
        from core.scheduled_guest_services import timezone_for
        reservation = legacy_restaurant_row(reservation, await timezone_for(db, current_user.tenant_id))

    current_status = reservation.get("status", "confirmed")
    if status == current_status:
        return reservation

    allowed_transitions = {
        "confirmed": {"seated", "cancelled"},
        "seated": {"completed", "cancelled"},
        "completed": set(),
        "cancelled": set(),
    }
    if status not in allowed_transitions.get(current_status, set()):
        raise HTTPException(status_code=409, detail=f"Rezervasyon {current_status} durumundan {status} durumuna geçirilemez.")

    if status == "cancelled" and reservation.get("package_allowance_charge_id"):
        raise HTTPException(409, "Folyoya işlenmiş paket aşımının iadesini finans ekibiyle tamamlayın.")

    if status == "cancelled" and reservation.get("package_booking_id"):
        posted_package = await db.spa_dining_package_bookings.find_one({
            "tenant_id": current_user.tenant_id, "id": reservation["package_booking_id"],
            "dining_reservation_id": reservation_id, "charge_to_room": True,
            "folio_charge_id": {"$type": "string"},
        })
        if posted_package:
            raise HTTPException(409, "Odaya işlenen yemeği Spa ve Yemek Paketleri ekranından iptal edin.")

    updated = await collection.find_one_and_update(
        {"tenant_id": current_user.tenant_id, "id": reservation_id, "status": current_status,
         "package_allowance_charge_id": reservation.get("package_allowance_charge_id")},
        {"$set": {"status": status, "updated_at": datetime.now(UTC).isoformat(), "updated_by": current_user.id}},
        return_document=True,
    )
    if not updated:
        raise HTTPException(status_code=409, detail="Rezervasyon başka bir kullanıcı tarafından güncellendi. Listeyi yenileyip tekrar deneyin.")

    updated.pop("_id", None)
    return {**reservation, **updated}
