"""Welcome e-mail a hotel sends to a guest before arrival.

Goes out through the hotel's own mail account (messaging settings). It only
reports "sent" when that account accepted the message; with no account, or one
in test mode, it says so instead.
"""

from __future__ import annotations

import html
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException

from modules.messaging.automation import _build_template_variables
from modules.messaging.providers import ProviderMode
from modules.messaging.service import MessagingService

SENDABLE_STATUSES = {"confirmed", "guaranteed"}


def build_welcome_email(variables: dict) -> tuple[str, str]:
    """Subject and HTML, from what the hotel has actually recorded."""
    hotel = variables["otel_adi"] or "Otelimiz"
    v = {key: html.escape(str(value or ""), quote=True) for key, value in variables.items()}
    hotel_html = html.escape(hotel, quote=True)
    rows = [("Giriş", v["giris_tarihi"]), ("Çıkış", v["cikis_tarihi"]), ("Rezervasyon no", v["konfirmasyon_no"])]
    contact = [("Telefon", v["telefon"]), ("E-posta", v["email"]), ("Adres", v["adres"])]
    details = "<br>".join(f"<strong>{label}:</strong> {value}" for label, value in rows if value)
    contacts = "<br>".join(f"<strong>{label}:</strong> {value}" for label, value in contact if value)
    body = (
        '<div style="font-family:Arial,sans-serif;line-height:1.6;color:#333;max-width:600px;margin:0 auto">'
        f"<h2>{hotel_html}</h2>"
        f"<p>Sayın {v['misafir_adi'] or 'Misafirimiz'},</p>"
        "<p>Rezervasyonunuz için teşekkür ederiz. Sizi ağırlamak için sabırsızlanıyoruz.</p>"
        f"<p>{details}</p>"
        + (f"<p>Sorularınız için bize ulaşabilirsiniz:<br>{contacts}</p>" if contacts else "")
        + f"<p>Görüşmek üzere,<br><strong>{hotel_html}</strong></p></div>"
    )
    subject = " ".join(f"{hotel} sizi bekliyor".split())
    return subject, body


async def send_welcome_email(db, tenant_id: str, booking_id: str, actor_id: str) -> dict:
    from core.email import _is_valid_email
    from security.encrypted_lookup import decrypt_guest_doc

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tenant_id}, {"_id": 0})
    if not booking:
        raise HTTPException(404, "Rezervasyon bulunamadı")
    if booking.get("status") not in SENDABLE_STATUSES:
        raise HTTPException(409, "Hoş geldin e-postası yalnız giriş bekleyen rezervasyonlara gönderilir")
    guest = decrypt_guest_doc(await db.guests.find_one({"id": booking.get("guest_id"), "tenant_id": tenant_id}, {"_id": 0}))
    if not guest:
        raise HTTPException(404, "Misafir bulunamadı")
    recipient = str(guest.get("email") or "").strip()
    if not _is_valid_email(recipient):
        raise HTTPException(400, "Misafirin geçerli bir e-posta adresi yok")

    service = MessagingService(db)
    config = await service._get_provider_config(tenant_id, "smtp_email")
    if not config:
        raise HTTPException(409, "E-posta gönderilmedi: otelin e-posta hesabı Mesajlaşma ayarlarında tanımlı değil")
    if service._resolve_mode(config) != ProviderMode.LIVE:
        raise HTTPException(409, "E-posta gönderilmedi: otelin e-posta hesabı test modunda")

    tenant = await db.tenants.find_one({"id": tenant_id}, {"_id": 0})
    subject, body = build_welcome_email(_build_template_variables(booking, guest, None, tenant))
    result = await service.send_message(
        tenant_id, "email", recipient, body=body, subject=subject,
        booking_id=booking_id, guest_id=booking.get("guest_id"), use_case="welcome_email",
    )
    if result.get("outcome_unknown"):
        raise HTTPException(502, "E-postanın ulaşıp ulaşmadığı belli değil. Yeniden göndermeden önce gönderim kayıtlarına bakın")
    if not result.get("success"):
        if result.get("error") == "Recipient opted out":
            raise HTTPException(409, "E-posta gönderilmedi: misafir ileti almak istemediğini bildirmiş")
        raise HTTPException(502, "E-posta gönderilemedi. Mesajlaşma ayarlarındaki e-posta hesabını kontrol edin")

    await db.pre_arrival_communications.insert_one({
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "booking_id": booking_id,
        "guest_id": booking.get("guest_id"),
        "communication_type": "welcome_email",
        "subject": subject,
        "message": body,
        "delivery_id": result.get("delivery_id"),
        "sent_at": datetime.now(UTC).isoformat(),
        "sent_by": actor_id,
        "opened": False,
        "clicked": False,
    })
    return {"success": True, "message": "Hoş geldin e-postası gönderildi", "delivery_id": result.get("delivery_id")}
