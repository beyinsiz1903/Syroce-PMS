"""Auto-split from hotel_services.py — backward-compatible sub-router."""

import hashlib
import logging
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException

from core.database import db
from core.security import get_current_user
from models.schemas import User, _ensure_hotel_context
from modules.pms_core.role_permission_service import require_op
from security.encrypted_lookup import decrypt_guest_doc

from ._common import (
    InvoiceItemSelection,
    _e,
    _safe_logo_src,
)

logger = logging.getLogger(__name__)
sub_router = APIRouter()


def _first_reservation_reference(*values) -> str:
    for value in values:
        cleaned = str(value or "").strip()
        if cleaned:
            return cleaned
    return ""


def _agency_reservation_reference_from_sources(
    booking: dict,
    *,
    raw_payload: dict | None = None,
    imported: dict | None = None,
) -> str:
    """Prefer the OTA/agency confirmation while retaining legacy fallbacks."""
    raw_payload = raw_payload or {}
    imported = imported or {}
    imported_raw = imported.get("raw_payload") or {}
    return _first_reservation_reference(
        booking.get("agency_reservation_number"),
        raw_payload.get("provider_number"),
        raw_payload.get("confirmation_number"),
        imported.get("agency_reservation_number"),
        imported_raw.get("provider_number"),
        imported_raw.get("confirmation_number"),
        imported.get("external_confirmation_number"),
        booking.get("external_confirmation"),
        booking.get("ota_confirmation"),
        booking.get("hr_number"),
        booking.get("external_reservation_id"),
    )


async def _resolve_agency_reservation_reference(booking: dict, tenant_id: str) -> str:
    """Resolve new bookings directly and older imports from retained provider data."""
    direct = _agency_reservation_reference_from_sources(booking)
    booking_id = str(booking.get("id") or "")
    external_id = str(booking.get("external_reservation_id") or "")
    raw_payload = None
    imported = None

    try:
        if external_id:
            raw_event = await db.raw_channel_events.find_one(
                {"tenant_id": tenant_id, "external_reservation_id": external_id},
                {"_id": 0, "raw_payload.provider_number": 1, "raw_payload.confirmation_number": 1},
                sort=[("received_at", -1)],
            )
            raw_payload = (raw_event or {}).get("raw_payload") or {}
    except Exception:  # legacy deployments may not have this collection/index yet
        raw_payload = None

    try:
        if booking_id:
            imported = await db.imported_reservations.find_one(
                {"tenant_id": tenant_id, "booking_id": booking_id},
                {"_id": 0, "agency_reservation_number": 1},
            )
            if not imported:
                imported = await db.cm_imported_reservations.find_one(
                    {"tenant_id": tenant_id, "pms_booking_id": booking_id},
                    {
                        "_id": 0,
                        "agency_reservation_number": 1,
                        "external_confirmation_number": 1,
                        "raw_payload.provider_number": 1,
                        "raw_payload.confirmation_number": 1,
                    },
                )
    except Exception:
        imported = None

    return (
        _agency_reservation_reference_from_sources(
            booking,
            raw_payload=raw_payload,
            imported=imported,
        )
        or direct
    )


def _invoice_note_with_agency_reference(note: str | None, reference: str) -> str:
    custom_note = str(note or "").strip()
    reference = str(reference or "").strip()
    if not reference or reference in custom_note:
        return custom_note
    reference_note = f"Acente rezervasyon no: {reference}"
    return f"{reference_note}\n{custom_note}" if custom_note else reference_note


def _invoice_charge_amount(charge: dict) -> float:
    for field in ("total", "charge_amount", "amount"):
        if field in charge and charge[field] is not None:
            return round(float(charge[field]), 2)
    return 0.0


def _charge_service_day(charge: dict) -> str:
    """The day the guest received the service, not the moment it was typed in.

    Night audit may run days late, so the hotel's open day and the wall clock
    differ; an invoice line must carry the service (business) day.
    """
    return str(charge.get("service_date") or charge.get("business_date") or charge.get("posted_at") or charge.get("created_at") or "")[:10]


def _invoice_charge_item(charge: dict) -> dict:
    return {
        "id": str(charge.get("id", "")),
        "description": charge.get("description") or charge.get("name") or charge.get("category") or "Masraf",
        "date": _charge_service_day(charge),
        "amount": _invoice_charge_amount(charge),
        "category": charge.get("charge_category") or charge.get("category") or charge.get("charge_type") or "other",
    }


def _merge_hotel_document_branding(settings: dict | None, tenant: dict | None) -> dict:
    """Resolve printable hotel branding without trusting placeholder defaults.

    Invoice settings own the uploaded logo and optional document contact data;
    the tenant profile owns the actual property identity.  A historical
    ``hotel_name='Hotel'`` placeholder must never hide the real property name.
    """
    settings = dict(settings or {})
    tenant = dict(tenant or {})
    tenant_name = tenant.get("property_name") or tenant.get("hotel_name") or tenant.get("name")
    configured_name = settings.get("hotel_name")
    settings["hotel_name"] = tenant_name or (configured_name if configured_name and configured_name.strip().lower() != "hotel" else None) or "Otel"
    settings["hotel_address"] = settings.get("hotel_address") or tenant.get("address") or ""
    settings["hotel_phone"] = settings.get("hotel_phone") or tenant.get("phone") or tenant.get("contact_phone") or ""
    settings["hotel_email"] = settings.get("hotel_email") or tenant.get("email") or tenant.get("contact_email") or ""
    settings["logo_data"] = settings.get("logo_data") or tenant.get("logo_data") or tenant.get("logo_url")
    return settings


def _format_document_date(value) -> str:
    raw = str(value or "")[:10]
    try:
        return datetime.fromisoformat(raw).strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return raw or "—"


def _format_document_money(value, currency: str = "TRY") -> str:
    """Format printable monetary values in the property's document locale."""
    try:
        amount = round(float(value or 0), 2)
    except (TypeError, ValueError):
        amount = 0.0

    formatted = f"{amount:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    currency_code = str(currency or "TRY").strip().upper()
    currency_label = "TL" if currency_code in {"TRY", "TL", "₺"} else currency_code
    return f"{formatted} {currency_label}".strip()


async def _load_reservation_charge_items(booking_id: str, tenant_id: str) -> list[dict]:
    """Read durable charge rows once, excluding voided and duplicate entries."""
    items: list[dict] = []
    seen_ids: set[str] = set()

    for collection in (db.folio_charges, db.extra_charges):
        cursor = collection.find(
            {
                "booking_id": booking_id,
                "tenant_id": tenant_id,
                "voided": {"$ne": True},
            },
            {"_id": 0},
        ).sort("created_at", 1)
        async for charge in cursor:
            if charge.get("voided"):
                continue
            # Existing-window debt allocation is not an additional service.
            # Only original revenue/tax lines can become invoice candidates.
            if charge.get("allocation_id") and charge.get("charge_category") == "split_adjustment":
                continue
            item = _invoice_charge_item(charge)
            if not item["id"] or item["id"] in seen_ids:
                continue
            seen_ids.add(item["id"])
            items.append(item)

    return items


def _is_posted_accommodation_charge(charge: dict) -> bool:
    """Return whether a ledger item is a nightly room posting.

    A reservation's ``total_amount`` is an estimate of the stay.  Once night
    audit has posted durable room charges, those postings are the authoritative
    accommodation amounts and must replace (not supplement) that estimate on
    an invoice.
    """
    category = str(charge.get("category") or "").strip().lower()
    return category == "room"


def _synthetic_accommodation_charge(booking: dict) -> dict | None:
    """Provide an accommodation candidate only before nightly postings exist."""
    total_amount = float(booking.get("total_amount") or 0)
    if total_amount <= 0:
        return None
    return {
        "id": "accommodation",
        "description": "Konaklama",
        "date": str(booking.get("check_in", ""))[:10],
        "amount": total_amount,
        "category": "room",
    }


async def _invoice_charge_candidates(booking: dict, tenant_id: str) -> list[dict]:
    """Build mutually-exclusive invoice candidates for a reservation.

    Do not combine the booking-level accommodation total with room charges
    posted by night audit; doing so invoices the same stay twice.
    """
    durable_charges = await _load_reservation_charge_items(str(booking["id"]), tenant_id)
    if any(_is_posted_accommodation_charge(charge) for charge in durable_charges):
        return durable_charges

    accommodation = _synthetic_accommodation_charge(booking)
    return ([accommodation] if accommodation else []) + durable_charges


@sub_router.get("/reservations/{booking_id}/invoice-pdf")
async def generate_invoice_pdf(
    booking_id: str,
    current_user: User = Depends(get_current_user),
):
    """Generate a PDF invoice from reservation folio."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    # Get booking
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadi")

    charge_items = await _load_reservation_charge_items(booking_id, tid)

    # Get payments
    payments = []
    async for p in db.payments.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0}).sort("created_at", 1):
        if not p.get("voided"):
            payments.append(p)

    # Get hotel settings
    settings = await db.hotel_settings.find_one({"tenant_id": tid}, {"_id": 0})
    if not settings:
        tenant = await db.tenants.find_one({"tenant_id": tid}, {"_id": 0})
        settings = {
            "hotel_name": tenant.get("property_name", "Hotel") if tenant else "Hotel",
            "hotel_address": tenant.get("address", "") if tenant else "",
            "hotel_phone": tenant.get("phone", "") if tenant else "",
            "hotel_email": tenant.get("email", "") if tenant else "",
            "tax_id": "",
            "tax_office": "",
            "logo_data": None,
            "invoice_footer": "",
            "currency_symbol": "₺",
        }

    # Get guest info
    guest = None
    if booking.get("guest_id"):
        guest = decrypt_guest_doc(await db.guests.find_one({"id": booking["guest_id"], "tenant_id": tid}, {"_id": 0}))

    # Build invoice data
    invoice_number = f"INV-{datetime.now(UTC).strftime('%Y%m%d')}-{booking_id[:8].upper()}"

    # Calculate totals
    total_payments = sum(p.get("amount", 0) for p in payments)

    # Also include accommodation total
    accommodation_total = booking.get("total_amount", 0)

    # Generate HTML for PDF
    currency = settings.get("currency_symbol", "₺")

    logo_html = ""
    safe_logo = _safe_logo_src(settings.get("logo_data"))
    if safe_logo:
        logo_html = f'<img src="{_e(safe_logo)}" style="max-height:80px;max-width:200px;" />'

    folio_rows = ""
    if accommodation_total > 0:
        folio_rows += f"""<tr>
            <td style="padding:8px;border-bottom:1px solid #eee;">Konaklama</td>
            <td style="padding:8px;border-bottom:1px solid #eee;">{_e(booking.get("check_in", ""))[:10]} - {_e(booking.get("check_out", ""))[:10]}</td>
            <td style="padding:8px;border-bottom:1px solid #eee;text-align:right;">{_e(currency)}{accommodation_total:,.2f}</td>
        </tr>"""

    for item in charge_items:
        folio_rows += f"""<tr>
            <td style="padding:8px;border-bottom:1px solid #eee;">{_e(item["description"])}</td>
            <td style="padding:8px;border-bottom:1px solid #eee;">{_e(item["date"])}</td>
            <td style="padding:8px;border-bottom:1px solid #eee;text-align:right;">{_e(currency)}{item["amount"]:,.2f}</td>
        </tr>"""

    payment_rows = ""
    for p in payments:
        method_label = {"cash": "Nakit", "card": "Kredi Karti", "bank_transfer": "Havale/EFT", "online": "Online"}.get(p.get("method", ""), p.get("method", ""))
        payment_rows += f"""<tr>
            <td style="padding:8px;border-bottom:1px solid #eee;">{_e(method_label)}</td>
            <td style="padding:8px;border-bottom:1px solid #eee;">{_e((p.get("created_at", ""))[:10])}</td>
            <td style="padding:8px;border-bottom:1px solid #eee;text-align:right;">{_e(currency)}{p.get("amount", 0):,.2f}</td>
        </tr>"""

    grand_total = accommodation_total + sum(item["amount"] for item in charge_items)
    balance = grand_total - total_payments

    guest_name = guest.get("name", booking.get("guest_name", "-")) if guest else booking.get("guest_name", "-")
    guest_email = guest.get("email", "") if guest else ""
    guest_phone = guest.get("phone", "") if guest else ""

    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
body {{ font-family: 'Segoe UI', Arial, sans-serif; margin:0; padding:40px; color:#333; font-size:13px; }}
.header {{ display:flex; justify-content:space-between; align-items:flex-start; margin-bottom:30px; border-bottom:3px solid #1a56db; padding-bottom:20px; }}
.hotel-info {{ text-align:right; }}
.hotel-name {{ font-size:22px; font-weight:700; color:#1a56db; }}
.invoice-title {{ font-size:28px; font-weight:700; color:#1a56db; margin:20px 0 10px; }}
.info-grid {{ display:grid; grid-template-columns:1fr 1fr; gap:20px; margin-bottom:25px; }}
.info-box {{ background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:16px; }}
.info-box h3 {{ margin:0 0 8px; font-size:13px; color:#64748b; text-transform:uppercase; letter-spacing:0.5px; }}
table {{ width:100%; border-collapse:collapse; margin-bottom:20px; }}
th {{ background:#f1f5f9; padding:10px 8px; text-align:left; font-weight:600; font-size:12px; color:#475569; text-transform:uppercase; }}
.total-row {{ font-weight:700; background:#f0f9ff; }}
.balance-row {{ font-weight:700; font-size:16px; background:#eff6ff; color:#1a56db; }}
.footer {{ margin-top:40px; padding-top:20px; border-top:2px solid #e2e8f0; text-align:center; color:#94a3b8; font-size:11px; }}
</style></head><body>

<div class="header">
    <div>{logo_html}</div>
    <div class="hotel-info">
        <div class="hotel-name">{_e(settings.get("hotel_name", ""))}</div>
        <div>{_e(settings.get("hotel_address", ""))}</div>
        <div>{_e(settings.get("hotel_phone", ""))}</div>
        <div>{_e(settings.get("hotel_email", ""))}</div>
        {f"<div>Vergi No: {_e(settings.get('tax_id', ''))}</div>" if settings.get("tax_id") else ""}
        {f"<div>Vergi Dairesi: {_e(settings.get('tax_office', ''))}</div>" if settings.get("tax_office") else ""}
    </div>
</div>

<div class="invoice-title">FATURA</div>
<div style="margin-bottom:20px;color:#64748b;">
    Fatura No: <strong>{_e(invoice_number)}</strong><br>
    Tarih: <strong>{datetime.now(UTC).strftime("%d.%m.%Y")}</strong>
</div>

<div class="info-grid">
    <div class="info-box">
        <h3>Misafir Bilgileri</h3>
        <div><strong>{_e(guest_name)}</strong></div>
        {f"<div>{_e(guest_email)}</div>" if guest_email else ""}
        {f"<div>{_e(guest_phone)}</div>" if guest_phone else ""}
    </div>
    <div class="info-box">
        <h3>Rezervasyon Bilgileri</h3>
        <div>Oda: <strong>{_e(booking.get("room_number", "-"))}</strong></div>
        <div>Giris: <strong>{_e((booking.get("check_in", ""))[:10])}</strong></div>
        <div>Cikis: <strong>{_e((booking.get("check_out", ""))[:10])}</strong></div>
    </div>
</div>

<h3 style="color:#1a56db;margin-bottom:8px;">Masraflar</h3>
<table>
    <thead><tr>
        <th>Aciklama</th>
        <th>Tarih</th>
        <th style="text-align:right;">Tutar</th>
    </tr></thead>
    <tbody>
        {folio_rows}
        <tr class="total-row">
            <td colspan="2" style="padding:10px 8px;">TOPLAM MASRAF</td>
            <td style="padding:10px 8px;text-align:right;">{_e(currency)}{grand_total:,.2f}</td>
        </tr>
    </tbody>
</table>

<h3 style="color:#1a56db;margin-bottom:8px;">Odemeler</h3>
<table>
    <thead><tr>
        <th>Odeme Yontemi</th>
        <th>Tarih</th>
        <th style="text-align:right;">Tutar</th>
    </tr></thead>
    <tbody>
        {payment_rows if payment_rows else '<tr><td colspan="3" style="padding:8px;text-align:center;color:#94a3b8;">Henuz odeme yok</td></tr>'}
        <tr class="total-row">
            <td colspan="2" style="padding:10px 8px;">TOPLAM ODEME</td>
            <td style="padding:10px 8px;text-align:right;">{_e(currency)}{total_payments:,.2f}</td>
        </tr>
    </tbody>
</table>

<table>
    <tr class="balance-row">
        <td colspan="2" style="padding:12px 8px;font-size:16px;">KALAN BAKIYE</td>
        <td style="padding:12px 8px;text-align:right;font-size:16px;">{_e(currency)}{balance:,.2f}</td>
    </tr>
</table>

<div class="footer">
    {_e(settings.get("invoice_footer", "") or "Bizi tercih ettiginiz icin tesekkur ederiz.")}
    <br><br>
    {_e(settings.get("hotel_name", ""))} | {_e(settings.get("hotel_address", ""))} | {_e(settings.get("hotel_phone", ""))}
</div>

</body></html>"""

    return {
        "success": True,
        "invoice_html": html,
        "invoice_number": invoice_number,
        "booking_id": booking_id,
        "guest_name": guest_name,
        "total_charges": grand_total,
        "total_payments": total_payments,
        "balance": balance,
    }


# ═══════════════════════════════════════════════════
# 6. GROUP FOLIO MERGING
# ═══════════════════════════════════════════════════


@sub_router.get("/reservations/{booking_id}/voucher")
async def generate_voucher(
    booking_id: str,
    current_user: User = Depends(get_current_user),
):
    from routers.reservation_detail import _reservation_financial_snapshot

    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadi")

    guest = None
    if booking.get("guest_id"):
        guest = decrypt_guest_doc(await db.guests.find_one({"id": booking["guest_id"], "tenant_id": tid}, {"_id": 0}))

    room = None
    if booking.get("room_id"):
        room = await db.rooms.find_one({"id": booking["room_id"], "tenant_id": tid}, {"_id": 0})

    settings = await db.hotel_settings.find_one({"tenant_id": tid}, {"_id": 0})
    tenant = await db.tenants.find_one({"id": tid}, {"_id": 0})
    if not tenant:
        tenant = await db.tenants.find_one({"tenant_id": tid}, {"_id": 0})
    settings = _merge_hotel_document_branding(settings, tenant)

    guest_name = guest.get("name", booking.get("guest_name", "-")) if guest else booking.get("guest_name", "-")
    nights = max(1, (datetime.fromisoformat(str(booking.get("check_out", ""))[:10]) - datetime.fromisoformat(str(booking.get("check_in", ""))[:10])).days)

    voucher_no = f"V-{datetime.now(UTC).strftime('%Y%m%d')}-{booking_id[:8].upper()}"
    safe_logo = _safe_logo_src(settings.get("logo_data"))
    logo_html = f'<img class="hotel-logo" src="{_e(safe_logo)}" alt="{_e(settings.get("hotel_name"))} logosu" />' if safe_logo else ""
    contact_parts = [settings.get("hotel_phone"), settings.get("hotel_email")]
    contact_line = " • ".join(str(part) for part in contact_parts if part)
    confirmation_no = booking.get("ota_confirmation") or booking.get("confirmation_number") or booking.get("reservation_number") or booking_id[:12]
    currency = booking.get("currency") or settings.get("currency") or "TRY"
    financials = await _reservation_financial_snapshot(tid, booking, database=db)
    total_amount = financials["gross_total"]
    paid_amount = financials["cash_collection_total"]
    balance = financials["reservation_total_due"]
    prior_paid_amount = financials.get("source_paid_amount", 0)
    non_cash_amount = round(total_amount - paid_amount - prior_paid_amount - balance, 2)
    settlement_note = (
        f'<div>İndirim, ikram, cari devir ve diğer mahsuplar: {_e(_format_document_money(non_cash_amount, currency))}</div>'
        if abs(non_cash_amount) > 0.005 else ""
    )
    prior_payment_note = (
        f'<div>Önceki sistemden devreden tahsilat: {_e(_format_document_money(prior_paid_amount, currency))}</div>'
        if abs(prior_paid_amount) > 0.005 else ""
    )
    special_requests_html = ""
    if booking.get("special_requests"):
        special_requests_html = f"""
        <div class="note-box">
            <div class="note-label">Özel İstekler</div>
            <div>{_e(booking.get("special_requests"))}</div>
        </div>"""

    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
* {{ box-sizing: border-box; }}
body {{ font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif; margin:0; padding:40px; color:#172033; font-size:13px; background:#f3f6fa; -webkit-font-smoothing:antialiased; }}
.voucher {{ background:#fff; border:1px solid #dbe3ee; border-radius:20px; padding:40px; max-width:780px; margin:0 auto; box-shadow:0 18px 50px rgba(15,23,42,.09); position:relative; overflow:hidden; }}
.voucher::before {{ content:""; position:absolute; inset:0 0 auto; height:6px; background:linear-gradient(90deg,#0f766e,#14b8a6,#2563eb); }}
.header {{ display:flex; align-items:center; justify-content:space-between; gap:28px; border-bottom:1px solid #dbe3ee; padding-bottom:26px; margin-bottom:28px; }}
.brand {{ display:flex; align-items:center; gap:16px; min-width:0; }}
.hotel-logo {{ display:block; max-height:68px; max-width:170px; object-fit:contain; }}
.hotel-name {{ font-size:23px; line-height:1.15; font-weight:750; color:#0f172a; letter-spacing:-.35px; }}
.hotel-address {{ font-size:11px; line-height:1.5; color:#64748b; margin-top:5px; max-width:330px; }}
.document-meta {{ text-align:right; flex:0 0 auto; }}
.eyebrow {{ color:#0f766e; font-size:10px; font-weight:750; letter-spacing:1.5px; text-transform:uppercase; }}
.voucher-title {{ font-size:20px; line-height:1.2; font-weight:750; color:#172033; margin-top:5px; letter-spacing:-.2px; }}
.voucher-no {{ display:inline-block; font-size:11px; color:#475569; margin-top:9px; background:#f1f5f9; border-radius:999px; padding:6px 10px; }}
.summary {{ display:flex; justify-content:space-between; align-items:center; gap:16px; background:linear-gradient(135deg,#ecfdf5,#eff6ff); border:1px solid #cfe8e2; border-radius:14px; padding:15px 18px; margin-bottom:20px; }}
.summary-label {{ font-size:10px; text-transform:uppercase; letter-spacing:.9px; font-weight:700; color:#64748b; }}
.summary-value {{ font-size:16px; font-weight:750; color:#0f172a; margin-top:3px; }}
.stay-pill {{ color:#0f766e; background:#fff; border:1px solid #b7dfd7; border-radius:999px; padding:8px 12px; font-weight:700; white-space:nowrap; }}
.info-grid {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; }}
.info-item {{ padding:14px 16px; background:#f8fafc; border:1px solid #edf1f6; border-radius:12px; min-height:72px; }}
.info-label {{ font-size:10px; color:#64748b; text-transform:uppercase; letter-spacing:.65px; font-weight:700; }}
.info-value {{ font-size:14px; line-height:1.35; font-weight:650; color:#172033; margin-top:6px; }}
.price-summary {{ display:grid; grid-template-columns:repeat(3,1fr); gap:12px; margin-top:16px; }}
.price-item {{ padding:15px 16px; border:1px solid #dbe3ee; border-radius:12px; background:#fff; }}
.price-item.total {{ background:#eff6ff; border-color:#bfdbfe; }}
.price-item.paid {{ background:#ecfdf5; border-color:#bbf7d0; }}
.price-item.balance {{ background:#fff7ed; border-color:#fed7aa; }}
.price-label {{ font-size:10px; color:#64748b; text-transform:uppercase; letter-spacing:.65px; font-weight:700; }}
.price-value {{ margin-top:6px; color:#172033; font-size:16px; font-weight:750; }}
.price-item.paid .price-value {{ color:#047857; }}
.price-item.balance .price-value {{ color:#c2410c; }}
.note-box {{ padding:14px 16px; background:#fffbeb; border:1px solid #fde68a; border-radius:12px; margin-top:16px; color:#78350f; line-height:1.5; }}
.note-label {{ font-size:10px; text-transform:uppercase; letter-spacing:.65px; font-weight:750; margin-bottom:4px; }}
.footer {{ text-align:center; margin-top:28px; padding-top:20px; border-top:1px solid #dbe3ee; color:#64748b; font-size:10px; line-height:1.7; }}
.footer strong {{ color:#334155; }}
@media (max-width:620px) {{ body {{ padding:12px; }} .voucher {{ padding:26px 20px; border-radius:14px; }} .header {{ display:block; }} .document-meta {{ text-align:left; margin-top:20px; }} .info-grid, .price-summary {{ grid-template-columns:1fr; }} }}
@media print {{ @page {{ size:A4; margin:14mm; }} body {{ padding:0; background:#fff; }} .voucher {{ max-width:none; box-shadow:none; border-color:#cbd5e1; }} }}
</style></head><body>
<div class="voucher">
    <div class="header">
        <div class="brand">
            {logo_html}
            <div>
                <div class="hotel-name">{_e(settings.get("hotel_name"))}</div>
                {f'<div class="hotel-address">{_e(settings.get("hotel_address"))}</div>' if settings.get("hotel_address") else ""}
            </div>
        </div>
        <div class="document-meta">
            <div class="eyebrow">Rezervasyon Belgesi</div>
            <div class="voucher-title">Konaklama Voucher’ı</div>
            <div class="voucher-no">Voucher No: {_e(voucher_no)}</div>
        </div>
    </div>
    <div class="summary">
        <div><div class="summary-label">Sayın Misafirimiz</div><div class="summary-value">{_e(guest_name)}</div></div>
        <div class="stay-pill">{nights} gece konaklama</div>
    </div>
    <div class="info-grid">
        <div class="info-item"><div class="info-label">Rezervasyon Numarası</div><div class="info-value">{_e(confirmation_no)}</div></div>
        <div class="info-item"><div class="info-label">Oda / Tip</div><div class="info-value">{_e(booking.get("room_number", room.get("room_number", "-") if room else "-"))} / {_e(room.get("room_type", "") if room else booking.get("room_type", ""))}</div></div>
        <div class="info-item"><div class="info-label">Giriş Tarihi</div><div class="info-value">{_e(_format_document_date(booking.get("check_in")))}</div></div>
        <div class="info-item"><div class="info-label">Çıkış Tarihi</div><div class="info-value">{_e(_format_document_date(booking.get("check_out")))}</div></div>
        <div class="info-item"><div class="info-label">Misafir Sayısı</div><div class="info-value">{int(booking.get("adults", 1) or 0)} yetişkin · {int(booking.get("children", 0) or 0)} çocuk</div></div>
        <div class="info-item"><div class="info-label">Konaklama Planı</div><div class="info-value">{_e(booking.get("rate_plan") or "Standart")}</div></div>
    </div>
    <div class="price-summary">
        <div class="price-item total"><div class="price-label">Konaklama ve Ekstralar</div><div class="price-value">{_e(_format_document_money(total_amount, currency))}</div></div>
        <div class="price-item paid"><div class="price-label">Net Tahsilat (PMS)</div><div class="price-value">{_e(_format_document_money(paid_amount, currency))}</div></div>
        <div class="price-item balance"><div class="price-label">PMS Hesabında Kalan</div><div class="price-value">{_e(_format_document_money(balance, currency))}</div></div>
    </div>
    <div class="note-box">
        <div>Konaklama: {_e(_format_document_money(financials["accommodation_total"], currency))} · Ekstralar: {_e(_format_document_money(financials["additional_charge_total"], currency))}</div>
        {settlement_note}
        {prior_payment_note}
        <div>İadeler tahsilattan düşülmüştür. Kanalın bildirdiği ve henüz PMS hesabına işlenmeyen ön ödemeler bu tahsilata dahil değildir.</div>
    </div>
    {special_requests_html}
    <div class="footer">
        <div>Bu belge <strong>{_e(settings.get("hotel_name"))}</strong> tarafından elektronik olarak düzenlenmiştir.</div>
        {f"<div>{_e(contact_line)}</div>" if contact_line else ""}
        <div>Düzenlenme tarihi: {datetime.now(UTC).strftime("%d.%m.%Y %H:%M UTC")}</div>
    </div>
</div>
</body></html>"""

    return {
        "success": True,
        "voucher_html": html,
        "voucher_no": voucher_no,
        "total_amount": total_amount,
        "paid_amount": paid_amount,
        "balance": balance,
        "non_cash_amount": non_cash_amount,
        "prior_paid_amount": prior_paid_amount,
        "currency": str(currency).upper(),
    }


# ═══════════════════════════════════════════════════
# 12. ADVANCED INVOICE WITH ITEM SELECTION
# ═══════════════════════════════════════════════════


@sub_router.post("/reservations/{booking_id}/generate-invoice")
async def generate_custom_invoice(
    booking_id: str,
    body: InvoiceItemSelection,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_charge")),  # v97 DW
):
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadi")

    guest = None
    if booking.get("guest_id"):
        guest = decrypt_guest_doc(await db.guests.find_one({"id": booking["guest_id"], "tenant_id": tid}, {"_id": 0}))

    settings = await db.hotel_settings.find_one({"tenant_id": tid}, {"_id": 0})
    if not settings:
        tenant = await db.tenants.find_one({"tenant_id": tid}, {"_id": 0})
        settings = {
            "hotel_name": tenant.get("property_name", "Hotel") if tenant else "Hotel",
            "hotel_address": tenant.get("address", "") if tenant else "",
            "hotel_phone": tenant.get("phone", "") if tenant else "",
            "hotel_email": tenant.get("email", "") if tenant else "",
            "tax_id": "",
            "tax_office": "",
            "currency_symbol": "₺",
            "invoice_footer": "",
        }

    all_charges = await _invoice_charge_candidates(booking, tid)

    if body.selected_charge_ids:
        requested_ids = set(body.selected_charge_ids)
        selected = [c for c in all_charges if c["id"] in requested_ids]
        resolved_ids = {c["id"] for c in selected}
        if resolved_ids != requested_ids:
            raise HTTPException(
                status_code=409,
                detail="Invoice charge selection changed; refresh and try again",
            )
    else:
        selected = all_charges

    currency = settings.get("currency_symbol", "₺")
    grand_total = sum(c["amount"] for c in selected)
    # Aynı kalemlerle tekrar basım (ör. Depozito Takibi'nde her tıklama)
    # yeni fatura kaydı açmaz; mevcut kayıt ve numarası yeniden kullanılır.
    selection_key = hashlib.sha256("|".join(sorted(str(c["id"]) for c in selected)).encode()).hexdigest()
    invoice_key = {
        "tenant_id": tid,
        "booking_id": booking_id,
        "selection_key": selection_key,
        "total": grand_total,
    }
    existing_invoice = await db.invoices.find_one(invoice_key, {"_id": 0, "invoice_number": 1})
    invoice_number = (existing_invoice or {}).get("invoice_number") or f"INV-{datetime.now(UTC).strftime('%Y%m%d%H%M')}-{booking_id[:6].upper()}"
    agency_reservation_number = await _resolve_agency_reservation_reference(booking, tid)
    invoice_note = _invoice_note_with_agency_reference(
        body.invoice_note,
        agency_reservation_number,
    )

    guest_name = body.billing_name or (guest.get("name", booking.get("guest_name", "-")) if guest else booking.get("guest_name", "-"))

    charge_rows = ""
    for c in selected:
        charge_rows += f"""<tr>
            <td style="padding:10px 12px;border-bottom:1px solid #f1f5f9;">{_e(c["description"])}</td>
            <td style="padding:10px 12px;border-bottom:1px solid #f1f5f9;text-align:center;">{_e(c["date"])}</td>
            <td style="padding:10px 12px;border-bottom:1px solid #f1f5f9;text-align:right;font-weight:600;">{_e(currency)}{c["amount"]:,.2f}</td>
        </tr>"""

    logo_html = ""
    safe_logo = _safe_logo_src(settings.get("logo_data"))
    if safe_logo:
        logo_html = f'<img src="{_e(safe_logo)}" style="max-height:70px;max-width:180px;" />'

    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
body {{ font-family: 'Segoe UI', Arial, sans-serif; margin:0; padding:0; color:#1e293b; font-size:13px; background:#fff; }}
.page {{ max-width:800px; margin:0 auto; padding:40px; }}
.header {{ display:flex; justify-content:space-between; align-items:flex-start; padding-bottom:24px; border-bottom:3px solid #1a56db; margin-bottom:28px; }}
.hotel-info {{ text-align:right; }}
.hotel-name {{ font-size:20px; font-weight:700; color:#1a56db; margin-bottom:4px; }}
.hotel-detail {{ font-size:11px; color:#64748b; line-height:1.6; }}
.invoice-badge {{ display:inline-block; background:linear-gradient(135deg,#1a56db,#3b82f6); color:#fff; padding:6px 16px; border-radius:6px; font-size:18px; font-weight:700; letter-spacing:1px; margin-bottom:12px; }}
.invoice-meta {{ color:#64748b; font-size:12px; line-height:1.8; }}
.invoice-meta strong {{ color:#1e293b; }}
.bill-grid {{ display:grid; grid-template-columns:1fr 1fr; gap:20px; margin-bottom:28px; }}
.bill-box {{ background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:16px; }}
.bill-box h4 {{ margin:0 0 8px; font-size:11px; color:#64748b; text-transform:uppercase; letter-spacing:0.5px; font-weight:600; }}
.bill-box p {{ margin:2px 0; font-size:13px; }}
table {{ width:100%; border-collapse:collapse; margin-bottom:24px; }}
thead th {{ background:#f1f5f9; padding:10px 12px; text-align:left; font-weight:600; font-size:11px; color:#475569; text-transform:uppercase; letter-spacing:0.5px; }}
.total-section {{ background:#f0f9ff; border:2px solid #bfdbfe; border-radius:8px; padding:16px; text-align:right; }}
.total-section .grand {{ font-size:20px; font-weight:700; color:#1a56db; }}
.footer {{ margin-top:40px; padding-top:20px; border-top:2px solid #e2e8f0; text-align:center; color:#94a3b8; font-size:10px; line-height:1.8; }}
</style></head><body>
<div class="page">
    <div class="header">
        <div>{logo_html}<div class="invoice-badge">FATURA</div>
            <div class="invoice-meta">Fatura No: <strong>{_e(invoice_number)}</strong><br>Tarih: <strong>{datetime.now(UTC).strftime("%d.%m.%Y")}</strong></div>
        </div>
        <div class="hotel-info">
            <div class="hotel-name">{_e(settings.get("hotel_name", ""))}</div>
            <div class="hotel-detail">
                {_e(settings.get("hotel_address", ""))}<br>
                Tel: {_e(settings.get("hotel_phone", ""))}<br>
                {_e(settings.get("hotel_email", ""))}
                {f"<br>Vergi No: {_e(settings.get('tax_id', ''))}" if settings.get("tax_id") else ""}
                {f"<br>V.D.: {_e(settings.get('tax_office', ''))}" if settings.get("tax_office") else ""}
            </div>
        </div>
    </div>

    <div class="bill-grid">
        <div class="bill-box">
            <h4>Fatura Edilen</h4>
            <p><strong>{_e(guest_name)}</strong></p>
            {f"<p>Vergi No: {_e(body.billing_tax_id)}</p>" if body.billing_tax_id else ""}
            {f"<p>V.D.: {_e(body.billing_tax_office)}</p>" if body.billing_tax_office else ""}
            {f"<p>{_e(body.billing_address)}</p>" if body.billing_address else ""}
            {f"<p>{_e(body.billing_email)}</p>" if body.billing_email else ""}
        </div>
        <div class="bill-box">
            <h4>Konaklama Bilgileri</h4>
            <p>Oda: <strong>{_e(booking.get("room_number", "-"))}</strong></p>
            <p>Giris: <strong>{_e(str(booking.get("check_in", ""))[:10])}</strong></p>
            <p>Cikis: <strong>{_e(str(booking.get("check_out", ""))[:10])}</strong></p>
            <p>Rez. No: <strong>{_e(agency_reservation_number or booking_id[:12])}</strong></p>
        </div>
    </div>

    <table>
        <thead><tr><th>Aciklama</th><th style="text-align:center;">Tarih</th><th style="text-align:right;">Tutar</th></tr></thead>
        <tbody>{charge_rows}</tbody>
    </table>

    <div class="total-section">
        <div class="grand">TOPLAM: {_e(currency)}{grand_total:,.2f}</div>
    </div>

    {f'<div style="margin-top:16px;padding:12px;background:#fffbeb;border-radius:8px;font-size:12px;white-space:pre-line;">{_e(invoice_note)}</div>' if invoice_note else ""}

    <div class="footer">
        {_e(settings.get("invoice_footer", "") or "Bizi tercih ettiginiz icin tesekkur ederiz.")}<br>
        {_e(settings.get("hotel_name", ""))} | {_e(settings.get("hotel_address", ""))} | {_e(settings.get("hotel_phone", ""))}
    </div>
</div>
</body></html>"""

    await db.invoices.update_one(
        invoice_key,
        {
            "$set": {
                "billing_name": guest_name,
                "billing_tax_id": body.billing_tax_id,
                "agency_reservation_number": agency_reservation_number,
                "notes": invoice_note,
                "item_count": len(selected),
                "updated_at": datetime.now(UTC).isoformat(),
            },
            "$setOnInsert": {
                "id": str(uuid.uuid4()),
                "invoice_number": invoice_number,
                "created_at": datetime.now(UTC).isoformat(),
                "created_by": current_user.name,
            },
        },
        upsert=True,
    )

    return {
        "success": True,
        "invoice_html": html,
        "invoice_number": invoice_number,
        "total": grand_total,
        "all_charges": all_charges,
    }


# ═══════════════════════════════════════════════════
# 13. GET INVOICE CHARGES (for frontend item selection)
# ═══════════════════════════════════════════════════


@sub_router.get("/reservations/{booking_id}/invoice-charges")
async def get_invoice_charges(
    booking_id: str,
    current_user: User = Depends(get_current_user),
):
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadi")

    charges = await _invoice_charge_candidates(booking, tid)

    agency_reservation_number = await _resolve_agency_reservation_reference(booking, tid)
    return {
        "charges": charges,
        "agency_reservation_number": agency_reservation_number,
    }


# ═══════════════════════════════════════════════════
# 14. ROOM CHANGE WITH ROOM TYPE FILTER AND PRICING
# ═══════════════════════════════════════════════════
