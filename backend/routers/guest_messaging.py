"""
Guest Messaging Router - Misafir Mesajlaşma Sistemi
Misafirlerin otel ile mesajlaşmasını sağlar.
"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core.security import get_current_user  # v89 DW

router = APIRouter(prefix="/api/guest/messages", tags=["guest-messaging"])

_db = None


def init_guest_messaging(db, get_current_user_dep):
    global _db
    _db = db


def _is_guest_role(user) -> bool:
    """True for both legacy 'guest' and the V2 mobile 'guest_app' role."""
    role = getattr(user, "role", None)
    role_s = getattr(role, "value", str(role))
    return role_s in ("guest", "guest_app")


async def _guest_stays(user) -> list[dict]:
    """Current stays of this guest at the hotel being viewed."""
    from core.guest_portal import owned_guest_ids

    if not user.tenant_id:
        return []
    ids = (await owned_guest_ids(user.email, user.tenant_id)).get(user.tenant_id, [])
    return await _db.bookings.find(
        {"tenant_id": user.tenant_id, "guest_id": {"$in": ids}, "status": "checked_in", "room_id": {"$nin": [None, ""]}}, {"_id": 0},
    ).to_list(20) if ids else []


async def _guest_conversations(user) -> list[dict]:
    """The room conversation reception reads in its own inbox, as the guest sees it."""
    from domains.guest.messaging import guest_requests as inbox

    conversations = []
    for stay in await _guest_stays(user):
        rows = await inbox.raw_db[inbox.GR_COLL].find(
            {"tenant_id": user.tenant_id, "room_id": stay["room_id"], "booking_id": stay["id"], "qr_guest_id": None},
        ).sort("created_at", -1).to_list(200)
        messages = [{
            "id": row["id"],
            "booking_id": stay["id"],
            "room_number": row.get("room_number"),
            "sender": row.get("sender_type"),
            "sender_name": row.get("sender_name"),
            "message": row.get("body"),
            "message_type": row.get("category") or "general",
            "read": row.get("sender_type") == "guest" or user.id in (row.get("read_by") or []),
            "created_at": inbox._message_timestamp(row.get("created_at")),
        } for row in rows]
        conversations.append({
            "booking_id": stay["id"],
            "guest_name": user.name,
            "guest_user_id": user.id,
            "room_number": messages[0]["room_number"] if messages else None,
            "messages": messages,
            "unread_count": sum(not message["read"] for message in messages),
            "last_message_at": messages[0]["created_at"] if messages else None,
        })
    return conversations


async def _send_from_guest(user, req) -> dict:
    from core.guest_property import room_property_id
    from domains.guest.messaging import guest_requests as inbox

    stays = await _guest_stays(user)
    stay = next((row for row in stays if not req.booking_id or row["id"] == req.booking_id), None)
    if not stay:
        raise HTTPException(409, "Otele girişiniz yapıldıktan sonra mesaj gönderebilirsiniz")
    room = await _db.rooms.find_one({"id": stay["room_id"], "tenant_id": user.tenant_id}, {"_id": 0}) or {}
    saved = await inbox.add_guest_message(
        tenant_id=user.tenant_id,
        property_id=room_property_id(user.tenant_id, room, stay),
        room_id=stay["room_id"],
        room_number=room.get("room_number"),
        sender_type="guest",
        body=req.message,
        booking_id=stay["id"],
        sender_user_id=user.id,
        sender_name=user.name,
        category=req.message_type,
    )
    await inbox.emit_guest_requests_ping(user.tenant_id, stay["room_id"])
    return {
        "id": saved["id"], "booking_id": stay["id"], "room_number": saved["room_number"], "sender": "guest",
        "sender_name": user.name, "message": saved["body"], "message_type": req.message_type, "read": False,
        "created_at": inbox._message_timestamp(saved["created_at"]),
    }


class SendMessageRequest(BaseModel):
    booking_id: str | None = None
    message: str = Field(min_length=1, max_length=2000)
    message_type: str | None = "general"  # general, request, complaint, feedback


class ReplyMessageRequest(BaseModel):
    message: str


@router.get("")
async def get_guest_messages(booking_id: str | None = None, current_user=Depends(get_current_user)):
    """Misafirin mesajlarını listele."""
    if _is_guest_role(current_user):
        own = [row for row in await _guest_conversations(current_user) if not booking_id or row["booking_id"] == booking_id]
        return {
            "conversations": own,
            "total_messages": sum(len(row["messages"]) for row in own),
            "unread_total": sum(row["unread_count"] for row in own),
        }
    query_filter = {"tenant_id": current_user.tenant_id}
    if booking_id:
        query_filter["booking_id"] = booking_id

    messages = await _db.guest_messages.find(query_filter, {"_id": 0}).sort("created_at", -1).to_list(200)

    # Group by conversation (booking_id or guest_user_id)
    conversations = {}
    for msg in messages:
        conv_key = msg.get("booking_id") or msg.get("guest_user_id", "unknown")
        if conv_key not in conversations:
            conversations[conv_key] = {
                "booking_id": msg.get("booking_id"),
                "guest_name": msg.get("guest_name", "Misafir"),
                "guest_user_id": msg.get("guest_user_id"),
                "room_number": msg.get("room_number"),
                "messages": [],
                "unread_count": 0,
                "last_message_at": msg.get("created_at"),
            }
        conversations[conv_key]["messages"].append(msg)
        # Unread = messages addressed TO the current viewer (opposite sender).
        if not msg.get("read") and msg.get("sender") == "guest":
            conversations[conv_key]["unread_count"] += 1

    return {
        "conversations": list(conversations.values()),
        "total_messages": len(messages),
        "unread_total": sum(c["unread_count"] for c in conversations.values()),
    }


@router.post("")
async def send_guest_message(
    req: SendMessageRequest,
    current_user=Depends(get_current_user),
):
    """Misafir mesajı gönder."""
    is_guest = _is_guest_role(current_user)
    booking = None
    if req.booking_id:
        booking = await _db.bookings.find_one({"id": req.booking_id, "tenant_id": current_user.tenant_id}, {"_id": 0})

    if is_guest:
        msg_doc = await _send_from_guest(current_user, req)
    else:
        msg_doc = {
            "id": str(uuid.uuid4()),
            "tenant_id": current_user.tenant_id,
            "booking_id": req.booking_id,
            "guest_user_id": None,
            "guest_name": (booking or {}).get("guest_name") or "Misafir",
            "room_number": (booking or {}).get("room_number"),
            "sender": "staff",
            "sender_name": getattr(current_user, "name", "Bilinmeyen"),
            "sender_id": current_user.id,
            "message": req.message,
            "message_type": req.message_type,
            "read": False,
            "created_at": datetime.now(UTC).isoformat(),
        }
        await _db.guest_messages.insert_one(msg_doc)
        msg_doc.pop("_id", None)

    # V3 — Syroce mobil: surface the message as an OS-level push.
    #
    # Routing rules (task contract: "atanmiş personele"):
    #   * Staff sender → notify the specific guest user (if they have a
    #     phone registered).
    #   * Guest sender → prefer the user(s) explicitly assigned to this
    #     booking (any of `assigned_staff_id`, `assigned_user_id`,
    #     `concierge_user_id`). Department fan-out is the fallback only
    #     when the booking has no assignment, so a quiet phone is never
    #     reached by broadcasting to whole departments.
    try:
        from services.expo_push import fire_and_forget_expo_push

        sender_label = msg_doc.get("sender_name") or ("Misafir" if is_guest else "Otel")
        room_label = msg_doc.get("room_number")
        title = f"Misafir mesajı · Oda {room_label}" if is_guest and room_label else f"Misafir mesajı · {sender_label}" if is_guest else f"{sender_label}"
        push_user_ids: list[str] | None = None
        push_departments: list[str] | None = None
        if is_guest:
            assigned_ids: list[str] = []
            if req.booking_id:
                _b = booking or {}
                for field in (
                    "assigned_staff_id",
                    "assigned_user_id",
                    "concierge_user_id",
                    "owner_id",
                ):
                    v = _b.get(field)
                    if isinstance(v, str) and v:
                        assigned_ids.append(v)
            if assigned_ids:
                push_user_ids = list(dict.fromkeys(assigned_ids))
            else:
                # No specific assignment on this booking → fall back to the
                # front-desk / reception rota so the message still gets
                # picked up promptly.
                push_departments = ["front_desk", "reception"]
        else:
            # Staff → guest direct push.
            if msg_doc.get("guest_user_id"):
                push_user_ids = [msg_doc["guest_user_id"]]
        fire_and_forget_expo_push(
            current_user.tenant_id,
            title=title,
            body=(req.message or "")[:140],
            data={
                "type": "guest_message",
                "thread_id": msg_doc.get("booking_id") or msg_doc.get("guest_user_id"),
                "booking_id": msg_doc.get("booking_id"),
                "sender": msg_doc.get("sender"),
                "message_id": msg_doc.get("id"),
            },
            departments=push_departments,
            user_ids=push_user_ids,
            priority="high" if req.message_type == "complaint" else "default",
        )
    except Exception:
        # Never block the message-send path on push delivery.
        pass

    return msg_doc


@router.post("/{message_id}/reply")
async def reply_to_message(
    message_id: str,
    req: ReplyMessageRequest,
    current_user=Depends(get_current_user),
):
    """Mesaja yanıt ver."""
    if _is_guest_role(current_user):
        raise HTTPException(403, "Yanıtınızı konuşmaya yeni mesaj olarak yazın")
    original = await _db.guest_messages.find_one({"id": message_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not original:
        raise HTTPException(status_code=404, detail="Mesaj bulunamadı")

    reply_doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "booking_id": original.get("booking_id"),
        "guest_user_id": original.get("guest_user_id"),
        "guest_name": original.get("guest_name"),
        "room_number": original.get("room_number"),
        "sender": "staff",
        "sender_name": getattr(current_user, "name", "Bilinmeyen"),
        "sender_id": current_user.id,
        "message": req.message,
        "message_type": original.get("message_type", "general"),
        "reply_to": message_id,
        "read": False,
        "created_at": datetime.now(UTC).isoformat(),
    }

    await _db.guest_messages.insert_one(reply_doc)
    reply_doc.pop("_id", None)

    return reply_doc


@router.put("/{message_id}/read")
async def mark_message_read(
    message_id: str,
    current_user=Depends(get_current_user),
):
    """Mesajı okundu olarak işaretle."""
    if _is_guest_role(current_user):
        raise HTTPException(403, "Bu işlem personele açıktır")
    await _db.guest_messages.update_one({"id": message_id, "tenant_id": current_user.tenant_id}, {"$set": {"read": True, "read_at": datetime.now(UTC).isoformat()}})
    return {"message": "Okundu olarak işaretlendi"}


@router.put("/mark-all-read")
async def mark_all_read(
    booking_id: str | None = None,
    current_user=Depends(get_current_user),
):
    """Tüm mesajları okundu işaretle."""
    if _is_guest_role(current_user):
        from domains.guest.messaging import guest_requests as inbox

        stays = [row["id"] for row in await _guest_stays(current_user) if not booking_id or row["id"] == booking_id]
        marked = await inbox.raw_db[inbox.GR_COLL].update_many(
            {"tenant_id": current_user.tenant_id, "booking_id": {"$in": stays}, "qr_guest_id": None,
             "sender_type": "staff", "read_by": {"$ne": current_user.id}},
            {"$addToSet": {"read_by": current_user.id}},
        )
        return {"marked_read": marked.modified_count}
    query = {"tenant_id": current_user.tenant_id, "read": False}
    if booking_id:
        query["booking_id"] = booking_id
    query["sender"] = "guest"

    result = await _db.guest_messages.update_many(query, {"$set": {"read": True, "read_at": datetime.now(UTC).isoformat()}})

    return {"marked_read": result.modified_count}


@router.get("/unread-count")
async def get_unread_count(current_user=Depends(get_current_user)):
    """Okunmamış mesaj sayısı."""
    if _is_guest_role(current_user):
        return {"unread_count": sum(row["unread_count"] for row in await _guest_conversations(current_user))}
    query = {"tenant_id": current_user.tenant_id, "read": False}
    query["sender"] = "guest"

    count = await _db.guest_messages.count_documents(query)
    return {"unread_count": count}
