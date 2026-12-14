"""Auto-split from reports.py — backward-compatible sub-router."""

import asyncio
import logging
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from datetime import date as date_type

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPBearer

from core.business_date_service import (
    ensure_business_date_initialized,
)
from core.database import db
from core.helpers import require_module
from core.report_cache import BASIC_DASHBOARD_CACHE_PREFIX
from core.reservation_occupancy import individual_guest_departure
from core.security import get_current_user
from models.schemas import User
from modules.pms_core.report_money import currency_code, money, resolve_ledger_currencies, rounded
from modules.pms_core.reporting_dates import date_period_match
from modules.pms_core.reporting_financials import (
    REPORTING_CURRENCY,
    deduplicate_report_payments,
    effective_folio_payment,
    is_valid_payment,
    report_payment_calendar_match,
    report_payment_day_match,
    report_payment_period_match,
    reporting_collection_amount,
)
from modules.pms_core.reporting_ledger import charge_amount as ledger_charge_amount
from modules.pms_core.reporting_ledger import charge_category, posted_revenue_rows
from modules.pms_core.revenue_categories import FNB_CATEGORIES as FNB_CHARGE_CATEGORIES
from modules.pms_core.role_permission_service import require_op
from modules.pms_core.room_revenue_reporting import room_period_performance
from modules.pms_core.stay_night_metrics import (
    calculate_stay_night_metrics,
    is_physical_room,
    load_stay_night_metrics,
    reservation_party_counts,
    room_block_overlap_match,
    stay_overlap_match,
    with_checkin_business_date_evidence,
)

security = HTTPBearer()

try:
    from domains.pms.night_audit_module import AuditStatus, AutomaticPosting, NightAuditRecord
except ImportError:
    NightAuditRecord = None
    AuditStatus = None
    AutomaticPosting = None


try:
    from infra.logging_service import get_logging_service
except ImportError:
    get_logging_service = None

try:
    from cache_manager import cached
except ImportError:

    def cached(ttl=300, key_prefix=""):
        def decorator(func):
            return func

        return decorator


logger = logging.getLogger(__name__)
sub_router = APIRouter()


NON_CASH_PAYMENT_METHODS = {"discount", "city_ledger", "complimentary", "correction", "ar"}
IN_HOUSE_STATUSES = {"checked_in", "in_house", "checked_out"}
ARRIVAL_STATUSES = {"confirmed", "guaranteed", "checked_in", "checked_out"}
ROOM_CHARGE_CATEGORIES = {"room", "accommodation", "room_charge"}
_FX_RECEIPT_RE = re.compile(
    r"\[Döviz Çevirici\]\s*[\d.,]+\s+[A-Z]{3}\s*=\s*([\d.,]+)\s+([A-Z]{3})",
    re.IGNORECASE,
)


def _received_payment_amount(payment: dict, fallback_currency: str = "TRY") -> dict:
    """Return the currency physically received, not the booking ledger currency."""
    def _signed(amount: float) -> float:
        return -amount if str(payment.get("payment_type") or "").strip().lower() == "refund" and amount > 0 else amount

    structured_amount = payment.get("received_amount")
    structured_currency = payment.get("received_currency")
    if structured_amount is not None and structured_currency:
        try:
            amount = float(structured_amount)
            return {"amount": _signed(amount), "currency": _currency_code(structured_currency)}
        except (TypeError, ValueError):
            pass
    match = _FX_RECEIPT_RE.search(str(payment.get("notes") or ""))
    if match:
        try:
            return {"amount": _signed(float(match.group(1).replace(",", "."))), "currency": match.group(2).upper()}
        except ValueError:
            pass
    return {
        "amount": _signed(float(payment.get("amount") or 0)),
        "currency": str(payment.get("currency") or fallback_currency or "TRY").upper(),
    }


def _currency_code(value, fallback: str = "TRY") -> str:
    code = str(value or fallback or "TRY").strip().upper()
    return code if len(code) == 3 and code.isalpha() else str(fallback or "TRY").upper()


def _add_currency_amount(target: dict[str, float], currency, amount) -> None:
    from modules.pms_core.report_money import add_amount

    code = _currency_code(currency)
    add_amount(target, code, amount or 0)


def _currency_breakdown(rows: list[dict], amount_getter, currency_getter) -> dict[str, float]:
    from modules.pms_core.report_money import rounded_totals

    totals: dict[str, float] = {}
    for row in rows:
        _add_currency_amount(totals, currency_getter(row), amount_getter(row))
    return {code: amount for code, amount in rounded_totals(totals).items() if amount != 0}


def _merge_currency_breakdowns(*breakdowns: dict[str, float]) -> dict[str, float]:
    from modules.pms_core.report_money import rounded_totals

    totals: dict[str, float] = {}
    for breakdown in breakdowns:
        for currency, amount in (breakdown or {}).items():
            _add_currency_amount(totals, currency, amount)
    return {code: amount for code, amount in rounded_totals(totals).items() if amount != 0}


def _single_currency_amount(breakdown: dict[str, float]) -> float:
    """Legacy scalar compatibility without ever adding unlike currencies."""
    values = [float(amount) for amount in (breakdown or {}).values() if float(amount) != 0]
    return rounded(values[0]) if len(values) == 1 else 0.0


def _normalized_room_status(value) -> str:
    """Map legacy/localized room states into the report's canonical buckets."""
    status = str(value or "available").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "checked_in": "occupied",
        "dolu": "occupied",
        "in_house": "occupied",
        "kirli": "dirty",
        "cleaning": "dirty",
        "temizlikte": "dirty",
        "repair": "maintenance",
        "bakim": "maintenance",
        "bakım": "maintenance",
        "blocked": "out_of_order",
        "ooo": "out_of_order",
        "sale_closed": "out_of_order",
        "clean": "available",
        "inspected": "available",
        "ready": "available",
        "bos": "available",
        "boş": "available",
    }
    return aliases.get(
        status,
        status if status in {"available", "occupied", "dirty", "maintenance", "out_of_order"} else "out_of_order",
    )


def _normalized_nationality(value) -> str:
    """Return one human-readable bucket for common country aliases.

    Guest imports may contain ISO-2, ISO-3, Turkish/English names or arbitrary
    casing.  Reports must not count the same nationality as several countries.
    """
    raw = " ".join(str(value or "").strip().split())
    if not raw:
        return "Belirtilmemiş"
    key = "".join(
        char for char in unicodedata.normalize("NFKD", raw.casefold())
        if not unicodedata.combining(char)
    ).replace("ı", "i").replace(".", "")
    aliases = {
        "tr": "Türkiye", "tur": "Türkiye", "turkiye": "Türkiye", "turkey": "Türkiye",
        "sa": "Suudi Arabistan", "sau": "Suudi Arabistan", "saudi arabia": "Suudi Arabistan", "suudi arabistan": "Suudi Arabistan",
        "cn": "Çin", "chn": "Çin", "china": "Çin", "cin": "Çin",
        "il": "İsrail", "isr": "İsrail", "israel": "İsrail", "israil": "İsrail",
        "ch": "İsviçre", "che": "İsviçre", "switzerland": "İsviçre", "isvicre": "İsviçre",
    }
    return aliases.get(key, raw.upper() if len(raw) in {2, 3} else raw.title())


def _normalized_room_type(value) -> str:
    """Normalize known legacy room-type spelling variants for reporting only."""
    raw = " ".join(str(value or "Standart").strip().split())
    folded = "".join(
        char for char in unicodedata.normalize("NFKD", raw.casefold())
        if not unicodedata.combining(char)
    ).replace("ı", "i")
    key = re.sub(r"[^\w]+", "", folded)
    aliases = {
        "standard": "Standart",
        "standart": "Standart",
        "jakuziliagacev": "Jakuzili ağaç ev",
        "jakuzisizagacev": "Jakuzisiz ağaç ev",
        "dublexagacev": "Dubleks ağaç ev",
        "dubleksagacev": "Dubleks ağaç ev",
        "suitodajakuzilivesomineli": "Jakuzili ve şömineli süit",
        "suitodaoturmaodasijakuzisomine": "Jakuzili ve şömineli süit",
    }
    return aliases.get(key, raw)


async def _revenue_attribution(tenant_id: str, charges: list[dict], bookings: list[dict]) -> tuple[list[dict], dict[str, dict]]:
    """Attribute the posting cohort, not just this period's arriving stays.

    Late adjustments/refunds and folio-only charges still belong to their
    authorized booking. Missing links remain explicitly unassigned; never
    invent a direct booking or discard revenue from the breakdown.
    """
    folio_ids = sorted({str(row["folio_id"]) for row in charges if row.get("folio_id") and not row.get("booking_id")})
    folios = await db.folios.find(
        {"tenant_id": tenant_id, "id": {"$in": folio_ids}}, {"_id": 0, "id": 1, "booking_id": 1},
    ).to_list(None) if folio_ids else []
    folio_booking_ids = {str(row["id"]): row.get("booking_id") for row in folios}
    charges = [{**row, "booking_id": row.get("booking_id") or folio_booking_ids.get(str(row.get("folio_id")))} for row in charges]
    booking_map = {str(row["id"]): row for row in bookings if row.get("id")}
    missing_ids = sorted({str(row["booking_id"]) for row in charges if row.get("booking_id") and str(row["booking_id"]) not in booking_map})
    if missing_ids:
        related = await db.bookings.find(
            {"tenant_id": tenant_id, "id": {"$in": missing_ids}},
            {"_id": 0, "id": 1, "room_id": 1, "room_type": 1, "room_type_id": 1, "booking_source": 1},
        ).to_list(None)
        booking_map.update({str(row["id"]): row for row in related})
    return charges, booking_map


def _invoice_payment_state_match(states: list[str]) -> dict:
    """New payment_status wins; legacy invoices keep payment state in status."""
    return {"$or": [{"payment_status": {"$in": states}}, {"payment_status": {"$in": [None, ""]}, "status": {"$in": states}}]}


def _date_part(value) -> str:
    """Return the ISO calendar date for date-only and datetime values."""
    if value is None:
        return ""
    if isinstance(value, (datetime, date_type)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    return str(value)[:10]


def _booking_occupied_on(booking: dict, target_date: str) -> bool:
    """Whether a booking represents an actual occupied room-night.

    Hotel stays use a half-open interval: arrival is included, departure is not.
    Confirmed bookings are arrivals, not in-house guests. Historical checked-out
    bookings remain visible for the nights they actually occupied the room.
    """
    status = str(booking.get("status") or "").lower()
    if status not in IN_HOUSE_STATUSES:
        return False
    check_in = _date_part(booking.get("check_in"))
    check_out = _date_part(booking.get("check_out"))
    if not check_in or not check_out or not (check_in <= target_date < check_out):
        return False

    # ``checked_in_at`` is a wall-clock audit timestamp. It must not be used as
    # the hotel calendar date: a property can legitimately operate on an older
    # PMS business date (for example after an interrupted night audit). In that
    # case comparing its real timestamp with ``target_date`` hides a guest who
    # is visibly checked in. The scheduled stay plus checked-in status is the
    # canonical occupancy interval; an actual checkout can still shorten it.
    actual_out = _date_part(booking.get("checked_out_business_date") or booking.get("checked_out_at"))
    if actual_out and target_date >= actual_out:
        return False
    return True


def _guest_display_name(guest: dict | None, booking: dict) -> str:
    if guest:
        name = guest.get("name") or f"{guest.get('first_name', '')} {guest.get('last_name', '')}".strip()
        if name:
            return str(name).strip()
    return str(booking.get("guest_name") or booking.get("primary_guest_name") or "Misafir bilgisi eksik").strip()


def _guest_identity(guest: dict | None, booking: dict) -> tuple[str | None, str | None]:
    guest = guest or {}
    national_id = (
        guest.get("national_id")
        or guest.get("tc_identity_number")
        or guest.get("identity_number")
        or guest.get("id_number")
        or booking.get("national_id")
        or booking.get("tc_identity_number")
        or booking.get("id_number")
    )
    passport = guest.get("passport_number") or booking.get("passport_number")
    if str(guest.get("id_type") or "").lower() == "passport" and not passport:
        passport = guest.get("id_number")
    return national_id, passport


def _payment_method(payment: dict) -> str:
    return str(payment.get("payment_method") or payment.get("method") or "other").strip().lower()


def _payment_is_effective(payment: dict) -> bool:
    return is_valid_payment(payment)


def _payment_is_collection(payment: dict) -> bool:
    """Return whether a payment row represents money actually collected.

    Discounts, complimentary stays and city-ledger transfers settle a folio but
    never enter a physical/virtual cashier.  Mixing those rows into the cash
    movements table made its row total disagree with the front-cashier cards.
    """
    return _payment_is_effective(payment) and _payment_method(payment) not in NON_CASH_PAYMENT_METHODS


def _nightly_booking_rate(booking: dict, target_day: str, daily_rate: dict | None = None) -> float:
    """Resolve the agreed nightly price without falling back to room rack rate."""
    if daily_rate and daily_rate.get("rate") is not None:
        return round(float(daily_rate.get("rate") or 0), 2)
    if booking.get("base_rate") is not None:
        return round(float(booking.get("base_rate") or 0), 2)
    check_in = _date_part(booking.get("check_in"))
    check_out = _date_part(booking.get("check_out"))
    try:
        nights = max(1, (datetime.fromisoformat(check_out) - datetime.fromisoformat(check_in)).days)
    except (TypeError, ValueError):
        nights = 1
    return round(float(booking.get("total_amount") or 0) / nights, 2)


def _complimentary_night_info(
    booking: dict,
    target_day: str,
    daily_rate: dict | None = None,
    payments: list[dict] | None = None,
) -> dict:
    """Describe whether the selected room-night is complimentary.

    A whole-stay Comp applies to every night. Partial Comp applies either to a
    zeroed open-night rate or to an immutable closed night named by the
    financial adjustment. Keeping this decision server-side makes the screen,
    print view and CSV export use the same accounting meaning.
    """
    daily_rate = daily_rate or {}
    payments = payments or []
    adjusted_closed_night = any(
        payment.get("payment_type") == "comp_adjustment"
        and target_day in {str(value)[:10] for value in (payment.get("comp_dates") or [])}
        for payment in payments
    )
    is_comp = bool(
        booking.get("is_complimentary")
        or daily_rate.get("is_complimentary")
        or adjusted_closed_night
    )
    return {
        "is_complimentary_night": is_comp,
        "complimentary_reason": (
            daily_rate.get("complimentary_reason")
            or booking.get("complimentary_reason")
            or None
        ) if is_comp else None,
        "complimentary_mode": booking.get("complimentary_mode") if is_comp else None,
    }


def _guest_link_active_on(link: dict, target_date: str) -> bool:
    checkout_date = _date_part(link.get("checkout_business_date") or link.get("checkout_date"))
    return not checkout_date or checkout_date > target_date


def _occupants_on(booking: dict, links: list[dict], target_date: str) -> list[tuple[str | None, bool]]:
    primary_id = str(booking["guest_id"]) if booking.get("guest_id") else None
    links_by_id = {str(link["guest_id"]): link for link in links if link.get("guest_id")}
    ids = dict.fromkeys(([primary_id] if primary_id else []) + list(links_by_id))
    if not ids:
        return [(None, True)]
    rows = []
    for guest_id in ids:
        checkout, business_day = individual_guest_departure(booking, guest_id, links_by_id.get(guest_id))
        if _guest_link_active_on({"checkout_date": checkout, "checkout_business_date": business_day}, target_date):
            rows.append((guest_id, guest_id == primary_id))
    return rows


def _period_performance(metric_rows: list[dict], room_charges_by_day: dict[str, float]) -> dict:
    """Compatibility adapter; active reports pass native-currency buckets."""
    return room_period_performance(metric_rows, {day: values if isinstance(values, dict) else {"TRY": values} for day, values in room_charges_by_day.items()})


async def _selected_report_day(value, tenant_id):
    if value is None:
        value = str((await ensure_business_date_initialized(db, tenant_id))["business_date"])[:10]
    try:
        day = date_type.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError("Noncanonical date")
        return day
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Geçersiz rapor tarihi; YYYY-MM-DD bekleniyor") from exc


@sub_router.get("/reports/official-guest-list")
async def get_official_guest_list(
    date: str | None = None,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("reports")),
    _permission: None = Depends(require_op("view_guest_list")),
):
    """Resmi misafir listesi (Maliye / resmi denetimler için).

    Verilen tarihte (veya PMS iş tarihinde) otelde konaklayan tüm misafirleri ve
    konaklama bilgilerini döner. Konaklama aralığı [giriş, çıkış) şeklindedir.
    """
    target_date = await _selected_report_day(date, current_user.tenant_id)
    from core.tenant_currency import get_tenant_currency

    native_currency = currency_code((await get_tenant_currency(current_user.tenant_id))[0])
    from security.guest_data_visibility import guest_visibility_summary, protect_guest_row

    # Stays are [check-in, check-out): a departure date is not another room-night.
    day_start = datetime.combine(target_date, datetime.min.time()).replace(tzinfo=UTC)
    next_day = day_start + timedelta(days=1)

    # İlgili tarihte otelde konaklayan rezervasyonlar
    day_start_iso = day_start.date().isoformat()
    next_day_iso = next_day.date().isoformat()
    bookings_cursor = db.bookings.find(
        {
            "tenant_id": current_user.tenant_id,
            "status": {"$nin": ["cancelled", "no_show"]},
            "$or": [
                {"check_in": {"$lt": next_day_iso}, "check_out": {"$gt": day_start_iso}},
                {"check_in": {"$lt": next_day}, "check_out": {"$gt": day_start}},
                {"check_in": {"$lt": next_day_iso}, "check_out": {"$gt": day_start}},
                {"check_in": {"$lt": next_day}, "check_out": {"$gt": day_start_iso}},
            ],
        },
        {
            "_id": 0,
            "id": 1,
            "guest_id": 1,
            "primary_guest_checkout": 1,
            "primary_guest_name": 1,
            "guest_name": 1,
            "status": 1,
            "room_number": 1,
            "room_id": 1,
            "id_number": 1,
            "passport_number": 1,
            "check_in": 1,
            "check_out": 1,
            "checked_in_at": 1,
            "checked_out_at": 1,
            "adults": 1,
            "children": 1,
            "total_amount": 1,
            "currency": 1,
            "billing_tax_number": 1,
            "billing_address": 1,
            "company_id": 1,
            "market_segment": 1,
        },
    )

    bookings = [
        booking
        for booking in await bookings_cursor.to_list(None)
        if _booking_occupied_on(booking, target_date.isoformat())
    ]

    # Fetch rooms to map room_id to room_number for official report
    room_ids = list({b.get("room_id") for b in bookings if b.get("room_id")})
    room_map = {}
    if room_ids:
        rooms = await db.rooms.find(
            {"tenant_id": current_user.tenant_id, "id": {"$in": room_ids}},
            {"_id": 0, "id": 1, "room_number": 1, "room_no": 1, "name": 1}
        ).to_list(None)
        for r in rooms:
            room_map[str(r.get("id"))] = str(r.get("room_number") or r.get("room_no") or r.get("name") or "?").strip()

    booking_ids = [b.get("id") for b in bookings if b.get("id")]
    guest_links = await db.booking_guests.find(
        {"tenant_id": current_user.tenant_id, "booking_id": {"$in": booking_ids}},
        {"_id": 0},
    ).to_list(None) if booking_ids else []

    links_by_booking: dict[str, list[dict]] = {}
    for link in guest_links:
        links_by_booking.setdefault(str(link.get("booking_id")), []).append(link)

    # Primary and additional occupants must all appear in the official list.
    guest_ids = {str(b["guest_id"]) for b in bookings if b.get("guest_id")}
    guest_ids.update(str(link["guest_id"]) for link in guest_links if link.get("guest_id"))

    guests_by_id = {}
    if guest_ids:
        guests_cursor = db.guests.find(
            {"tenant_id": current_user.tenant_id, "id": {"$in": list(guest_ids)}},
            {
                "_id": 0,
                "id": 1,
                "first_name": 1,
                "last_name": 1,
                "name": 1,
                "national_id": 1,
                "tc_identity_number": 1,
                "identity_number": 1,
                "id_number": 1,
                "id_type": 1,
                "passport_number": 1,
                "country": 1,
                "nationality": 1,
                "city": 1,
                "date_of_birth": 1,
                "birth_date": 1,
            },
        )
        from security.encrypted_lookup import decrypt_guest_doc

        guest_docs = [decrypt_guest_doc(g) for g in await guests_cursor.to_list(None)]
        guests_by_id = {str(g["id"]): g for g in guest_docs}

    rows = []
    for b in bookings:
        occupants = _occupants_on(b, links_by_booking.get(str(b.get("id")), []), target_date.isoformat())
        for occupant_index, (guest_id, is_contact) in enumerate(occupants):
            guest = guests_by_id.get(guest_id)
            contact_snapshot = b if is_contact else {}
            national_id, passport_number = _guest_identity(guest, contact_snapshot)
            rows.append(
                protect_guest_row({
                    "id": f"{b.get('id')}:{guest_id or occupant_index}",
                    "booking_id": b.get("id"),
                    "guest_id": guest_id,
                    "guest_name": _guest_display_name(guest, contact_snapshot),
                    "national_id": national_id,
                    "passport_number": passport_number,
                    "country": (guest or {}).get("country") or (guest or {}).get("nationality"),
                    "city": (guest or {}).get("city"),
                    "date_of_birth": (guest or {}).get("date_of_birth") or (guest or {}).get("birth_date"),
                    "room_number": str(b.get("room_number") or room_map.get(str(b.get("room_id"))) or "?").strip() or "?",
                    "check_in": b.get("check_in"),
                    "check_out": b.get("check_out"),
                    "adults": b.get("adults", 1) if occupant_index == 0 else 0,
                    "children": b.get("children", 0) if occupant_index == 0 else 0,
                    "reservation_adults": b.get("adults", 1),
                    "reservation_children": b.get("children", 0),
                    "total_amount": b.get("total_amount", 0.0) if occupant_index == 0 else 0.0,
                    "currency": currency_code(b.get("currency"), native_currency),
                    "billing_tax_number": b.get("billing_tax_number"),
                    "billing_address": b.get("billing_address"),
                    "company_id": b.get("company_id"),
                    "market_segment": b.get("market_segment"),
                }, current_user)
            )

    return {
        "date": target_date.isoformat(),
        "count": len(rows),
        "rows": rows,
        "privacy": guest_visibility_summary(current_user),
    }


def _user_has_pii_access(user) -> bool:
    """KVKK PII gate: TCKN / pasaport sadece yöneticilere açıktır.

    - Admin / Super-Admin / Manager / General Manager rolleri: tam erişim.
    - Diğer roller: yalnızca `granted_permissions` içinde "view_guest_pii"
      anahtarı bulunan kullanıcılar PII alanlarını görebilir.
    """
    role = getattr(user, "role", None)
    role_str = getattr(role, "value", None) or str(role or "")
    if role_str in ("admin", "super_admin", "manager", "general_manager"):
        return True
    granted = getattr(user, "granted_permissions", None) or []
    return "view_guest_pii" in granted


def _mask_pii(value):
    if not value:
        return value
    s = str(value)
    if len(s) <= 4:
        return "*" * len(s)
    return s[:2] + "*" * (len(s) - 4) + s[-2:]


@sub_router.get("/reports/basic-dashboard")
async def get_basic_reports_dashboard(
    date: str = None,
    period: str = "monthly",
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("basic_reporting")),
    nocache: bool = False,
):
    """
    Temel Raporlar Dashboard - OPTIMIZED: Batch queries + cache (Tur 28).
    """
    if period not in {"daily", "monthly"}:
        raise HTTPException(status_code=422, detail="Geçersiz rapor dönemi")
    date = (await _selected_report_day(date, current_user.tenant_id)).isoformat()
    # Cache the complete tenant-scoped report, then apply the current user's
    # field policy outside the cache.  This prevents one employee's unmasked
    # response from ever being reused for another employee.
    result = await _basic_dashboard_impl(current_user, True, date, period, _nocache=nocache)
    from copy import deepcopy

    from security.guest_data_visibility import guest_visibility_summary, protect_guest_row

    result = deepcopy(result)
    result["guest_list"] = [protect_guest_row(row, current_user) for row in result.get("guest_list", [])]
    result["daily_lists"] = {
        key: [protect_guest_row(row, current_user) for row in rows]
        for key, rows in (result.get("daily_lists") or {}).items()
    }
    if isinstance(result.get("payments"), dict):
        result["payments"]["rows"] = [protect_guest_row(row, current_user) for row in result["payments"].get("rows", [])]
    if isinstance(result.get("cash_movements"), dict):
        result["cash_movements"]["rows"] = [
            protect_guest_row(row, current_user) for row in result["cash_movements"].get("rows", [])
        ]
    if isinstance(result.get("housekeeping"), dict):
        result["housekeeping"]["rows"] = [protect_guest_row(row, current_user) for row in result["housekeeping"].get("rows", [])]
    result["room_rate_control"] = [protect_guest_row(row, current_user) for row in result.get("room_rate_control", [])]
    result["privacy"] = guest_visibility_summary(current_user)
    return result


@cached(ttl=120, key_prefix=BASIC_DASHBOARD_CACHE_PREFIX, role_aware=True)
async def _basic_dashboard_impl(current_user: User, has_pii: bool, target_date: str, period: str = "monthly"):
    today = datetime.fromisoformat(target_date[:10]).replace(tzinfo=UTC)
    today_start = today.replace(hour=0, minute=0, second=0, microsecond=0)
    next_day = today_start + timedelta(days=1)
    target_day = today_start.date().isoformat()
    tenant_id = current_user.tenant_id
    from core.tenant_currency import get_tenant_currency

    native_currency = currency_code((await get_tenant_currency(tenant_id))[0])
    calendar_settings = await db.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "timezone": 1})
    calendar_timezone = str((calendar_settings or {}).get("timezone") or "Europe/Istanbul")
    if period == "daily":
        month_start = today_start
        trend_start = today_start
        week_start = today_start
        previous_start = today_start - timedelta(days=1)
        previous_end = today_start
        last_year_start = today_start - timedelta(days=365)
        last_year_end = last_year_start + timedelta(days=1)
    else:
        month_start = (today - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = (today - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        trend_start = (today - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
        previous_start = trend_start - timedelta(days=30)
        previous_end = trend_start
        last_year_start = trend_start - timedelta(days=365)
        last_year_end = today_start - timedelta(days=364)

    charge_range_start = min(last_year_start, previous_start, trend_start).date().isoformat()
    live_invoice = {"status": {"$nin": ["draft", "void", "voided", "cancelled", "canceled", "deleted"]},
        "voided": {"$ne": True}, "deleted": {"$ne": True}}

    # Dataset selection is tenant-scoped. Financial totals must never be capped.
    results = await asyncio.gather(
        db.rooms.find({"tenant_id": tenant_id}).to_list(None),
        db.bookings.find(
            {
                "tenant_id": tenant_id,
                "$or": [
                    {"check_in": {"$gte": trend_start.date().isoformat(), "$lt": next_day.date().isoformat()}},
                    {"check_in": {"$gte": trend_start, "$lt": next_day}},
                    {"check_out": {"$gte": trend_start.date().isoformat(), "$lt": next_day.date().isoformat()}},
                    {"check_out": {"$gte": trend_start, "$lt": next_day}},
                    stay_overlap_match(trend_start.date(), today_start.date()),
                    {"status": {"$in": ["cancelled", "canceled"]}, "cancelled_at": {"$gte": trend_start.isoformat(), "$lt": next_day.isoformat()}},
                    {"status": {"$in": ["cancelled", "canceled"]}, "cancelled_at": {"$gte": trend_start, "$lt": next_day}},
                    {"status": {"$in": ["cancelled", "canceled"]}, "updated_at": {"$gte": trend_start.isoformat(), "$lt": next_day.isoformat()}},
                    {"status": {"$in": ["cancelled", "canceled"]}, "updated_at": {"$gte": trend_start, "$lt": next_day}},
                ],
            },
            {
                "_id": 0,
                "check_in": 1,
                "check_out": 1,
                "total_amount": 1,
                "currency": 1,
                "status": 1,
                "booking_source": 1,
                "room_type": 1,
                "room_type_id": 1,
                "created_at": 1,
                "updated_at": 1,
                "cancelled_at": 1,
                "id": 1,
                "guest_id": 1,
                "guest_name": 1,
                "guest_email": 1,
                "guest_phone": 1,
                "room_number": 1,
                "room_id": 1,
                "nationality": 1,
                "id_number": 1,
                "passport_number": 1,
                "checked_in_at": 1,
                "checked_in_business_date": 1,
                "checked_out_at": 1,
                "checked_out_business_date": 1,
                "adults": 1,
                "children": 1,
                "base_rate": 1,
                "is_complimentary": 1,
                "is_partially_complimentary": 1,
                "complimentary_mode": 1,
                "complimentary_scope": 1,
                "complimentary_reason": 1,
                "complimentary_original_total": 1,
            },
        ).to_list(None),
        db.bookings.count_documents(
            {
                "tenant_id": tenant_id,
                "check_in": {"$lt": next_day.date().isoformat()},
                "check_out": {"$gt": target_day},
                "status": {"$in": list(IN_HOUSE_STATUSES)},
            }
        ),
        db.housekeeping_tasks.find(
            {
                "tenant_id": tenant_id,
                "$or": [
                    *(date_period_match(field, today.date(), today.date()) for field in ("created_at", "started_at", "completed_at", "scheduled_date")),
                    {
                        "status": {"$in": ["pending", "assigned", "open", "new", "in_progress", "inprogress", "active", "cleaning"]},
                        "$or": [{"created_at": {"$lt": next_day.date().isoformat()}}, {"created_at": {"$lt": next_day}}],
                    },
                ],
            }
        ).to_list(None),
        db.maintenance_tasks.count_documents({"tenant_id": tenant_id, "status": {"$in": ["open", "in_progress", "pending"]}}),
        db.maintenance_tasks.count_documents({"tenant_id": tenant_id, "status": "completed", **date_period_match("completed_at", month_start.date(), today.date())}),
        db.invoices.count_documents({"tenant_id": tenant_id, **live_invoice, **_invoice_payment_state_match(["pending", "partial", "sent", "overdue", "unpaid"])}),
        db.invoices.count_documents({"tenant_id": tenant_id, **live_invoice, "$and": [
            _invoice_payment_state_match(["paid"]),
            {"$or": [date_period_match("issue_date", month_start.date(), today.date()),
                {"issue_date": {"$in": [None, ""]}, **date_period_match("created_at", month_start.date(), today.date())}]},
        ]}),
        db.guests.find(
            {"tenant_id": tenant_id},
            {
                "_id": 0,
                "id": 1,
                "name": 1,
                "first_name": 1,
                "last_name": 1,
                "email": 1,
                "phone": 1,
                "nationality": 1,
                "country": 1,
                "city": 1,
                "national_id": 1,
                "tc_identity_number": 1,
                "identity_number": 1,
                "id_number": 1,
                "id_type": 1,
                "passport_number": 1,
            },
        ).to_list(None),
        db.payments.find(
            {
                "tenant_id": tenant_id,
                **report_payment_day_match(target_day),
            },
            {"_id": 0},
        ).to_list(None),
        # Kasa hareketleri kullaniciya gercek islem tarihini vaat eder. PMS is
        # gunu gece denetimi yapilana kadar acik kalabildigi icin business_date
        # burada kullanilirsa haftalar sonraki tahsilatlar eski gunde gorunur.
        db.payments.find(
            {
                "tenant_id": tenant_id,
                **report_payment_calendar_match(target_day, target_day, calendar_timezone),
            },
            {"_id": 0},
        ).to_list(None),
        db.bookings.find(
            {
                "tenant_id": tenant_id,
                "$or": [
                    {"check_in": {"$gte": previous_start.date().isoformat(), "$lt": previous_end.date().isoformat()}},
                    {"check_in": {"$gte": previous_start, "$lt": previous_end}},
                ],
                "status": {"$in": ["confirmed", "guaranteed", "checked_in", "in_house", "checked_out"]},
            },
            {"_id": 0, "total_amount": 1, "check_in": 1, "check_out": 1},
        ).to_list(None),
        db.bookings.find(
            {
                "tenant_id": tenant_id,
                "$or": [
                    {"check_in": {"$gte": last_year_start.date().isoformat(), "$lt": last_year_end.date().isoformat()}},
                    {"check_in": {"$gte": last_year_start, "$lt": last_year_end}},
                ],
                "status": {"$in": ["confirmed", "guaranteed", "checked_in", "in_house", "checked_out"]},
            },
            {"_id": 0, "total_amount": 1, "check_in": 1, "check_out": 1},
        ).to_list(None),
        db.room_blocks.find(
            {
                "tenant_id": tenant_id,
                "status": "active",
                "allow_sell": {"$ne": True},
                **room_block_overlap_match(trend_start.date(), today_start.date()),
            },
            {"_id": 0, "room_id": 1, "start_date": 1, "end_date": 1, "status": 1, "allow_sell": 1},
        ).to_list(None),
    )
    rooms, all_bk, in_house, hk_tasks, maint_open, maint_completed, pending_invoices, paid_invoices, all_guests, all_payments, cash_movement_payments, prev_bookings, ly_bookings, room_blocks = results
    all_bk = await with_checkin_business_date_evidence(db, tenant_id, all_bk)
    from modules.pms_core.report_room_types import load_room_type_labels

    type_labels = await load_room_type_labels(db, tenant_id, rooms)
    rooms, all_bk = type_labels.normalize(rooms), type_labels.normalize(all_bk)
    all_bk = [{**booking, "currency": currency_code(booking.get("currency"), native_currency),
        "status": {"in_house": "checked_in", "noshow": "no_show", "canceled": "cancelled"}.get(str(booking.get("status") or "").strip().lower(), str(booking.get("status") or "").strip().lower())} for booking in all_bk]
    all_payments = deduplicate_report_payments(await resolve_ledger_currencies(all_payments, tenant_id, database=db))
    cash_movement_payments = deduplicate_report_payments(await resolve_ledger_currencies(cash_movement_payments, tenant_id, database=db))

    loaded_booking_ids = {str(booking.get("id")) for booking in all_bk if booking.get("id")}
    missing_payment_booking_ids = list(
        {
            str(payment.get("booking_id"))
            for payment in [*all_payments, *cash_movement_payments]
            if payment.get("booking_id") and str(payment.get("booking_id")) not in loaded_booking_ids
        }
    )
    payment_only_bookings = (
        await db.bookings.find(
            {"tenant_id": tenant_id, "id": {"$in": missing_payment_booking_ids}},
            {"_id": 0, "id": 1, "room_id": 1, "room_number": 1, "guest_id": 1, "guest_name": 1, "primary_guest_name": 1},
        ).to_list(None)
        if missing_payment_booking_ids
        else []
    )

    booking_ids = [str(booking.get("id")) for booking in all_bk if booking.get("id")]
    daily_rate_rows = (
        await db.daily_rates.find(
            {
                "tenant_id": tenant_id,
                "booking_id": {"$in": booking_ids},
                "date": target_day,
            },
            {
                "_id": 0,
                "booking_id": 1,
                "date": 1,
                "rate": 1,
                "is_complimentary": 1,
                "complimentary_reason": 1,
            },
        ).to_list(None)
        if booking_ids
        else []
    )
    daily_rates_by_booking = {str(row.get("booking_id")): row for row in daily_rate_rows}
    booking_payment_rows = (
        await db.payments.find(
            {
                "tenant_id": tenant_id,
                "booking_id": {"$in": booking_ids},
                "voided": {"$ne": True},
            },
            {
                "_id": 0,
                "booking_id": 1,
                "amount": 1,
                "currency": 1,
                "received_amount": 1,
                "received_currency": 1,
                "notes": 1,
                "method": 1,
                "payment_method": 1,
                "payment_type": 1,
                "status": 1,
                "voided": 1,
                "comp_dates": 1,
            },
        ).to_list(None)
        if booking_ids
        else []
    )
    received_payments_by_booking: dict[str, list[dict]] = {}
    payments_by_booking: dict[str, list[dict]] = {}
    booking_currency_by_id = {
        str(booking.get("id")): str(booking.get("currency") or "TRY").upper()
        for booking in all_bk
        if booking.get("id")
    }
    for payment in booking_payment_rows:
        booking_id = str(payment.get("booking_id") or "")
        payments_by_booking.setdefault(booking_id, []).append(payment)
        if not _payment_is_collection(payment):
            continue
        received = _received_payment_amount(payment, booking_currency_by_id.get(booking_id, "TRY"))
        if received["amount"] > 0:
            received_payments_by_booking.setdefault(booking_id, []).append(received)

    currency_exchanges, cash_currency_exchanges = await asyncio.gather(
        db.currency_exchanges.find(
            {"tenant_id": tenant_id, "status": "posted", **report_payment_period_match(
                target_day, target_day, date_fields=("created_at",),
            )}, {"_id": 0},
        ).sort("created_at", 1).to_list(None),
        db.currency_exchanges.find(
            {"tenant_id": tenant_id, "status": "posted", **report_payment_period_match(
                target_day, target_day, use_business_date=False, date_fields=("created_at", "business_date"),
            )}, {"_id": 0},
        ).sort("created_at", 1).to_list(None),
    )

    # Same source as Flash, EOD, weekly and standard revenue: posted folio /
    # manual extras / finalized POS transactions, with refunds and no mirrors.
    period_charges = [
        {**row, "date": row.get("business_date") or row.get("date") or row.get("charge_date") or row.get("posted_at") or row.get("created_at"),
         "charge_category": charge_category(row)}
        for row in await posted_revenue_rows(tenant_id, date_type.fromisoformat(charge_range_start), today_start.date(), database=db)
    ]

    def charge_amount(charge: dict) -> float:
        return ledger_charge_amount(charge)

    def charge_currency(charge: dict) -> str:
        booking = booking_currency_by_id.get(str(charge.get("booking_id") or ""))
        return _currency_code(charge.get("currency"), booking or "TRY")

    def charges_between(start: datetime, end_exclusive: datetime) -> list[dict]:
        start_key, end_key = start.date().isoformat(), end_exclusive.date().isoformat()
        return [charge for charge in period_charges if start_key <= _date_part(charge.get("business_date") or charge.get("date")) < end_key]

    # FIX: Room Mapping
    room_map = {}
    for r in rooms:
        room_map[str(r.get("id"))] = r.get("room_number") or r.get("room_no") or r.get("name") or "?"

    from security.encrypted_lookup import decrypt_guest_doc

    all_guests = [decrypt_guest_doc(g) for g in all_guests]
    guests_by_id = {str(g.get("id")): g for g in all_guests if g.get("id")}

    booking_ids = [b.get("id") for b in all_bk if b.get("id")]
    guest_links = (
        await db.booking_guests.find(
            {"tenant_id": tenant_id, "booking_id": {"$in": booking_ids}},
            {"_id": 0},
        ).to_list(None)
        if booking_ids
        else []
    )
    links_by_booking: dict[str, list[dict]] = {}
    for link in guest_links:
        links_by_booking.setdefault(str(link.get("booking_id")), []).append(link)

    def booking_guest_rows(booking: dict, include_additional: bool = True) -> list[dict]:
        links = links_by_booking.get(str(booking.get("id")), []) if include_additional else []
        occupants = _occupants_on(booking, links, target_day)
        booking_id = str(booking.get("id"))
        daily_rate = daily_rates_by_booking.get(booking_id)
        nightly_rate = _nightly_booking_rate(booking, target_day, daily_rate)
        comp_info = _complimentary_night_info(
            booking,
            target_day,
            daily_rate,
            payments_by_booking.get(booking_id),
        )
        rows = []
        for index, (guest_id, is_contact) in enumerate(occupants):
            guest = guests_by_id.get(guest_id)
            contact_snapshot = booking if is_contact else {}
            identity, passport = _guest_identity(guest, contact_snapshot)
            rows.append(
                {
                    "id": f"{booking.get('id')}:{guest_id or index}",
                    "booking_id": booking.get("id"),
                    "guest_id": guest_id,
                    "guest_name": _guest_display_name(guest, contact_snapshot),
                    "guest_email": (guest or {}).get("email") or contact_snapshot.get("guest_email"),
                    "guest_phone": (guest or {}).get("phone") or contact_snapshot.get("guest_phone"),
                    "room_number": str(booking.get("room_number") or room_map.get(str(booking.get("room_id"))) or "?").strip() or "?",
                    "room_type": booking.get("room_type"),
                    "check_in": booking.get("check_in"),
                    "check_out": booking.get("check_out"),
                    "checked_in_at": booking.get("checked_in_at"),
                    "checked_out_at": booking.get("checked_out_at"),
                    "total_amount": booking.get("total_amount", 0) if index == 0 else 0,
                    "currency": booking.get("currency") or "TRY",
                    # A room charge belongs to the stay, not to every occupant.
                    # Count the stay once, even when its contact already left.
                    "nightly_rate": nightly_rate if index == 0 else None,
                    "guest_nightly_charge": (0.0 if comp_info["is_complimentary_night"] else nightly_rate) if index == 0 else None,
                    "reference_nightly_rate": nightly_rate if comp_info["is_complimentary_night"] and index == 0 else None,
                    **comp_info,
                    "received_payments": received_payments_by_booking.get(str(booking.get("id")), []) if index == 0 else [],
                    "status": booking.get("status"),
                    "nationality": (guest or {}).get("nationality") or (guest or {}).get("country") or booking.get("nationality"),
                    "id_number": identity if has_pii else _mask_pii(identity),
                    "passport_number": passport if has_pii else _mask_pii(passport),
                    "booking_source": booking.get("booking_source"),
                    "is_primary": is_contact,
                    "shows_reservation_finance": index == 0,
                    "occupant_count": len(occupants),
                }
            )
        return rows

    active_rooms = [room for room in rooms if is_physical_room(room)]
    total_rooms = len(active_rooms)
    room_types = {}
    for r in active_rooms:
        rt = _normalized_room_type(r.get("room_type"))
        room_types[rt] = room_types.get(rt, 0) + 1

    room_status_counts = {"available": 0, "occupied": 0, "dirty": 0, "maintenance": 0, "out_of_order": 0}
    for r in active_rooms:
        st = _normalized_room_status(r.get("current_status", r.get("status", "available")))
        room_status_counts[st] = room_status_counts.get(st, 0) + 1

    month_day, week_day = month_start.date().isoformat(), week_start.date().isoformat()
    occupied_today = arrivals = departures = no_shows = cancellations = today_revenue = 0
    period_arrivals = period_departures = period_no_shows = period_cancellations = 0
    recent_bookings = []
    week_bookings = []
    month_bookings = []
    recent_guests_data = []
    ALL_REVENUE_STATUSES = ("confirmed", "guaranteed", "checked_in", "checked_out")

    daily_in_house = []
    in_house_bookings = []
    physical_room_ids = {str(room.get("id")) for room in active_rooms if room.get("id")}
    daily_arrivals = []
    daily_departures = []
    for bk in all_bk:
        ci, co, status = bk.get("check_in", ""), bk.get("check_out", ""), bk.get("status", "")
        amt = bk.get("total_amount", 0) or 0
        created = str(bk.get("created_at") or "")
        ci_day, co_day = _date_part(ci), _date_part(co)
        if ci_day == target_day and status in ARRIVAL_STATUSES:
            arrivals += 1
            daily_arrivals.extend(booking_guest_rows(bk))
        if co_day == target_day and status not in ("cancelled", "no_show"):
            departures += 1
            daily_departures.extend(booking_guest_rows(bk))
        if _booking_occupied_on(bk, target_day) and str(bk.get("room_id")) in physical_room_ids:
            in_house_bookings.append(bk)
            daily_in_house.extend(booking_guest_rows(bk))
        if ci_day == target_day and status == "no_show":
            no_shows += 1
        cancellation_day = _date_part(bk.get("cancelled_at") or bk.get("updated_at") or created)
        if status == "cancelled" and cancellation_day == target_day:
            cancellations += 1
        if trend_start.date().isoformat() <= ci_day <= target_day:
            if status in ARRIVAL_STATUSES:
                period_arrivals += 1
            if status == "no_show":
                period_no_shows += 1
        if trend_start.date().isoformat() <= co_day <= target_day and status not in ("cancelled", "no_show"):
            period_departures += 1
        if status == "cancelled" and trend_start.date().isoformat() <= cancellation_day <= target_day:
            period_cancellations += 1
        if month_day <= ci_day <= target_day and status in ALL_REVENUE_STATUSES:
            recent_bookings.append(bk)
        if ci_day >= week_day and status in ALL_REVENUE_STATUSES:
            week_bookings.append(bk)
        # Rapor dönemi listeleri aynı tarih tanımını kullanır. İptaller giriş
        # tarihine değil iptal hareketinin tarihine aittir.
        include_in_period_list = False
        if month_day <= ci_day <= target_day and status in (*ALL_REVENUE_STATUSES, "no_show"):
            include_in_period_list = True
            if status in ALL_REVENUE_STATUSES:
                month_bookings.append(bk)
        elif status == "cancelled" and month_day <= cancellation_day <= target_day:
            include_in_period_list = True
        if include_in_period_list:
            recent_guests_data.extend(booking_guest_rows(bk))

    # Summary uses occupied rooms, while lists contain every occupant.
    in_house_room_count = len({row["room_number"] for row in daily_in_house if row.get("room_number") not in (None, "?")})
    in_house = in_house_room_count

    # Dashboard dates are realised operational history, not inventory forecast.
    # Confirmed-but-never-arrived reservations must not inflate occupancy.
    metric_rows = calculate_stay_night_metrics(all_bk, active_rooms, trend_start.date(), today.date(), actual_only=True, room_blocks=room_blocks)
    today_metric = metric_rows[-1] if metric_rows else {}
    occupied_today = today_metric.get("occupied_rooms", 0)
    charges_by_day_currency: dict[str, dict[str, float]] = {}
    room_charges_by_day_currency: dict[str, dict[str, float]] = {}
    for charge in period_charges:
        charge_day = _date_part(charge.get("business_date") or charge.get("date"))
        amount = charge_amount(charge)
        _add_currency_amount(charges_by_day_currency.setdefault(charge_day, {}), charge_currency(charge), amount)
        category = str(charge.get("charge_category") or charge.get("charge_type") or "").lower()
        if category in {"room", "accommodation", "room_charge"}:
            _add_currency_amount(room_charges_by_day_currency.setdefault(charge_day, {}), charge_currency(charge), amount)
    daily_period_charges = charges_between(today_start, next_day)
    daily_performance = room_period_performance([today_metric] if today_metric else [], room_charges_by_day_currency, fallback_currency=native_currency)
    period_performance = room_period_performance(metric_rows, room_charges_by_day_currency, fallback_currency=native_currency)
    today_room_revenue = daily_performance["posted_room_revenue"]
    # Revenue cards are accounting reports: only posted, non-voided charges
    # belong here. Accrued room revenue remains available separately for
    # operational ADR/RevPAR until night audit posts the room charges.
    today_revenue = round(sum(charge_amount(charge) for charge in daily_period_charges), 2)
    today_revenue_by_currency = _currency_breakdown(daily_period_charges, charge_amount, charge_currency)
    posted_room_revenue_by_currency = daily_performance["posted_room_revenue_by_currency"]
    today_room_revenue_by_currency = daily_performance["room_revenue_by_currency"]
    fnb_revenue_by_currency = _currency_breakdown(
        [charge for charge in daily_period_charges if str(charge.get("charge_category") or charge.get("charge_type") or "").strip().lower() in FNB_CHARGE_CATEGORIES],
        charge_amount,
        charge_currency,
    )
    # Legacy scalar values are retained only when the total has one currency.
    # A numeric EUR + TRY sum is not a financial total and must never leak to
    # an API consumer that has not yet adopted the breakdown fields.
    fnb_revenue = _single_currency_amount(fnb_revenue_by_currency)
    occupancy_pct = daily_performance["occupancy_percentage"]
    adr = daily_performance["adr"]
    available_rooms_today = int(today_metric.get("total_rooms", total_rooms) or 0)
    revpar = daily_performance["revpar"]
    occupancy_trend = [
        {"date": row["date"], "label": datetime.fromisoformat(row["date"]).strftime("%d %b"), "occupancy": row["occupancy_rate"], "rooms_occupied": row["occupied_rooms"]} for row in metric_rows
    ]
    revenue_trend = []
    for row in metric_rows:
        day = row["date"]
        day_revenue_by_currency = _merge_currency_breakdowns(charges_by_day_currency.get(day, {}))
        revenue_trend.append(
            {
                "date": day,
                "label": datetime.fromisoformat(day).strftime("%d %b"),
                "revenue": _single_currency_amount(day_revenue_by_currency),
                "revenue_by_currency": day_revenue_by_currency,
            }
        )

    tasks_by_room: dict[str, list[dict]] = {}
    for task in hk_tasks:
        if task.get("room_id"):
            tasks_by_room.setdefault(str(task["room_id"]), []).append(task)
    departures_by_room = {
        str(booking.get("room_id")): booking
        for booking in all_bk
        if booking.get("room_id")
        and _date_part(booking.get("check_out")) == target_day
        and str(booking.get("status") or "").lower() not in {"cancelled", "no_show"}
    }
    housekeeping_rows = []
    for room in active_rooms:
        room_id = str(room.get("id"))
        tasks = sorted(
            tasks_by_room.get(room_id, []),
            key=lambda task: str(task.get("completed_at") or task.get("started_at") or task.get("created_at") or ""),
            reverse=True,
        )
        task = tasks[0] if tasks else {}
        departure = departures_by_room.get(room_id)
        room_status = _normalized_room_status(
            room.get("housekeeping_status") or room.get("hk_status") or room.get("status") or "available"
        )
        task_status = str(task.get("status") or task.get("task_status") or "").lower()
        departed = bool(departure and (departure.get("checked_out_at") or departure.get("status") == "checked_out"))
        housekeeping_rows.append(
            {
                "id": task.get("id") or f"room:{room_id}",
                "room_id": room_id,
                "room_number": str(room.get("room_number") or room.get("room_no") or "?").strip() or "?",
                "room_type": room.get("room_type"),
                "room_status": room_status,
                "task_type": task.get("task_type") or ("checkout_cleaning" if departure else "room_status"),
                "status": task_status or ("pending" if room_status in {"dirty", "cleaning"} else "ready"),
                "assigned_to": task.get("assigned_to_name") or task.get("assigned_to"),
                "priority": task.get("priority") or ("high" if departure else "normal"),
                "created_at": task.get("created_at"),
                "started_at": task.get("started_at"),
                "completed_at": task.get("completed_at"),
                "due_out": bool(departure),
                "departed": departed,
                "departure_guest": _guest_display_name(guests_by_id.get(str((departure or {}).get("guest_id"))), departure or {}) if departure else None,
                "scheduled_checkout": (departure or {}).get("check_out"),
                "actual_checkout": (departure or {}).get("checked_out_at"),
            }
        )
    hk_completed = sum(1 for row in housekeeping_rows if row["status"] == "completed")
    hk_pending = sum(1 for row in housekeeping_rows if row["status"] in {"pending", "assigned", "open", "new"})
    hk_in_progress = sum(1 for row in housekeeping_rows if row["status"] in {"in_progress", "inprogress", "active", "cleaning"})

    source_distribution = {}
    source_revenue_by_currency: dict[str, dict[str, float]] = {}
    source_booking_ids: dict[str, set[str]] = {}
    for bk in recent_bookings:
        src = str(bk.get("booking_source") or "direct").strip() or "direct"
        source_booking_ids.setdefault(src, set()).add(str(bk.get("id") or f"arrival:{len(source_booking_ids.get(src, set()))}"))
    report_end = today_start + timedelta(days=1)
    attributed_charges, revenue_bookings = await _revenue_attribution(tenant_id, charges_between(trend_start, report_end), all_bk)
    for charge in attributed_charges:
        booking = revenue_bookings.get(str(charge.get("booking_id")))
        src = (str(booking.get("booking_source") or "direct").strip() or "direct") if booking else "unassigned"
        _add_currency_amount(source_revenue_by_currency.setdefault(src, {}), charge_currency(charge), charge_amount(charge))
        ids = source_booking_ids.setdefault(src, set())
        if booking:
            ids.add(str(booking["id"]))
    source_distribution = {src: len(ids) for src, ids in source_booking_ids.items()}

    week_charges = charges_between(week_start, report_end)
    month_charges = charges_between(trend_start, report_end)
    week_revenue = sum(charge_amount(charge) for charge in week_charges)
    month_revenue = sum(charge_amount(charge) for charge in month_charges)
    week_revenue_by_currency = _currency_breakdown(week_charges, charge_amount, charge_currency)
    month_revenue_by_currency = _currency_breakdown(month_charges, charge_amount, charge_currency)

    # Milliyet dağılımı rezervasyon sayısını değil, rapor dönemindeki tüm
    # konaklayan kişileri (ek misafirler dahil) sayar.
    country_dist = {}
    for guest_row in recent_guests_data:
        c = _normalized_nationality(guest_row.get("nationality"))
        country_dist[c] = country_dist.get(c, 0) + 1

    blocked_room_ids = {
        str(block.get("room_id"))
        for block in room_blocks
        if block.get("room_id")
        and _date_part(block.get("start_date")) <= target_day
        and (not block.get("end_date") or target_day < _date_part(block.get("end_date")))
    }
    occupied_room_ids = {
        str(booking.get("room_id"))
        for booking in all_bk
        if booking.get("room_id") and _booking_occupied_on(booking, target_day)
    }
    room_type_occ = {}
    for rt_name in room_types:
        rt_rooms = [r for r in active_rooms if _normalized_room_type(r.get("room_type")) == rt_name and str(r.get("id")) not in blocked_room_ids]
        rt_room_ids = {str(r.get("id")) for r in rt_rooms if r.get("id")}
        rt_count = len(rt_rooms)
        rt_occ = len(rt_room_ids & occupied_room_ids)
        room_type_occ[rt_name] = {"total": rt_count, "occupied": rt_occ, "occupancy": round((rt_occ / rt_count * 100), 1) if rt_count > 0 else 0, "revenue": 0, "revenue_by_currency": {}}
    rooms_by_id = {str(room["id"]): room for room in rooms if room.get("id")}
    for charge in attributed_charges:
        booking = revenue_bookings.get(str(charge.get("booking_id"))) or {}
        room_type = booking.get("room_type") or rooms_by_id.get(str(booking.get("room_id")), {}).get("room_type")
        rt = _normalized_room_type(type_labels(room_type)) if room_type else "Eşleştirilmemiş"
        # Retired types and unassigned POS revenue have no current inventory,
        # but still reconcile to the period ledger rather than disappearing.
        row = room_type_occ.setdefault(rt, {"total": 0, "occupied": 0, "occupancy": 0, "revenue": 0, "revenue_by_currency": {}})
        _add_currency_amount(row["revenue_by_currency"], charge_currency(charge), charge_amount(charge))
    for rt in room_type_occ:
        room_type_occ[rt]["revenue_by_currency"] = {
            code: rounded(amount) for code, amount in sorted(room_type_occ[rt]["revenue_by_currency"].items())
        }
        room_type_occ[rt]["revenue"] = _single_currency_amount(room_type_occ[rt]["revenue_by_currency"])

    booking_by_id = {
        str(booking.get("id")): booking
        for booking in [*all_bk, *payment_only_bookings]
        if booking.get("id")
    }
    payment_methods = {}
    total_paid = 0
    payment_totals_by_currency: dict[str, float] = {}
    received_payment_totals_by_currency: dict[str, float] = {}
    # Balance effects include valid non-cash offsets, unlike cash collection.
    ledger_payment_totals_by_currency = _currency_breakdown(
        all_payments, effective_folio_payment, lambda row: row.get("currency"),
    )
    payment_totals_by_method_currency: dict[str, dict[str, float]] = {}
    payment_conversion_issues = []
    payment_rows = []
    for p in all_payments:
        if not _payment_is_collection(p):
            continue
        method = _payment_method(p)
        amt = float(p.get("amount", 0) or 0)
        if str(p.get("payment_type") or "").lower() == "refund" and amt > 0:
            amt = -amt
        payment_booking = booking_by_id.get(str(p.get("booking_id"))) or {}
        received = _received_payment_amount(p, p.get("currency") or payment_booking.get("currency") or "TRY")
        received_currency = str(received.get("currency") or "TRY").upper()
        received_amount = float(received.get("amount") or 0)
        ledger_currency = str(p.get("currency") or payment_booking.get("currency") or "TRY").upper()
        _add_currency_amount(received_payment_totals_by_currency, received_currency, received_amount)
        reporting_amount = reporting_collection_amount(p)
        if reporting_amount is None:
            payment_conversion_issues.append({
                "id": p.get("id"),
                "currency": ledger_currency,
                "received_currency": received_currency,
                "reason": "historical_exchange_rate_missing",
            })
        else:
            total_paid = money(total_paid) + money(reporting_amount)
            _add_currency_amount(payment_totals_by_currency, REPORTING_CURRENCY, reporting_amount)
            method_totals = payment_totals_by_method_currency.setdefault(method, {})
            _add_currency_amount(method_totals, REPORTING_CURRENCY, reporting_amount)
            payment_methods[method] = money(payment_methods.get(method, 0)) + money(reporting_amount)
        payment_rows.append(
            {
                "id": p.get("id"),
                "booking_id": p.get("booking_id"),
                "folio_id": p.get("folio_id"),
                "room_number": str(p.get("room_number") or payment_booking.get("room_number") or room_map.get(str(payment_booking.get("room_id"))) or "?").strip() or "?",
                "guest_name": _guest_display_name(guests_by_id.get(str(payment_booking.get("guest_id"))), payment_booking) if payment_booking else None,
                "amount": rounded(amt),
                "currency": ledger_currency,
                "received_amount": rounded(received_amount),
                "received_currency": received_currency,
                "reporting_amount": rounded(reporting_amount) if reporting_amount is not None else None,
                "reporting_currency": REPORTING_CURRENCY,
                "conversion_missing": reporting_amount is None,
                "exchange_rate": p.get("exchange_rate"),
                "exchange_rate_date": p.get("exchange_rate_date") or p.get("payment_date") or str(p.get("processed_at") or "")[:10],
                "method": method,
                "payment_type": p.get("payment_type"),
                "status": p.get("status") or "paid",
                "reference": p.get("reference"),
                "notes": p.get("notes"),
                "processed_by": p.get("processed_by_name") or p.get("created_by_name") or p.get("processed_by") or p.get("created_by"),
                "processed_at": p.get("processed_at") or p.get("payment_date") or p.get("date") or p.get("created_at"),
            }
        )
    payment_methods = {method: rounded(amount) for method, amount in payment_methods.items()}

    # The accounting-day summary above intentionally follows business_date.
    # The cash-movements screen is an operational audit trail and must instead
    # follow the timestamp on which the payment was actually processed.
    cash_movement_rows = []
    cash_movement_methods: dict[str, float] = {}
    cash_movement_total = 0.0
    cash_movement_conversion_issues = []
    for p in cash_movement_payments:
        if not _payment_is_collection(p):
            continue
        method = _payment_method(p)
        amount = float(p.get("amount", 0) or 0)
        if str(p.get("payment_type") or "").lower() == "refund" and amount > 0:
            amount = -amount
        payment_booking = booking_by_id.get(str(p.get("booking_id"))) or {}
        received = _received_payment_amount(p, p.get("currency") or payment_booking.get("currency") or "TRY")
        reporting_amount = reporting_collection_amount(p)
        if reporting_amount is None:
            cash_movement_conversion_issues.append(
                {
                    "id": p.get("id"),
                    "currency": str(p.get("currency") or "TRY").upper(),
                    "received_currency": str(received.get("currency") or "TRY").upper(),
                    "reason": "historical_exchange_rate_missing",
                }
            )
        else:
            cash_movement_total = money(cash_movement_total) + money(reporting_amount)
            cash_movement_methods[method] = money(cash_movement_methods.get(method, 0)) + money(reporting_amount)
        cash_movement_rows.append(
            {
                "id": p.get("id"),
                "booking_id": p.get("booking_id"),
                "folio_id": p.get("folio_id"),
                "room_number": str(
                    p.get("room_number")
                    or payment_booking.get("room_number")
                    or room_map.get(str(payment_booking.get("room_id")))
                    or "?"
                ).strip()
                or "?",
                "guest_name": _guest_display_name(
                    guests_by_id.get(str(payment_booking.get("guest_id"))), payment_booking
                )
                if payment_booking
                else None,
                "amount": rounded(amount),
                "currency": str(p.get("currency") or payment_booking.get("currency") or "TRY").upper(),
                "received_amount": rounded(received.get("amount") or 0),
                "received_currency": str(received.get("currency") or "TRY").upper(),
                "reporting_amount": rounded(reporting_amount) if reporting_amount is not None else None,
                "reporting_currency": REPORTING_CURRENCY,
                "conversion_missing": reporting_amount is None,
                "exchange_rate": p.get("exchange_rate"),
                "exchange_rate_date": p.get("exchange_rate_date") or p.get("payment_date") or str(p.get("processed_at") or "")[:10],
                "method": method,
                "payment_type": p.get("payment_type"),
                "status": p.get("status") or "paid",
                "reference": p.get("reference"),
                "notes": p.get("notes"),
                "processed_by": p.get("processed_by_name") or p.get("created_by_name"),
                "processed_at": p.get("processed_at") or p.get("payment_date") or p.get("date") or p.get("created_at"),
            }
        )
    cash_movements = {
        "received_totals_by_currency": _currency_breakdown(
            cash_movement_rows, lambda row: row["received_amount"], lambda row: row["received_currency"],
        ),
        "by_method": {method: rounded(value) for method, value in cash_movement_methods.items()},
        "total_paid": rounded(cash_movement_total),
        "transaction_count": len(cash_movement_rows),
        "rows": sorted(cash_movement_rows, key=lambda row: str(row.get("processed_at") or "")),
        "reporting_currency": REPORTING_CURRENCY,
        "conversion_issue_count": len(cash_movement_conversion_issues),
        "conversion_issues": cash_movement_conversion_issues,
        "currency_exchanges": cash_currency_exchanges,
    }

    daily_charges = daily_period_charges
    charge_totals_by_currency = _currency_breakdown(daily_charges, charge_amount, charge_currency)
    balance_change_by_currency = {
        code: rounded(money(charge_totals_by_currency.get(code, 0)) - money(ledger_payment_totals_by_currency.get(code, 0)))
        for code in set(charge_totals_by_currency) | set(ledger_payment_totals_by_currency)
    }
    uncollected_by_currency = {code: max(amount, 0) for code, amount in balance_change_by_currency.items()}
    charge_total = _single_currency_amount(charge_totals_by_currency)
    total_paid = rounded(total_paid)
    cash_breakdown = payment_totals_by_method_currency.get("cash", {})
    cash_total = _single_currency_amount(cash_breakdown)
    non_cash_breakdown = _merge_currency_breakdowns(*(
        totals for method, totals in payment_totals_by_method_currency.items() if method != "cash"
    ))
    non_cash_total = _single_currency_amount(non_cash_breakdown)
    daily_balance_change = _single_currency_amount(balance_change_by_currency)
    uncollected_charges = _single_currency_amount(uncollected_by_currency)

    room_rate_rows = []
    occupied_booking_ids = {row.get("booking_id") for row in daily_in_house if row.get("booking_id")}
    for booking in all_bk:
        if booking.get("id") not in occupied_booking_ids:
            continue
        booking_id = str(booking.get("id"))
        daily_rate = daily_rates_by_booking.get(booking_id)
        agreed_rate = _nightly_booking_rate(booking, target_day, daily_rate)
        comp_info = _complimentary_night_info(
            booking,
            target_day,
            daily_rate,
            payments_by_booking.get(booking_id),
        )
        room = next((r for r in rooms if str(r.get("id")) == str(booking.get("room_id"))), {})
        room_postings = [charge for charge in daily_charges
            if str(charge.get("booking_id")) == booking_id and charge_category(charge) == "room"]
        posted_by_currency = _currency_breakdown(room_postings, charge_amount, charge_currency)
        agreed_currency = _currency_code(booking.get("currency"))
        currency_mismatch = any(charge_currency(charge) != agreed_currency for charge in room_postings)
        posted_rate = None if currency_mismatch else round(sum(charge_amount(charge) for charge in room_postings), 2)
        room_rate_rows.append(
            {
                "booking_id": booking.get("id"),
                "room_number": str(booking.get("room_number") or room_map.get(str(booking.get("room_id"))) or "?").strip() or "?",
                "room_type": booking.get("room_type") or room.get("room_type"),
                "guest_name": _guest_display_name(guests_by_id.get(str(booking.get("guest_id"))), booking),
                "agreed_rate": agreed_rate,
                "posted_rate": posted_rate,
                "variance": None if currency_mismatch else round(posted_rate - agreed_rate, 2),
                "currency": agreed_currency,
                "posted_rate_by_currency": posted_by_currency,
                "currency_mismatch": currency_mismatch,
                "posting_status": "complimentary" if comp_info["is_complimentary_night"] else ("posted" if room_postings else "pending"),
                **comp_info,
            }
        )

    expected_room_revenue_by_currency = _currency_breakdown(room_rate_rows, lambda row: row["agreed_rate"], lambda row: row["currency"])
    expected_room_revenue = _single_currency_amount(expected_room_revenue_by_currency)
    analysis_room_revenue = daily_performance["room_revenue"]
    analysis_revenue_source = daily_performance["revenue_source"]
    analysis_adr = daily_performance["adr"]
    analysis_revpar = daily_performance["revpar"]

    previous_charges = charges_between(previous_start, previous_end)
    prev_metrics = await load_stay_night_metrics(
        db,
        tenant_id,
        previous_start.date(),
        (previous_end - timedelta(days=1)).date(),
        actual_only=True,
    )
    prev_room_charges_by_day = {}
    for charge in charges_between(previous_start, previous_end):
        category = str(charge.get("charge_category") or charge.get("charge_type") or "").lower()
        if category in ROOM_CHARGE_CATEGORIES:
            day = _date_part(charge.get("business_date") or charge.get("date"))
            _add_currency_amount(prev_room_charges_by_day.setdefault(day, {}), charge_currency(charge), charge_amount(charge))
    prev_performance = room_period_performance(prev_metrics, prev_room_charges_by_day, fallback_currency=native_currency)
    prev_revenue = sum(charge_amount(charge) for charge in previous_charges)
    prev_revenue_by_currency = _currency_breakdown(previous_charges, charge_amount, charge_currency)
    prev_adr_by_currency = prev_performance["adr_by_currency"]
    # Preserve this endpoint's legacy mixed-currency scalar contract. Native
    # consumers use prev_month_adr_by_currency; never sum unlike currencies.
    prev_adr = _single_currency_amount(prev_adr_by_currency)
    ly_charges = charges_between(last_year_start, last_year_end)
    ly_revenue = sum(charge_amount(charge) for charge in ly_charges)
    ly_revenue_by_currency = _currency_breakdown(ly_charges, charge_amount, charge_currency)

    today_revenue = _single_currency_amount(today_revenue_by_currency)
    week_revenue = _single_currency_amount(week_revenue_by_currency)
    month_revenue = _single_currency_amount(month_revenue_by_currency)
    prev_revenue = _single_currency_amount(prev_revenue_by_currency)
    ly_revenue = _single_currency_amount(ly_revenue_by_currency)

    from modules.pms_core.property_report_projections import property_income_report, property_revenue_kpis
    from modules.pms_core.property_reporting_currency import load_historical_rates
    property_rates = await load_historical_rates(db, tenant_id, date_type.fromisoformat(charge_range_start), today_start.date(),
        base_currency=native_currency, currencies={charge_currency(row) for row in period_charges} | {currency_code(row.get("currency"), native_currency) for row in all_payments})
    base = property_rates.currency
    def projected(rows, metrics, first, last):
        return property_revenue_kpis(rows, metrics, first, last, property_rates)
    day_kpis = projected(daily_period_charges, [today_metric], today_start.date(), today_start.date())
    period_kpis = projected(month_charges, metric_rows, trend_start.date(), today_start.date())
    prev_kpis = projected(previous_charges, prev_metrics, previous_start.date(), (previous_end-timedelta(days=1)).date())
    def performance_view(old, kpis):
        return {**old, "currency": base, "currency_policy": kpis["currency_policy"],
            "room_revenue": kpis["room_revenue"], "room_revenue_by_currency": kpis["room_revenue_by_currency"],
            "room_revenue_net": kpis["room_revenue_net"], "room_revenue_net_by_currency": kpis["room_revenue_net_by_currency"],
            "adr": kpis["adr"], "adr_by_currency": kpis["adr_by_currency"],
            "revpar": kpis["rev_par"], "revpar_by_currency": kpis["rev_par_by_currency"],
            "revenue_source": "posted", "adr_basis": kpis["adr_basis"], "posting_pending": kpis["posting_pending"],
            "posting_gap_days": kpis.get("posting_gap_days", [])}
    property_summary = {"today_revenue": day_kpis["total_revenue"],
        "today_revenue_by_currency": day_kpis["total_revenue_by_currency"],
        "today_room_revenue": day_kpis["room_revenue"], "today_room_revenue_by_currency": day_kpis["room_revenue_by_currency"],
        "posted_room_revenue": day_kpis["room_revenue"], "posted_room_revenue_by_currency": day_kpis["room_revenue_by_currency"],
        "adr": day_kpis["adr"], "adr_by_currency": day_kpis["adr_by_currency"],
        "revpar": day_kpis["rev_par"], "revpar_by_currency": day_kpis["rev_par_by_currency"],
        "fnb_revenue": day_kpis["fb_revenue"], "fnb_revenue_by_currency": day_kpis["fb_revenue_by_currency"],
        "room_revenue_source": "posted"}
    property_comparison = {}
    for prefix, rows, first, last in (("week", week_charges, week_start.date(), today_start.date()),
            ("month", month_charges, trend_start.date(), today_start.date()),
            ("prev_month", previous_charges, previous_start.date(), (previous_end-timedelta(days=1)).date()),
            ("last_year", ly_charges, last_year_start.date(), (last_year_end-timedelta(days=1)).date())):
        value = projected(rows, [], first, last)["total_revenue"]
        property_comparison[prefix+"_revenue"] = value
        property_comparison[prefix+"_revenue_by_currency"] = {base: value}
    property_comparison.update(prev_month_adr=prev_kpis["adr"], prev_month_adr_by_currency=prev_kpis["adr_by_currency"],
        prev_period_revpar=prev_kpis["rev_par"], prev_period_revpar_by_currency=prev_kpis["rev_par_by_currency"])
    from modules.pms_core.property_reporting_currency import PropertyAccumulator
    grouped_values = PropertyAccumulator(property_rates)
    for charge in attributed_charges:
        booking = revenue_bookings.get(str(charge.get("booking_id"))) or {}
        src = (str(booking.get("booking_source") or "direct").strip() or "direct") if booking else "unassigned"
        room_type = booking.get("room_type") or rooms_by_id.get(str(booking.get("room_id")), {}).get("room_type")
        kind = _normalized_room_type(type_labels(room_type)) if room_type else "Eşleştirilmemiş"
        grouped_values.add("source:"+src, charge_amount(charge), charge)
        grouped_values.add("type:"+kind, charge_amount(charge), charge)
    property_sources = {"revenue": {key: grouped_values.total("source:"+key) for key in source_distribution},
        "revenue_by_currency": {key: {base: grouped_values.total("source:"+key)} for key in source_distribution}}
    property_room_types = {key: {**row, "revenue": grouped_values.total("type:"+key),
        "revenue_by_currency": {base: grouped_values.total("type:"+key)}} for key, row in room_type_occ.items()}
    property_trend = property_income_report(month_charges, trend_start.date(), today_start.date(), property_rates)["revenue_trend"]
    for row in property_trend:
        row["label"] = datetime.fromisoformat(row["date"]).strftime("%d %b")

    from modules.pms_core.property_front_cashier import property_front_cashier
    property_cashier = property_front_cashier(daily_charges, all_payments, property_rates)

    return {
        "property_reporting": {**property_cashier, "currency": base, "currency_policy": period_kpis["currency_policy"],
            "summary": property_summary, "booking_sources": property_sources, "room_type_occupancy": property_room_types, "period_metrics": performance_view(period_performance, period_kpis),
            "period_comparison": property_comparison, "revenue_trend": property_trend,
            "daily_analysis": {"collections": property_cashier["payments"]["total_paid"],
                "collections_by_currency": property_cashier["payments"]["totals_by_currency"],
                "room_revenue": day_kpis["room_revenue"], "room_revenue_by_currency": day_kpis["room_revenue_by_currency"],
                "posted_room_revenue": day_kpis["room_revenue"], "posted_room_revenue_by_currency": day_kpis["room_revenue_by_currency"],
                "adr": day_kpis["adr"], "adr_by_currency": day_kpis["adr_by_currency"],
                "revpar": day_kpis["rev_par"], "revpar_by_currency": day_kpis["rev_par_by_currency"], "revenue_source": "posted"}},
        "date": today.strftime("%Y-%m-%d"),
        "summary": {
            "total_rooms": available_rooms_today,
            "physical_rooms": total_rooms,
            "blocked_rooms": max(total_rooms - available_rooms_today, 0),
            "occupied_rooms": occupied_today,
            "occupancy_percentage": occupancy_pct,
            "arrivals": arrivals,
            "departures": departures,
            "in_house": in_house,
            "no_shows": no_shows,
            "cancellations": cancellations,
            "today_revenue": round(today_revenue, 2),
            "today_revenue_by_currency": today_revenue_by_currency,
            "today_revenue_source": "posted",
            "today_room_revenue": daily_performance["room_revenue"],
            "today_room_revenue_by_currency": today_room_revenue_by_currency,
            "posted_room_revenue": today_room_revenue,
            "posted_room_revenue_by_currency": posted_room_revenue_by_currency,
            "room_revenue_source": daily_performance["revenue_source"],
            "adr": adr,
            "adr_by_currency": daily_performance["adr_by_currency"],
            "revpar": revpar,
            "revpar_by_currency": daily_performance["revpar_by_currency"],
            "fnb_revenue": round(fnb_revenue, 2),
            "fnb_revenue_by_currency": fnb_revenue_by_currency,
        },
        "period_metrics": period_performance,
        "period_activity": {
            "arrivals": period_arrivals,
            "departures": period_departures,
            "no_shows": period_no_shows,
            "cancellations": period_cancellations,
        },
        "period_comparison": {
            "week_revenue": round(week_revenue, 2),
            "week_revenue_by_currency": week_revenue_by_currency,
            "week_revenue_source": "posted",
            "week_bookings": len(week_bookings),
            "month_revenue": round(month_revenue, 2),
            "month_revenue_by_currency": month_revenue_by_currency,
            "month_revenue_source": "posted",
            "month_bookings": len(month_bookings),
            "prev_month_revenue": round(prev_revenue, 2),
            "prev_month_revenue_by_currency": prev_revenue_by_currency,
            "prev_month_bookings": len(prev_bookings),
            "prev_month_adr": prev_adr,
            "prev_month_adr_by_currency": prev_adr_by_currency,
            "prev_period_occupancy": prev_performance["occupancy_percentage"],
            "prev_period_revpar": prev_performance["revpar"],
            "prev_period_revpar_by_currency": prev_performance["revpar_by_currency"],
            "last_year_revenue": round(ly_revenue, 2),
            "last_year_revenue_by_currency": ly_revenue_by_currency,
            "last_year_bookings": len(ly_bookings),
        },
        "occupancy_trend": occupancy_trend,
        "revenue_trend": revenue_trend,
        "room_status": room_status_counts,
        "room_status_snapshot": "current",
        "room_types": room_types,
        "room_type_occupancy": room_type_occ,
        "booking_sources": {
            "distribution": source_distribution,
            "revenue": {
                source: _single_currency_amount(totals)
                for source, totals in source_revenue_by_currency.items()
            },
            "revenue_by_currency": {
                source: {code: rounded(amount) for code, amount in sorted(totals.items())}
                for source, totals in source_revenue_by_currency.items()
            },
        },
        "country_distribution": country_dist,
        "payments": {
            "by_method": payment_methods,
            "total_paid": round(total_paid, 2),
            "total_pending": pending_invoices,
            "transaction_count": len(payment_rows),
            "rows": sorted(payment_rows, key=lambda row: str(row.get("processed_at") or "")),
            "totals_by_currency": {code: rounded(amount) for code, amount in payment_totals_by_currency.items()},
            "reporting_currency": REPORTING_CURRENCY,
            "received_totals_by_currency": {code: rounded(amount) for code, amount in received_payment_totals_by_currency.items()},
            "conversion_issue_count": len(payment_conversion_issues),
            "conversion_issues": payment_conversion_issues,
            "totals_by_method_currency": {
                method: {code: rounded(amount) for code, amount in totals.items()}
                for method, totals in payment_totals_by_method_currency.items()
            },
            "currency_exchanges": currency_exchanges,
        },
        "cash_movements": cash_movements,
        # Return the complete selected-period guest dataset; frontend search /
        # CSV must not silently disagree with the summary's person counts.
        "guest_list": recent_guests_data,
        "daily_lists": {
            "in_house": daily_in_house,
            "arrivals": daily_arrivals,
            "departures": daily_departures,
        },
        "housekeeping": {
            "room_status_snapshot": "current",
            "completed": hk_completed,
            "pending": hk_pending,
            "in_progress": hk_in_progress,
            "total": len(housekeeping_rows),
            "dirty": sum(1 for row in housekeeping_rows if row["room_status"] == "dirty"),
            "clean": sum(1 for row in housekeeping_rows if row["room_status"] in {"available", "clean", "inspected"}),
            "due_out": sum(1 for row in housekeeping_rows if row["due_out"] and not row["departed"]),
            "departed": sum(1 for row in housekeeping_rows if row["departed"]),
            "rows": sorted(housekeeping_rows, key=lambda row: (str(row.get("room_number") or ""), str(row.get("created_at") or ""))),
        },
        "front_cashier": {
            "charge_total": charge_total,
            "charge_total_by_currency": charge_totals_by_currency,
            "collection_total": total_paid,
            "cash_total": cash_total,
            "non_cash_total": non_cash_total,
            "net_cash_movement": cash_total,
            "net_cash_movement_by_currency": payment_totals_by_method_currency.get("cash", {}),
            "daily_balance_change": daily_balance_change,
            "daily_balance_change_by_currency": balance_change_by_currency,
            "uncollected_charges": uncollected_charges,
            "uncollected_charges_by_currency": uncollected_by_currency,
            "charge_count": len(daily_charges),
            "payment_count": len(payment_rows),
        },
        "room_rate_control": room_rate_rows,
        "daily_analysis": {
            "date": target_day,
            "occupied_rooms": occupied_today,
            "total_rooms": available_rooms_today,
            "physical_rooms": total_rooms,
            "blocked_rooms": max(total_rooms - available_rooms_today, 0),
            "occupancy_percentage": occupancy_pct,
            "arrivals": arrivals,
            "departures": departures,
            "in_house_guests": reservation_party_counts(in_house_bookings)["total"],
            "in_house_party": reservation_party_counts(in_house_bookings),
            "registered_guest_profiles": len(daily_in_house),
            "room_revenue": analysis_room_revenue,
            "room_revenue_by_currency": daily_performance["room_revenue_by_currency"],
            "posted_room_revenue": today_room_revenue,
            "posted_room_revenue_by_currency": posted_room_revenue_by_currency,
            "expected_room_revenue": expected_room_revenue,
            "expected_room_revenue_by_currency": expected_room_revenue_by_currency,
            "revenue_source": analysis_revenue_source,
            "adr": analysis_adr,
            "revpar": analysis_revpar,
            "collections": total_paid,
            "collections_by_currency": {code: rounded(amount) for code, amount in payment_totals_by_currency.items()},
            "adr_by_currency": daily_performance["adr_by_currency"],
            "revpar_by_currency": daily_performance["revpar_by_currency"],
        },
        "maintenance": {"open": maint_open, "completed_month": maint_completed},
        "finance": {"pending_invoices": pending_invoices, "paid_invoices_month": paid_invoices},
    }
