"""Bakımdaki odanın satışa dönüş kuralı.

Oda bakıma kat hizmetlerinden, mobil arıza bildiriminden ya da teknik
servisten alınabiliyor. Önceden oda bir kez ``maintenance`` olunca kat
hizmetleri "temiz" yapsa da, iş emri kapansa da satış durumu bakımda
kalıyordu (kat hizmetleri temiz, oda satılamaz).

Kural:
- Odada açık iş emri ya da açık mobil arıza yoksa temizlik oda durumunu
  günceller (temiz -> satışa açık).
- Açık kayıt varsa oda bakımda kalır; son açık kayıt kapanınca oda, kat
  hizmetleri durumuna göre satışa açılır (temiz) ya da kirliye düşer.
- İş emri olmadan elle ``out_of_order`` (arızalı) yapılan odayı temizlik
  satışa açmaz; odayı süpervizör ya da yönetici açar.
"""

from __future__ import annotations

from datetime import UTC, datetime

from core.database import db

MAINTENANCE_STATUSES = frozenset({"maintenance", "out_of_order"})
OPEN_WORK_ORDER_STATUSES = ["open", "new", "assigned", "in_progress", "pending", "on_hold", "waiting_parts"]
CLOSED_WORK_ORDER_STATUSES = frozenset({"completed", "cancelled"})


async def maintenance_hold_reason(room: dict, tenant_id: str, database=None) -> str | None:
    """Odayı satış dışı tutan açık arıza kaydının açıklaması, yoksa None."""
    database = database if database is not None else db
    room_id = room.get("id")
    if not room_id:
        return None
    scope = {"tenant_id": tenant_id, "room_id": room_id, "status": {"$in": OPEN_WORK_ORDER_STATUSES}}
    if await database.maintenance_work_orders.find_one(scope, {"_id": 1}):
        return "Odada açık teknik servis iş emri var; iş emri kapanınca oda satışa döner."
    if await database.tasks.find_one({**scope, "department": "maintenance"}, {"_id": 1}):
        return "Odada açık arıza bildirimi var; teknik servis kapatınca oda satışa döner."
    return None


_ROOM_RELEASE_ROLES = frozenset({"supervisor", "admin", "super_admin"})


async def cleaning_hold_reason(room: dict, tenant_id: str, user, database=None) -> str | None:
    """Temizlik işleminin satış dışı odayı açmasını engelleyen neden, yoksa None.

    İş emri olmadan arızalı yapılan odada kapanacak bir kayıt yoktur; odayı
    neden kapattığını bilen yetkili açmalı, kat görevlisinin "temiz"i değil.
    """
    reason = await maintenance_hold_reason(room, tenant_id, database)
    if reason or room.get("status") != "out_of_order":
        return reason
    role = getattr(user, "role", None)
    if str(getattr(role, "value", role) or "") in _ROOM_RELEASE_ROLES:
        return None
    return "Oda elle arızalı yapılmış; odayı süpervizör veya yönetici satışa açabilir."


async def release_room_after_maintenance(tenant_id: str, room_id: str | None, actor: str | None = None) -> bool:
    """Son açık arıza kapandıysa bakımdaki boş odayı satışa geri açar."""
    if not room_id:
        return False
    room = await db.rooms.find_one({"tenant_id": tenant_id, "id": room_id}, {"_id": 0})
    if not room or room.get("status") not in MAINTENANCE_STATUSES or room.get("current_booking_id"):
        return False
    if await maintenance_hold_reason(room, tenant_id):
        return False
    hk = room.get("housekeeping_status") or room.get("hk_status")
    if hk == "clean":
        new_status, new_hk = "available", "clean"
    elif hk in ("inspected", "dirty", "cleaning"):
        new_status, new_hk = hk, hk
    else:
        # Onarım sonrası oda temizlenmeden satılmamalı.
        new_status, new_hk = "dirty", "dirty"
    now = datetime.now(UTC).isoformat()
    result = await db.rooms.update_one(
        {"tenant_id": tenant_id, "id": room_id, "status": room.get("status"), "current_booking_id": room.get("current_booking_id")},
        {"$set": {"status": new_status, "room_status": new_status, "housekeeping_status": new_hk, "hk_status": new_hk,
                  "updated_at": now, "maintenance_released_at": now, "maintenance_released_by": actor}},
    )
    if result.modified_count:
        try:
            from routers.housekeeping import _invalidate_hk_caches

            _invalidate_hk_caches(tenant_id)
        except Exception:  # önbellek temizliği işlemi bozmamalı
            pass
    return bool(result.modified_count)


async def mirror_fault_to_work_order(
    tenant_id: str,
    room: dict | None,
    *,
    room_id: str | None,
    issue_type: str,
    priority: str,
    description: str | None,
    source: str,
    reported_by_user_id: str | None,
    reported_by_role: str | None,
    link: dict,
) -> str:
    """Mobil arıza bildirimini teknik servis iş emri listesine de yazar.

    Mobil uygulamalar arızayı kendi koleksiyonlarına (``tasks`` ve
    ``housekeeping_tasks``) yazıyordu; teknik servis ekranı ise yalnız
    ``maintenance_work_orders`` okuyor. Bildirim bu yüzden ekranda hiç
    görünmüyordu. ``link`` iki kaydı birbirine bağlar (ör. mobile_task_id).
    """
    import uuid

    doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "room_id": room_id,
        "room_number": (room or {}).get("room_number"),
        "issue_type": issue_type or "other",
        "priority": priority or "normal",
        "status": "open",
        "source": source,
        "description": description,
        "reported_by_user_id": reported_by_user_id,
        "reported_by_role": reported_by_role,
        "created_at": datetime.now(UTC).isoformat(),
        **link,
    }
    await db.maintenance_work_orders.insert_one(doc)
    return doc["id"]


async def close_linked_fault_records(tenant_id: str, work_order: dict, status: str, actor: str | None = None) -> None:
    """İş emri kapanınca ona bağlı mobil arıza kayıtlarını da kapatır."""
    now = datetime.now(UTC)
    if work_order.get("mobile_task_id"):
        await db.tasks.update_one(
            {"tenant_id": tenant_id, "id": work_order["mobile_task_id"], "status": {"$in": OPEN_WORK_ORDER_STATUSES}},
            {"$set": {"status": status, "updated_at": now, "updated_by": actor, f"{status}_at": now}},
        )
    if work_order.get("housekeeping_task_id"):
        await db.housekeeping_tasks.update_one(
            {"tenant_id": tenant_id, "id": work_order["housekeeping_task_id"], "status": {"$in": OPEN_WORK_ORDER_STATUSES}},
            {"$set": {"status": status, "completed_at": now.isoformat()}},
        )


async def close_work_orders_for_mobile_task(tenant_id: str, task_id: str, status: str) -> None:
    """Mobilde kapanan arızanın iş emrini de kapatır (iki yönlü eşitleme)."""
    updates = {"status": status, "closed_from": "mobile"}
    if status == "completed":
        updates["completed_at"] = datetime.now(UTC)
    await db.maintenance_work_orders.update_many(
        {"tenant_id": tenant_id, "mobile_task_id": task_id, "status": {"$in": OPEN_WORK_ORDER_STATUSES}},
        {"$set": updates},
    )
