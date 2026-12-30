"""Auto-split from finance.py — section: folio."""

import logging

logger = logging.getLogger(__name__)
import asyncio
import html
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.security import HTTPBearer
from pydantic import BaseModel, Field, field_validator

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side  # noqa: F401
    from openpyxl.utils import get_column_letter  # noqa: F401
except ImportError:
    Workbook = None

from core.business_date_service import ensure_business_date_initialized, stamp_open_business_date
from core.database import client, db
from core.helpers import create_audit_log
from core.pagination import PaginationParams, paginate
from core.security import get_current_user
from core.utils import calculate_folio_balance
from models.enums import ChargeCategory, FolioOperationType, PaymentType
from models.schemas import (
    ChargeCreate,
    Folio,
    FolioCharge,
    FolioCreate,
    FolioOperation,
    FolioOperationCreate,
    Payment,
    PaymentCreate,
    User,
)
from modules.folio.services.folio_balance_read_service import FolioBalanceReadService
from modules.folio.services.open_folio_service import OpenFolioService
from modules.pms_core.payment_cashier_snapshot import cash_refundable_minor, cashier_values
from modules.pms_core.receivable_reporting import folio_snapshots, receivable_rows, report_day, row_totals
from modules.pms_core.report_money import add_amount, amounts_text, rounded_totals, single_amount
from modules.pms_core.reporting_financials import deduplicate_report_payments, is_valid_payment, stamp_reporting_values
from modules.pms_core.role_permission_service import require_any_op, require_op
from modules.pms_core.split_folio_collection import SplitCollection, collect_split_folio
from shared_kernel.atomic_workflow import run_atomic
from shared_kernel.idempotency import (
    build_request_hash,
    claim_idempotency,
    claim_short_window_dedup,
    complete_idempotency,
    get_idempotency_key,
    release_idempotency,
)
from shared_kernel.shadow_metrics import compare_folio_payloads, run_shadow_compare

try:
    from cache_manager import cache, cached
except ImportError:
    cache = None  # type: ignore

    def cached(ttl=300, key_prefix=""):
        def decorator(func):
            return func

        return decorator


router = APIRouter()
security = HTTPBearer()


@router.get('/folio/booking/{booking_id}/paid-counter-preview')
async def preview_paid_counter(booking_id: str, review_closed_folios: bool = False, current_user: User = Depends(get_current_user),
    _perm=Depends(require_op('manage_city_ledger'))):
    from modules.pms_core.payment_counter_reconciliation import preview

    return await preview(db, current_user.tenant_id, booking_id, review_closed_folios=review_closed_folios)


@router.post('/folio/booking/{booking_id}/reconcile-paid-counter')
async def reconcile_paid_counter(booking_id: str, body: dict = Body(...),
    current_user: User = Depends(get_current_user), _perm=Depends(require_op('manage_city_ledger'))):
    from pymongo.errors import OperationFailure

    from modules.pms_core.payment_counter_reconciliation import reconcile

    if set(body) not in ({'source_revision', 'reason'}, {'source_revision', 'reason', 'review_closed_folios'}):
        raise HTTPException(422, 'Güncel kaynak önizlemesi gereklidir')
    if 'review_closed_folios' in body and body['review_closed_folios'] is not True:
        raise HTTPException(422, 'Kapalı folyolar için açık inceleme onayı gereklidir')
    if not isinstance(body['source_revision'], str) or len(body['source_revision']) != 64:
        raise HTTPException(422, 'Güncel kaynak önizlemesi gereklidir')
    if not isinstance(body['reason'], str) or not 5 <= len(body['reason'].strip()) <= 500:
        raise HTTPException(422, '5–500 karakterlik mutabakat nedeni gereklidir')
    try:
        return await reconcile(db, current_user.tenant_id, booking_id, body['source_revision'], body['reason'].strip(), current_user.id,
                               review_closed_folios=body.get('review_closed_folios', False))
    except OperationFailure as exc:
        if exc.has_error_label('TransientTransactionError'):
            raise HTTPException(409, 'Kaynak eşzamanlı değişti; önizlemeyi yenileyin') from None
        raise


def _ts_sort_key(value) -> str:
    """Type-safe sort key for timestamp fields that may arrive as a mix of
    `datetime`/`date` (newer writers) and `str`/`None` (legacy/transfer ops).
    Sorting a mixed list directly raises `TypeError: '<' not supported between
    datetime and str` and 500s the endpoint, so coerce everything to a
    comparable ISO string here.
    """
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        try:
            return value.isoformat()
        except Exception:
            return str(value)
    return str(value)


def _normalize_currency(value: object, fallback: str = "TRY") -> str:
    code = str(value or fallback or "TRY").strip().upper()
    return "TRY" if code in {"TL", "TRL"} else code


folio_balance_read_service = FolioBalanceReadService()
open_folio_service = OpenFolioService()


async def _company_receivable_rows(tenant_id, company_id=None):
    from core.tenant_currency import get_tenant_currency

    state = await ensure_business_date_initialized(db, tenant_id)
    currency, _ = await get_tenant_currency(tenant_id)
    day = report_day(state["business_date"])
    return day, await receivable_rows(db, tenant_id, day, fallback_currency=currency, company_id=company_id)


def _folio_export_transactions(charges: list[dict], payments: list[dict]) -> list[dict]:
    """Return the financially effective transactions for a folio statement.

    An exported statement is an accounting document, not a raw event log.  It
    must therefore apply the same invalid-payment rule as financial reports:
    voided, failed, cancelled and rejected payments never reduce the amount
    due or appear as a successful collection.
    """
    transactions: list[dict] = []
    for charge in charges:
        if charge.get("voided"):
            continue
        transactions.append(
            {
                "date": charge.get("business_date") or str(charge.get("created_at") or "")[:10],
                "desc": charge.get("description", "Charge"),
                "type": str(charge.get("charge_type", "N/A")).title(),
                "amount": float(charge.get("amount", 0)),
                "is_charge": True,
            }
        )
    for payment in payments:
        if not is_valid_payment(payment):
            continue
        transactions.append(
            {
                "date": payment.get("payment_date") or payment.get("date") or str(payment.get("created_at") or "")[:10],
                "desc": payment.get("description", str(payment.get("method", "Payment")).title()),
                "type": "Payment",
                "amount": float(payment.get("amount", 0)),
                "is_charge": False,
            }
        )
    return sorted(transactions, key=lambda transaction: str(transaction["date"]))


async def _increment_booking_paid_amount(tenant_id: str, booking_id: str, amount: float, currency: str) -> None:
    """Keep the legacy reservation counter aligned with a NEW kept receipt.

    Preserve prior source credit and increment atomically, rather than replacing
    it with the current payment rows. Exact replays return before this step;
    cash-shift compensation also finishes before it. Never invent cross-ledger
    conversion for a reservation counter denominated in a different currency.
    """
    bookings = getattr(db, "bookings", None)
    if bookings is None:
        return
    booking = await bookings.find_one({"id": booking_id, "tenant_id": tenant_id}, {"_id": 0, "currency": 1})
    if booking is None:
        return
    if booking.get("currency") and _normalize_currency(booking["currency"]) != _normalize_currency(currency):
        logger.warning("Folio receipt counter needs explicit cross-currency reconciliation")
        return
    await bookings.update_one(
        {"id": booking_id, "tenant_id": tenant_id, "currency": booking.get("currency")},
        [{"$set": {"paid_amount": {"$round": [{"$add": [{"$ifNull": ["$paid_amount", 0]}, amount]}, 2]}}}],
    )


async def _decrement_booking_paid_amount(tenant_id: str, booking_id: str, amount: float, currency: str | None = None, *, database=None) -> float:
    """Reverse only the amount previously credited to a booking payment total."""
    storage = database if database is not None else db
    projection = {"_id": 0, "paid_amount": 1}
    if currency:
        projection["currency"] = 1
    booking = await storage.bookings.find_one(
        {"id": booking_id, "tenant_id": tenant_id},
        projection,
    )
    if not booking:
        return 0.0
    if currency and booking.get("currency") and _normalize_currency(booking["currency"]) != _normalize_currency(currency):
        logger.warning("Folio refund counter needs explicit cross-currency reconciliation")
        return 0.0
    adjustment = min(float(booking.get("paid_amount") or 0), float(amount or 0))
    if adjustment:
        await storage.bookings.update_one(
            {"id": booking_id, "tenant_id": tenant_id},
            {"$inc": {"paid_amount": -adjustment}},
        )
    return adjustment


@router.post("/folio/create", response_model=Folio)
async def create_folio(
    folio_data: FolioCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Create a new folio for a booking"""
    from modules.pms_core.role_permission_service import RolePermissionService  # Bug CQ-R2

    RolePermissionService().enforce_user_permission(current_user, "post_charge")
    return await open_folio_service.create(folio_data, current_user, request)


@router.get("/folio/list")
async def list_folios(status: str | None = None, p: PaginationParams = Depends(paginate(default_limit=50, max_limit=500)), current_user: User = Depends(get_current_user)):
    """List all folios for the current tenant with optional status filter."""
    limit, offset = p.limit, p.offset
    query = {"tenant_id": current_user.tenant_id}
    if status:
        query["status"] = status

    # Sprint 33: parallelize list + count, then BATCH-fetch bookings via $in
    # (was N+1 — one find_one per folio causing 6.6s on 50 rows).
    import asyncio as _asyncio

    folios_q = db.folios.find(query, {"_id": 0}).sort("created_at", -1).skip(offset).limit(limit).to_list(limit)
    total_q = db.folios.count_documents(query)
    folios, total = await _asyncio.gather(folios_q, total_q)

    from core.tenant_currency import get_tenant_currency
    currency, _ = await get_tenant_currency(current_user.tenant_id)
    snapshots = await folio_snapshots(db, current_user.tenant_id, folios, fallback_currency=currency, include_booking_extras=True)

    room_ids = list({snap["booking"].get("room_id") for snap in snapshots.values() if snap["booking"].get("room_id")})
    rooms = await db.rooms.find({"tenant_id": current_user.tenant_id, "id": {"$in": room_ids}}, {"_id": 0, "id": 1, "room_number": 1}).to_list(len(room_ids)) if room_ids else []
    room_numbers = {room["id"]: room.get("room_number", "") for room in rooms}
    for folio in folios:
        snapshot = snapshots[folio["id"]]
        booking = snapshot["booking"]
        folio["currency"] = snapshot["currency"]
        folio["balance_by_currency"] = snapshot["balance_by_currency"]
        folio["balance"] = single_amount(snapshot["balance_by_currency"])
        if booking:
            folio["guest_name"] = booking.get("guest_name", "")
            folio["room_number"] = booking.get("room_number") or room_numbers.get(booking.get("room_id"), "")
            folio["check_in"] = booking.get("check_in", "")
            folio["check_out"] = booking.get("check_out", "")

    return {
        "folios": folios,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/folio/dashboard-stats")
@cached(ttl=300, key_prefix="folio_dashboard_stats")  # Cache for 5 minutes
async def get_folio_dashboard_stats(
    current_user=Depends(get_current_user),  # v68 Bug DE: tenant-scoped cache key
    _perm=Depends(require_op("view_finance_reports")),  # v70 Bug DG: HK/FO finance leak
    _nocache: bool = Query(False, alias="nocache"),
):
    """Get folio statistics for dashboard"""

    try:
        tid = current_user.tenant_id
        day, rows = await _company_receivable_rows(tid)
        from core.tenant_currency import get_tenant_currency
        currency, _ = await get_tenant_currency(tid)
        now = datetime.now(UTC)
        since = now - timedelta(hours=24)

        async def recent(collection, fields):
            clauses = []
            for field in fields:
                clauses.extend([{field: {"$gte": since.isoformat(), "$lte": now.isoformat()}}, {field: {"$gte": since, "$lte": now}}])
            candidates = await collection.find({"tenant_id": tid, "$or": clauses}, {"_id": 0}).to_list(None)
            result = []
            for row in candidates:
                for field in fields:
                    value = row.get(field)
                    if not value or (isinstance(value, str) and len(value) <= 10):
                        continue
                    try:
                        timestamp = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
                        timestamp = timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp.astimezone(UTC)
                    except (ValueError, TypeError):
                        continue
                    if since <= timestamp <= now:
                        result.append(row)
                    break
            return result

        charges, payments, total_open = await asyncio.gather(
            recent(db.folio_charges, ("posted_at", "created_at", "date")),
            recent(db.payments, ("processed_at", "payment_date", "date", "created_at")),
            db.folios.count_documents({"tenant_id": tid, "status": "open"}),
        )
        totals = row_totals(rows)
        return {
            "total_open_folios": total_open,
            "total_outstanding_balance": single_amount(totals),
            "outstanding_by_currency": totals,
            "currency": next(iter(totals), currency) if len(totals) <= 1 else None,
            "as_of_date": day.isoformat(),
            "recent_charges_24h": sum(not row.get("voided") for row in charges),
            "recent_payments_24h": sum(is_valid_payment(row) for row in deduplicate_report_payments(payments)),
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Folio dashboard report failed tenant=%s", current_user.tenant_id)
        raise HTTPException(status_code=503, detail="Folyo özeti alınamadı; lütfen yeniden deneyin.") from exc


@router.get("/folio/pending-ar")
@cached(ttl=600, key_prefix="folio_pending_ar")  # Cache for 10 min
async def get_pending_ar(
    current_user=Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
    _nocache: bool = Query(False, alias="nocache"),
):
    """Company receivables, never a sum of nominal currencies or a cached balance."""
    try:
        tid = current_user.tenant_id
        companies = await db.companies.find({"tenant_id": tid}, {"_id": 0}).to_list(None)
        day, rows = await _company_receivable_rows(tid)
        grouped = {}
        for row in rows:
            if row.get("company_id"):
                grouped.setdefault(row["company_id"], []).append(row)
        known = {company["id"] for company in companies}
        companies.extend({"id": cid, "name": "Şirket kaydı bulunamadı"} for cid in grouped if cid not in known)
        result = []
        for company in companies:
            folios = grouped.get(company["id"], [])
            if not folios:
                continue
            totals = row_totals(folios)
            buckets = {key: {} for key in ("0-7", "8-14", "15-30", "30+", "unknown")}
            ages = []
            for row in folios:
                created = report_day(row["created_at"])
                age = max((day - created).days, 0) if created else None
                ages.append((created, age))
                key = "unknown" if age is None else "0-7" if age <= 7 else "8-14" if age <= 14 else "15-30" if age <= 30 else "30+"
                for code, amount in row["balance_by_currency"].items():
                    add_amount(buckets[key], code, amount)
            known_ages = [(created, age) for created, age in ages if created is not None]
            oldest, age = min(known_ages) if known_ages else (None, None)
            result.append({**{key: company.get(key) for key in ("contact_person", "contact_email", "contact_phone", "corporate_code")},
                "company_id": company["id"], "company_name": company.get("name") or "—", "payment_terms": company.get("payment_terms", "Net 30"),
                "total_outstanding": single_amount(totals), "total_outstanding_by_currency": totals, "open_folios_count": len(folios),
                "oldest_invoice_date": oldest.isoformat() if oldest else None, "days_outstanding": age,
                "aging": {key: single_amount(value) for key, value in buckets.items()},
                "aging_by_currency": {key: rounded_totals(value) for key, value in buckets.items()},
                "unknown_age_count": sum(created is None for created, _ in ages),
                "as_of_date": day.isoformat(), "basis": "posted_folio_ledger", "aging_basis": "folio_created_date"})
        return sorted(result, key=lambda row: -(row["days_outstanding"] or 0))
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Company receivables could not be verified")
        raise HTTPException(503, "Alacak bakiyeleri doğrulanamadı; yeniden deneyin.") from exc


@router.get("/folio/pending-ar/excel")
async def export_pending_ar(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    """Export exactly the company-linked open-folio cohort used on this page."""
    from core.utils import create_excel_workbook, excel_response

    companies = await db.companies.find({"tenant_id": current_user.tenant_id}, {"_id": 0}).to_list(None)
    company_map = {c["id"]: c for c in companies}
    day, rows = await _company_receivable_rows(current_user.tenant_id)
    data = []
    for row in rows:
        if not row.get("company_id"):
            continue
        company = company_map.get(row["company_id"], {"name": "Şirket kaydı bulunamadı"})
        created = report_day(row["created_at"])
        age = max((day - created).days, 0) if created else None
        for code, amount in row["balance_by_currency"].items():
            data.append([company.get("name") or "—", company.get("corporate_code") or "", row["folio_number"] or row["folio_id"],
                         row["guest_name"], row["created_at"], age, code, amount])
    workbook = create_excel_workbook(f"Açık Cari Folyolar — {day.isoformat()}",
        ["Şirket", "Cari Kod", "Folyo", "Misafir", "Açılış Tarihi", "Folyo Yaşı (Gün)", "Para Birimi", "Açık Bakiye"], data)
    return excel_response(workbook, f"company-open-folios-{day.isoformat()}.xlsx")


@router.get("/folio/pending-ar/{company_id}")
async def get_pending_ar_details(
    company_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    tenant_id = current_user.tenant_id
    company = await db.companies.find_one({"id": company_id, "tenant_id": tenant_id}, {"_id": 0})
    day, rows = await _company_receivable_rows(tenant_id, company_id=company_id)
    if not company:
        if not rows:
            raise HTTPException(404, "Cari hesap bulunamadı")
        company = {"name": "Şirket kaydı bulunamadı"}
    totals = row_totals(rows)
    return {"company": {"id": company_id, **{key: company.get(key) for key in ("name", "contact_person", "contact_email", "contact_phone")}},
            "folios": [{**row, "check_out": row["checkout_date"], "folio_number": row["folio_number"] or f'F-{row["folio_id"][:8]}'} for row in rows],
            "total_outstanding": single_amount(totals), "total_outstanding_by_currency": totals,
            "as_of_date": day.isoformat(), "basis": "posted_folio_ledger"}


@router.post("/folio/pending-ar/{company_id}/send-reminder")
async def send_pending_ar_reminder(
    company_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_charge")),
):
    details = await get_pending_ar_details(company_id, current_user, None)
    company = details["company"]
    recipient = (company.get("contact_email") or "").strip()
    if not recipient:
        raise HTTPException(status_code=422, detail="Cari hesap için iletişim e-postası tanımlı değil")

    tenant = await db.tenants.find_one({"id": current_user.tenant_id}, {"_id": 0, "name": 1})
    hotel_name = (tenant or {}).get("name") or "Syroce PMS"
    rows_html = "".join(
        "<tr>"
        f"<td>{html.escape(str(row['folio_number']))}</td>"
        f"<td>{html.escape(str(row['room_number']))}</td>"
        f"<td>{html.escape(str(row['guest_name']))}</td>"
        f"<td style='text-align:right'>{html.escape(amounts_text(row['balance_by_currency']))}</td>"
        "</tr>"
        for row in details["folios"]
    )
    body = (
        f"<p>Sayın {html.escape(company.get('contact_person') or company.get('name') or 'Yetkili')},</p>"
        f"<p>{html.escape(hotel_name)} nezdindeki toplam <strong>{' · '.join(f'{amount:,.2f} {html.escape(code)}' for code, amount in details['total_outstanding_by_currency'].items())}</strong> "
        "tutarındaki açık bakiyenize ilişkin döküm aşağıdadır.</p>"
        "<table style='border-collapse:collapse;width:100%'><thead><tr>"
        "<th>Folyo</th><th>Oda</th><th>Misafir</th><th style='text-align:right'>Bakiye</th>"
        f"</tr></thead><tbody>{rows_html}</tbody></table>"
        "<p>Ödeme durumu hakkında bilgi vermenizi rica ederiz.</p>"
    )
    from core.email import send_email

    result = await send_email(
        to=recipient,
        subject=f"{hotel_name} açık bakiye hatırlatması",
        html=body,
    )
    if not result.get("sent"):
        raise HTTPException(status_code=502, detail=result.get("error") or "Hatırlatma e-postası gönderilemedi")

    reminder = {
        "id": str(uuid.uuid4()),
        "tenant_id": current_user.tenant_id,
        "company_id": company_id,
        "recipient": recipient,
        "amount": details["total_outstanding"],
        "amount_by_currency": details["total_outstanding_by_currency"],
        "folio_ids": [row["folio_id"] for row in details["folios"]],
        "sent_by": current_user.id,
        "sent_at": datetime.now(UTC).isoformat(),
        "provider": result.get("provider"),
        "provider_id": result.get("id"),
    }
    await db.ar_reminders.insert_one(reminder)
    await create_audit_log(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action="pending_ar_reminder_sent",
        entity_type="company",
        entity_id=company_id,
        changes={"recipient": recipient, "amount": details["total_outstanding"], "amount_by_currency": details["total_outstanding_by_currency"]},
    )
    return {"sent": True, "recipient": recipient, "sent_at": reminder["sent_at"]}


@router.get("/folio/booking/{booking_id}", response_model=list[Folio])
# Not cached: golf, spa, POS and outbox consumers post charges from many
# places, so a cached balance stayed minutes behind the ledger.
async def get_booking_folios(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_op("view_folio", "view_finance_reports")),  # v70 Bug DG
):
    """Get all folios for a booking"""
    folios = await db.folios.find({"booking_id": booking_id, "tenant_id": current_user.tenant_id}, {"_id": 0}).to_list(1000)

    # Calculate current balance + backfill legacy folios that pre-date the
    # folio_number / folio_type schema fields (Pydantic response model would
    # otherwise raise 500 ResponseValidationError on rows missing these keys).
    for folio in folios:
        folio["balance"] = await calculate_folio_balance(folio["id"], current_user.tenant_id)
        if not folio.get("folio_number"):
            folio["folio_number"] = f"F-{(folio.get('id') or '')[:8] or 'LEGACY'}"
        if not folio.get("folio_type"):
            folio["folio_type"] = "guest"

    return folios


@router.get("/folio/{folio_id}", response_model=dict[str, Any])
# Not cached (see get_booking_folios). `nocache` is kept for older clients.
async def get_folio_details(
    folio_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_op("view_folio", "view_finance_reports")),  # v70 Bug DG
    _nocache: bool = Query(False, alias="nocache"),
):
    """Get folio with charges and payments"""
    semantic_response = await folio_balance_read_service.get_folio_details(
        tenant_id=current_user.tenant_id,
        folio_id=folio_id,
    )
    asyncio.create_task(
        run_shadow_compare(
            endpoint="folio",
            tenant_id=current_user.tenant_id,
            property_id=request.headers.get("x-property-id"),
            correlation_id=request.headers.get("x-correlation-id"),
            semantic_payload=semantic_response,
            legacy_loader=lambda: _legacy_get_folio_details(
                tenant_id=current_user.tenant_id,
                folio_id=folio_id,
            ),
            comparator=compare_folio_payloads,
            entity_id=folio_id,
        )
    )
    return semantic_response


async def _legacy_get_folio_details(tenant_id: str, folio_id: str):
    folio = await db.folios.find_one({"id": folio_id, "tenant_id": tenant_id}, {"_id": 0})

    if not folio:
        raise HTTPException(status_code=404, detail="Folio not found")

    from modules.folio.repository import FolioRepository

    repository = FolioRepository()
    charges = await repository.get_charges(tenant_id, folio_id)
    payments = await repository.get_payments(tenant_id, folio_id)
    balance = await repository.get_balance(tenant_id, folio_id)
    folio["balance"] = balance

    return {"folio": folio, "charges": charges, "payments": payments, "balance": balance}


@router.get("/folio/{folio_id}/excel")
# Not cached: a printed folio must show the current ledger.
async def export_folio_excel(
    folio_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_op("view_folio", "view_finance_reports")),  # v70 Bug DG
):
    """Export Folio to a Professional Excel Document"""
    folio_data = await _legacy_get_folio_details(current_user.tenant_id, folio_id)

    folio = folio_data["folio"]
    charges = folio_data["charges"]
    payments = folio_data["payments"]

    tenant_info = await db.properties.find_one({"tenant_id": current_user.tenant_id}) or {}
    hotel_name = tenant_info.get("name", "Syroce PMS Hotel")

    if not Workbook:
        raise HTTPException(status_code=500, detail="Excel export is not available (openpyxl missing)")

    wb = Workbook()
    ws = wb.active
    ws.title = f"Folio_{folio.get('folio_number', folio_id[-6:])}"

    # Styles
    title_font = Font(size=18, bold=True, color="333333")
    header_font = Font(size=12, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="4F81BD", end_color="4F81BD", fill_type="solid")
    border_side = Side(border_style="thin", color="CCCCCC")
    box_border = Border(left=border_side, right=border_side, top=border_side, bottom=border_side)
    align_center = Alignment(horizontal="center", vertical="center")
    align_right = Alignment(horizontal="right")

    # Hotel Header
    ws["A1"] = hotel_name.upper()
    ws["A1"].font = title_font
    ws.merge_cells("A1:E1")

    ws["A2"] = "GUEST FOLIO / HESAP DÖKÜMÜ"
    ws["A2"].font = Font(size=14, italic=True, color="666666")
    ws.merge_cells("A2:E2")

    # Folio Details
    details = [
        ("Folio No", folio.get("folio_number", "N/A")),
        ("Status", folio.get("status", "open").upper()),
        ("Guest Name", folio.get("guest_name", "Unknown Guest")),
        ("Room", folio.get("room_number", "N/A")),
        ("Print Date", datetime.now(UTC).strftime("%Y-%m-%d %H:%M"))
    ]

    row_num = 4
    for k, v in details:
        ws[f"A{row_num}"] = k + ":"
        ws[f"A{row_num}"].font = Font(bold=True)
        ws[f"B{row_num}"] = v
        row_num += 1

    # Transactions Header
    row_num += 2
    headers = ["Date", "Description", "Type", "Charge (+)", "Payment (-)"]
    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=row_num, column=col, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = align_center
        cell.border = box_border

    # Adjust Column Widths
    ws.column_dimensions['A'].width = 15
    ws.column_dimensions['B'].width = 40
    ws.column_dimensions['C'].width = 15
    ws.column_dimensions['D'].width = 15
    ws.column_dimensions['E'].width = 15

    # Transactions Data
    row_num += 1
    total_charges = 0.0
    total_payments = 0.0

    transactions = _folio_export_transactions(charges, payments)
    if folio.get("opening_balance"):
        transactions.insert(0, {"date": folio.get("opening_balance_date") or "", "desc": "Önceki PMS devir bakiyesi (yeni gelir/tahsilat değildir)",
                                "type": "Devir", "amount": float(folio["opening_balance"]), "is_charge": True})

    for tx in transactions:
        ws.cell(row=row_num, column=1, value=tx["date"]).border = box_border
        ws.cell(row=row_num, column=2, value=tx["desc"]).border = box_border
        ws.cell(row=row_num, column=3, value=tx["type"]).border = box_border

        charge_cell = ws.cell(row=row_num, column=4, value=f"{tx['amount']:.2f}" if tx["is_charge"] else "")
        charge_cell.border = box_border
        charge_cell.alignment = align_right

        payment_cell = ws.cell(row=row_num, column=5, value=f"{tx['amount']:.2f}" if not tx["is_charge"] else "")
        payment_cell.border = box_border
        payment_cell.alignment = align_right

        if tx["is_charge"]: total_charges += tx["amount"]
        else: total_payments += tx["amount"]
        row_num += 1

    # Totals
    row_num += 1
    ws.cell(row=row_num, column=3, value="TOTALS:").font = Font(bold=True)
    ws.cell(row=row_num, column=4, value=f"{total_charges:.2f}").font = Font(bold=True)
    ws.cell(row=row_num, column=5, value=f"{total_payments:.2f}").font = Font(bold=True)

    # Balance
    row_num += 2
    ws.cell(row=row_num, column=4, value="BALANCE DUE:").font = Font(bold=True, size=12)
    balance_val = total_charges - total_payments
    bal_cell = ws.cell(row=row_num, column=5, value=f"{balance_val:.2f}")
    bal_cell.font = Font(bold=True, size=12, color="FF0000" if balance_val > 0 else "0070C0")

    import os
    import tempfile

    from fastapi.responses import FileResponse
    fd, path = tempfile.mkstemp(suffix=".xlsx")
    os.close(fd)
    wb.save(path)
    return FileResponse(path, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", filename=f"Folio_{folio.get('folio_number', folio_id)}.xlsx")


@router.post("/folio/{folio_id}/charge", response_model=FolioCharge)
async def post_charge_to_folio(folio_id: str, charge_data: ChargeCreate, request: Request, current_user: User = Depends(get_current_user)):
    """Post a charge to folio"""
    # Role / permission enforcement (Bug CP fix)
    from modules.pms_core.role_permission_service import RolePermissionService

    RolePermissionService().enforce_user_permission(current_user, "post_charge")

    # Optional Idempotency-Key replay protection (cashier double-click / retry).
    idem_key = get_idempotency_key(request)
    idem_lock_id = None
    if idem_key:
        claim = await claim_idempotency(
            db,
            tenant_id=current_user.tenant_id,
            scope=f"folio_charge:{folio_id}",
            idempotency_key=idem_key,
            request_hash=build_request_hash(charge_data.model_dump(mode="json")),
        )
        if claim["status"] == "mismatch":
            raise HTTPException(409, "Aynı işlem anahtarı farklı bir ücret için kullanılamaz")
        if claim["status"] == "replay":
            return claim["response"]
        if claim["status"] == "in_flight":
            raise HTTPException(
                status_code=409,
                detail="Ayni Idempotency-Key ile baska bir istek isleniyor",
            )
        idem_lock_id = claim["lock_id"]

    try:
        folio = await db.folios.find_one({"id": folio_id, "tenant_id": current_user.tenant_id, "status": "open"})

        if not folio:
            raise HTTPException(status_code=404, detail="Folio not found or closed")

        # Calculate amounts with proper rounding
        subtotal = round(charge_data.amount * charge_data.quantity, 2)
        discount = round(max(0.0, float(charge_data.discount_amount or 0.0)), 2)
        if discount > subtotal:
            raise HTTPException(status_code=400, detail="İndirim ara toplamı aşamaz")
        net = round(subtotal - discount, 2)
        vat_rate = max(0.0, min(100.0, float(charge_data.vat_rate or 0.0)))
        vat_amount = round(net * vat_rate / 100.0, 2)
        tax_amount = 0.0

        # Auto-calculate city tax if requested
        if charge_data.auto_calculate_tax and charge_data.charge_category == ChargeCategory.ROOM:
            # Get city tax rule
            tax_rule = await db.city_tax_rules.find_one({"tenant_id": current_user.tenant_id, "active": True})
            if tax_rule:
                if tax_rule.get("flat_amount"):
                    tax_amount = round(tax_rule["flat_amount"], 2)
                else:
                    # Oran, tarihe göre yasal oranı ve yürürlük tarihini dikkate
                    # alan ortak hesaptan gelir (ham kayıttaki oran değil).
                    from routers.finance.konaklama_vergisi_core import get_accommodation_tax_rate

                    open_day = await ensure_business_date_initialized(db, current_user.tenant_id)
                    rate = await get_accommodation_tax_rate(current_user.tenant_id, open_day.get("business_date"))
                    tax_amount = round(net * rate, 2)

        total = round(net + vat_amount + tax_amount, 2)

        charge = FolioCharge(
            tenant_id=current_user.tenant_id,
            folio_id=folio_id,
            booking_id=folio["booking_id"],
            charge_category=charge_data.charge_category,
            description=charge_data.description,
            unit_price=charge_data.amount,
            quantity=charge_data.quantity,
            amount=net,
            subtotal=subtotal,
            discount_amount=discount,
            discount_reason=(charge_data.discount_reason or None) if discount > 0 else None,
            vat_rate=vat_rate,
            vat_amount=vat_amount,
            tax_amount=tax_amount,
            total=total,
            posted_by=current_user.id,
        )

        charge_dict = charge.model_dump()
        charge_dict["date"] = charge_dict["date"].isoformat()
        await stamp_open_business_date(db, current_user.tenant_id, charge_dict)
        await db.folio_charges.insert_one(charge_dict)

        # Persist the replay body immediately after the durable insert so a
        # retry that arrives while we are still running the best-effort
        # side-effects below (balance / audit / webhook) replays the cached
        # row instead of inserting a second one.
        if idem_lock_id:
            replay_body = {k: v for k, v in charge_dict.items() if k != "_id"}
            await complete_idempotency(db, lock_id=idem_lock_id, response_body=replay_body)
            idem_lock_id = None

        # Update folio balance
        balance = await calculate_folio_balance(folio_id, current_user.tenant_id)
        await db.folios.update_one({"id": folio_id}, {"$set": {"balance": balance}})

        # Audit log
        await create_audit_log(
            tenant_id=current_user.tenant_id,
            user=current_user,
            action="POST_CHARGE",
            entity_type="folio_charge",
            entity_id=charge.id,
            changes={
                "charge_category": charge_data.charge_category,
                "subtotal": subtotal,
                "discount": discount,
                "vat_rate": vat_rate,
                "vat_amount": vat_amount,
                "city_tax": tax_amount,
                "total": total,
                "folio_id": folio_id,
            },
        )

        # v95.1 — revenue raporu cache'ini geçersiz kıl (yeni charge eklenince)
        if cache:
            cache.invalidate_tenant_cache(current_user.tenant_id, "folio_revenue_by_category_v2")
            cache.invalidate_tenant_cache(current_user.tenant_id, "reports_basic_dashboard_v2")

        # Acente webhook: rezervasyon güncellendi (yeni charge → toplam değişti)
        from routers.webhook_retry_service import schedule_emit_reservation_updated

        schedule_emit_reservation_updated(
            current_user.tenant_id,
            folio["booking_id"],
            "charge_added",
            {"charge_id": charge.id, "amount": total, "category": str(charge_data.charge_category)},
        )

        return charge
    except HTTPException:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id)
        raise
    except Exception as exc:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id, error=str(exc))
        raise


async def _refresh_reservation_payment_state(tenant_id: str, folio: dict) -> None:
    from core.booking_payment_state import refresh_booking_payment_state

    if folio.get("booking_id"):
        await refresh_booking_payment_state(db, tenant_id, folio["booking_id"])


@router.post("/folio/{folio_id}/split-payment")
async def post_split_payment_to_folio(
    folio_id: str,
    data: SplitCollection,
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),
):
    key = get_idempotency_key(request)
    if not key:
        raise HTTPException(422, "Karma tahsilat için işlem anahtarı gerekli.")
    folio = await db.folios.find_one({"tenant_id": current_user.tenant_id, "id": folio_id},
        {"_id": 0, "booking_id": 1})
    if not folio or not folio.get("booking_id"):
        raise HTTPException(404, "Rezervasyona bağlı folyo bulunamadı.")
    return await collect_split_folio(db, current_user, folio["booking_id"], data,
        folio_id=folio_id, request_key=key)


@router.post("/folio/{folio_id}/payment", response_model=Payment)
async def post_payment_to_folio(folio_id: str, payment_data: PaymentCreate, request: Request, current_user: User = Depends(get_current_user)):
    """Post a payment to folio"""
    from modules.pms_core.enterprise_billing import manual_collection_method

    manual_collection_method(payment_data.method)
    # Role / permission enforcement (Bug CP fix)
    from modules.pms_core.role_permission_service import RolePermissionService

    RolePermissionService().enforce_user_permission(current_user, "post_payment")
    if payment_data.payment_type == PaymentType.REFUND:
        raise HTTPException(422, "İade, tahsilat olarak kaydedilemez; ödemenin iade akışını kullanın")

    # Optional Idempotency-Key replay protection (cashier double-click / retry).
    idem_key = get_idempotency_key(request)
    idem_lock_id = None
    if idem_key:
        claim = await claim_idempotency(
            db,
            tenant_id=current_user.tenant_id,
            scope=f"folio_payment:{folio_id}",
            idempotency_key=idem_key,
            request_hash=build_request_hash(payment_data.model_dump(mode="json")),
        )
        if claim["status"] == "mismatch":
            raise HTTPException(409, "Aynı işlem anahtarı farklı bir ödeme için kullanılamaz")
        if claim["status"] == "replay":
            return claim["response"]
        if claim["status"] == "in_flight":
            raise HTTPException(
                status_code=409,
                detail="Ayni Idempotency-Key ile baska bir istek isleniyor",
            )
        idem_lock_id = claim["lock_id"]

    # No explicit Idempotency-Key -> server-side short-window guard so a cashier
    # double-click (same folio + amount + method + type, seconds apart) cannot
    # double-charge. Secondary to the explicit key above; rejected (409) not
    # replayed (no verifiable client intent).
    auto_lock_id = None
    cached_auto_lock_id = None
    if not idem_key:
        _method = payment_data.method.value if hasattr(payment_data.method, "value") else str(payment_data.method)
        _ptype = payment_data.payment_type.value if hasattr(payment_data.payment_type, "value") else str(payment_data.payment_type)
        dedup = await claim_short_window_dedup(
            db,
            tenant_id=current_user.tenant_id,
            scope=f"auto_payment_dedup:folio:{folio_id}",
            fingerprint=f"{round(float(payment_data.amount), 2)}|{_method}|{_ptype}",
        )
        if dedup["status"] == "duplicate":
            raise HTTPException(
                status_code=409,
                detail="Olası çift ödeme: aynı tutar saniyeler içinde tekrar gönderildi",
            )
        auto_lock_id = dedup["lock_id"]

    try:
        folio = await db.folios.find_one({"id": folio_id, "tenant_id": current_user.tenant_id})

        if not folio:
            raise HTTPException(status_code=404, detail="Folio not found")
        if folio.get("status") != "open":
            raise HTTPException(409, "Kapalı folyoya yeni ödeme eklenemez")

        # Vardiya kontrolü: nakit ödemede aktif vardiya zorunlu (5y kasa standardı)
        from domains.pms.cashier_service import ensure_active_shift, record_cash_transaction

        method_str = payment_data.method.value if hasattr(payment_data.method, "value") else str(payment_data.method)
        await ensure_active_shift(current_user.tenant_id, method_str)

        payment_payload = payment_data.model_dump(exclude_none=True)
        folio_currency = folio.get("currency")
        if not folio_currency:
            booking = None
            bookings_collection = getattr(db, "bookings", None)
            if bookings_collection is not None:
                booking = await bookings_collection.find_one(
                    {"id": folio["booking_id"], "tenant_id": current_user.tenant_id},
                    {"_id": 0, "currency": 1},
                )
            folio_currency = (booking or {}).get("currency") or "TRY"
        folio_currency = _normalize_currency(folio_currency)
        if payment_payload.get("currency") and _normalize_currency(payment_payload["currency"]) != folio_currency:
            raise HTTPException(422, "Ödeme tutarı seçili folyonun para biriminde olmalı; alınan dövizi ayrı belirtin")
        payment_payload["currency"] = folio_currency
        if payment_payload.get("received_currency"):
            payment_payload["received_currency"] = _normalize_currency(payment_payload["received_currency"])

        payment = Payment(
            tenant_id=current_user.tenant_id,
            folio_id=folio_id,
            booking_id=folio["booking_id"],
            processed_by=current_user.id,
            **payment_payload,
        )

        payment_dict = payment.model_dump()
        payment_dict["processed_at"] = payment_dict["processed_at"].isoformat()
        payment_dict["processed_by_name"] = current_user.name  # Add user name
        await stamp_open_business_date(db, current_user.tenant_id, payment_dict)
        stamp_reporting_values(payment_dict)
        # Validate FX before inserting anything. Ledger currency and the TRY
        # drawer value are distinct; never silently book foreign money as TRY.
        cash_snapshot = cashier_values(payment_dict)
        await db.payments.insert_one(payment_dict)

        # Update folio balance
        balance = await calculate_folio_balance(folio_id, current_user.tenant_id)
        await db.folios.update_one({"id": folio_id}, {"$set": {"balance": balance}})
        # Persist replay body now: the payment row is durable. Any retry that
        # races a still-running cashier/webhook call below must replay this
        # response, never re-insert.
        if idem_lock_id:
            replay_body = {k: v for k, v in payment_dict.items() if k != "_id"}
            await complete_idempotency(db, lock_id=idem_lock_id, response_body=replay_body)
            cached_idem_lock_id = idem_lock_id
            idem_lock_id = None
        else:
            cached_idem_lock_id = None

        # Auto-dedup slot: the payment row is durable. KEEP the slot (don't
        # release) so a double-click within the window is still caught; stash it
        # for the cashier-409 rollback path below.
        cached_auto_lock_id = auto_lock_id
        auto_lock_id = None

        # Kasa hareketine yaz (idempotent — aynı payment.id için tek kayıt)
        # Cash için vardiya zorunlu: TOCTOU race'inde 409 → ödemeyi geri al
        is_cash = method_str.lower() == "cash"
        try:
            await record_cash_transaction(
                tenant_id=current_user.tenant_id,
                **cash_snapshot,
                method=method_str,
                direction="in",
                description=f"Folio ödemesi - {folio.get('folio_number') or folio_id[:8]}",
                txn_type="folio_payment",
                ref_type="payment",
                ref_id=payment.id,
                created_by=current_user.email,
                created_by_name=getattr(current_user, "name", None) or current_user.email,
                idempotency_key=f"payment:{payment.id}",
                require_open_shift=is_cash,
            )
        except HTTPException as he:
            if is_cash and he.status_code == 409:
                # vardiya kapanmış → ödemeyi rollback et
                try:
                    await db.payments.delete_one({"id": payment.id, "tenant_id": current_user.tenant_id})
                    new_balance = await calculate_folio_balance(folio_id, current_user.tenant_id)
                    await db.folios.update_one({"id": folio_id}, {"$set": {"balance": new_balance}})
                    # The payment is gone: the reservation must not stay "paid".
                    await _refresh_reservation_payment_state(current_user.tenant_id, folio)
                    # Row no longer exists → wipe the replay cache so the
                    # client can retry the same key after reopening a shift.
                    if cached_idem_lock_id:
                        await release_idempotency(db, lock_id=cached_idem_lock_id)
                        cached_idem_lock_id = None
                    # Row removed -> free the auto-dedup slot so the cashier can
                    # retry the same payment after reopening a shift.
                    if cached_auto_lock_id:
                        await release_idempotency(db, lock_id=cached_auto_lock_id)
                        cached_auto_lock_id = None
                except Exception:
                    import logging as _lg

                    _lg.getLogger(__name__).exception("payment rollback failed after cashier 409")
            raise
        except Exception:
            # Kasa kayıt arızası (kart/banka) ödemeyi düşürmesin (loglanır)
            import logging as _lg

            _lg.getLogger(__name__).exception("cashier txn record failed")

        # The receipt is kept: increment the legacy source counter once, then
        # refresh canonical balance/status. Neither runs on an exact replay or
        # after cash-shift compensation has removed the payment.
        await _increment_booking_paid_amount(current_user.tenant_id, folio["booking_id"], float(payment.amount), payment.currency)
        await _refresh_reservation_payment_state(current_user.tenant_id, folio)

        # Acente webhook: rezervasyon güncellendi (ödeme alındı → bakiye değişti)
        from routers.webhook_retry_service import schedule_emit_reservation_updated

        schedule_emit_reservation_updated(
            current_user.tenant_id,
            folio["booking_id"],
            "payment_added",
            {"payment_id": payment.id, "amount": float(payment.amount), "method": method_str},
        )
        if cache:
            cache.invalidate_tenant_cache(current_user.tenant_id, "reports_basic_dashboard_v2")

        return payment
    except HTTPException:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id)
        # Non-None only when the payment never became durable -> free the slot.
        if auto_lock_id:
            await release_idempotency(db, lock_id=auto_lock_id)
        raise
    except Exception as exc:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id, error=str(exc))
        if auto_lock_id:
            await release_idempotency(db, lock_id=auto_lock_id, error=str(exc))
        raise


@router.get("/folio/reports/revenue-by-category")
@cached(ttl=30, key_prefix="posted_revenue_category_property_v4")
async def revenue_by_category(
    date_from: str | None = None,
    date_to: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    """One scope and one posted ledger for cards, categories, trend and export."""
    import hashlib
    import json

    from modules.pms_core.report_room_types import room_revenue_by_type
    from modules.pms_core.reporting_ledger import posted_revenue_rows

    if not date_to:
        date_to = (await ensure_business_date_initialized(db, current_user.tenant_id))["business_date"]
    try:
        last = date.fromisoformat(date_to)
        first = date.fromisoformat(date_from) if date_from else last - timedelta(days=29)
        if last.isoformat() != date_to or (date_from and first.isoformat() != date_from) or last.year == 9999:
            raise ValueError
    except (ValueError, TypeError):
        raise HTTPException(422, "Tarih formatı YYYY-MM-DD olmalı")
    if first > last:
        raise HTTPException(400, "date_from > date_to olamaz")
    if (last - first).days > 365:
        raise HTTPException(422, "En fazla 366 günlük aralık seçin.")
    charges = await posted_revenue_rows(current_user.tenant_id, first, last, database=db)
    from modules.pms_core.property_report_projections import property_income_report
    from modules.pms_core.property_reporting_currency import load_historical_rates

    try:
        rates = await load_historical_rates(db, current_user.tenant_id, first, last,
            currencies={row.get("currency") for row in charges})
    except ValueError as error:
        raise HTTPException(409, "Otelin rapor para birimi doğrulanamadı; ayarları kontrol edin.") from error
    result = property_income_report(charges, first, last, rates)
    result["room_type_revenue"] = await room_revenue_by_type(charges, current_user.tenant_id,
        database=db, reporting_rates=rates)
    result["snapshot"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result


@router.get("/folio/reports/revenue-by-category/excel")
async def revenue_by_category_excel(
    date_from: str, date_to: str, snapshot: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),
):
    from io import BytesIO

    from fastapi.responses import StreamingResponse

    from modules.pms_core.revenue_report import FIELDS

    # Re-read without the JSON cache: a changed ledger must return 409 rather
    # than silently export numbers different from the report on screen.
    result = await revenue_by_category.__wrapped__(date_from, date_to, current_user, _perm)
    if snapshot != result["snapshot"]:
        raise HTTPException(409, "Gelir verisi değişti; raporu yenileyip tekrar indirin.")
    if Workbook is None:
        raise HTTPException(503, "Excel üreticisi kullanılamıyor")
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Gelir"
    sheet.append(["Başlangıç", date_from, "Bitiş", date_to])
    sheet.append(["Kapsam", result["definitions"]["total"]])
    sheet.append(["Not", result["definitions"]["net"]])
    sheet.append(["Kategori", "Para birimi", "İşlem", "Ara toplam", "İndirim", "Kaynak net", "KDV", "Konaklama vergisi", "Diğer / ayrıştırılmamış vergi", "Açıklanamayan fark", "Toplam"])
    for row in result["rows"]:
        for code, values in row["by_currency"].items():
            sheet.append([row["label"], code, values["count"], *[values[field] for field in FIELDS]])
    rounding = result.get("currency_policy", {}).get("rounding_difference_by_field", {})
    if rounding:
        sheet.append(["Kur yuvarlama farkı (kategori–toplam)", result["reporting_currency"], 0,
            *[rounding.get(field, 0) for field in FIELDS]])
    for code, values in result["totals_by_currency"].items():
        sheet.append(["TOPLAM", code, values["count"], *[values[field] for field in FIELDS]])
    for row in sheet.iter_rows(min_row=5, min_col=4):
        for cell in row:
            cell.number_format = '#,##0.00;[Red]-#,##0.00'
    sheet.freeze_panes = "C5"
    sheet.auto_filter.ref = f"A4:K{sheet.max_row}"
    sheet.column_dimensions["A"].width = 34
    for key in "DEFGHIJK":
        sheet.column_dimensions[key].width = 22
    sheet.append(["Eksik vergi kırılımlı işlem", result["reconciliation"]["tax_unknown_count"]])
    sheet.append(["Uyumsuz kaynak hareketi", result["reconciliation"]["issue_count"]])
    sheet.append(["Özgün ikram dökümü eksik işlem", result["reconciliation"].get("concession_unknown_count", 0)])
    if result["reconciliation"].get("demo_reconstructed_count"):
        sheet.append(["DEMO RECONSTRUCTION — NOT HISTORICALLY VERIFIED", result["reconciliation"]["demo_reconstructed_count"]])
    if result["reconciliation"].get("demo_comp_definition_sources"):
        reconstruction = workbook.create_sheet("Sentetik Test Düzeltmeleri")
        reconstruction.append(["Not", "Yeni %20 KDV dahil test tanımı; özgün tarihî vergi doğrulanmadı. Önceki kaynak sürümleri korunur."])
        reconstruction.append(["Kaynak", "Kimlik", "Kaynak tarihi", "Tanım iş günü", "Politika", "Önceki sürüm hash", "Düzeltme zamanı", "Gerekçe"])
        for source in result["reconciliation"]["demo_comp_definition_sources"]:
            reconstruction.append([source.get(key) for key in ("source", "id", "date", "definition_business_date", "policy_id", "before_hash", "applied_at", "reason")])
    trend = workbook.create_sheet("Günlük Tutarlar")
    trend.append(["Tarih", "Para birimi", "İşlenen tutar (vergi dahil)"])
    for row in result["revenue_trend"]:
        for code in result["totals_by_currency"]:
            trend.append([row["date"], code, row["revenue_by_currency"].get(code, 0)])
    room_types = workbook.create_sheet("Konaklama - Oda Tipi")
    room_types.append(["Oda tipi", "Para birimi", "Yalnız konaklama (vergi dahil)"])
    for row in result["room_type_revenue"]:
        for code, amount in row["revenue_by_currency"].items():
            room_types.append([row["name"], code, amount])
    issues = workbook.create_sheet("Doğrulama")
    issues.append(["Kaynak", "Hareket kimliği", "Tarih", "Para birimi", "Açıklanamayan fark", "Açıklama"])
    for issue in result["reconciliation"]["issues"]:
        issues.append([issue["source"], issue["id"], issue["date"], issue["currency"], issue["difference"], "; ".join(issue["reasons"])])
    missing_tax = workbook.create_sheet("Eksik Vergi Kaynakları")
    missing_tax.append(["Eksik vergi kırılımlı işlem", result["reconciliation"]["tax_unknown_count"]])
    missing_tax.append(["Not", "İlk 100 kaynak gösterilir. Vergi tahmin edilmez; kaynak kayıt değiştirilmez."])
    missing_tax.append(["Kaynak", "Hareket kimliği", "Tarih", "Para birimi", "Kategori", "Toplam (vergi dahil)"])
    for source in result["reconciliation"].get("tax_unknown_sources", []):
        missing_tax.append([source["source"], source["id"], source["date"], source["currency"], source["category"], source["total"]])
    missing_tax.freeze_panes = "A4"
    concessions = workbook.create_sheet("Eksik İkram Dökümleri")
    concessions.append(["Not", "Özgün net/vergi bilinmiyor; indirim sıfır kabul edilmez. İşlenmiş gelir/vergi değiştirilmez."])
    concessions.append(["Kaynak", "Hareket kimliği", "Tarih", "Para birimi", "Kategori", "Özgün liste bedeli (vergi dahil)"])
    for source in result["reconciliation"].get("concession_unknown_sources", []):
        concessions.append([source["source"], source["id"], source["date"], source["currency"], source["category"], source["original_gross"]])
    sheet.append(["Rapor para birimi", result.get("reporting_currency")])
    sheet.append(["Kur esası", "İşlemin iş günündeki kayıtlı kur; bugünkü kurla tahmin yapılmaz."])
    if result.get("original_currency_breakdown"):
        native = workbook.create_sheet("Özgün Döviz Girdileri")
        native.append(["Kaynak tutarlar; rapor toplamına tekrar eklenmez."])
        native.append(["Para birimi", "İşlem", "Net", "Vergi dahil"])
        for code, values in result["original_currency_breakdown"].items():
            native.append([code, values["count"], values["verified_net"], values["total"]])
    fx = workbook.create_sheet("Kur Kanıtı")
    fx.append(["Rapor para birimi", result.get("reporting_currency")])
    fx.append(["İş günü", "Özgün para birimi", "Kur", "Kur tarihi", "Kanıt türü", "Kaynak kimliği"])
    for rate in result.get("currency_policy", {}).get("rates", []):
        fx.append([rate["business_date"], rate["source_currency"], rate["rate"], rate.get("date"), rate.get("kind"), rate.get("id")])
    for issue in result.get("currency_policy", {}).get("missing_rates", []):
        fx.append([issue.get("date"), issue.get("currency"), None, None, "Tarihî kur eksik", issue.get("id")])
    for page in workbook:
        for row in page:
            for cell in row:
                # Legacy type names and source IDs are data, never formulas.
                if cell.data_type == "f":
                    cell.data_type = "s"
    stream = BytesIO()
    workbook.save(stream)
    stream.seek(0)
    return StreamingResponse(stream, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="gelir_{date_from}_{date_to}.xlsx"'})


@router.post("/folio/transfer", response_model=FolioOperation)
async def transfer_charges(operation_data: FolioOperationCreate, current_user: User = Depends(get_current_user)):
    """Transfer charges from one folio to another"""
    from modules.pms_core.role_permission_service import RolePermissionService  # Bug CQ-R2

    RolePermissionService().enforce_user_permission(current_user, "transfer_folio")
    if operation_data.operation_type != FolioOperationType.TRANSFER:
        raise HTTPException(status_code=400, detail="Invalid operation type")

    from core.booking_atomicity import is_replica_set_unavailable
    from modules.pms_core.folio_transfer import transfer_posted_charges

    try:
        result = await transfer_posted_charges(db, db.client, current_user.tenant_id, current_user.id, operation_data)
    except Exception as exc:
        if is_replica_set_unavailable(exc):
            raise HTTPException(503, "Folyo aktarımı için transaction desteği gerekli") from exc
        raise
    from core.report_cache import invalidate_financial_report_caches

    invalidate_financial_report_caches(current_user.tenant_id)
    return result


@router.post("/folio/{folio_id}/void-charge/{charge_id}")
async def void_charge(folio_id: str, charge_id: str, void_reason: str, current_user: User = Depends(get_current_user)):
    """Void a charge"""
    from modules.pms_core.role_permission_service import RolePermissionService  # Bug CQ-R2

    RolePermissionService().enforce_user_permission(current_user, "void_charge")
    charge = await db.folio_charges.find_one({"id": charge_id, "folio_id": folio_id, "tenant_id": current_user.tenant_id, "voided": False})

    if not charge:
        raise HTTPException(status_code=404, detail="Charge not found or already voided")

    if charge.get("source_minibar_log_id") or charge.get("source_minibar_reversal_id"):
        from shared_kernel.minibar import MINIBAR_VOID_NOTICE

        raise HTTPException(409, MINIBAR_VOID_NOTICE)

    await db.folio_charges.update_one({"id": charge_id}, {"$set": {"voided": True, "void_reason": void_reason, "voided_by": current_user.id, "voided_at": datetime.now(UTC).isoformat()}})

    # Update folio balance
    balance = await calculate_folio_balance(folio_id, current_user.tenant_id)
    await db.folios.update_one({"id": folio_id}, {"$set": {"balance": balance}})

    # Create operation record
    operation = FolioOperation(
        tenant_id=current_user.tenant_id,
        operation_type=FolioOperationType.VOID,
        from_folio_id=folio_id,
        charge_ids=[charge_id],
        amount=charge["total"],
        reason=void_reason,
        performed_by=current_user.id,
    )

    operation_dict = operation.model_dump()
    operation_dict["performed_at"] = operation_dict["performed_at"].isoformat()
    await db.folio_operations.insert_one(operation_dict)

    # v95.1 — revenue raporu cache'ini geçersiz kıl (charge void edilince)
    if cache:
        cache.invalidate_tenant_cache(current_user.tenant_id, "folio_revenue_by_category_v2")
        cache.invalidate_tenant_cache(current_user.tenant_id, "reports_basic_dashboard_v2")

    # Acente webhook: rezervasyon güncellendi (charge iptal → toplam değişti)
    if charge.get("booking_id"):
        from routers.webhook_retry_service import schedule_emit_reservation_updated

        schedule_emit_reservation_updated(
            current_user.tenant_id,
            charge["booking_id"],
            "charge_voided",
            {"charge_id": charge_id, "amount": charge.get("total"), "reason": void_reason},
        )

    # Task #568 — kritik finansal mutasyon: tamper-evident audit trail'e
    # before/after snapshot ile yaz (IP/UA ve hash zinciri otomatik eklenir).
    try:
        from core.audit import log_audit_event

        await log_audit_event(
            tenant_id=current_user.tenant_id,
            user_id=current_user.id,
            action="folio_charge_voided",
            entity_type="folio_charge",
            entity_id=charge_id,
            details=f"Charge voided on folio {folio_id}: {void_reason}",
            before_value={"voided": False, "total": charge.get("total")},
            after_value={"voided": True, "void_reason": void_reason, "voided_by": current_user.id},
            severity="warning",
        )
    except Exception:
        logger.exception("audit log for void_charge failed")

    return {"message": "Charge voided successfully"}


class CashFolioRefund(BaseModel):
    amount_minor: int = Field(gt=0, le=100_000_000_000, strict=True)
    reason: str = Field(min_length=1, max_length=500)
    request_id: uuid.UUID

    @field_validator("reason", mode="before")
    @classmethod
    def strip_reason(cls, value):
        return value.strip() if isinstance(value, str) else value


@router.post("/folio/{folio_id}/payment/{payment_id}/cash-refund")
async def refund_cash_payment(
    folio_id: str,
    payment_id: str,
    body: CashFolioRefund,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("void_payment")),
):
    """Keep the cash receipt and post a linked refund, drawer movement and audit together."""
    from core.audit import log_audit_event
    from core.booking_payment_state import refresh_booking_payment_state
    from domains.pms.cashier_service import record_cash_transaction

    tenant_id = current_user.tenant_id
    refund_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"cash-refund:{tenant_id}:{folio_id}:{payment_id}:{body.request_id}"))
    scope = {"tenant_id": tenant_id, "folio_id": folio_id}
    amount = body.amount_minor / 100

    async def commit(storage):
        prior = await storage.payments.find_one({**scope, "id": refund_id, "original_payment_id": payment_id})
        if prior:
            if prior["amount"] != -amount or prior["notes"] != body.reason:
                raise HTTPException(409, "Bu iade isteği farklı bilgilerle daha önce kullanılmış.")
            return {"refund_id": refund_id, "amount": amount, "new_balance": prior["balance_after_refund"]}

        payment = await storage.payments.find_one({**scope, "id": payment_id})
        if not payment:
            raise HTTPException(404, "Ödeme bulunamadı.")
        open_folio = await storage.folios.find_one(
            {"tenant_id": tenant_id, "id": folio_id, "status": "open"}, {"_id": 0, "currency": 1, "booking_id": 1},
        )
        if not open_folio:
            raise HTTPException(409, "İade için folyo açık olmalıdır.")
        if not payment.get("currency"):
            booking = await storage.bookings.find_one({"tenant_id": tenant_id, "id": open_folio.get("booking_id")}, {"currency": 1})
            settings = await storage.hotel_settings.find_one({"tenant_id": tenant_id}, {"currency": 1})
            payment["currency"] = _normalize_currency(
                open_folio.get("currency") or (booking or {}).get("currency"), (settings or {}).get("currency", "TRY"),
            )
        remaining = cash_refundable_minor(payment)
        if remaining is None:
            raise HTTPException(409, "Bu işlem yalnızca TL nakit folyo tahsilatı için kullanılabilir.")
        if body.amount_minor > remaining:
            raise HTTPException(409, "İade tutarı tahsilattan kalan tutarı aşıyor. Folyoyu yenileyin.")
        if await storage.payments.find_one({
            **scope, "original_payment_id": payment_id, "payment_type": "refund", "local_cash_refund": {"$ne": True},
        }, {"_id": 1}):
            raise HTTPException(409, "Tahsilatın önceden işlenmiş iadesi var. Bağlı kayıtları kontrol edin.")
        cashier_values(dict(payment))
        now = datetime.now(UTC).isoformat()
        refund = {
            **scope, "id": refund_id, "original_payment_id": payment_id, "booking_id": payment.get("booking_id"),
            "amount": -amount, "currency": "TRY", "method": "cash", "payment_type": "refund", "status": "paid",
            "notes": body.reason, "processed_by": current_user.id, "processed_by_name": current_user.name,
            "processed_at": now, "payment_date": now, "created_at": now, "local_cash_refund": True,
        }
        movement = await record_cash_transaction(
            tenant_id=tenant_id, amount=amount, method="cash", direction="out", txn_type="refund",
            description=f"Folyo nakit iadesi · {body.reason}", ref_type="payment", ref_id=refund_id,
            created_by=current_user.email, created_by_name=current_user.name,
            idempotency_key=f"payment:{refund_id}", require_open_shift=True, session=storage.session,
        )
        refund["business_date"] = movement["business_date"]
        await storage.payments.update_one({**scope, "id": payment_id}, {"$inc": {"local_refunded_minor": body.amount_minor}})
        await storage.payments.insert_one(stamp_reporting_values(refund))
        new_balance = await calculate_folio_balance(folio_id, tenant_id, database=storage)
        updated = await storage.folios.update_one(
            {"tenant_id": tenant_id, "id": folio_id, "status": "open"}, {"$set": {"balance": new_balance}},
        )
        if updated.matched_count != 1:
            raise HTTPException(409, "Folyo işlem sırasında kapandı. Folyoyu yenileyin.")
        if payment.get("booking_id"):
            await _decrement_booking_paid_amount(tenant_id, payment["booking_id"], amount, currency="TRY", database=storage)
            await refresh_booking_payment_state(storage, tenant_id, payment["booking_id"], strict=True)
        await storage.payments.update_one({**scope, "id": refund_id}, {"$set": {"balance_after_refund": new_balance}})
        await log_audit_event(
            tenant_id=tenant_id, user_id=current_user.id, action="folio_cash_payment_refunded",
            entity_type="payment", entity_id=refund_id, details=body.reason,
            before_value={"refundable_minor": remaining},
            after_value={"original_payment_id": payment_id, "amount_minor": body.amount_minor,
                         "cashier_transaction_id": movement["id"], "new_balance": new_balance},
            db=db, session=storage.session, severity="warning",
        )
        return {"refund_id": refund_id, "amount": amount, "new_balance": new_balance}

    return await run_atomic(db, client, tenant_id, f"cash-refund:{payment_id}", commit)


@router.post("/folio/{folio_id}/payment/{payment_id}/void")
async def void_payment(
    folio_id: str,
    payment_id: str,
    body: dict = Body(...),
    current_user: User = Depends(get_current_user),
):
    """
    Ödemeyi iade eder (void). Kasaya negatif kayıt (refund) düşer.
    Body: { reason: str }
    """
    from modules.pms_core.role_permission_service import RolePermissionService

    # Wave 9 RBAC fix: voiding a payment is a reversal/refund action and must
    # require the dedicated `void_payment` op (VOID_CHARGE), NOT `post_payment`
    # (POST_PAYMENT). pms_hardening.py's void-payment route already uses the
    # correct op; this aligns the legacy finance route to the same contract so a
    # role that can only POST payments cannot also VOID them.
    RolePermissionService().enforce_user_permission(current_user, "void_payment")

    reason = (body or {}).get("reason", "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="İade nedeni zorunlu")

    payment = await db.payments.find_one(
        {
            "id": payment_id,
            "folio_id": folio_id,
            "tenant_id": current_user.tenant_id,
        }
    )
    if not payment:
        raise HTTPException(status_code=404, detail="Ödeme bulunamadı")
    if payment.get("deposit_id") or str(payment.get("payment_type") or "").lower() == "deposit":
        raise HTTPException(409, "Depozito iadesini rezervasyonun bağlı depozito akışından yapın")
    if payment.get("billing_settlement_id"):
        raise HTTPException(409, "Kurumsal mahsubu kendi bağlı ters kayıt akışından düzeltin")
    if payment.get("mice_event_id"):
        raise HTTPException(409, "Banket tahsilatını etkinliğin iade akışından düzeltin")
    if payment.get("security_fund_id") or payment.get("concession_id"):
        raise HTTPException(409, "Bu kayıt tahsilat değildir; güvence/ikram mutabakatı üzerinden düzeltme gerekir")
    if payment.get("provider_ref"):
        raise HTTPException(409, "Entegre kart tahsilatı yalnız ödeme kuruluşunun doğrulanmış iade/iptal akışında düzeltilebilir")
    if payment.get("local_refunded_minor") or payment.get("local_cash_refund"):
        raise HTTPException(409, "Kısmi iadeli tahsilatta yalnızca kalan tutarı nakit iade ekranından iade edin.")
    if payment.get("voided"):
        raise HTTPException(status_code=400, detail="Ödeme zaten iade edilmiş")

    folio = await db.folios.find_one(
        {"id": folio_id, "tenant_id": current_user.tenant_id},
        {"_id": 0, "status": 1},
    )
    if not folio:
        raise HTTPException(status_code=404, detail="Folyo bulunamadı")
    if folio.get("status") != "open":
        raise HTTPException(
            status_code=409,
            detail="Kapalı folyodaki ödeme iade edilemez",
        )

    # Reverse the immutable transaction-time value, not a foreign ledger
    # amount mislabeled as TRY. Missing FX evidence rejects BEFORE the void.
    cash_snapshot = cashier_values(dict(payment))

    method_str = payment.get("method") or "cash"
    if hasattr(method_str, "value"):
        method_str = method_str.value
    method_str = str(method_str).lower()
    is_cash = method_str == "cash"

    # Vardiya kontrolü: nakit iadesi için aktif vardiya zorunlu
    from domains.pms.cashier_service import ensure_active_shift, record_cash_transaction

    await ensure_active_shift(current_user.tenant_id, method_str)

    # CAS: voided != True koşullu update — eşzamanlı iki istek ikinci kez geçemez
    now = datetime.now(UTC)
    cas_res = await db.payments.update_one(
        {
            "id": payment_id,
            "tenant_id": current_user.tenant_id,
            "$or": [{"voided": {"$exists": False}}, {"voided": False}],
            "local_refunded_minor": {"$in": [None, 0]},
        },
        {
            "$set": {
                "voided": True,
                "void_reason": reason,
                "voided_by": current_user.id,
                "voided_by_name": current_user.name,
                "voided_at": now.isoformat(),
            }
        },
    )
    if cas_res.modified_count == 0:
        raise HTTPException(status_code=409, detail="Ödeme zaten iade edilmiş veya değiştirildi")

    new_balance = await calculate_folio_balance(folio_id, current_user.tenant_id)
    await db.folios.update_one(
        {"id": folio_id, "tenant_id": current_user.tenant_id},
        {"$set": {"balance": new_balance}},
    )

    booking_paid_adjustment = 0.0
    if payment.get("booking_id"):
        booking_paid_adjustment = await _decrement_booking_paid_amount(
            current_user.tenant_id,
            payment["booking_id"],
            float(payment.get("amount") or 0),
            currency=payment.get("currency"),
        )

    async def _rollback_void():
        await db.payments.update_one(
            {"id": payment_id, "tenant_id": current_user.tenant_id}, {"$set": {"voided": False}, "$unset": {"void_reason": "", "voided_by": "", "voided_by_name": "", "voided_at": ""}}
        )
        restored = await calculate_folio_balance(folio_id, current_user.tenant_id)
        await db.folios.update_one(
            {"id": folio_id, "tenant_id": current_user.tenant_id},
            {"$set": {"balance": restored}},
        )
        if booking_paid_adjustment and payment.get("booking_id"):
            await db.bookings.update_one(
                {"id": payment["booking_id"], "tenant_id": current_user.tenant_id},
                {"$inc": {"paid_amount": booking_paid_adjustment}},
            )
        if payment.get("booking_id"):
            from core.booking_payment_state import refresh_booking_payment_state

            await refresh_booking_payment_state(db, current_user.tenant_id, payment["booking_id"])

    # Kasaya iade kaydı (negatif/out) — başarısızsa void'i geri al (compensation)
    try:
        await record_cash_transaction(
            tenant_id=current_user.tenant_id,
            **cash_snapshot,
            method=method_str,
            direction="out",
            description=f"Ödeme iadesi - {reason}",
            txn_type="refund",
            ref_type="payment",
            ref_id=payment_id,
            created_by=current_user.email,
            created_by_name=getattr(current_user, "name", None) or current_user.email,
            idempotency_key=f"void:{payment_id}",
            require_open_shift=is_cash,
        )
    except HTTPException:
        await _rollback_void()
        raise
    except Exception as e:
        import logging as _lg

        _lg.getLogger(__name__).exception("cashier refund record failed")
        await _rollback_void()
        raise HTTPException(status_code=500, detail=f"Kasa iade kaydı başarısız, iade geri alındı: {e}")

    # Acente webhook: rezervasyon güncellendi (ödeme iade → bakiye değişti)
    if payment.get("booking_id"):
        from routers.webhook_retry_service import schedule_emit_reservation_updated

        schedule_emit_reservation_updated(
            current_user.tenant_id,
            payment["booking_id"],
            "payment_voided",
            {"payment_id": payment_id, "amount": payment.get("amount"), "method": method_str, "reason": reason},
        )

    # Task #568 — kritik finansal mutasyon (ödeme iadesi) audit trail'e
    # before/after snapshot ile yazılır (IP/UA + hash zinciri otomatik).
    try:
        from core.audit import log_audit_event

        await log_audit_event(
            tenant_id=current_user.tenant_id,
            user_id=current_user.id,
            action="folio_payment_voided",
            entity_type="payment",
            entity_id=payment_id,
            details=f"Payment voided on folio {folio_id}: {reason}",
            before_value={"voided": False, "amount": payment.get("amount"), "method": method_str},
            after_value={"voided": True, "void_reason": reason, "voided_by": current_user.id, "new_balance": new_balance},
            severity="warning",
        )
    except Exception:
        logger.exception("audit log for void_payment failed")

    if payment.get("booking_id"):
        from core.booking_payment_state import refresh_booking_payment_state

        await refresh_booking_payment_state(db, current_user.tenant_id, payment["booking_id"])
    return {
        "message": "Ödeme iade edildi",
        "payment_id": payment_id,
        "amount": payment.get("amount"),
        "method": method_str,
        "new_balance": new_balance,
    }


@router.post("/folio/{folio_id}/close")
async def close_folio(folio_id: str, current_user: User = Depends(get_current_user)):
    """Close a folio"""
    from modules.pms_core.role_permission_service import RolePermissionService  # Bug CQ-R2

    RolePermissionService().enforce_user_permission(current_user, "close_folio")
    folio = await db.folios.find_one({"id": folio_id, "tenant_id": current_user.tenant_id, "status": "open"})

    if not folio:
        raise HTTPException(status_code=404, detail="Folio not found or already closed")

    # Check balance
    balance = await calculate_folio_balance(folio_id, current_user.tenant_id)

    if balance > 0.01:  # Allow small rounding differences
        raise HTTPException(status_code=400, detail=f"Cannot close folio with outstanding balance: {balance}")

    closed_at = datetime.now(UTC).isoformat()
    await db.folios.update_one({"id": folio_id}, {"$set": {"status": "closed", "balance": 0.0, "closed_at": closed_at}})

    # Task #578 — kritik operasyonel/finansal mutasyon: folio kapatma
    # tamper-evident audit trail'e before/after snapshot ile yazılır
    # (IP/UA + hash zinciri otomatik). Kapatılan bir folio'ya artık
    # charge/payment eklenemediği için bu işlem geri-alınamaz kabul edilir.
    try:
        from core.audit import log_audit_event

        await log_audit_event(
            tenant_id=current_user.tenant_id,
            user_id=current_user.id,
            action="folio_closed",
            entity_type="folio",
            entity_id=folio_id,
            details=f"Folio {folio.get('folio_number') or folio_id} closed",
            before_value={"status": folio.get("status", "open"), "balance": balance},
            after_value={"status": "closed", "balance": 0.0, "closed_at": closed_at},
            severity="warning",
        )
    except Exception:
        logger.exception("audit log for close_folio failed")

    return {"message": "Folio closed successfully"}


@router.get("/folio/{folio_id}/activity-log")
async def get_folio_activity_log(folio_id: str, current_user: User = Depends(get_current_user)):
    """Get activity log for a folio"""
    folio = await db.folios.find_one({"id": folio_id, "tenant_id": current_user.tenant_id}, {"_id": 0})

    if not folio:
        raise HTTPException(status_code=404, detail="Folio not found")

    # Get all activities
    activities = []

    # Charges
    charges = await db.folio_charges.find({"folio_id": folio_id, "tenant_id": current_user.tenant_id}, {"_id": 0}).to_list(1000)

    for charge in charges:
        activities.append(
            {
                "type": "charge",
                "action": "voided" if charge.get("voided") else "added",
                "timestamp": charge.get("posted_at"),
                "description": charge.get("description"),
                "amount": charge.get("total", charge.get("amount", 0)),
                "user": charge.get("posted_by"),
                "details": charge,
            }
        )

    # Payments
    payments = await db.payments.find({"folio_id": folio_id, "tenant_id": current_user.tenant_id}, {"_id": 0}).to_list(1000)

    for payment in payments:
        activities.append(
            {
                "type": "payment",
                "action": "voided" if payment.get("voided") else "processed",
                "timestamp": payment.get("voided_at") if payment.get("voided") else payment.get("processed_at"),
                "description": f"{payment.get('method', 'Payment')} - {payment.get('payment_type', '')}",
                "amount": payment.get("amount", 0),
                "user": payment.get("voided_by") if payment.get("voided") else payment.get("processed_by"),
                "details": payment,
            }
        )

    # Operations (transfers, etc)
    operations = await db.folio_operations.find({"$or": [{"from_folio_id": folio_id}, {"to_folio_id": folio_id}], "tenant_id": current_user.tenant_id}, {"_id": 0}).to_list(1000)

    for op in operations:
        activities.append(
            {
                "type": "operation",
                "action": op.get("operation_type"),
                "timestamp": op.get("performed_at"),
                "description": f"Operation: {op.get('operation_type')}",
                "user": op.get("performed_by"),
                "details": op,
            }
        )

    # Sort by timestamp
    activities.sort(key=lambda x: _ts_sort_key(x.get("timestamp")), reverse=True)

    return {"folio": folio, "activities": activities, "total_count": len(activities)}


@router.get("/folio/{folio_id}/operations")
async def get_folio_operations(
    folio_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_op("view_folio", "view_finance_reports")),
):
    """Folio'ya ait transfer/işlem geçmişi (from veya to == folio_id)."""
    folio = await db.folios.find_one({"id": folio_id, "tenant_id": current_user.tenant_id}, {"_id": 0, "folio_number": 1})
    if not folio:
        raise HTTPException(status_code=404, detail="Folio bulunamadı")

    ops = await db.folio_operations.find({"tenant_id": current_user.tenant_id, "$or": [{"from_folio_id": folio_id}, {"to_folio_id": folio_id}]}, {"_id": 0}).to_list(500)

    # performed_by → kullanıcı adı çöz
    user_ids = list({op.get("performed_by") for op in ops if op.get("performed_by")})
    users = {}
    if user_ids:
        async for u in db.users.find({"tenant_id": current_user.tenant_id, "id": {"$in": user_ids}}, {"_id": 0, "id": 1, "name": 1, "email": 1}):
            users[u["id"]] = u.get("name") or u.get("email") or u["id"]

    # Karşı folio numaralarını çöz
    other_ids = set()
    for op in ops:
        for k in ("from_folio_id", "to_folio_id"):
            v = op.get(k)
            if v and v != folio_id:
                other_ids.add(v)
    other_folios = {}
    if other_ids:
        async for f in db.folios.find({"tenant_id": current_user.tenant_id, "id": {"$in": list(other_ids)}}, {"_id": 0, "id": 1, "folio_number": 1}):
            other_folios[f["id"]] = f.get("folio_number") or f["id"][:8]

    items = []
    for op in ops:
        items.append(
            {
                "id": op.get("id"),
                "operation_type": op.get("operation_type"),
                "from_folio_id": op.get("from_folio_id"),
                "from_folio_number": folio.get("folio_number") if op.get("from_folio_id") == folio_id else other_folios.get(op.get("from_folio_id")),
                "to_folio_id": op.get("to_folio_id"),
                "to_folio_number": folio.get("folio_number") if op.get("to_folio_id") == folio_id else other_folios.get(op.get("to_folio_id")),
                "direction": "out" if op.get("from_folio_id") == folio_id else "in",
                "charge_ids": op.get("charge_ids") or [],
                "amount": op.get("amount"),
                "reason": op.get("reason"),
                "performed_by": op.get("performed_by"),
                "performed_by_name": users.get(op.get("performed_by")) if op.get("performed_by") else None,
                "performed_at": op.get("performed_at"),
            }
        )
    items.sort(key=lambda x: _ts_sort_key(x.get("performed_at")), reverse=True)
    return {"folio_id": folio_id, "folio_number": folio.get("folio_number"), "operations": items, "count": len(items)}


@router.post("/folio/{folio_id}/proforma")
async def generate_folio_proforma(
    folio_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_any_op("view_folio", "view_finance_reports")),
):
    """Proforma fatura verisi: KDV oranı bazlı kırılım + toplamlar (folio'yu kapatmaz)."""
    folio = await db.folios.find_one({"id": folio_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not folio:
        raise HTTPException(status_code=404, detail="Folio bulunamadı")

    from core.tenant_currency import get_tenant_currency
    from modules.folio.proforma import proforma_amounts
    from modules.pms_core.service_timing import project_service_times
    from security.encrypted_lookup import decrypt_guest_doc

    currency, _ = await get_tenant_currency(current_user.tenant_id)
    snapshot = (await folio_snapshots(db, current_user.tenant_id, [folio], fallback_currency=currency, include_booking_extras=True))[folio_id]
    try:
        charges, vat_groups, totals = proforma_amounts(snapshot)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await project_service_times(db, current_user.tenant_id, charges)
    source_booking = snapshot["booking"]
    booking = {key: source_booking[key] for key in ("check_in", "check_out", "room_id", "room_number", "adults", "children") if key in source_booking}
    if not booking.get("room_number") and booking.get("room_id"):
        room = await db.rooms.find_one({"id": booking["room_id"], "tenant_id": current_user.tenant_id}, {"_id": 0, "room_number": 1})
        booking["room_number"] = (room or {}).get("room_number")
    guest_id = folio.get("guest_id") or source_booking.get("guest_id")
    guest = decrypt_guest_doc(await db.guests.find_one({"id": guest_id, "tenant_id": current_user.tenant_id},
        {"_id": 0, "id": 1, "name": 1, "email": 1, "phone": 1, "tc_no": 1, "address": 1})) if guest_id else None
    if not guest and source_booking.get("guest_name"):
        guest = {"name": source_booking["guest_name"]}

    # Tenant ad
    tenant = await db.tenants.find_one({"id": current_user.tenant_id}, {"_id": 0, "name": 1, "tax_no": 1, "tax_office": 1, "address": 1}) or {}

    return {
        "status": "draft",
        "document_type": "proforma",
        "generated_at": datetime.now(UTC).isoformat(),
        "folio": {
            "id": folio.get("id"),
            "folio_number": folio.get("folio_number"),
            "folio_type": folio.get("folio_type"),
            "status": folio.get("status"),
        },
        "hotel": tenant,
        "guest": guest or {},
        "booking": booking or {},
        "currency": snapshot["currency"],
        "charges": sorted(charges, key=lambda row: str(row.get("service_date") or row.get("business_date") or row.get("created_at") or "")),
        "vat_breakdown": vat_groups,
        "totals": totals,
    }
