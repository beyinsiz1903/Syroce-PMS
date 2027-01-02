"""
Reservation Detail Router - Comprehensive reservation management endpoints
Provides full reservation detail view, folio operations, activity logging,
payment processing, cari transfers, room changes, and front office operations.
"""

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from uuid import UUID

from bson import ObjectId
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import DuplicateKeyError

from core.accommodation_charges import is_base_room_charge
from core.business_date_service import ensure_business_date_initialized, stamp_open_business_date
from core.channel_room_charge_pricing import (
    analyze_legacy_double_tax_charge,
    is_channel_total_tax_inclusive,
)
from core.database import db
from core.provider_nightly_rates import booking_daily_rate_plan
from core.reservation_mutability import ensure_reservation_mutable, reservation_is_historical
from core.reservation_occupancy import primary_guest_checkout_date, record_individual_departure
from core.security import get_current_user
from domains.channel_manager.providers.hotelrunner_notes import resolve_legacy_hotelrunner_note
from models.schemas import User, _ensure_hotel_context
from models.schemas.bookings import BookingCreate
from modules.pms_core.deposit_operations import append_cashier as _append_deposit_cashier
from modules.pms_core.deposit_operations import cashier_snapshot as _deposit_cashier_snapshot
from modules.pms_core.deposit_operations import intent as _deposit_intent
from modules.pms_core.deposit_operations import refresh_reports as _refresh_deposit_reports
from modules.pms_core.deposit_operations import remaining as _deposit_remaining
from modules.pms_core.deposit_operations import remember as _remember_deposit
from modules.pms_core.deposit_operations import replay as _replay_deposit
from modules.pms_core.guest_identity import ensure_document_owner_matches, ensure_valid_national_id, find_existing_guest_by_identity
from modules.pms_core.reporting_financials import stamp_reporting_values
from modules.pms_core.role_permission_service import (
    RolePermissionService,
    require_module_role,  # v97 DW
    require_op,  # v97 DW
)
from modules.reservations.services.create_reservation_service import (
    CreateReservationService,
)
from routers.finance.konaklama_vergisi_core import get_accommodation_tax_rate
from security.field_encryption import get_field_encryption_service
from shared_kernel.audit_helper import audit_log
from shared_kernel.idempotency import claim_short_window_dedup, release_idempotency

# Bug CP fix — shared role-permission enforcement for financial endpoints
_rps = RolePermissionService()
logger = logging.getLogger(__name__)


def _enforce_perm(role: str, op: str) -> None:
    _rps.enforce_permission(getattr(role, "role", role), op, getattr(role, "granted_permissions", None))


def _cari_balance(account: dict) -> float:
    """Resolve legacy cari balance fields without losing posted receivables."""
    values = [float(account.get(field) or 0) for field in ("balance", "current_balance") if field in account]
    return max(values, default=0.0)


def _cari_account_lookup_filters(tenant_id: str, account_id: str) -> list[dict]:
    """Support both current UUID records and legacy Mongo-backed cari records."""
    raw_id = str(account_id or "").strip()
    lookup_values: list[object] = [raw_id]
    # Older cari imports stored otherwise identical identifiers as BSON numbers.
    # The list API serializes every identifier as a string for the browser, so a
    # transfer must restore the numeric candidate when looking the record up.
    if raw_id.isdecimal():
        lookup_values.append(int(raw_id))
    filters = [{"tenant_id": tenant_id, field: value} for field in ("id", "account_id", "legacy_id", "_id") for value in lookup_values]
    if ObjectId.is_valid(raw_id):
        filters.append({"tenant_id": tenant_id, "_id": ObjectId(raw_id)})
    return filters


def _canonical_cari_account_id(account: dict) -> str:
    return str(account.get("id") or account.get("account_id") or account.get("legacy_id") or account.get("_id") or "")


def _canonical_cari_account_name(account: dict) -> str:
    return str(account.get("name") or account.get("account_name") or account.get("company_name") or "Cari Hesap")


def _cari_transfer_lookup_id(account: dict) -> str:
    """Expose the persisted Mongo identity used by the transfer write path."""
    return str(account.get("_id") or _canonical_cari_account_id(account))


async def _find_cari_account(
    tenant_id: str,
    account_id: str,
    *,
    account_name: str | None = None,
    session=None,
):
    """Return account, collection kind and its exact update filter."""
    find_kwargs = {"session": session} if session is not None else {}
    collections = (
        (getattr(db, "cari_accounts", None), False),
        (getattr(db, "city_ledger_accounts", None), True),
    )
    for collection, is_city_ledger in collections:
        if collection is None:
            continue
        for query in _cari_account_lookup_filters(tenant_id, account_id):
            account = await collection.find_one(query, **find_kwargs)
            if account:
                return account, is_city_ledger, query

    # BSON UUID representation settings can make a value query miss even when
    # the same persisted identity was serialized for the browser. On this
    # fallback path, inspect only this tenant's small account set and compare
    # the exact serialized identity exposed by ``list_cari_accounts``. Keep the
    # original ``_id`` object for the subsequent atomic update.
    raw_id = str(account_id or "").strip()
    serialized_matches = []
    for collection, is_city_ledger in collections:
        find = getattr(collection, "find", None) if collection is not None else None
        if find is None:
            continue
        cursor = find({"tenant_id": tenant_id}, **find_kwargs)
        async for account in cursor:
            identities = {
                _cari_transfer_lookup_id(account),
                _canonical_cari_account_id(account),
            }
            if raw_id in identities:
                serialized_matches.append((account, is_city_ledger))

    unique_serialized_matches = {}
    for account, is_city_ledger in serialized_matches:
        persisted_id = account.get("_id")
        identity = (is_city_ledger, type(persisted_id).__name__, repr(persisted_id))
        unique_serialized_matches[identity] = (account, is_city_ledger)
    if len(unique_serialized_matches) == 1:
        account, is_city_ledger = next(iter(unique_serialized_matches.values()))
        return (
            account,
            is_city_ledger,
            {
                "tenant_id": tenant_id,
                "_id": account.get("_id"),
            },
        )

    # Some legacy city-ledger rows have had their public and persisted IDs
    # regenerated independently. The account list still knows the row, but an
    # ID round-trip can therefore miss it. Allow the UI to supply the exact
    # displayed account name as a guarded fallback. Refuse ambiguous matches so
    # a financial posting can never be routed to an arbitrary account.
    normalized_name = str(account_name or "").strip()
    if not normalized_name:
        return None, False, None

    matches = []
    name_query = {
        "tenant_id": tenant_id,
        "$or": [
            {"name": normalized_name},
            {"account_name": normalized_name},
            {"company_name": normalized_name},
        ],
    }
    for collection, is_city_ledger in collections:
        if collection is None:
            continue
        account = await collection.find_one(name_query, **find_kwargs)
        if account:
            matches.append((account, is_city_ledger))

    unique_matches = {}
    for account, is_city_ledger in matches:
        identity = _cari_transfer_lookup_id(account)
        unique_matches[identity] = (account, is_city_ledger)
    if len(unique_matches) == 1:
        account, is_city_ledger = next(iter(unique_matches.values()))
        return (
            account,
            is_city_ledger,
            {
                "tenant_id": tenant_id,
                "_id": account.get("_id"),
            },
        )
    return None, False, None


def _extra_charge_total(charge: dict) -> float:
    """Resolve heterogeneous extra-charge totals while preserving an explicit zero."""
    for field in ("total", "charge_amount", "amount"):
        value = charge.get(field)
        if value is not None:
            return float(value)
    return 0.0


def _money_cents(value) -> int:
    """Compare money values without float rounding noise."""
    try:
        return int(
            (Decimal(str(value or 0)) * 100).quantize(
                Decimal("1"),
                rounding=ROUND_HALF_UP,
            )
        )
    except (ValueError, TypeError, ArithmeticError):
        return 0


def _allocate_daily_rates(total: object, stay_dates: list[str]) -> dict[str, float]:
    """Allocate a reservation total across nights without losing a cent.

    Daily-rate rows are the source used by Night Audit for future room charges.
    A rounded floating-point division can otherwise make their sum differ from
    the reservation total (for example 100.01 / 3 becoming 33.34 each).
    """
    if not stay_dates:
        return {}

    nightly_cents, remainder = divmod(_money_cents(total), len(stay_dates))
    return {
        date_key: (nightly_cents + (1 if index < remainder else 0)) / 100
        for index, date_key in enumerate(stay_dates)
    }


def _room_charge_rate_mismatches(
    charges: list[dict],
    expected_rates_by_date: dict[str, float],
) -> list[dict]:
    """Return posted room charges that no longer equal their nightly gross rate."""
    mismatches: list[dict] = []
    for charge in charges:
        if charge.get("voided"):
            continue
        if not is_base_room_charge(charge):
            continue
        charge_date = _reservation_calendar_date(charge.get("date"))
        if charge_date is None:
            continue
        date_key = charge_date.isoformat()
        expected = expected_rates_by_date.get(date_key)
        if expected is None:
            continue
        observed = charge.get("total", charge.get("amount", 0))
        if _money_cents(observed) != _money_cents(expected):
            mismatches.append(
                {
                    "date": date_key,
                    "charge_id": charge.get("id"),
                    "expected_total": round(float(expected), 2),
                    "posted_total": round(float(observed or 0), 2),
                }
            )
    return mismatches


async def _posted_room_charge_rate_mismatches(
    tenant_id: str,
    booking_id: str,
    *,
    expected_rates_by_date: dict[str, float] | None = None,
    session=None,
) -> list[dict]:
    """Load the posted-room-rate invariant without blocking legacy rows.

    Old reservations without any daily-rate rows cannot be compared safely.
    Once daily rates exist, however, a room charge must equal the stored gross
    rate before another payment may be accepted.
    """
    if getattr(db, "daily_rates", None) is None or getattr(db, "folio_charges", None) is None:
        return []
    if expected_rates_by_date is None:
        rate_rows = [
            row
            async for row in db.daily_rates.find(
                {"tenant_id": tenant_id, "booking_id": booking_id},
                {"_id": 0, "date": 1, "rate": 1},
                **({"session": session} if session is not None else {}),
            )
        ]
        expected_rates_by_date = {}
        for row in rate_rows:
            rate_date = _reservation_calendar_date(row.get("date"))
            if rate_date is not None:
                expected_rates_by_date[rate_date.isoformat()] = float(row.get("rate", 0) or 0)

    if not expected_rates_by_date:
        return []

    charges = [
        row
        async for row in db.folio_charges.find(
            {
                "tenant_id": tenant_id,
                "booking_id": booking_id,
                "voided": {"$ne": True},
                "$or": [{"charge_category": "room"}, {"charge_type": "room_charge"}],
            },
            {"_id": 0, "id": 1, "date": 1, "amount": 1, "total": 1, "charge_category": 1, "charge_type": 1},
            **({"session": session} if session is not None else {}),
        )
    ]
    return _room_charge_rate_mismatches(charges, expected_rates_by_date)


async def _posted_accommodation_charge_total(tenant_id: str, booking_id: str) -> float:
    """Return the guest-price components already posted to the folio.

    Daily-rate rows can retain an older allocation after an in-stay price edit.
    That allocation difference must remain auditable, but it must not block a
    legitimate payment when the posted accommodation total still equals the
    confirmed reservation total.
    """
    charges = [
        row
        async for row in db.folio_charges.find(
            {
                "tenant_id": tenant_id,
                "booking_id": booking_id,
                "voided": {"$ne": True},
                "$or": [
                    {"charge_category": {"$in": ["room", "tax", "city_tax"]}},
                    {"charge_type": {"$in": ["room_charge", "tax"]}},
                    {"konaklama_vergisi": True},
                ],
            },
            {"_id": 0, "amount": 1, "total": 1, "charge_type": 1},
        )
    ]
    return round(
        sum(float(charge.get("total", charge.get("amount", 0)) or 0) for charge in charges
            if charge.get("charge_type") != "room_upgrade"),
        2,
    )


_create_reservation_service = CreateReservationService()
_field_enc = get_field_encryption_service()


def _is_automatic_accommodation_tax_charge(charge: dict) -> bool:
    """Identify the system-generated konaklama vergisi folio line."""
    # ``city_tax`` may also be chosen deliberately by an accountant.  Only
    # the explicit marker written by ``post_konaklama_vergisi_to_folio`` is
    # eligible for an automatic reversal.
    return bool(charge.get("konaklama_vergisi"))


def _redundant_automatic_accommodation_taxes(booking: dict, charges: list[dict]) -> list[dict]:
    """Return auto-tax rows already included in the agreed guest price.

    ``calculate_room_charge`` and checkout reconciliation persist
    ``tax_inclusive=True``: each room-charge amount is already the agreed
    guest-payable amount.  A reservation can be only partly posted before
    checkout, so the posted room rows do not have to equal the full booking
    total.  An older checkout path could still append a separate city-tax row
    because that row did not carry a tax breakdown.  That row is neither a
    new debt nor a tax that should be collected twice.
    """
    active_room_charges = [charge for charge in charges if not charge.get("voided") and is_base_room_charge(charge)]
    if not active_room_charges or not all(charge.get("tax_inclusive") is True for charge in active_room_charges):
        return []

    return [charge for charge in charges if not charge.get("voided") and _is_automatic_accommodation_tax_charge(charge) and float(charge.get("total", charge.get("amount", 0)) or 0) > 0]


def _build_financial_summary(
    booking: dict,
    charges: list[dict],
    payments: list[dict],
    extra_charges: list[dict],
    deposits: list[dict],
) -> dict:
    """Build reservation and currently-posted folio financial totals.

    A stay can have only some of its nightly room charges posted while a night
    audit is in progress.  Keep the operational folio balance separate from
    the full reservation amount so the UI never makes a partially posted stay
    look as though part of its confirmed price disappeared.
    """
    from core.booking_payment_state import is_effective
    from modules.pms_core.reporting_financials import INSTRUMENT_SETTLEMENT_METHODS, deduplicate_report_payments, effective_collection, effective_folio_payment

    # Failed / cancelled / rejected payment rows moved no money: the same
    # filter as the collected amount, so balance and status cannot disagree.
    active_charges = [charge for charge in charges if not charge.get("voided")]
    total_charges = sum(charge.get("total", charge.get("amount", 0)) for charge in active_charges)
    total_payments = sum(payment.get("amount", 0) for payment in payments if is_effective(payment) and payment.get("method") != "discount")
    city_ledger_transfer_total = sum(payment.get("amount", 0) for payment in payments if is_effective(payment) and str(payment.get("method") or "").lower() in {"city_ledger", "ar", "direct_bill"})
    security_application_total = sum(payment.get("amount", 0) for payment in payments if is_effective(payment) and payment.get("method") == "security_deposit_application")
    instrument_settlement_total = sum(effective_folio_payment(payment) for payment in deduplicate_report_payments(payments) if payment.get("method") in INSTRUMENT_SETTLEMENT_METHODS)
    cash_collection_total = sum(effective_collection(payment) for payment in deduplicate_report_payments(payments) if str(payment.get("method") or "").lower() != "direct_bill")
    prepayment_total = sum(
        payment.get("amount", 0)
        for payment in payments
        if is_effective(payment)
        and payment.get("method") != "discount"
        and str(payment.get("payment_type") or "").lower() == "prepayment"
    )
    total_discounts = sum(payment.get("amount", 0) for payment in payments if is_effective(payment) and payment.get("method") == "discount")
    complimentary_adjustment_total = sum(
        payment.get("amount", 0)
        for payment in payments
        if is_effective(payment)
        and payment.get("method") == "discount"
        and str(payment.get("payment_type") or "").lower() == "comp_adjustment"
    )
    # Closed Night Audit rows are immutable. A later commercial rate correction
    # is recorded as a separate, auditable discount instead of rewriting room
    # revenue from a closed business day.
    rate_correction_total = sum(
        payment.get("amount", 0)
        for payment in payments
        if is_effective(payment)
        and payment.get("method") == "discount"
        and str(payment.get("payment_type") or "").lower() == "rate_correction"
    )
    total_extra = sum(_extra_charge_total(charge) for charge in extra_charges if not charge.get("voided"))
    total_deposits = sum(
        max(
            0,
            float(deposit.get("amount", 0) or 0) - float(deposit.get("refunded_amount", 0) or 0),
        )
        for deposit in deposits
        if deposit.get("status") != "refunded"
    )

    room_charge_total = sum(charge.get("total", charge.get("amount", 0)) for charge in active_charges if is_base_room_charge(charge))
    # Accommodation taxes are generated together with the nightly room
    # charge.  They are not a receptionist-entered extra service, so they
    # must participate in the same agreed-price reconciliation.  Otherwise a
    # tax row created after a rate update is incorrectly presented as a new
    # guest debt even when the confirmed reservation total was paid in full.
    accommodation_tax_total = sum(
        charge.get("total", charge.get("amount", 0))
        for charge in active_charges
        if (charge.get("charge_type") == "tax" or charge.get("charge_category") in {"tax", "city_tax"} or charge.get("konaklama_vergisi"))
    )
    reservation_price_component_total = room_charge_total + accommodation_tax_total
    room_charge_posted = room_charge_total > 0
    unposted_room_total = 0 if room_charge_posted else booking.get("total_amount", 0)
    balance = unposted_room_total + total_charges + total_extra - total_payments - total_discounts
    folio_balance = total_charges + total_extra - total_payments - total_discounts
    # The confirmed stay total remains collectible even before every night is
    # posted to the folio.  ``max`` protects legacy bookings where the posted
    # room charge is already larger than the booking total (for example when a
    # separately-posted tax is excluded from the original total).
    reservation_total_due = (
        max(float(booking.get("total_amount", 0) or 0), float(reservation_price_component_total or 0))
        + (total_charges - reservation_price_component_total)
        + total_extra
        - total_payments
        - total_discounts
    )
    # Keep the commercial stay price and guest-added services separate in the
    # API contract.  The old UI only had ``total_amount`` and ``total_charges``;
    # once a restaurant/minibar row was posted it therefore looked as if the
    # room price itself had changed.  ``additional_charge_total`` mirrors the
    # exact non-accommodation component used by ``reservation_total_due`` and
    # deliberately includes both folio-native rows and legacy booking-scoped
    # ``extra_charges`` without counting either twice.
    accommodation_total = max(
        float(booking.get("total_amount", 0) or 0),
        float(reservation_price_component_total or 0),
    )
    additional_charge_total = total_charges - reservation_price_component_total + total_extra
    gross_total = accommodation_total + additional_charge_total
    # A posted accommodation amount above the confirmed reservation total is
    # a pricing reconciliation problem, not an amount the receptionist should
    # collect.  This includes system-generated accommodation-tax rows.
    booking_total = float(booking.get("total_amount", 0) or 0)
    expected_dates: set[str] = set()
    check_in = _reservation_calendar_date(booking.get("check_in"))
    check_out = _reservation_calendar_date(booking.get("check_out"))
    if check_in and check_out and check_out > check_in:
        expected_dates = {
            (check_in + timedelta(days=offset)).isoformat()
            for offset in range((check_out - check_in).days)
        }
    posted_room_dates = {
        parsed.isoformat()
        for charge in active_charges
        if is_base_room_charge(charge)
        for parsed in [_reservation_calendar_date(charge.get("business_date") or charge.get("night_audit_date"))]
        if parsed is not None
    }
    room_plan_fully_posted = bool(expected_dates) and posted_room_dates == expected_dates
    # Only a commercial Comp conversion changes the agreed room-price header.
    # Item concessions (including room concessions) leave that header gross
    # and settle the folio separately. Subtracting them here invents a price
    # mismatch after the last night posts; an F&B/SPA concession must never
    # change this room-price comparison either. Legacy conversions did not
    # have comp_mode, but explicitly marked the booking as complimentary.
    room_price_comp_conversion_total = sum(
        float(payment.get("amount", 0) or 0)
        for payment in payments
        if is_effective(payment)
        and payment.get("method") == "discount"
        and str(payment.get("payment_type") or "").lower() == "comp_adjustment"
        and not payment.get("concession_id")
        and (
            payment.get("comp_mode") in {"entire_stay", "open_nights", "closed_nights_adjustment"}
            or booking.get("is_complimentary")
            or booking.get("is_partially_complimentary")
        )
    )
    # A full-stay conversion can follow an already-applied item concession.
    # That room credit is still valid after the agreed stay price becomes zero.
    # Attribute only explicit room-only concessions; an unrelated restaurant
    # credit or an ambiguous mixed-service legacy concession cannot hide a
    # genuine accommodation-price difference.
    if booking.get("is_complimentary") and booking.get("complimentary_mode") == "entire_stay":
        room_ids = {charge["id"] for charge in active_charges if charge.get("id") and is_base_room_charge(charge)}
        prior_room_concessions = sum(
            max(0.0, effective_folio_payment(payment))
            for payment in deduplicate_report_payments(payments)
            if is_effective(payment)
            and payment.get("method") == "discount"
            and payment.get("payment_type") == "comp_adjustment"
            and payment.get("concession_id")
            and payment.get("charge_ids")
            and set(payment["charge_ids"]).issubset(room_ids)
        )
        room_price_comp_conversion_total += min(
            prior_room_concessions, max(0.0, float(room_charge_total) - room_price_comp_conversion_total),
        )
    reconciled_reservation_price_component_total = max(
        0.0,
        float(reservation_price_component_total or 0)
        - room_price_comp_conversion_total
        - float(rate_correction_total or 0),
    )
    raw_pricing_difference = reconciled_reservation_price_component_total - booking_total
    # A higher booking header is only a mismatch once every stay night is
    # posted; before then it is simply the unposted remainder of an active stay.
    pricing_reconciliation_difference = round(
        abs(raw_pricing_difference) if room_plan_fully_posted else max(0, raw_pricing_difference),
        2,
    )
    pricing_reconciliation_direction = (
        "posted_above_booking" if raw_pricing_difference > 0.01
        else "booking_above_posted" if raw_pricing_difference < -0.01 and room_plan_fully_posted
        else None
    )

    source_snapshot = booking.get("migration_financial_snapshot") or {}
    opening_balance = float(source_snapshot.get("charged") or 0) - float(source_snapshot.get("paid") or 0)
    if source_snapshot:
        prior_room = float(source_snapshot.get("accommodation") or 0)
        prior_extra = float(source_snapshot.get("charged") or 0) - prior_room
        remaining_room = max(0, float(booking.get("total_amount") or 0) - prior_room)
        live_extra = total_charges - reservation_price_component_total + total_extra
        folio_balance = opening_balance + total_charges + total_extra - total_payments - total_discounts
        reservation_total_due = opening_balance + max(remaining_room, reservation_price_component_total) + live_extra - total_payments - total_discounts
        balance = reservation_total_due
        additional_charge_total = prior_extra + live_extra
        gross_total = float(booking.get("total_amount") or 0) + additional_charge_total
        accommodation_total = float(booking.get("total_amount") or 0)
        reconciled_reservation_price_component_total += prior_room
        raw_pricing_difference = reconciled_reservation_price_component_total - booking_total
        cutoff = str(booking.get("migration_cutover_date") or "")
        expected_live_dates = {day for day in expected_dates if day >= cutoff}
        room_plan_fully_posted = bool(expected_live_dates) and posted_room_dates == expected_live_dates
        pricing_reconciliation_difference = round(abs(raw_pricing_difference) if room_plan_fully_posted else max(0, raw_pricing_difference), 2)
        pricing_reconciliation_direction = "posted_above_booking" if raw_pricing_difference > .01 else "booking_above_posted" if raw_pricing_difference < -.01 and room_plan_fully_posted else None
        total_charges += float(source_snapshot.get("charged") or 0)
        total_payments += float(source_snapshot.get("paid") or 0)
        room_charge_total += prior_room

    # A cancelled stay's quotation is not a posted receivable. Keep actual
    # charges, prepayments/refunds and migrated ledger balances intact.
    is_cancelled = str(booking.get("status") or "").strip().lower() in {"cancelled", "canceled"}
    if is_cancelled:
        balance = reservation_total_due = folio_balance
        accommodation_total = reservation_price_component_total + float(source_snapshot.get("accommodation") or 0)
        gross_total = accommodation_total + additional_charge_total
        pricing_reconciliation_difference = 0
        pricing_reconciliation_direction = None

    return {
        "total_amount": booking.get("total_amount", 0),
        "opening_balance": round(opening_balance, 2),
        "source_paid_amount": float(source_snapshot.get("paid") or 0),
        "source_charged_amount": float(source_snapshot.get("charged") or 0),
        "total_charges": round(total_charges, 2),
        "total_payments": round(total_payments, 2),
        "cash_collection_total": round(cash_collection_total, 2),
        "city_ledger_transfer_total": round(city_ledger_transfer_total, 2),
        "security_application_total": round(security_application_total, 2),
        "instrument_settlement_total": round(instrument_settlement_total, 2),
        "prepayment_total": round(prepayment_total, 2),
        "other_payments_total": round(total_payments - prepayment_total, 2),
        "total_discounts": round(total_discounts, 2),
        "complimentary_adjustment_total": round(complimentary_adjustment_total, 2),
        "rate_correction_total": round(rate_correction_total, 2),
        "total_extra": round(total_extra, 2),
        "accommodation_total": round(accommodation_total, 2),
        "additional_charge_total": round(additional_charge_total, 2),
        "gross_total": round(gross_total, 2),
        "accommodation_tax_total": round(accommodation_tax_total, 2),
        "total_deposits": round(total_deposits, 2),
        "balance": round(balance, 2),
        "folio_balance": round(folio_balance, 2),
        "unposted_room_amount": 0 if is_cancelled else round(max(0, float(booking.get("total_amount", 0) or 0) - float(room_charge_total or 0)), 2),
        "reservation_total_due": round(reservation_total_due, 2),
        "pricing_reconciliation_required": pricing_reconciliation_difference > 0.01,
        "pricing_reconciliation_difference": pricing_reconciliation_difference,
        "pricing_reconciliation_direction": pricing_reconciliation_direction,
        "room_plan_fully_posted": room_plan_fully_posted,
        "pricing_reconciliation_target_total": round(reconciled_reservation_price_component_total, 2),
        "paid_amount": booking.get("paid_amount", 0),
    }


def _booking_or_folio_scope_query(
    tenant_id: str,
    booking_id: str,
    folio_ids: list[str],
) -> dict:
    """Scope financial rows to a reservation, including legacy folio-only rows.

    Older posting paths stored ``folio_id`` without also copying
    ``booking_id``. A reservation detail must include both shapes.
    """
    selectors: list[dict] = [{"booking_id": booking_id}]
    valid_folio_ids = [folio_id for folio_id in folio_ids if folio_id]
    if valid_folio_ids:
        selectors.append({"folio_id": {"$in": valid_folio_ids}})
    return {"tenant_id": tenant_id, "$or": selectors}


def _build_channel_pricing_issue(
    booking: dict,
    charges: list[dict],
    payments: list[dict],
    *,
    accommodation_tax_rate: float,
) -> dict | None:
    """Summarize safely repairable automatic pricing overages."""
    issues = [
        issue
        for charge in charges
        if (
            issue := analyze_legacy_double_tax_charge(
                booking,
                charge,
                accommodation_tax_rate=accommodation_tax_rate,
            )
        )
        is not None
    ]
    redundant_auto_taxes = _redundant_automatic_accommodation_taxes(booking, charges)
    if redundant_auto_taxes:
        overcharge = round(sum(float(charge.get("total", charge.get("amount", 0)) or 0) for charge in redundant_auto_taxes), 2)
        return {
            "code": "AUTOMATIC_ACCOMMODATION_TAX_DUPLICATE",
            "charge_count": len(redundant_auto_taxes),
            "observed_total": round(float(booking.get("total_amount", 0) or 0) + overcharge, 2),
            "expected_total": round(float(booking.get("total_amount", 0) or 0), 2),
            "overcharge": overcharge,
            # This row was appended after the tax-inclusive room total. It is
            # safe to reverse even after a payment; invoice protection is
            # checked by the repair endpoint.
            "repairable": True,
            "blocked_reason": None,
        }
    if not issues:
        return None
    has_payments = any(not payment.get("voided") and float(payment.get("amount", 0) or 0) > 0 for payment in payments)
    return {
        "code": "CHANNEL_TOTAL_TAXED_TWICE",
        "charge_count": len(issues),
        "observed_total": round(sum(issue["observed_total"] for issue in issues), 2),
        "expected_total": round(sum(issue["expected_total"] for issue in issues), 2),
        "overcharge": round(sum(issue["overcharge"] for issue in issues), 2),
        "repairable": not has_payments,
        "blocked_reason": "payment_exists" if has_payments else None,
    }


async def _project_reservation_folio_balances(database, tenant_id: str, booking: dict, folios: list[dict]) -> list[dict]:
    """Return the same source-derived balances used by the folio window cards.

    Cached folio.balance can retain a voided extra or an old payment. It must
    not become a payment default or an expected merge balance in full-detail.
    This is a read projection; source records and cached balances are untouched.
    """
    if not folios:
        return []
    from modules.pms_core.receivable_reporting import folio_snapshots

    snapshots = await folio_snapshots(database, tenant_id, folios,
        fallback_currency=booking.get("currency") or "TRY", include_booking_extras=True)
    projected = []
    for folio in folios:
        snapshot = snapshots[folio["id"]]
        code = snapshot["currency"]
        if any(currency != code and amount for currency, amount in snapshot["balance_by_currency"].items()):
            raise HTTPException(409, "Çok para birimli folyo: hesap detayında para birimi bazında mutabakat yapın")
        projected.append({**folio, "currency": code,
            "balance": snapshot["balance_by_currency"].get(code, 0),
            "balance_by_currency": snapshot["balance_by_currency"]})
    return projected


async def _reservation_financial_snapshot(
    tenant_id: str,
    booking: dict,
    *,
    session=None,
    database=None,
) -> dict:
    """Read the booking-scoped financial summary without rewriting sources."""
    handle = database if database is not None else db
    kwargs = {"session": session} if session is not None else {}
    folios = [
        folio
        async for folio in handle.folios.find(
            {"booking_id": booking["id"], "tenant_id": tenant_id},
            {"_id": 0, "id": 1},
            **kwargs,
        )
    ]
    financial_query = _booking_or_folio_scope_query(
        tenant_id,
        booking["id"],
        [folio.get("id") for folio in folios],
    )
    booking_query = {"booking_id": booking["id"], "tenant_id": tenant_id}

    async def collect(collection) -> list[dict]:
        kwargs = {"session": session} if session is not None else {}
        return [document async for document in collection.find(booking_query, {"_id": 0}, **kwargs)]

    async def collect_financial(collection) -> list[dict]:
        kwargs = {"session": session} if session is not None else {}
        return [document async for document in collection.find(financial_query, {"_id": 0}, **kwargs)]

    charges = await collect_financial(handle.folio_charges)
    payments = await collect_financial(handle.payments)
    extra_charges = await collect(handle.extra_charges)
    deposits = await collect(handle.deposits)
    return _build_financial_summary(
        booking,
        charges,
        payments,
        extra_charges,
        deposits,
    )


async def _reservation_outstanding_balance(
    tenant_id: str,
    booking: dict,
    *,
    session=None,
    database=None,
) -> float:
    """Return the same booking-scoped balance shown by reservation detail."""
    summary = await _reservation_financial_snapshot(tenant_id, booking, session=session, database=database)
    return float(summary["balance"])


async def _run_reservation_financial_transaction(
    *,
    tenant_id: str,
    booking_id: str,
    resources: list[tuple[str, str]],
    callback,
):
    """Serialize and atomically commit a reservation financial mutation."""
    from core.booking_atomicity import with_resource_locks
    from core.database import client

    return await with_resource_locks(
        client=client,
        db=db,
        tenant_id=tenant_id,
        locks_collection="reservation_financial_locks",
        resources=[("booking", booking_id), *resources],
        callback=callback,
    )


async def _run_post_commit_hook(hook, *, operation: str) -> None:
    """Keep non-authoritative cache/audit hooks from obscuring a durable commit."""
    try:
        await hook()
    except Exception:
        logger.warning(
            "reservation financial post-commit hook failed",
            extra={"operation": operation},
        )


async def _release_dedup_safely(lock_id: str | None, *, operation: str) -> None:
    if not lock_id:
        return
    try:
        await release_idempotency(db, lock_id=lock_id)
    except Exception:
        logger.warning(
            "reservation financial dedup release failed",
            extra={"operation": operation},
        )


async def _refresh_cached_folio_balance(tenant_id: str, folio_id: str) -> float:
    """Keep the operational checkout cache aligned with durable folio rows."""
    from core.utils import calculate_folio_balance

    balance = await calculate_folio_balance(folio_id, tenant_id)
    await db.folios.update_one(
        {"id": folio_id, "tenant_id": tenant_id},
        {"$set": {"balance": balance}},
    )
    # Every folio money movement also re-derives the reservation's balance
    # and payment status (paid / partial / transferred / refunded).
    try:
        folio = await db.folios.find_one({"id": folio_id, "tenant_id": tenant_id}, {"_id": 0, "booking_id": 1})
    except Exception:  # noqa: BLE001 - the folio balance above is already durable
        folio = None
    if folio and folio.get("booking_id"):
        from core.booking_payment_state import refresh_booking_payment_state

        await refresh_booking_payment_state(db, tenant_id, folio["booking_id"])
    return balance


async def _ensure_reservation_folio(
    tenant_id: str,
    booking: dict,
    *,
    preferred_folio_id: str | None = None,
    session=None,
) -> dict:
    """Resolve the reservation folio used by deposits and their refunds.

    Deposits are payments, not room-price adjustments. They therefore need
    the same concrete folio link as regular payments so folio history and the
    cached outstanding balance stay in sync. ``preferred_folio_id`` keeps a
    refund on the original folio even when that folio has since been closed.
    """
    query = {"tenant_id": tenant_id, "booking_id": booking["id"]}
    if preferred_folio_id:
        query["id"] = preferred_folio_id
    else:
        query.update({"booking_id": booking["id"], "status": "open"})

    kwargs = {"session": session} if session is not None else {}
    folio = await db.folios.find_one(query, {"_id": 0}, **kwargs)
    if folio:
        return folio

    if preferred_folio_id:
        raise HTTPException(409, "Depozitonun kaynak folyosu rezervasyona ait değil veya bulunamadı; önce kaynak kaydı incelenmeli")

    from core.utils import generate_folio_number

    now = datetime.now(UTC).isoformat()
    folio = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "booking_id": booking["id"],
        "folio_number": await generate_folio_number(tenant_id),
        "folio_type": "guest",
        "status": "open",
        "guest_id": booking.get("guest_id"),
        "balance": 0.0,
        "created_at": now,
        "updated_at": now,
    }
    await db.folios.insert_one({**folio}, **kwargs)
    return folio


# ── Group bookings cache (TTL 30s) ─────────────────────────────
# /pms/group-bookings list endpoint'i her grup için bookings.find()
# çağırıyordu (N+1). Single-query bucket pattern'a geçirdikten sonra
# tek tenant başına 30s'lik bir snapshot tutmak yeterli; mutasyon
# yapan endpoint'ler (create/check-in-all/check-out-all/add-room)
# tenant cache'ini düşürür.
from cache_manager import cache as _gb_cache  # noqa: E402
from core.report_cache import invalidate_financial_report_caches  # noqa: E402

_GROUP_BOOKINGS_CACHE_TTL = 30
_GROUP_BOOKINGS_CACHE_PREFIX = "group_bookings_list"


def _gb_cache_key(tenant_id: str) -> str:
    return f"cache:{tenant_id}:{_GROUP_BOOKINGS_CACHE_PREFIX}"


def _invalidate_group_bookings_cache(tenant_id: str) -> None:
    _gb_cache.safe_invalidate(tenant_id, _GROUP_BOOKINGS_CACHE_PREFIX)


def _request_with_idempotency_key(req: Request, key: str) -> Request:
    """Aynı HTTP isteği içinde N alt-rezervasyon yaratırken her birine
    benzersiz Idempotency-Key enjekte eden ince sarmalayıcı."""
    headers = [(k, v) for k, v in req.scope["headers"] if k.lower() != b"idempotency-key"]
    headers.append((b"idempotency-key", key.encode()))
    new_scope = {**req.scope, "headers": headers}
    return Request(new_scope, req.receive)


router = APIRouter(prefix="/api/pms", tags=["reservation-detail"])


# ── Request/Response Models ──


class PaymentRecord(BaseModel):
    # Bug CP fix — financial input validation (positive amounts, sane bounds)
    amount: float = Field(..., gt=0, le=1e9)
    folio_id: str | None = Field(None, min_length=1, max_length=100)
    method: str = Field(..., min_length=1, max_length=50)  # cash, card, bank_transfer, online
    payment_type: str = Field("interim", max_length=50)  # prepayment, deposit, interim, final
    reference: str | None = Field(None, max_length=200)
    notes: str | None = Field(None, max_length=2000)
    currency: str | None = Field(None, min_length=3, max_length=3)
    received_currency: str | None = Field(None, min_length=3, max_length=3)
    received_amount: float | None = Field(None, gt=0, le=1e9)
    exchange_rate: float | None = Field(None, gt=0, le=1e9)
    received_to_try_rate: float | None = Field(None, gt=0, le=1e9)


def _same_payment_record(existing: dict, data: PaymentRecord) -> bool:
    return (
        round(float(existing.get("amount") or 0), 2) == round(float(data.amount), 2)
        and (data.folio_id is None or existing.get("folio_id") == data.folio_id)
        and (data.currency is None or str(existing.get("currency") or "TRY").upper() == data.currency.upper())
        and (existing.get("method") or "") == data.method
        and (existing.get("payment_type") or "") == data.payment_type
        and (not data.received_currency or str(existing.get("received_currency") or existing.get("currency") or "TRY").upper() == str(data.received_currency).upper())
        and (data.received_amount is None or round(float(existing.get("received_amount") or existing.get("amount") or 0), 2) == round(float(data.received_amount), 2))
        and (data.received_to_try_rate is None or existing.get("received_to_try_rate") == data.received_to_try_rate)
        and (data.exchange_rate is None or existing.get("exchange_rate", 1) == data.exchange_rate)
    )


class ChannelPricingRepairRequest(BaseModel):
    reason: str = Field(
        "Nihai rezervasyon tutarına mükerrer vergi eklenmesinin düzeltilmesi",
        min_length=10,
        max_length=500,
    )


class CariTransfer(BaseModel):
    amount: float = Field(..., gt=0, le=1e9)
    folio_id: str | None = Field(None, min_length=1, max_length=100)
    cari_account_id: str
    cari_account_name: str | None = Field(None, max_length=200)
    description: str | None = Field(None, max_length=2000)


class CariAgencyTransfer(CariTransfer):
    amount: Decimal = Field(..., gt=0, le=1e9, max_digits=12, decimal_places=2, allow_inf_nan=False)
    request_id: UUID


class AgencyPaymentRecord(BaseModel):
    amount: float = Field(..., gt=0, le=1e9)
    agency_name: str | None = Field(None, max_length=200)
    reference: str | None = Field(None, max_length=200)
    notes: str | None = Field(None, max_length=2000)


class ChargeSplit(BaseModel):
    charge_id: str
    target_folio_id: str | None = None
    target_booking_id: str | None = None
    split_amount: float = Field(..., gt=0, le=1e9)
    reason: str | None = Field(None, max_length=2000)
    request_id: uuid.UUID | None = None


class NoteCreate(BaseModel):
    content: str
    note_type: str = "general"  # general, important, internal, guest_request


class RoomChangeRequest(BaseModel):
    new_room_id: str
    reason: str = Field(..., min_length=3, max_length=500)
    transfer_folio: bool = True
    extra_charge: float = Field(0.0, ge=0, le=1e9)


class EarlyCheckinRequest(BaseModel):
    checkin_time: str | None = None
    extra_charge: float = Field(0.0, ge=0, le=1e9)


class LateCheckoutRequest(BaseModel):
    checkout_time: str | None = None
    extra_charge: float = Field(0.0, ge=0, le=1e9)


class DepositRecord(BaseModel):
    request_id: UUID
    folio_id: str | None = Field(None, min_length=1, max_length=100)
    amount: float = Field(..., gt=0, le=1e9)
    method: str = Field("cash", max_length=50)
    reference: str | None = Field(None, max_length=200)
    received_to_try_rate: float | None = Field(None, gt=0, le=1e9)


class DailyRateEntry(BaseModel):
    # Zero is a valid daily value only for an already-authorised complimentary
    # stay. The route below enforces that business rule after it loads the
    # booking; keeping the schema at ``ge=0`` lets all nights in a comp stay
    # be validated together instead of Pydantic returning one opaque error per
    # night before the route can inspect the booking.
    date: str = Field(..., min_length=8, max_length=32)
    rate: float = Field(..., ge=0, le=1e9)


class DailyRateUpdate(BaseModel):
    rates: list[DailyRateEntry] = Field(..., min_length=1, max_length=400)


class ComplimentaryReservationRequest(BaseModel):
    """Audited complimentary scope for a reservation with no posted revenue."""

    reason: str = Field(..., min_length=3, max_length=500)
    scope: Literal["accommodation_only", "full"] = "accommodation_only"


class ComplimentaryPlanRequest(BaseModel):
    """Explicit comp treatment for active stays with open and closed nights."""

    reason: str = Field(..., min_length=3, max_length=500)
    mode: Literal["entire_stay", "open_nights", "closed_nights_adjustment"]


class PostedStayRateCorrectionRequest(BaseModel):
    """Target a commercial stay total without rewriting closed room charges."""

    target_total: float = Field(..., ge=0, le=1e9)
    reason: str = Field(..., min_length=3, max_length=500)


class CariAccountCreate(BaseModel):
    name: str
    account_type: str = "company"  # company, agency, individual
    company_id: str | None = None
    contact_person: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    credit_limit: float = Field(0.0, ge=0, le=1e9, allow_inf_nan=False)
    payment_terms_days: int = Field(30, ge=0, le=3650)
    currency: str | None = Field(None, pattern=r"^[A-Z]{3}$")


class ExtraChargeAdd(BaseModel):
    description: str = Field(..., min_length=1, max_length=500)
    category: str = Field("other", max_length=50)  # room, food, beverage, minibar, spa, laundry, other
    # Zero-value rows represent a complimentary item. They remain auditable
    # without creating revenue or changing the folio balance.
    amount: float = Field(..., ge=0, le=1e9, allow_inf_nan=False)
    quantity: float = Field(1.0, gt=0, le=1e6, allow_inf_nan=False)
    input_currency: str | None = Field(None, min_length=3, max_length=3)
    # Booking-currency units produced by one input-currency unit.
    exchange_rate: float | None = Field(None, gt=0, le=1e9, allow_inf_nan=False)
    vat_rate: float | None = Field(None, ge=0, le=100, allow_inf_nan=False)
    service_date: date | None = None
    service_time: str | None = Field(None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")

    @field_validator("service_time")
    @classmethod
    def service_time_needs_date(cls, value, info):
        if value and not info.data.get("service_date"):
            raise ValueError("Hizmet saati için hizmet tarihi de gereklidir")
        return value


class ExtraChargeVoid(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500)


class GuestUpdate(BaseModel):
    name: str | None = None
    email: str | None = None
    phone: str | None = None
    id_number: str | None = None
    nationality: str | None = None
    id_type: str | None = None
    date_of_birth: str | None = None
    gender: str | None = None
    address: str | None = None
    city: str | None = None
    country: str | None = None
    notes: str | None = Field(None, max_length=2000)
    vip_status: bool | None = None


class NewGroupBookingRow(BaseModel):
    """Grup oluştururken aynı anda yaratılacak yeni rezervasyon."""

    guest_name: str
    room_id: str
    check_in: str
    check_out: str
    total_amount: float
    adults: int = 1
    children: int = 0


class GroupBookingCreate(BaseModel):
    group_name: str
    booking_ids: list[str] = []
    # Yeni: aynı dialog'tan toplu rezervasyon yaratıp gruba bağlama
    new_bookings: list[NewGroupBookingRow] = []


class GroupBookingAddRoom(BaseModel):
    booking_id: str


class CommunicationLogCreate(BaseModel):
    channel: str = "email"  # email, sms, phone, whatsapp
    direction: str = "outbound"  # inbound, outbound
    subject: str | None = None
    content: str
    recipient: str | None = None


class DepositRefund(BaseModel):
    request_id: UUID
    deposit_id: str
    refund_amount: float = Field(..., gt=0, le=1e9)
    refund_method: str = Field("cash", max_length=50)
    reason: str | None = Field(None, max_length=2000)


# ── Helper ──


def _clean_doc(doc):
    """Remove MongoDB _id from document."""
    if doc and "_id" in doc:
        del doc["_id"]
    return doc


def _clean_docs(docs):
    """Remove MongoDB _id from list of documents."""
    return [_clean_doc(d) for d in docs]


def _reservation_calendar_date(value) -> date | None:
    """Best-effort calendar date parsing for legacy/provider reservations.

    Full-detail must remain readable even when an old imported reservation has
    a malformed date. Returning ``None`` simply suppresses generated daily-rate
    rows; it must not turn the entire reservation detail endpoint into a 500.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None

    normalized = value.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized).date()
    except ValueError:
        try:
            return date.fromisoformat(normalized[:10])
        except ValueError:
            logger.warning("Invalid reservation date in full-detail response: %r", value)
            return None


def _room_charge_business_date(charge: dict) -> date | None:
    """Resolve the accounting date from current and legacy room-charge rows."""
    return _reservation_calendar_date(
        charge.get("business_date")
        or charge.get("night_audit_date")
        or charge.get("date")
    )


def _daily_rate_cents(value) -> int:
    """Convert a persisted monetary value to integer cents without float drift."""
    try:
        return int((Decimal(str(value or 0)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (ArithmeticError, ValueError):
        return 0


def _complete_daily_rates_for_stay(daily_rates: list[dict], booking: dict) -> list[dict]:
    """Return exactly one rate row for every chargeable night in a stay.

    Provider imports and older reservations can contain only part of a stay's
    daily-rate plan.  Keep every existing night intact (closed business dates
    may be immutable) and allocate the reservation total still unaccounted for
    across only the missing nights.
    """
    check_in = _reservation_calendar_date(booking.get("check_in"))
    check_out = _reservation_calendar_date(booking.get("check_out"))
    if check_in is None or check_out is None or check_out <= check_in:
        return daily_rates

    expected_dates: list[date] = []
    current = check_in
    while current < check_out:
        expected_dates.append(current)
        current += timedelta(days=1)

    rows_by_date: dict[date, dict] = {}
    for row in daily_rates:
        row_date = _reservation_calendar_date(row.get("date"))
        if row_date in expected_dates and row_date not in rows_by_date:
            rows_by_date[row_date] = row

    missing_dates = [night for night in expected_dates if night not in rows_by_date]
    if not missing_dates:
        return [rows_by_date[night] for night in expected_dates]

    # Exely stores its per-night amounts on the booking, not in daily_rates.
    # Use a complete, reconciled source plan for readback before generating an
    # average. Never override explicit PMS/closed-night prices or persist here.
    source_rates = booking_daily_rate_plan(booking)
    if source_rates is not None and any(
        _daily_rate_cents(row.get("rate")) != source_rates[night]
        for night, row in rows_by_date.items()
    ):
        source_rates = None
    if source_rates is not None:
        for night in missing_dates:
            rows_by_date[night] = {
                "date": night.isoformat(), "rate": source_rates[night] / 100,
                "generated": True, "generated_reason": "revenue_plan_quote" if booking.get('pricing_source') == 'revenue_controls' else "provider_daily_rate",
            }
        return [rows_by_date[night] for night in expected_dates]

    target_cents = _daily_rate_cents(booking.get("total_amount"))
    known_cents = sum(_daily_rate_cents(row.get("rate")) for row in rows_by_date.values())
    remaining_cents = target_cents - known_cents
    is_complimentary = bool(booking.get("is_complimentary"))

    minimum_total = 0 if is_complimentary else len(missing_dates)
    if remaining_cents >= minimum_total:
        distributable_cents = remaining_cents
    else:
        fallback_cents = _daily_rate_cents(booking.get("base_rate"))
        if fallback_cents <= 0 and rows_by_date:
            fallback_cents = round(known_cents / len(rows_by_date))
        if fallback_cents <= 0 and expected_dates:
            fallback_cents = round(target_cents / len(expected_dates))
        distributable_cents = max(fallback_cents, 0 if is_complimentary else 1) * len(missing_dates)

    cents_per_night, remainder = divmod(distributable_cents, len(missing_dates))
    for index, night in enumerate(missing_dates):
        cents = cents_per_night + (1 if index < remainder else 0)
        rows_by_date[night] = {
            "date": night.isoformat(),
            "rate": cents / 100,
            "generated": True,
            "generated_reason": "missing_daily_rate",
        }

    return [rows_by_date[night] for night in expected_dates]


async def _log_activity(tenant_id: str, booking_id: str, action: str, actor: str, details: dict = None):
    """Log an activity for a reservation."""
    log_entry = {
        "id": str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "booking_id": booking_id,
        "action": action,
        "actor": actor,
        "details": details or {},
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.reservation_activity_log.insert_one(log_entry)
    return log_entry


def _audit_log_to_reservation_history_entry(audit_entry: dict) -> dict:
    """Expose legacy reservation audit entries in the operator-facing timeline."""
    metadata = audit_entry.get("metadata") or {}
    return {
        "id": f"audit:{audit_entry.get('id') or audit_entry.get('_id')}",
        "action": metadata.get("activity_action") or audit_entry.get("action") or "reservation_modified",
        "actor": metadata.get("actor_name") or metadata.get("channel") or "Sistem",
        "details": {
            **metadata,
            "source": metadata.get("source") or "PMS denetim kaydı",
            "correlation_id": audit_entry.get("correlation_id"),
        },
        "correlation_id": audit_entry.get("correlation_id"),
        "created_at": audit_entry.get("timestamp") or audit_entry.get("created_at"),
    }


def _history_correlation_ids(history: list[dict]) -> set[str]:
    return {
        str(correlation_id)
        for entry in history
        for correlation_id in (
            entry.get("correlation_id"),
            (entry.get("details") or {}).get("correlation_id"),
        )
        if correlation_id
    }


_IDENTITY_FIELD_GROUPS = frozenset({"identity", "birth_date", "identity_photo"})


def _hide_identity_without_folio_access(user: User, rows: list[dict | None]) -> list[dict | None]:
    """Remove identity numbers for viewers who only follow bookings.

    Reception, cashier and finance need them for check-in and invoicing. Sales
    and revenue read the same screen without a folio permission, so they get the
    identity mode of their data profile (hidden unless an admin opened it).
    """
    from security.guest_data_visibility import mask_guest_value, user_guest_data_visibility, visibility_mode_for_field

    if RolePermissionService().check_permission(user.role, "view_folio", getattr(user, "granted_permissions", None)):
        return rows
    policy, _source = user_guest_data_visibility(user)

    def protect(value):
        if isinstance(value, list):
            return [protect(item) for item in value]
        if not isinstance(value, dict):
            return value
        protected = {}
        for key, item in value.items():
            group, mode = visibility_mode_for_field(policy, key)
            protected[key] = mask_guest_value(item, group, mode) if group in _IDENTITY_FIELD_GROUPS else protect(item)
        return protected

    return [protect(row) for row in rows]


# ── Endpoints ──


@router.get("/reservations/{booking_id}/full-detail")
async def get_reservation_full_detail(booking_id: str, current_user: User = Depends(get_current_user), target_tenant: str | None = Header(None, alias="X-Tenant-ID")):
    """Get comprehensive reservation detail with all related data."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    is_cross_tenant = False
    if target_tenant and target_tenant != current_user.tenant_id:
        if current_user.role != "super_admin":
            # For non-super_admins, pretend the resource doesn't exist to prevent leakage
            raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
        tid = target_tenant
        is_cross_tenant = True

    from core.tenant_db import tenant_context

    with tenant_context(tid):
        booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
        if not booking:
            raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")

        # Fetch related data in parallel-like fashion
        guest = None
        if booking.get("guest_id"):
            guest = await db.guests.find_one({"id": booking["guest_id"], "tenant_id": tid}, {"_id": 0})

        room = None
        if booking.get("room_id"):
            room = await db.rooms.find_one({"id": booking["room_id"], "tenant_id": tid}, {"_id": 0})

        # Folios
        folios = []
        async for f in db.folios.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0}):
            folios.append(f)

        financial_query = _booking_or_folio_scope_query(
            tid,
            booking_id,
            [folio.get("id") for folio in folios],
        )

        # Use authoritative ledger balances in every guest-card selector and
        # mutation preview, not only in the separately refreshed window cards.
        folios = await _project_reservation_folio_balances(db, tid, booking, folios)

        # Charges per folio
        charges = []
        async for c in db.folio_charges.find(financial_query, {"_id": 0}):
            charges.append(c)

        # Payments per folio
        payments = []
        async for p in db.payments.find(financial_query, {"_id": 0}):
            payments.append(p)

        # Extra charges
        extra_charges = []
        async for ec in db.extra_charges.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0}):
            extra_charges.append(ec)

        from modules.pms_core.service_timing import project_service_times

        await project_service_times(db, tid, charges + extra_charges)

        # Notes
        notes = []
        async for n in db.reservation_notes.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0}).sort("created_at", -1):
            notes.append(n)
        if not any(note.get("source") == "hotelrunner" for note in notes):
            provider_note = await resolve_legacy_hotelrunner_note(
                db,
                tenant_id=tid,
                booking=booking,
            )
            if provider_note and not any(str(note.get("content") or "").strip() == provider_note["content"] for note in notes):
                notes.append(provider_note)
                notes.sort(key=lambda note: str(note.get("created_at") or ""), reverse=True)

        # Activity log / history
        history = []
        async for h in db.reservation_activity_log.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0}).sort("created_at", -1):
            history.append(h)

        # Reservation changes were historically recorded in the immutable
        # audit ledger but not copied to the detail timeline.  Surface those
        # older entries too, without duplicating newly written activity rows.
        activity_correlations = _history_correlation_ids(history)
        async for audit_entry in db.audit_logs.find(
            {
                "tenant_id": tid,
                "entity_type": "reservation",
                "entity_id": booking_id,
                "action": {"$in": ["reservation_modified", "concession_applied", "concession_rejected"]},
            },
            {"_id": 0},
        ).sort("timestamp", -1):
            correlation_id = audit_entry.get("correlation_id")
            if correlation_id and str(correlation_id) in activity_correlations:
                continue
            history.append(_audit_log_to_reservation_history_entry(audit_entry))
        # Durable provider versions are the immutable source of import changes.
        # Read-only projection: do not mutate a booking or replay an old import.
        async for version in db.exely_reservation_versions.find(
            {"tenant_id": tid, "processing_state": "PMS_DURABLE", "ack_confirmations.pms_booking_id": booking_id},
            {"_id": 0, "version_identity": 1, "pms_durable_at": 1, "reservation_notification_kind": 1,
             "operator_changes_v1": 1},
        ):
            if version.get("reservation_notification_kind") not in {"reservation_modified", "reservation_cancelled"}:
                continue
            history.append({"id": "exely-version-" + version["version_identity"],
                "action": "exely_reservation_updated", "actor": "Exely", "created_at": version.get("pms_durable_at"),
                "details": {"source": "Exely", "external_changes": version.get("operator_changes_v1") or [],
                            "changes_recorded": "operator_changes_v1" in version}})
        history.sort(key=lambda entry: str(entry.get("created_at") or ""), reverse=True)

        # Room move history
        room_moves = []
        async for rm in db.room_move_history.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0}).sort("moved_at", -1):
            room_moves.append(rm)

        # Daily rates
        daily_rates = []
        check_in_date = _reservation_calendar_date(booking.get("check_in"))
        check_out_date = _reservation_calendar_date(booking.get("check_out"))
        async for dr in db.daily_rates.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0}).sort("date", 1):
            rate_date = _reservation_calendar_date(dr.get("date"))
            if (
                rate_date is not None
                and check_in_date is not None
                and check_out_date is not None
                and check_in_date <= rate_date < check_out_date
            ):
                daily_rates.append(dr)

        # Imported and legacy reservations may have a partially populated rate
        # plan. Complete missing stay nights without changing persisted rows.
        daily_rates = _complete_daily_rates_for_stay(daily_rates, booking)

        # Guests associated with this booking
        guests_list = []
        if guest:
            departure = primary_guest_checkout_date(booking, guest.get("id"))
            guests_list.append({**guest, "checkout_date": departure} if departure else guest)
        # Also check for additional guests
        ag_links = await db.booking_guests.find(
            {"booking_id": booking_id, "tenant_id": tid},
            {"_id": 0},
        ).to_list(100)
        ag_ids = [link["guest_id"] for link in ag_links if link.get("guest_id") and link.get("guest_id") != booking.get("guest_id")]
        if ag_ids:
            async for ag in db.guests.find({"id": {"$in": ag_ids}, "tenant_id": tid}, {"_id": 0}):
                # inject checkout_date from bg_link
                for link in ag_links:
                    if link.get("guest_id") == ag.get("id"):
                        if link.get("checkout_date"):
                            ag["checkout_date"] = link["checkout_date"]
                        break
                guests_list.append(ag)
        # Older additional-guest records embedded the guest payload directly in
        # booking_guests. Keep them readable while all new writes use guest_id.
        known_guest_ids = {item.get("id") for item in guests_list if item.get("id")}
        for link in ag_links:
            if link.get("guest_id") or not link.get("name"):
                continue
            legacy_guest = {key: value for key, value in link.items() if key not in {"booking_id", "tenant_id"}}
            legacy_id = legacy_guest.get("id")
            if legacy_id and legacy_id in known_guest_ids:
                continue
            guests_list.append(legacy_guest)
            if legacy_id:
                known_guest_ids.add(legacy_id)

        # Company info
        company = None
        if booking.get("company_id"):
            company = await db.companies.find_one({"id": booking["company_id"], "tenant_id": tid}, {"_id": 0})

        # Communication logs
        communication_logs = []
        async for cl in db.communication_logs.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0}).sort("created_at", -1):
            communication_logs.append(cl)

        # Deposits
        deposits = []
        async for dep in db.deposits.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0}).sort("created_at", -1):
            deposits.append(dep)

        business_date = await ensure_business_date_initialized(db, tid)
        accommodation_tax_rate = await get_accommodation_tax_rate(
            tid,
            booking.get("check_in") or business_date["business_date"],
        )
        read_only = reservation_is_historical(booking, business_date["business_date"])

    summary = _build_financial_summary(booking, charges, payments, extra_charges, deposits)
    summary["channel_pricing_issue"] = _build_channel_pricing_issue(
        booking,
        charges,
        payments,
        accommodation_tax_rate=accommodation_tax_rate,
    )

    # Decrypt PII fields for authorized response (KVKK: only after auth/perm checks)
    try:
        if booking:
            booking = _field_enc.decrypt_document(booking, collection="bookings")
        if guest:
            guest = _field_enc.decrypt_document(guest, collection="guests")
        guests_list = [_field_enc.decrypt_document(g, collection="guests") for g in guests_list]
    except Exception:
        # Fail-open on decrypt errors: API still works, audit handled in service
        pass

    booking, guest, *guests_list = _hide_identity_without_folio_access(current_user, [booking, guest, *guests_list])

    if is_cross_tenant:
        # Execute outside of the with block so it logs to the Super Admin's tenant
        with tenant_context(current_user.tenant_id):
            await db.audit_logs.insert_one(
                {"event_type": "super_admin_cross_tenant_access", "user_id": current_user.id, "resource": f"booking:{booking_id}", "target_tenant": target_tenant, "tenant_id": current_user.tenant_id}
            )

    return {
        "booking": booking,
        "guest": guest,
        "room": room,
        "company": company,
        "folios": folios,
        "charges": charges,
        "payments": payments,
        "extra_charges": extra_charges,
        "notes": notes,
        "history": history,
        "room_moves": room_moves,
        "daily_rates": daily_rates,
        "guests": guests_list,
        "communication_logs": communication_logs,
        "deposits": deposits,
        "summary": summary,
        "read_only": read_only,
        "business_date": business_date["business_date"],
    }


@router.post("/reservations/{booking_id}/repair-channel-pricing")
async def repair_channel_pricing(
    booking_id: str,
    data: ChannelPricingRepairRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("void_charge")),
):
    """Repair an exact legacy gross-total double-tax posting in place.

    The reservation, provider reference, folio, and room-charge ID are kept.
    Only an unpaid/uninvoiced night-audit charge matching the deterministic
    double-tax signature can be corrected. The before value is retained on the
    charge and in both reservation and tamper-evident audit streams.
    """
    _enforce_perm(current_user, "void_charge")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one(
        {"id": booking_id, "tenant_id": tid},
        {"_id": 0},
    )
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    accommodation_tax_rate = await get_accommodation_tax_rate(
        tid,
        booking.get("check_in"),
    )
    folios = [
        folio
        async for folio in db.folios.find(
            {"booking_id": booking_id, "tenant_id": tid},
            {"_id": 0, "id": 1},
        )
    ]
    resources = [("folio", folio["id"]) for folio in folios if folio.get("id")]

    async def _repair(session):
        locked_booking = await db.bookings.find_one(
            {"id": booking_id, "tenant_id": tid},
            {"_id": 0},
            session=session,
        )
        if not locked_booking:
            raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")

        charges = [
            charge
            async for charge in db.folio_charges.find(
                {"booking_id": booking_id, "tenant_id": tid},
                {"_id": 0},
                session=session,
            )
        ]
        issues = [
            (charge, issue)
            for charge in charges
            if (
                issue := analyze_legacy_double_tax_charge(
                    locked_booking,
                    charge,
                    accommodation_tax_rate=accommodation_tax_rate,
                )
            )
            is not None
        ]
        if not issues:
            return {
                "success": True,
                "already_repaired": True,
                "booking_id": booking_id,
                "message": "Rezervasyon fiyatı zaten doğru",
            }

        folio_ids = sorted({str(issue["folio_id"]) for _, issue in issues if issue.get("folio_id")})
        active_payment = await db.payments.find_one(
            {
                "tenant_id": tid,
                "$or": [
                    {"booking_id": booking_id},
                    {"folio_id": {"$in": folio_ids}},
                ],
                "voided": {"$ne": True},
                "amount": {"$gt": 0},
            },
            {"_id": 0, "id": 1},
            session=session,
        )
        if active_payment:
            raise HTTPException(
                status_code=409,
                detail="Ödeme bulunan rezervasyon otomatik düzeltilemez; finans onayı gerekir",
            )

        issued_invoice = await db.invoices.find_one(
            {
                "tenant_id": tid,
                "$or": [
                    {"booking_id": booking_id},
                    {"folio_id": {"$in": folio_ids}},
                ],
                "status": {"$nin": ["draft", "cancelled", "voided"]},
            },
            {"_id": 0, "id": 1},
            session=session,
        )
        if issued_invoice:
            raise HTTPException(
                status_code=409,
                detail="Faturalanmış rezervasyon otomatik düzeltilemez; iade/düzeltme belgesi gerekir",
            )

        now = datetime.now(UTC).isoformat()
        repaired_rows = []
        for charge, issue in issues:
            corrected = issue["corrected"]
            before = {
                "amount": charge.get("amount"),
                "unit_price": charge.get("unit_price"),
                "tax_rate": charge.get("tax_rate"),
                "tax_amount": charge.get("tax_amount"),
                "tax_breakdown": charge.get("tax_breakdown"),
                "total": charge.get("total"),
            }
            updated = await db.folio_charges.update_one(
                {
                    "id": charge["id"],
                    "tenant_id": tid,
                    "booking_id": booking_id,
                    "voided": {"$ne": True},
                    "total": charge.get("total"),
                },
                {
                    "$set": {
                        "amount": corrected["amount"],
                        "unit_price": corrected["unit_price"],
                        "tax_rate": corrected["tax_rate"],
                        "tax_amount": corrected["tax_amount"],
                        "tax_breakdown": corrected["tax_breakdown"],
                        "tax_inclusive": True,
                        "total": corrected["total"],
                        "pricing_repaired": True,
                        "pricing_repair_reason": data.reason,
                        "pricing_repair_before": before,
                        "pricing_repaired_at": now,
                        "pricing_repaired_by": current_user.id,
                    }
                },
                session=session,
            )
            if updated.modified_count != 1:
                raise HTTPException(
                    status_code=409,
                    detail="Folyo satırı eşzamanlı değişti; yenileyip tekrar deneyin",
                )
            repaired_rows.append(
                {
                    "charge_id": charge["id"],
                    "folio_id": charge.get("folio_id"),
                    "before_total": issue["observed_total"],
                    "after_total": issue["expected_total"],
                    "difference": issue["overcharge"],
                }
            )

        # Keep the cached operational balances aligned inside the same commit.
        for folio_id in folio_ids:
            active_charges = [
                row
                async for row in db.folio_charges.find(
                    {"folio_id": folio_id, "tenant_id": tid, "voided": {"$ne": True}},
                    {"_id": 0, "total": 1, "amount": 1},
                    session=session,
                )
            ]
            active_payments = [
                row
                async for row in db.payments.find(
                    {"folio_id": folio_id, "tenant_id": tid, "voided": {"$ne": True}},
                    {"_id": 0, "amount": 1},
                    session=session,
                )
            ]
            balance = round(
                sum(float(row.get("total", row.get("amount", 0)) or 0) for row in active_charges) - sum(float(row.get("amount", 0) or 0) for row in active_payments),
                2,
            )
            await db.folios.update_one(
                {"id": folio_id, "tenant_id": tid},
                {"$set": {"balance": balance, "updated_at": now}},
                session=session,
            )

        fallback_source = "channel_manager" if is_channel_total_tax_inclusive(locked_booking) else "manual"
        await db.bookings.update_one(
            {"id": booking_id, "tenant_id": tid},
            {
                "$set": {
                    "pricing_tax_inclusive": True,
                    "pricing_source": locked_booking.get("pricing_source") or fallback_source,
                    "pricing_repaired_at": now,
                    "updated_at": now,
                }
            },
            session=session,
        )
        audit_details = {
            "reason": data.reason,
            "repairs": repaired_rows,
            "provider_reference": (locked_booking.get("external_confirmation") or locked_booking.get("external_reservation_id")),
        }
        await db.reservation_activity_log.insert_one(
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tid,
                "booking_id": booking_id,
                "action": "channel_pricing_repaired",
                "actor": current_user.name,
                "details": audit_details,
                "created_at": now,
            },
            session=session,
        )
        await db.pms_audit_trail.insert_one(
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tid,
                "entity_type": "booking",
                "entity_id": booking_id,
                "action": "channel_pricing_repaired",
                "performed_by": current_user.id,
                "metadata": audit_details,
                "created_at": now,
            },
            session=session,
        )
        return {
            "success": True,
            "already_repaired": False,
            "booking_id": booking_id,
            "repaired_charges": repaired_rows,
            "total_reduction": round(sum(row["difference"] for row in repaired_rows), 2),
            "new_booking_balance": round(
                sum(float(row.get("total", row.get("amount", 0)) or 0) for row in charges if not row.get("voided")) - sum(row["difference"] for row in repaired_rows),
                2,
            ),
        }

    return await _run_reservation_financial_transaction(
        tenant_id=tid,
        booking_id=booking_id,
        resources=resources,
        callback=_repair,
    )


@router.post("/reservations/{booking_id}/repair-automatic-accommodation-tax")
async def repair_automatic_accommodation_tax(
    booking_id: str,
    data: ChannelPricingRepairRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("void_charge")),
):
    """Reverse only the duplicate auto-posted accommodation-tax row.

    This is deliberately narrower than a price edit: it applies solely when
    every posted room row is explicitly tax-inclusive and the system also
    appended its own ``city_tax`` row.  The original row and the tax-posting
    trace remain in the database for audit; the row is voided rather than
    deleted.  An issued invoice is never altered automatically.
    """
    _enforce_perm(current_user, "void_charge")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one(
        {"id": booking_id, "tenant_id": tid},
        {"_id": 0},
    )
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    folios = [
        folio
        async for folio in db.folios.find(
            {"booking_id": booking_id, "tenant_id": tid},
            {"_id": 0, "id": 1},
        )
    ]
    resources = [("folio", folio["id"]) for folio in folios if folio.get("id")]

    async def _repair(session):
        locked_booking = await db.bookings.find_one(
            {"id": booking_id, "tenant_id": tid},
            {"_id": 0},
            session=session,
        )
        if not locked_booking:
            raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
        charges = [
            charge
            async for charge in db.folio_charges.find(
                {"booking_id": booking_id, "tenant_id": tid},
                {"_id": 0},
                session=session,
            )
        ]
        duplicate_taxes = _redundant_automatic_accommodation_taxes(locked_booking, charges)
        if not duplicate_taxes:
            return {
                "success": True,
                "already_repaired": True,
                "booking_id": booking_id,
                "message": "Mükerrer otomatik konaklama vergisi bulunmuyor",
            }

        folio_ids = sorted({str(charge["folio_id"]) for charge in duplicate_taxes if charge.get("folio_id")})
        issued_invoice = await db.invoices.find_one(
            {
                "tenant_id": tid,
                "$or": [
                    {"booking_id": booking_id},
                    {"folio_id": {"$in": folio_ids}},
                ],
                "status": {"$nin": ["draft", "cancelled", "voided"]},
            },
            {"_id": 0, "id": 1},
            session=session,
        )
        if issued_invoice:
            raise HTTPException(
                status_code=409,
                detail="Faturalanmış rezervasyondaki vergi otomatik düzeltilemez; iade/düzeltme belgesi gerekir",
            )

        now = datetime.now(UTC).isoformat()
        repaired_rows = []
        for charge in duplicate_taxes:
            charge_id = charge.get("id")
            if not charge_id:
                raise HTTPException(
                    status_code=409,
                    detail="Vergi satırının kimliği eksik; finans onayı gerekir",
                )
            amount = round(float(charge.get("total", charge.get("amount", 0)) or 0), 2)
            updated = await db.folio_charges.update_one(
                {
                    "id": charge_id,
                    "tenant_id": tid,
                    "booking_id": booking_id,
                    "voided": {"$ne": True},
                },
                {
                    "$set": {
                        "voided": True,
                        "voided_at": now,
                        "voided_by": current_user.id,
                        "void_reason": "tax_inclusive_booking_total",
                        "void_note": data.reason,
                    }
                },
                session=session,
            )
            if updated.modified_count != 1:
                raise HTTPException(
                    status_code=409,
                    detail="Vergi satırı eşzamanlı değişti; yenileyip tekrar deneyin",
                )
            await db.accommodation_tax_postings.update_many(
                {"tenant_id": tid, "folio_id": charge.get("folio_id"), "charge_id": charge_id},
                {
                    "$set": {
                        "reversed_at": now,
                        "reversed_by": current_user.id,
                        "reversal_reason": "tax_inclusive_booking_total",
                    }
                },
                session=session,
            )
            repaired_rows.append({"charge_id": charge_id, "folio_id": charge.get("folio_id"), "difference": amount})

        for folio_id in folio_ids:
            active_charges = [
                row
                async for row in db.folio_charges.find(
                    {"folio_id": folio_id, "tenant_id": tid, "voided": {"$ne": True}},
                    {"_id": 0, "total": 1, "amount": 1},
                    session=session,
                )
            ]
            active_payments = [
                row
                async for row in db.payments.find(
                    {"folio_id": folio_id, "tenant_id": tid, "voided": {"$ne": True}},
                    {"_id": 0, "amount": 1},
                    session=session,
                )
            ]
            balance = round(
                sum(float(row.get("total", row.get("amount", 0)) or 0) for row in active_charges) - sum(float(row.get("amount", 0) or 0) for row in active_payments),
                2,
            )
            await db.folios.update_one(
                {"id": folio_id, "tenant_id": tid},
                {"$set": {"balance": balance, "updated_at": now}},
                session=session,
            )

        audit_details = {
            "reason": data.reason,
            "repairs": repaired_rows,
            "total_reduction": round(sum(row["difference"] for row in repaired_rows), 2),
        }
        await db.reservation_activity_log.insert_one(
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tid,
                "booking_id": booking_id,
                "action": "automatic_accommodation_tax_reversed",
                "actor": current_user.name,
                "details": audit_details,
                "created_at": now,
            },
            session=session,
        )
        await db.pms_audit_trail.insert_one(
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tid,
                "entity_type": "booking",
                "entity_id": booking_id,
                "action": "automatic_accommodation_tax_reversed",
                "performed_by": current_user.id,
                "metadata": audit_details,
                "created_at": now,
            },
            session=session,
        )
        return {
            "success": True,
            "already_repaired": False,
            "booking_id": booking_id,
            "repaired_charges": repaired_rows,
            "total_reduction": audit_details["total_reduction"],
        }

    return await _run_reservation_financial_transaction(
        tenant_id=tid,
        booking_id=booking_id,
        resources=resources,
        callback=_repair,
    )


async def _add_booking_paid_amount(tenant_id: str, booking_id: str, amount: float) -> None:
    """Add in the database: a value read earlier loses a payment taken meanwhile."""
    await db.bookings.update_one(
        {"id": booking_id, "tenant_id": tenant_id},
        [{"$set": {"paid_amount": {"$round": [{"$add": [{"$ifNull": ["$paid_amount", 0]}, float(amount)]}, 2]}}}],
    )


@router.post("/reservations/{booking_id}/record-payment")
async def record_payment(
    booking_id: str,
    data: PaymentRecord,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v97 DW
):
    """Record a payment on the reservation's folio."""
    from modules.pms_core.enterprise_billing import manual_collection_method

    manual_collection_method(data.method)
    if data.payment_type not in {"prepayment", "deposit", "interim", "final"}:
        raise HTTPException(422, "Bu ekran yalnız tahsilat kaydeder; iade ve diğer mahsuplar için ayrı işlem akışını kullanın")
    _enforce_perm(current_user, "post_payment")  # Bug CP fix
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")

    pricing_mismatches = await _posted_room_charge_rate_mismatches(tid, booking_id)
    if pricing_mismatches:
        posted_accommodation_total = await _posted_accommodation_charge_total(tid, booking_id)
        confirmed_total = float(booking.get("total_amount", 0) or 0)
        if _money_cents(posted_accommodation_total) != _money_cents(confirmed_total):
            raise HTTPException(
                status_code=409,
                detail="Oda tahakkuku ile günlük fiyat uyuşmuyor; finansal mutabakat tamamlanmadan ödeme alınamaz",
            )

    # Task #184 — Idempotency: aynı (tenant_id, booking_id, reference) ile gelen
    # retry/double-click/network-replay isteği misafiri çift kreditlememeli.
    # Bu kontrol folio create'ten ÖNCE yapılır; aksi halde idempotent retry
    # boş bir folio yaratır (yan-etki). Reference verilmişse önce mevcut
    # non-voided satırı ara; payload uyuşuyorsa orijinali döndür, farklıysa
    # 409 at. Race fast-path kaybederse insert sırasındaki DuplicateKeyError
    # partial-unique index garantisiyle yakalanır
    # (bkz. bootstrap/phases/perf_indexes.py uniq_payment_reference_active).
    ref_key = (data.reference or "").strip()
    if ref_key:
        existing = await db.payments.find_one(
            {"tenant_id": tid, "booking_id": booking_id, "reference": ref_key, "voided": False},
            {"_id": 0},
        )
        if existing:
            if not _same_payment_record(existing, data):
                raise HTTPException(
                    status_code=409,
                    detail="Duplicate payment reference with different payload",
                )
            await _refresh_cached_folio_balance(tid, existing["folio_id"])
            return {"success": True, "payment": existing, "idempotent": True}

    # No explicit reference -> server-side short-window guard so a double-click
    # (same booking + amount + method + type, seconds apart) cannot double-credit
    # the guest. Rejected (409), not replayed: without a client reference there
    # is no verifiable intent for a deliberate identical second payment.
    from modules.pms_core.folio_selection import select_booking_folio

    target_folio = await select_booking_folio(db, tid, booking_id, data.folio_id)
    currency = str(booking.get("currency") or (target_folio or {}).get("currency") or "TRY").upper()
    if data.currency and data.currency.upper() != currency:
        raise HTTPException(422, "Ödeme tutarı folyonun para biriminde olmalı; alınan dövizi ayrı alana girin")
    from modules.pms_core.payment_cashier_snapshot import cashier_values

    # Reject invalid FX before an empty folio or short-window dedup lease is
    # created; a corrected rate must not be blocked as a double payment.
    cashier_values({**data.model_dump(), "currency": currency})
    auto_lock_id = None
    if not ref_key:
        dedup = await claim_short_window_dedup(
            db,
            tenant_id=tid,
            scope=f"auto_payment_dedup:booking:{booking_id}",
            fingerprint=f"{round(float(data.amount), 2)}|{data.method}|{data.payment_type}|{(target_folio or {}).get('id', '')}",
        )
        if dedup["status"] == "duplicate":
            raise HTTPException(
                status_code=409,
                detail="Olası çift ödeme: aynı tutar saniyeler içinde tekrar gönderildi",
            )
        auto_lock_id = dedup["lock_id"]

    # Find or create folio. If this fails before the payment becomes durable,
    # free the auto-dedup slot so a legitimate retry is not blocked for the
    # whole window.
    try:
        folio = target_folio
        if not folio:
            from core.utils import generate_folio_number

            folio_id = str(uuid.uuid4())
            folio = {
                "id": folio_id,
                "tenant_id": tid,
                "booking_id": booking_id,
                "folio_number": await generate_folio_number(tid),
                "folio_type": "guest",
                "status": "open",
                "guest_id": booking.get("guest_id"),
                "balance": 0.0,
                "created_at": datetime.now(UTC).isoformat(),
            }
            await db.folios.insert_one({**folio})
    except Exception:
        if auto_lock_id:
            await release_idempotency(db, lock_id=auto_lock_id)
        raise

    payment = {
        "id": str(uuid.uuid4()),
        "tenant_id": tid,
        "folio_id": folio["id"],
        "booking_id": booking_id,
        "amount": data.amount,
        "currency": currency,
        "received_currency": str(data.received_currency or currency).upper(),
        "received_amount": float(data.received_amount if data.received_amount is not None else data.amount),
        "exchange_rate": float(data.exchange_rate if data.exchange_rate is not None else 1),
        "received_to_try_rate": data.received_to_try_rate,
        "method": data.method,
        "payment_type": data.payment_type,
        "status": "paid",
        "reference": ref_key or None,
        "notes": data.notes,
        "processed_by": current_user.name,
        "processed_at": datetime.now(UTC).isoformat(),
        "voided": False,
    }
    await stamp_open_business_date(db, tid, payment)
    stamp_reporting_values(payment)
    cash_snapshot = cashier_values(payment)

    # The reservation detail dialog is one of the main front-desk payment
    # entry points.  Keep it on the same cashier contract as the dedicated
    # folio endpoint: cash may not be posted without an open shift and every
    # durable payment must have exactly one shift transaction.
    from domains.pms.cashier_service import ensure_active_shift, record_cash_transaction

    method_str = str(data.method or "").lower()
    await ensure_active_shift(tid, method_str)
    try:
        await db.payments.insert_one({**payment})
    except Exception as exc:
        from pymongo.errors import DuplicateKeyError

        if isinstance(exc, DuplicateKeyError) and ref_key:
            existing = await db.payments.find_one(
                {"tenant_id": tid, "booking_id": booking_id, "reference": ref_key, "voided": False},
                {"_id": 0},
            )
            if existing:
                if not _same_payment_record(existing, data):
                    raise HTTPException(409, "Duplicate payment reference with different payload") from exc
                await _refresh_cached_folio_balance(tid, existing["folio_id"])
                return {"success": True, "payment": existing, "idempotent": True}
            raise HTTPException(status_code=409, detail="Duplicate payment reference") from exc
        # Payment never became durable -> free the auto-dedup slot for a retry.
        if auto_lock_id:
            await release_idempotency(db, lock_id=auto_lock_id)
        raise

    is_cash = method_str == "cash"
    actor_email = getattr(current_user, "email", None) or getattr(current_user, "id", None)
    try:
        await record_cash_transaction(
            tenant_id=tid,
            **cash_snapshot,
            method=method_str,
            direction="in",
            description=f"Rezervasyon ödemesi - {booking.get('reservation_number') or booking_id[:8]}",
            txn_type="folio_payment",
            ref_type="payment",
            ref_id=payment["id"],
            created_by=actor_email,
            created_by_name=getattr(current_user, "name", None) or actor_email,
            idempotency_key=f"payment:{payment['id']}",
            require_open_shift=is_cash,
        )
    except HTTPException as exc:
        if is_cash and exc.status_code == 409:
            # The shift can close in the small interval between the pre-check
            # and the atomic append.  Do not leave an orphan payment behind.
            await db.payments.delete_one({"id": payment["id"], "tenant_id": tid})
            if auto_lock_id:
                await release_idempotency(db, lock_id=auto_lock_id)
        raise

    # Update booking paid_amount
    await _add_booking_paid_amount(tid, booking_id, data.amount)
    await _refresh_cached_folio_balance(tid, folio["id"])

    await _log_activity(
        tid,
        booking_id,
        "payment_recorded",
        current_user.name,
        {
            "amount": data.amount,
            "currency": currency,
            "method": data.method,
            "payment_type": data.payment_type,
            "payment_id": payment['id'],
            "folio_id": folio['id'],
            "actor_id": current_user.id,
            "received_currency": payment['received_currency'],
            "received_amount": payment['received_amount'],
            "exchange_rate": payment['exchange_rate'],
            "reason": data.notes,
        },
    )

    # Acente webhook: rezervasyon güncellendi (ödeme alındı → bakiye değişti)
    from routers.webhook_retry_service import schedule_emit_reservation_updated

    schedule_emit_reservation_updated(
        tid,
        booking_id,
        "payment_added",
        {"payment_id": payment["id"], "amount": data.amount, "currency": currency, "method": data.method, "payment_type": data.payment_type},
    )

    payment.pop("_id", None)
    return {"success": True, "payment": payment}


@router.post("/reservations/{booking_id}/complete-pending-room-charge")
async def complete_pending_room_charge(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
):
    """Repair a historical folio credit caused by a missing final room charge.

    Normal checkout performs this automatically.  The endpoint is deliberately
    limited to an already checked-out reservation so it cannot be used as a
    substitute for nightly posting on an active stay.
    """
    _enforce_perm(current_user, "checkout")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    if booking.get("status") != "checked_out":
        raise HTTPException(status_code=409, detail="Tahakkuk tamamlama yalnızca çıkışı yapılmış rezervasyonlarda kullanılabilir")

    from core.folio_checkout_reconciliation import reconcile_unposted_room_charge

    try:
        result = await reconcile_unposted_room_charge(
            db,
            tenant_id=tid,
            booking=booking,
            posted_by=f"historical_checkout_repair:{current_user.name}",
            allow_closed_folio=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if result["posted"]:
        await _log_activity(
            tid,
            booking_id,
            "pending_room_charge_completed",
            current_user.name,
            {"amount": result["amount"], "charge_id": result["charge_id"]},
        )
    return {"success": True, **result}


@router.get("/cari-transfer-resolution")
async def diagnose_cari_transfer_resolution(
    booking_id: str,
    account_id: str,
    account_name: str | None = None,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),
):
    """Read-only check for the identities required by a cari transfer."""
    _enforce_perm(current_user, "post_payment")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one(
        {"id": booking_id, "tenant_id": tid},
        {"_id": 0, "id": 1},
    )
    account, is_city_ledger, _ = await _find_cari_account(
        tid,
        account_id,
        account_name=account_name,
    )
    return {
        "booking_found": bool(booking),
        "account_found": bool(account),
        "account_collection": "city_ledger_accounts" if account and is_city_ledger else "cari_accounts" if account else None,
        "canonical_account_id": _canonical_cari_account_id(account) if account else None,
        "transfer_id": _cari_transfer_lookup_id(account) if account else None,
        "persisted_id_type": type(account.get("_id")).__name__ if account else None,
    }


@router.post("/reservations/{booking_id}/transfer-to-cari")
async def transfer_to_cari(
    booking_id: str,
    data: CariTransfer,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v97 DW
):
    """Transfer an amount from reservation folio to a cari (account receivable) account."""
    _enforce_perm(current_user, "post_payment")  # Bug CP fix
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(
            status_code=409,
            detail="Cari aktarımı için rezervasyon başlangıçta bulunamadı",
        )

    outstanding_balance = await _reservation_outstanding_balance(tid, booking)
    if outstanding_balance <= 0:
        raise HTTPException(status_code=409, detail="Cariye aktarılacak açık bakiye bulunmuyor")
    if data.amount - outstanding_balance > 0.005:
        raise HTTPException(status_code=409, detail="Cari aktarım tutarı açık bakiyeyi aşamaz")

    cari, resolved_is_city_ledger, resolved_cari_filter = await _find_cari_account(
        tid,
        data.cari_account_id,
        account_name=data.cari_account_name,
    )
    if not cari:
        raise HTTPException(
            status_code=409,
            detail="Cari aktarımı için seçilen cari başlangıçta çözümlenemedi",
        )

    from modules.pms_core.folio_selection import select_booking_folio

    folio = await select_booking_folio(db, tid, booking_id, data.folio_id)
    if folio and folio.get("cari_account_id") and folio["cari_account_id"] != _canonical_cari_account_id(cari):
        raise HTTPException(409, "Seçilen folyo başka bir cari hesaba bağlı")
    prepared_folio_number = None
    if not folio:
        from core.utils import generate_folio_number

        prepared_folio_number = await generate_folio_number(tid)

    dedup = await claim_short_window_dedup(
        db,
        tenant_id=tid,
        scope=f"cari_transfer:booking:{booking_id}",
        fingerprint=f"{round(float(data.amount), 2)}|{data.cari_account_id}|{(folio or {}).get('id', '')}",
    )
    if dedup["status"] == "duplicate":
        raise HTTPException(
            status_code=409,
            detail="Olası çift cari aktarımı: aynı işlem saniyeler içinde tekrar gönderildi",
        )
    dedup_lock_id = dedup["lock_id"]

    now = datetime.now(UTC).isoformat()
    transaction_id = str(uuid.uuid4())
    payment_id = str(uuid.uuid4())
    commit_stage = {"name": "transaction başlangıcı"}

    async def _commit(session):
        commit_stage["name"] = "rezervasyon yeniden okuma"
        current_booking = await db.bookings.find_one(
            {"id": booking_id, "tenant_id": tid},
            {"_id": 0},
            session=session,
        )
        if not current_booking:
            raise HTTPException(
                status_code=409,
                detail="Cari aktarım transaction'ında rezervasyon yeniden okunamadı",
            )

        commit_stage["name"] = "cari hesabı yeniden okuma"
        current_is_city_ledger = resolved_is_city_ledger
        current_cari_filter = resolved_cari_filter
        current_cari_collection = db.city_ledger_accounts if current_is_city_ledger else db.cari_accounts
        current_cari = await current_cari_collection.find_one(
            current_cari_filter,
            session=session,
        )
        if not current_cari:
            raise HTTPException(
                status_code=409,
                detail="Cari aktarım transaction'ında çözümlenen cari yeniden okunamadı",
            )
        canonical_account_id = _canonical_cari_account_id(current_cari)

        from modules.pms_core.enterprise_billing import assert_direct_bill_capacity

        assert_direct_bill_capacity(current_cari, current_booking.get("currency") or "TRY", data.amount,
                                    current_cari.get("current_balance", 0) if current_is_city_ledger else _cari_balance(current_cari))

        commit_stage["name"] = "açık bakiye doğrulama"
        current_outstanding = await _reservation_outstanding_balance(
            tid,
            current_booking,
            session=session,
        )
        if current_outstanding <= 0:
            raise HTTPException(status_code=409, detail="Cariye aktarılacak açık bakiye bulunmuyor")
        if data.amount - current_outstanding > 0.005:
            raise HTTPException(status_code=409, detail="Cari aktarım tutarı açık bakiyeyi aşamaz")

        commit_stage["name"] = "folyo hazırlama"
        current_folio = await select_booking_folio(db, tid, booking_id, (folio or {}).get("id"), session=session)
        if current_folio and current_folio.get("cari_account_id") and current_folio["cari_account_id"] != canonical_account_id:
            raise HTTPException(409, "Seçilen folyo başka bir cari hesaba bağlı")
        if data.folio_id and current_folio:
            from modules.pms_core.folio_selection import ensure_folio_transfer_amount

            await ensure_folio_transfer_amount(db, tid, current_folio, data.amount, str(current_booking.get("currency") or "TRY"), session=session)
        if not current_folio:
            current_folio = {
                "id": str(uuid.uuid4()),
                "tenant_id": tid,
                "booking_id": booking_id,
                "folio_number": prepared_folio_number,
                "folio_type": "guest",
                "status": "open",
                "guest_id": current_booking.get("guest_id"),
                "balance": 0.0,
                "created_at": now,
            }
            await db.folios.insert_one({**current_folio}, session=session)

        commit_stage["name"] = "cari hareketi oluşturma"
        transaction = {
            "id": transaction_id,
            "tenant_id": tid,
            "booking_id": booking_id,
            "transaction_type": "charge",
            "amount": data.amount,
            "description": data.description or f"Rezervasyon {booking_id} - Cariye aktarım",
            "posted_by": current_user.name,
            "created_at": now,
            "currency": str(current_booking.get("currency") or "TRY").upper(),
        }
        transaction_day = await stamp_open_business_date(db, tid, transaction)
        try:
            terms = int(current_cari.get("payment_terms_days", 30))
            if not 0 <= terms <= 3650:
                raise ValueError
            transaction["due_date"] = (date.fromisoformat(transaction_day) + timedelta(days=terms)).isoformat()
        except (ValueError, TypeError):
            raise HTTPException(409, "Cari hesap vadesi/iş günü doğrulanamadı") from None
        if current_is_city_ledger:
            transaction["account_id"] = canonical_account_id
            transaction["transaction_date"] = now
            await db.city_ledger_transactions.insert_one({**transaction}, session=session)
        else:
            transaction["cari_account_id"] = canonical_account_id
            await db.cari_transactions.insert_one({**transaction}, session=session)

        commit_stage["name"] = "folyo ödemesi oluşturma"
        payment = {
            "id": payment_id,
            "tenant_id": tid,
            "folio_id": current_folio["id"],
            "booking_id": booking_id,
            "amount": data.amount,
            "method": "city_ledger",
            "payment_type": "city_ledger_transfer",
            "currency": str(current_booking.get("currency") or "TRY").upper(),
            "status": "paid",
            "reference": f"cari-transfer:{transaction_id}",
            "cari_account_id": canonical_account_id,
            "notes": data.description,
            "processed_by": current_user.name,
            "processed_at": now,
            "voided": False,
        }
        await stamp_open_business_date(db, tid, payment)
        await db.payments.insert_one({**payment}, session=session)

        commit_stage["name"] = "cari bakiyesi güncelleme"
        if current_is_city_ledger:
            new_cari_balance = float(current_cari.get("current_balance", 0.0) or 0) + data.amount
            await db.city_ledger_accounts.update_one(
                current_cari_filter,
                {"$set": {"current_balance": new_cari_balance}},
                session=session,
            )
        else:
            new_cari_balance = _cari_balance(current_cari) + data.amount
            await db.cari_accounts.update_one(
                current_cari_filter,
                {
                    "$set": {
                        "balance": new_cari_balance,
                        "current_balance": new_cari_balance,
                    }
                },
                session=session,
            )

        commit_stage["name"] = "rezervasyon ödenen tutarı güncelleme"
        new_paid = float(current_booking.get("paid_amount", 0) or 0) + data.amount
        await db.bookings.update_one(
            {"id": booking_id, "tenant_id": tid},
            {"$set": {"paid_amount": round(new_paid, 2)}},
            session=session,
        )

        transaction.pop("_id", None)
        payment.pop("_id", None)
        return {
            "success": True,
            "transaction": transaction,
            "payment": payment,
            "folio_id": current_folio["id"],
            "cari_account_id": canonical_account_id,
            "cari_name": _canonical_cari_account_name(current_cari),
            "remaining_balance": round(max(0.0, current_outstanding - data.amount), 2),
        }

    try:
        result = await _run_reservation_financial_transaction(
            tenant_id=tid,
            booking_id=booking_id,
            resources=[("cari_account", _canonical_cari_account_id(cari))],
            callback=_commit,
        )
    except DuplicateKeyError:
        await _release_dedup_safely(dedup_lock_id, operation="transfer_to_cari")
        raise HTTPException(
            status_code=409,
            detail="Cari aktarımı eşzamanlı veya tekrarlanan işlem nedeniyle tamamlanamadı",
        ) from None
    except HTTPException:
        await _release_dedup_safely(dedup_lock_id, operation="transfer_to_cari")
        raise
    except Exception:
        await _release_dedup_safely(dedup_lock_id, operation="transfer_to_cari")
        logger.exception(
            "cari transfer transaction failed",
            extra={"stage": commit_stage["name"]},
        )
        raise HTTPException(
            status_code=409,
            detail=f"Cari aktarımı {commit_stage['name']} aşamasında tamamlanamadı",
        ) from None

    await _run_post_commit_hook(
        lambda: _refresh_cached_folio_balance(tid, result["folio_id"]),
        operation="transfer_to_cari_cache",
    )

    await _run_post_commit_hook(
        lambda: _log_activity(
            tid,
            booking_id,
            "transferred_to_cari",
            current_user.name,
            {
                "amount": data.amount,
                "cari_account": result["cari_name"],
                "cari_account_id": result["cari_account_id"],
            },
        ),
        operation="transfer_to_cari_activity",
    )

    result.pop("folio_id", None)
    result.pop("cari_name", None)
    return result


@router.post("/reservations/{booking_id}/record-agency-payment")
async def record_agency_payment(
    booking_id: str,
    data: AgencyPaymentRecord,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v97 DW
):
    """Record a payment made by an agency."""
    _enforce_perm(current_user, "post_payment")  # Bug CP fix
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")

    pricing_mismatches = await _posted_room_charge_rate_mismatches(tid, booking_id)
    if pricing_mismatches:
        raise HTTPException(
            status_code=409,
            detail="Oda tahakkuku ile günlük fiyat uyuşmuyor; finansal mutabakat tamamlanmadan ödeme alınamaz",
        )

    folio = await db.folios.find_one({"booking_id": booking_id, "tenant_id": tid, "status": "open"}, {"_id": 0})
    if not folio:
        from core.utils import generate_folio_number

        folio_id = str(uuid.uuid4())
        folio = {
            "id": folio_id,
            "tenant_id": tid,
            "booking_id": booking_id,
            "folio_number": await generate_folio_number(tid),
            "folio_type": "agency",
            "status": "open",
            "guest_id": booking.get("guest_id"),
            "balance": 0.0,
            "created_at": datetime.now(UTC).isoformat(),
        }
        await db.folios.insert_one({**folio})

    payment = {
        "id": str(uuid.uuid4()),
        "tenant_id": tid,
        "folio_id": folio["id"],
        "booking_id": booking_id,
        "amount": data.amount,
        "method": "agency",
        "payment_type": "agency_payment",
        "status": "paid",
        "reference": data.reference,
        "notes": data.notes,
        "agency_name": data.agency_name or booking.get("source_channel", ""),
        "processed_by": current_user.name,
        "processed_at": datetime.now(UTC).isoformat(),
        "voided": False,
    }
    await stamp_open_business_date(db, tid, payment)
    await db.payments.insert_one({**payment})

    await _add_booking_paid_amount(tid, booking_id, data.amount)
    await _refresh_cached_folio_balance(tid, folio["id"])

    await _log_activity(
        tid,
        booking_id,
        "agency_payment_recorded",
        current_user.name,
        {
            "amount": data.amount,
            "agency_name": data.agency_name,
        },
    )

    payment.pop("_id", None)
    return {"success": True, "payment": payment}


@router.post("/reservations/{booking_id}/split-charge")
async def split_charge(
    booking_id: str,
    data: ChargeSplit,
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_charge")),  # v97 DW
):
    """Transfer a service item atomically; never duplicate taxable revenue."""
    _enforce_perm(current_user, "split_folio")  # Bug CP fix
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    from core.booking_atomicity import is_replica_set_unavailable
    from modules.pms_core.service_charge_split import split_service_charge

    key = str(data.request_id or request.headers.get("Idempotency-Key") or "").strip()
    if not key:
        raise HTTPException(422, "Güvenli aktarım için işlem anahtarı gerekli; ekranı yenileyin")
    operation_id = uuid.uuid5(uuid.NAMESPACE_URL, f"service-split:{tid}:{booking_id}:{key}")
    target_id = data.target_booking_id
    if data.target_folio_id:
        target = await db.folios.find_one({"tenant_id": tid, "id": data.target_folio_id}, {"_id": 0, "booking_id": 1})
        if not target:
            raise HTTPException(404, "Hedef folyo bulunamadı")
        if target_id and target_id != target.get("booking_id"):
            raise HTTPException(422, "Hedef folyo ve rezervasyon uyuşmuyor")
        target_id = target.get("booking_id")
    if not target_id:
        raise HTTPException(422, "Hedef rezervasyon veya folyo gerekli")
    folios = await db.folios.find({"tenant_id": tid, "booking_id": {"$in": [booking_id, target_id]}}, {"_id": 0, "id": 1}).to_list(None)

    async def commit(session):
        return await split_service_charge(db, tid, current_user.name, booking_id, data, operation_id, session=session, actor_id=current_user.id)

    try:
        result = await _run_reservation_financial_transaction(tenant_id=tid, booking_id=booking_id,
            resources=[("booking", target_id), *[("folio", f["id"]) for f in sorted(folios, key=lambda f: f["id"])]], callback=commit)
    except Exception as exc:
        if is_replica_set_unavailable(exc):
            raise HTTPException(503, "Masraf aktarımı için transaction desteği gerekli") from exc
        raise
    invalidate_financial_report_caches(tid)
    async def refresh_transferred_booking_states():
        from core.booking_payment_state import refresh_booking_payment_state

        for affected in sorted({booking_id, target_id}):
            await refresh_booking_payment_state(db, tid, affected)

    await _run_post_commit_hook(refresh_transferred_booking_states, operation="service_charge_split_state")
    if not result.get("replayed"):
        async def record_split_activity():
            await _log_activity(tid, booking_id, "charge_split", current_user.name,
                {"charge_id": data.charge_id, "split_amount": data.split_amount,
                 "target_booking_id": target_id, "reason": data.reason, "actor_id": current_user.id,
                 "source_booking_id": booking_id, "currency": result['new_charge'].get('currency'),
                 "target_folio_id": result['new_charge'].get('folio_id')})

        await _run_post_commit_hook(record_split_activity, operation="service_charge_split_activity")
    return result


@router.post("/reservations/{booking_id}/ensure-folio")
async def ensure_folio(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_charge")),  # v97 DW
):
    """Idempotently ensure an OPEN guest folio exists for the reservation.

    Folyo Böl akışı için: bir rezervasyonda masraf (örn. restoran) bulunsa bile
    folio belgesi yalnızca ödeme/bölme anında tembel oluşturulduğu için
    `db.folios` boş kalabilir. Bu uç nokta, aynı record-payment / split-charge
    yollarındaki "find or create folio" desenini izleyerek:
      - Zaten AÇIK bir folio varsa onu olduğu gibi döndürür (mutasyon yok).
      - Aksi halde yeni bir açık misafir folyosu oluşturur ve YALNIZCA bu
        booking kapsamındaki orphan masrafları (folio_id boş veya bu booking'e
        ait hiçbir folioya işaret etmeyen) yeni folioya bağlar (orphan backfill).
    Geniş/pilot mutasyon yapılmaz; yalnızca ilgili booking'in masrafları işlenir.

    Kapsam kararı (Task #425): `extra_charges` (booking kapsamlı, folio_id'siz
    ekstra masraflar) burada KASITLI olarak migrate EDİLMEZ. Bunlar
    `calculate_folio_balance`'a dâhil değildir; ensure-folio'da topluca
    folio_charges'a çevirmek, split yapılmasa bile her booking için folio
    bakiyesi semantiğini değiştirirdi. Bunun yerine ekstra masraflar split
    motoru tarafından talep üzerine (yalnızca seçilenler) hedef folioya
    normalize edilip taşınır (bkz. FolioHardeningService.split_folio).
    """
    _enforce_perm(current_user, "split_folio")  # Bug CP fix
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")

    # Zaten açık folio varsa onu döndür — yeni oluşturma / mutasyon yok.
    existing = await db.folios.find_one({"booking_id": booking_id, "tenant_id": tid, "status": "open"}, {"_id": 0})
    if existing:
        return {"success": True, "folio": existing, "created": False, "bound_charges": 0}

    # Bu booking'e ait TÜM folio id'lerini topla (örn. kapanmış folyolar) ki
    # kapalı bir folyoya bağlı masrafları yanlışlıkla yeniden bağlamayalım.
    existing_folio_ids: set[str] = set()
    async for f in db.folios.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0, "id": 1}):
        if f.get("id"):
            existing_folio_ids.add(f["id"])

    # Yeni açık misafir folyosu oluştur.
    from core.utils import generate_folio_number

    folio_id = str(uuid.uuid4())
    folio = {
        "id": folio_id,
        "tenant_id": tid,
        "booking_id": booking_id,
        "folio_number": await generate_folio_number(tid),
        "folio_type": "guest",
        "status": "open",
        "guest_id": booking.get("guest_id"),
        "balance": 0.0,
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.folios.insert_one({**folio})

    # Orphan backfill — yalnızca bu booking kapsamında: folio_id boş veya bu
    # booking'e ait mevcut hiçbir folioya işaret etmeyen masrafları bağla.
    bound = 0
    async for c in db.folio_charges.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0, "id": 1, "folio_id": 1}):
        fid = c.get("folio_id")
        if not fid or fid not in existing_folio_ids:
            await db.folio_charges.update_one(
                {"id": c["id"], "tenant_id": tid},
                {"$set": {"folio_id": folio_id}},
            )
            bound += 1

    # Yeni folyonun bakiyesini bağlanan masraflardan yeniden hesapla.
    try:
        from modules.pms_core.folio_hardening_service import FolioHardeningService

        await FolioHardeningService()._recalculate_folio_balance(tid, folio_id)
        refreshed = await db.folios.find_one({"id": folio_id, "tenant_id": tid}, {"_id": 0})
        if refreshed:
            folio = refreshed
    except Exception:
        # Bakiye hesaplaması başarısız olsa bile folio oluştu ve masraflar bağlandı.
        pass

    await _log_activity(
        tid,
        booking_id,
        "folio_ensured",
        current_user.name,
        {
            "folio_id": folio_id,
            "bound_charges": bound,
        },
    )

    folio.pop("_id", None)
    return {"success": True, "folio": folio, "created": True, "bound_charges": bound}


@router.post("/reservations/{booking_id}/add-note")
async def add_reservation_note(
    booking_id: str,
    data: NoteCreate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Add a note to a reservation."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    await ensure_reservation_mutable(db, tid, booking)

    note = {
        "id": str(uuid.uuid4()),
        "tenant_id": tid,
        "booking_id": booking_id,
        "content": data.content,
        "note_type": data.note_type,
        "created_by": current_user.name,
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.reservation_notes.insert_one({**note})

    await _log_activity(
        tid,
        booking_id,
        "note_added",
        current_user.name,
        {
            "note_type": data.note_type,
        },
    )

    note.pop("_id", None)
    return {"success": True, "note": note}


@router.post("/reservations/{booking_id}/room-change")
async def room_change(
    booking_id: str,
    data: RoomChangeRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Change room, calendar locks, fee and audit as one durable operation."""
    _enforce_perm(current_user, "edit_booking")  # Bug CP Round-4
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    await ensure_reservation_mutable(db, tid, booking)
    if len(data.reason.strip()) < 3:
        raise HTTPException(422, "Oda değişikliği gerekçesi en az 3 karakter olmalıdır")
    from core.reservation_room_move import move_reservation_room

    day = (await ensure_business_date_initialized(db, tid))["business_date"]
    result, folio_id = await move_reservation_room(db, tenant_id=tid, booking_id=booking_id,
        data=data, actor=current_user, business_date=day, ensure_folio=_ensure_reservation_folio)
    if folio_id:
        await _run_post_commit_hook(lambda: _refresh_cached_folio_balance(tid, folio_id), operation="room_move_balance")
    invalidate_financial_report_caches(tid)
    move_record = result["move_record"]

    # Acente webhook: rezervasyon güncellendi (oda değişti)
    from routers.webhook_retry_service import schedule_emit_reservation_updated

    schedule_emit_reservation_updated(
        tid,
        booking_id,
        "room_moved",
        {"new_room_id": data.new_room_id, "new_room_number": move_record["to_room_number"], "reason": data.reason},
    )

    return result


@router.post("/reservations/{booking_id}/early-checkin")
async def early_checkin(
    booking_id: str,
    data: EarlyCheckinRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Process early check-in with optional extra charge — atomic transaction."""
    _enforce_perm(current_user, "checkin")  # Bug CP Round-4
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    await ensure_reservation_mutable(db, tid, booking)

    from core.atomic_checkin_checkout import CheckInError, check_in_booking_atomic

    extra_fields = {"early_checkin": True}
    if data.checkin_time:
        extra_fields["checked_in_at"] = data.checkin_time

    try:
        result = await check_in_booking_atomic(
            booking_id=booking_id,
            tenant_id=tid,
            actor_id=current_user.id,
            actor_name=current_user.name,
            extra_fields=extra_fields,
        )
    except CheckInError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Add extra charge if any (outside transaction — non-critical)
    full_comp = booking.get("is_complimentary") and booking.get("complimentary_scope") == "full"
    effective_extra_charge = 0.0 if full_comp else data.extra_charge
    if data.extra_charge > 0:
        charge = {
            "id": str(uuid.uuid4()),
            "tenant_id": tid,
            "booking_id": booking_id,
            "charge_name": "Erken Giriş Ücreti",
            "charge_amount": effective_extra_charge,
            "amount": effective_extra_charge,
            "quantity": 1,
            "total": effective_extra_charge,
            "category": "room",
            "is_complimentary": bool(full_comp),
            "complimentary_scope": "full" if full_comp else None,
            "complimentary_original_amount": data.extra_charge if full_comp else None,
            "created_at": datetime.now(UTC).isoformat(),
        }
        await stamp_open_business_date(db, tid, charge)
        from modules.pms_core.automatic_folio_routing import insert_booking_extra

        charge = await insert_booking_extra(db, tid, charge)
        invalidate_financial_report_caches(tid)

    await _log_activity(
        tid,
        booking_id,
        "early_checkin",
        current_user.name,
        {
            "checkin_time": data.checkin_time or result.get("checked_in_at"),
            "extra_charge": effective_extra_charge,
            "complimentary_original_amount": data.extra_charge if full_comp else None,
        },
    )

    # Acente webhook: rezervasyon güncellendi (erken check-in yapıldı)
    from routers.webhook_retry_service import schedule_emit_reservation_updated

    schedule_emit_reservation_updated(
        tid,
        booking_id,
        "checked_in",
        {"early_checkin": True, "checkin_time": data.checkin_time or result.get("checked_in_at"), "extra_charge": effective_extra_charge},
    )

    return {"success": True, "message": "Erken giriş yapıldı"}


@router.post("/reservations/{booking_id}/late-checkout")
async def late_checkout(
    booking_id: str,
    data: LateCheckoutRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Process late check-out with optional extra charge."""
    _enforce_perm(current_user, "checkout")  # Bug CP Round-4
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    if str(booking.get("status") or "").lower() != "checked_in":
        raise HTTPException(status_code=409, detail="Geç çıkış yalnız içerideki rezervasyona uygulanabilir")
    await ensure_reservation_mutable(db, tid, booking)

    updates = {"late_checkout": True}
    if data.checkout_time:
        updates["check_out_time"] = data.checkout_time

    await db.bookings.update_one({"id": booking_id, "tenant_id": tid}, {"$set": updates})

    full_comp = booking.get("is_complimentary") and booking.get("complimentary_scope") == "full"
    effective_extra_charge = 0.0 if full_comp else data.extra_charge
    if data.extra_charge > 0:
        charge = {
            "id": str(uuid.uuid4()),
            "tenant_id": tid,
            "booking_id": booking_id,
            "charge_name": "Geç Çıkış Ücreti",
            "charge_amount": effective_extra_charge,
            "amount": effective_extra_charge,
            "quantity": 1,
            "total": effective_extra_charge,
            "category": "room",
            "is_complimentary": bool(full_comp),
            "complimentary_scope": "full" if full_comp else None,
            "complimentary_original_amount": data.extra_charge if full_comp else None,
            "created_at": datetime.now(UTC).isoformat(),
        }
        await stamp_open_business_date(db, tid, charge)
        from modules.pms_core.automatic_folio_routing import insert_booking_extra

        charge = await insert_booking_extra(db, tid, charge)
        invalidate_financial_report_caches(tid)

    await _log_activity(
        tid,
        booking_id,
        "late_checkout",
        current_user.name,
        {
            "checkout_time": data.checkout_time,
            "extra_charge": effective_extra_charge,
            "complimentary_original_amount": data.extra_charge if full_comp else None,
        },
    )

    # Acente webhook: rezervasyon güncellendi (geç çıkış kaydedildi)
    from routers.webhook_retry_service import schedule_emit_reservation_updated

    schedule_emit_reservation_updated(
        tid,
        booking_id,
        "late_checkout_approved",
        {"checkout_time": data.checkout_time, "extra_charge": effective_extra_charge},
    )

    return {"success": True, "message": "Geç çıkış kaydedildi"}


@router.post("/reservations/{booking_id}/mark-noshow")
async def mark_noshow(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Mark a reservation as no-show."""
    _enforce_perm(current_user, "edit_booking")  # Bug CP Round-4
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    if str(booking.get("status") or "").lower() not in {"pending", "confirmed", "guaranteed"}:
        raise HTTPException(status_code=409, detail="Bu rezervasyon mevcut durumunda no-show yapılamaz")

    await db.bookings.update_one(
        {"id": booking_id, "tenant_id": tid},
        {"$set": {"status": "no_show", "no_show_at": datetime.now(UTC).isoformat()}},
    )

    # Release the physical room only when this reservation still owns it.
    # Historical corrections must never clear a room that has since been
    # assigned to another in-house guest.
    if booking.get("room_id"):
        await db.rooms.update_one(
            {
                "id": booking["room_id"],
                "tenant_id": tid,
                "current_booking_id": booking_id,
            },
            {"$set": {"status": "available", "current_booking_id": None}},
        )

    # Keep durable room-night availability aligned with this state transition.
    from core.atomic_booking import release_booking_nights

    try:
        await release_booking_nights(tid, booking_id, reason="no_show")
    except Exception as exc:
        # The status write is already durable; make the transition retry-safe
        # and surface the stale inventory lock to operations instead of asking
        # the caller to retry a no-longer-eligible no-show action.
        logger.exception("No-show room-night release failed booking=%s: %s", booking_id, exc)

    await _log_activity(tid, booking_id, "marked_noshow", current_user.name, {})

    return {"success": True, "message": "No-show olarak işaretlendi"}


@router.put("/reservations/{booking_id}/vip-status")
async def update_vip_status(
    booking_id: str,
    vip: bool = True,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Toggle VIP status for the guest of a reservation."""
    _enforce_perm(current_user, "edit_booking")  # Bug CP Round-4
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    await ensure_reservation_mutable(db, tid, booking)

    if booking.get("guest_id"):
        await db.guests.update_one(
            {"id": booking["guest_id"], "tenant_id": tid},
            {"$set": {"vip_status": vip}},
        )

    await _log_activity(tid, booking_id, "vip_status_changed", current_user.name, {"vip": vip})

    return {"success": True, "vip_status": vip}


@router.post("/reservations/{booking_id}/record-deposit")
async def record_deposit(
    booking_id: str,
    data: DepositRecord,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),
):
    """Record a folio prepayment atomically; replay uses the original identity."""
    _enforce_perm(current_user, "post_payment")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id
    key, digest = _deposit_intent(data, tid, booking_id, "receive")
    prior = await _replay_deposit(db, tid, key, digest)
    if prior:
        await _run_post_commit_hook(lambda: _refresh_deposit_reports(tid), operation="deposit_replay_reports")
        await _run_post_commit_hook(lambda: _refresh_cached_folio_balance(tid, prior["payment"]["folio_id"]), operation="deposit_replay_balance")
        return prior

    async def commit(session):
        prior = await _replay_deposit(db, tid, key, digest, session=session)
        if prior:
            return prior
        booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0}, session=session)
        if not booking:
            raise HTTPException(404, "Rezervasyon bulunamadı")
        if booking.get("status") in {"checked_out", "cancelled", "canceled", "no_show", "noshow"}:
            raise HTTPException(409, "Tamamlanmış veya iptal edilmiş rezervasyona depozito alınamaz")
        from modules.pms_core.enterprise_billing import require_cent_currency
        from modules.pms_core.folio_selection import select_booking_folio

        folio = await select_booking_folio(db, tid, booking_id, data.folio_id, session=session)
        if not folio:
            folio = await _ensure_reservation_folio(tid, booking, session=session)
        currency = require_cent_currency(booking.get("currency") or folio.get("currency"))
        if folio.get("currency") and require_cent_currency(folio["currency"]) != currency:
            raise HTTPException(409, "Depozito ve folyo para birimleri uyuşmuyor")
        now = datetime.now(UTC).isoformat()
        deposit = {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, key + ":deposit")), "tenant_id": tid,
            "booking_id": booking_id, "folio_id": folio["id"], "amount": data.amount, "currency": currency,
            "method": data.method, "reference": data.reference, "deposit_type": "deposit", "status": "received",
            "recorded_by": current_user.name, "created_at": now, "request_id": str(data.request_id),
            "execution": "external_record_only"}
        payment = {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, key + ":payment")), "tenant_id": tid,
            "folio_id": folio["id"], "booking_id": booking_id, "deposit_id": deposit["id"],
            "amount": data.amount, "currency": currency, "method": data.method, "payment_type": "deposit",
            "status": "paid", "reference": data.reference, "processed_by": current_user.name,
            "processed_at": now, "voided": False, "request_id": str(data.request_id)}
        await stamp_open_business_date(db, tid, payment)
        payment["received_to_try_rate"] = data.received_to_try_rate
        cash_snapshot, _ = _deposit_cashier_snapshot(payment)
        if currency != "TRY" and not (data.reference or "").strip():
            raise HTTPException(422, "Döviz depozitosunun kaynak kur/dekont referansını girin")
        deposit.update(cashier_snapshot_version=1, received_to_try_rate=data.received_to_try_rate,
            reporting_currency="TRY", reporting_amount=payment["reporting_amount"])
        deposit["business_date"] = payment["business_date"]
        await db.deposits.insert_one({**deposit}, session=session)
        await db.payments.insert_one({**payment}, session=session)
        await _append_deposit_cashier(current_user, payment, cash_snapshot, session=session)
        new_paid = round(float(booking.get("paid_amount", 0) or 0) + data.amount, 2)
        await db.bookings.update_one({"id": booking_id, "tenant_id": tid}, {"$set": {"paid_amount": new_paid}}, session=session)
        result = {"success": True, "replayed": False, "deposit": deposit, "payment": payment}
        await _remember_deposit(db, current_user, key, digest, booking_id, "received", result, session=session)
        return result

    try:
        result = await _run_reservation_financial_transaction(tenant_id=tid, booking_id=booking_id, resources=[], callback=commit)
    except Exception as exc:
        from core.booking_atomicity import is_replica_set_unavailable
        if is_replica_set_unavailable(exc):
            raise HTTPException(503, "Depozito için Mongo transaction desteği gerekli") from exc
        raise
    await _run_post_commit_hook(lambda: _refresh_deposit_reports(tid), operation="record_deposit_reports")
    await _run_post_commit_hook(lambda: _refresh_cached_folio_balance(tid, result["payment"]["folio_id"]), operation="record_deposit_balance")
    if not result.get("replayed"):
        await _run_post_commit_hook(lambda: _log_activity(tid, booking_id, "deposit_recorded", current_user.name,
            {"amount": data.amount, "method": data.method, "request_id": str(data.request_id)}), operation="record_deposit_activity")
        async def emit():
            from routers.webhook_retry_service import schedule_emit_reservation_updated
            schedule_emit_reservation_updated(tid, booking_id, "payment_added", {
                "payment_id": result["payment"]["id"], "amount": data.amount, "currency": result["payment"]["currency"],
                "method": data.method, "payment_type": "deposit"})
        await _run_post_commit_hook(emit, operation="record_deposit_webhook")
    return result


@router.post("/reservations/{booking_id}/add-extra-charge")
async def add_extra_charge_detail(
    booking_id: str,
    data: ExtraChargeAdd,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_charge")),  # v97 DW
):
    """Add an extra charge to a reservation."""
    _enforce_perm(current_user, "post_charge")  # Bug CP fix
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    await ensure_reservation_mutable(db, tid, booking)

    if data.vat_rate is None:
        raise HTTPException(422, "Ek ücret için ürün/hizmet KDV oranı zorunludur; boş oranla mali kayıt oluşturulamaz")

    booking_currency = str(booking.get("currency") or "TRY").upper()
    if booking_currency == "TL":
        booking_currency = "TRY"
    input_currency = str(data.input_currency or booking_currency).upper()
    if input_currency == "TL":
        input_currency = "TRY"
    exchange_rate = 1.0 if input_currency == booking_currency else data.exchange_rate
    if exchange_rate is None:
        raise HTTPException(status_code=422, detail="Farklı para birimi için geçerli kur zorunludur")
    input_total = float((Decimal(str(data.amount)) * Decimal(str(data.quantity))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    requested_total = float((Decimal(str(input_total)) * Decimal(str(exchange_rate))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    full_comp = booking.get("is_complimentary") and booking.get("complimentary_scope") == "full"
    total = 0.0 if full_comp else requested_total
    is_complimentary = full_comp or total == 0
    charge = {
        "id": str(uuid.uuid4()),
        "tenant_id": tid,
        "booking_id": booking_id,
        "charge_name": data.description,
        "description": data.description,
        "category": data.category,
        "charge_category": data.category,
        "charge_amount": total,
        "amount": 0.0 if full_comp else round(data.amount * exchange_rate, 2),
        "quantity": data.quantity,
        "total": total,
        "currency": booking_currency,
        "entered_amount": data.amount,
        "entered_total": input_total,
        "entered_currency": input_currency,
        "exchange_rate": exchange_rate,
        "is_complimentary": is_complimentary,
        "complimentary_scope": "full" if full_comp else ("item" if is_complimentary else None),
        "complimentary_original_amount": requested_total if full_comp else None,
        "posted_by": current_user.name,
        "created_at": datetime.now(UTC).isoformat(),
        "voided": False,
    }
    # The entered price is gross. Explicit zero is known tax-free; missing is
    # unknown and must never become an inferred zero in downstream accounting.
    if data.vat_rate is not None:
        gross = Decimal(str(total))
        net = (gross / (1 + Decimal(str(data.vat_rate)) / 100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        vat = gross - net
        charge.update(net_amount=float(net), subtotal=float(net), vat_amount=float(vat), tax_amount=0.0,
            vat_rate=data.vat_rate, tax_inclusive=True, tax_evidence_status="verified",
            tax_breakdown={"vat": float(vat)},
            tax_snapshot={"version": 1, "inclusive": True, "status": "verified", "currency": booking_currency,
                "gross": total, "net": float(net), "vat": float(vat), "basis": "manual_entry"})
    else:
        charge.update(net_amount=None, vat_amount=None, tax_amount=None, tax_evidence_status="missing")
    if full_comp:
        original_gross = Decimal(str(requested_total))
        original_net = (original_gross / (1 + Decimal(str(data.vat_rate)) / 100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        charge["complimentary_original_tax_snapshot"] = {
            "net_amount": float(original_net), "vat_amount": float(original_gross - original_net), "tax_amount": 0.0,
            "basis": "explicit_manual_vat_rate", "vat_rate": data.vat_rate, "currency": booking_currency,
        }
    # Report and cashier date filters are based on the hotel's open business
    # date, not the server's UTC calendar day.  Without this stamp a charge
    # posted after midnight (before night audit) disappears into the next
    # day's reports.
    await stamp_open_business_date(db, tid, charge)
    if data.service_date:
        charge["service_date"] = data.service_date.isoformat()
        charge["service_time"] = data.service_time
        charge["service_timing_source"] = "manual_entry"
    from modules.pms_core.automatic_folio_routing import insert_booking_extra

    charge = await insert_booking_extra(db, tid, charge)

    invalidate_financial_report_caches(tid)

    await _log_activity(
        tid,
        booking_id,
        "extra_charge_added",
        current_user.name,
        {
            "description": data.description,
            "amount": total,
            "category": data.category,
            "is_complimentary": is_complimentary,
            "service_date": charge.get("service_date"),
            "service_time": charge.get("service_time"),
        },
    )

    # Acente webhook: rezervasyon güncellendi (ek charge → toplam değişti)
    from routers.webhook_retry_service import schedule_emit_reservation_updated

    schedule_emit_reservation_updated(
        tid,
        booking_id,
        "charge_added",
        {"charge_id": charge["id"], "amount": total, "category": data.category, "description": data.description},
    )

    charge.pop("_id", None)
    return {"success": True, "charge": charge}


@router.post("/reservations/{booking_id}/extra-charges/{charge_id}/void")
async def void_reservation_extra_charge(
    booking_id: str,
    charge_id: str,
    data: ExtraChargeVoid,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("void_charge")),
):
    """Auditably cancel a mistaken booking-scoped extra charge."""
    _enforce_perm(current_user, "void_charge")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id
    charge = await db.extra_charges.find_one(
        {"id": charge_id, "booking_id": booking_id, "tenant_id": tid, "voided": {"$ne": True}},
        {"_id": 0},
    )
    if not charge:
        raise HTTPException(status_code=404, detail="Ek ücret bulunamadı veya daha önce iptal edildi")

    now = datetime.now(UTC).isoformat()
    await db.extra_charges.update_one(
        {"id": charge_id, "booking_id": booking_id, "tenant_id": tid, "voided": {"$ne": True}},
        {"$set": {"voided": True, "void_reason": data.reason, "voided_by": current_user.id, "voided_at": now}},
    )
    invalidate_financial_report_caches(tid)

    await _log_activity(
        tid,
        booking_id,
        "extra_charge_voided",
        current_user.name,
        {"charge_id": charge_id, "amount": _extra_charge_total(charge), "reason": data.reason},
    )
    from routers.webhook_retry_service import schedule_emit_reservation_updated

    schedule_emit_reservation_updated(
        tid,
        booking_id,
        "charge_voided",
        {"charge_id": charge_id, "amount": _extra_charge_total(charge), "reason": data.reason},
    )
    try:
        from core.audit import log_audit_event

        await log_audit_event(
            tenant_id=tid,
            user_id=current_user.id,
            action="reservation_extra_charge_voided",
            entity_type="extra_charge",
            entity_id=charge_id,
            details=f"Reservation extra charge voided: {data.reason}",
            before_value={"voided": False, "amount": _extra_charge_total(charge), "currency": charge.get("currency")},
            after_value={"voided": True, "void_reason": data.reason, "voided_by": current_user.id},
            severity="warning",
        )
    except Exception:
        logger.exception("audit log for reservation extra-charge void failed")
    return {"success": True, "voided": True, "charge_id": charge_id}


@router.post("/reservations/{booking_id}/apply-complimentary-plan")
async def apply_reservation_complimentary_plan(
    booking_id: str,
    data: ComplimentaryPlanRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("override_rate")),
):
    """Apply an explicit comp treatment without rewriting closed business days.

    Open nights are changed at the rate-plan level because Night Audit has not
    consumed them yet. Closed nights are immutable; when selected, their
    already-posted room revenue is offset with an auditable folio discount.
    """
    _enforce_perm(current_user, "override_rate")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    await ensure_reservation_mutable(db, tid, booking)

    check_in = _reservation_calendar_date(booking.get("check_in"))
    check_out = _reservation_calendar_date(booking.get("check_out"))
    if check_in is None or check_out is None or check_out <= check_in:
        raise HTTPException(status_code=409, detail="Rezervasyonun geçerli bir konaklama aralığı yok")

    business_state = await ensure_business_date_initialized(db, tid)
    business_date = str(business_state["business_date"])[:10]
    stay_dates = [
        (check_in + timedelta(days=offset)).isoformat()
        for offset in range((check_out - check_in).days)
    ]
    closed_dates = [rate_date for rate_date in stay_dates if rate_date < business_date]
    open_dates = [rate_date for rate_date in stay_dates if rate_date >= business_date]
    if data.mode == "open_nights" and not open_dates:
        raise HTTPException(status_code=409, detail="Comp yapılabilecek açık veya kalan gece bulunmuyor")
    if data.mode == "closed_nights_adjustment" and not closed_dates:
        raise HTTPException(status_code=409, detail="Finansal düzeltme gerektiren kapanmış gece bulunmuyor")

    folios = [
        folio
        async for folio in db.folios.find(
            {"booking_id": booking_id, "tenant_id": tid},
            {"_id": 0},
        )
    ]
    folio_ids = [folio["id"] for folio in folios if folio.get("id")]
    financial_query = _booking_or_folio_scope_query(tid, booking_id, folio_ids)

    existing_rows = [
        row
        async for row in db.daily_rates.find(
            {"booking_id": booking_id, "tenant_id": tid},
            {"_id": 0, "date": 1, "rate": 1},
        )
    ]
    existing_by_date: dict[str, dict] = {}
    for row in existing_rows:
        parsed = _reservation_calendar_date(row.get("date"))
        if parsed is None:
            raise HTTPException(status_code=409, detail="Geçersiz tarihli mevcut günlük fiyat kaydı bulundu; düzeltme gerekir")
        date_key = parsed.isoformat()
        if date_key in existing_by_date:
            raise HTTPException(status_code=409, detail=f"{date_key} için yinelenen günlük fiyat kaydı bulundu; düzeltme gerekir")
        existing_by_date[date_key] = row

    original_total = round(float(booking.get("total_amount", 0) or 0), 2)
    total_cents = _money_cents(original_total)
    per_night_cents, remainder = divmod(total_cents, len(stay_dates))
    rates_by_date: dict[str, float] = {}
    original_daily_rates: list[dict] = []
    for index, rate_date in enumerate(stay_dates):
        fallback = (per_night_cents + (1 if index < remainder else 0)) / 100
        rate = round(float(existing_by_date.get(rate_date, {}).get("rate", fallback) or 0), 2)
        rates_by_date[rate_date] = rate
        original_daily_rates.append({"date": rate_date, "rate": rate})

    room_charges = [
        charge
        async for charge in db.folio_charges.find(
            {
                "tenant_id": tid,
                "voided": {"$ne": True},
                "$and": [
                    {"$or": financial_query["$or"]},
                    {"$or": [{"charge_category": "room"}, {"charge_type": "room_charge"}]},
                ],
            },
            {"_id": 0},
        )
    ]
    # Ownership scope and category alternatives live in separate $and arms so
    # one $or can never overwrite the other in a Python dictionary.
    correction_dates = closed_dates if data.mode in {"entire_stay", "closed_nights_adjustment"} else []
    correction_date_set = set(correction_dates)
    correction_charges = []
    for charge in room_charges:
        charge_date = _reservation_calendar_date(
            charge.get("business_date") or charge.get("night_audit_date") or charge.get("date")
        )
        if charge_date and charge_date.isoformat() in correction_date_set:
            correction_charges.append(charge)
    correction_amount = round(
        sum(max(0.0, float(charge.get("total", charge.get("amount", 0)) or 0)) for charge in correction_charges),
        2,
    )
    if data.mode == "closed_nights_adjustment" and correction_amount <= 0:
        raise HTTPException(
            status_code=409,
            detail="Kapanmış gecelere ait aktif oda tahakkuku bulunamadı; otomatik finansal düzeltme oluşturulamaz",
        )

    if correction_amount > 0:
        invoice_query = {
            "tenant_id": tid,
            "status": {"$nin": ["draft", "cancelled", "voided"]},
            "$or": [{"booking_id": booking_id}],
        }
        if folio_ids:
            invoice_query["$or"].append({"folio_id": {"$in": folio_ids}})
        if await db.invoices.find_one(invoice_query, {"_id": 0, "id": 1}):
            raise HTTPException(
                status_code=409,
                detail="Kapanmış geceler faturalanmış; folyo indirimi yerine fatura iade/düzeltme belgesi oluşturulmalıdır",
            )

    zero_dates = set(open_dates if data.mode in {"entire_stay", "open_nights"} else [])
    resulting_rates = {
        rate_date: (0.0 if rate_date in zero_dates else rate)
        for rate_date, rate in rates_by_date.items()
    }
    new_total = 0.0 if data.mode == "entire_stay" else round(sum(resulting_rates.values()), 2)
    now = datetime.now(UTC).isoformat()
    adjustment_reference = None
    adjustment_created = False
    affected_folio_id = None
    existing_adjustment = None
    if correction_amount > 0:
        adjustment_reference = "COMP-" + uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"{tid}:{booking_id}:{','.join(correction_dates)}",
        ).hex
        existing_adjustment = await db.payments.find_one(
            {
                "tenant_id": tid,
                "booking_id": booking_id,
                "reference": adjustment_reference,
                "voided": False,
            },
            {"_id": 0},
        )
        if existing_adjustment and (
            existing_adjustment.get("method") != "discount"
            or existing_adjustment.get("payment_type") != "comp_adjustment"
            or _money_cents(existing_adjustment.get("amount")) != _money_cents(correction_amount)
        ):
            raise HTTPException(
                status_code=409,
                detail="Aynı geceler için farklı tutarlı bir Comp düzeltmesi zaten mevcut; finans ekibiyle mutabakat gerekir",
            )

    async with await db.client.start_session() as session:
        async with session.start_transaction():
            for rate_date in zero_dates:
                existing = existing_by_date.get(rate_date, {})
                try:
                    await db.daily_rates.update_one(
                        {
                            "booking_id": booking_id,
                            "tenant_id": tid,
                            "date": existing.get("date", rate_date),
                        },
                        {
                            "$set": {
                                "date": rate_date,
                                "rate": 0.0,
                                "daily_rate_key": f"{booking_id}:{rate_date}",
                                "is_complimentary": True,
                                "complimentary_reason": data.reason.strip(),
                                "updated_by": current_user.name,
                                "updated_at": now,
                            }
                        },
                        upsert=True,
                        session=session,
                    )
                except DuplicateKeyError as exc:
                    raise HTTPException(
                        status_code=409,
                        detail=f"{rate_date} için eşzamanlı Comp işlemi tespit edildi; ekranı yenileyip tekrar deneyin",
                    ) from exc

            if correction_amount > 0:
                open_folio = next((folio for folio in folios if folio.get("status") == "open"), None)
                folio = open_folio or (folios[0] if folios else None)
                if folio is None:
                    folio = await _ensure_reservation_folio(tid, booking, session=session)
                affected_folio_id = folio["id"]
                payment = {
                    "id": str(uuid.uuid4()),
                    "tenant_id": tid,
                    "folio_id": affected_folio_id,
                    "booking_id": booking_id,
                    "amount": correction_amount,
                    "currency": str(booking.get("currency") or folio.get("currency") or "TRY").upper(),
                    "received_currency": str(booking.get("currency") or folio.get("currency") or "TRY").upper(),
                    "received_amount": correction_amount,
                    "exchange_rate": 1.0,
                    "method": "discount",
                    "payment_type": "comp_adjustment",
                    "status": "paid",
                    "reference": adjustment_reference,
                    "description": "Comp finansal düzeltmesi",
                    "notes": f"Comp finansal düzeltmesi: {data.reason.strip()}",
                    "processed_by": current_user.name,
                    "processed_at": now,
                    "voided": False,
                    "comp_dates": correction_dates,
                    "comp_mode": data.mode,
                }
                await stamp_open_business_date(db, tid, payment)
                upsert_result = await db.payments.update_one(
                    {
                        "tenant_id": tid,
                        "booking_id": booking_id,
                        "reference": adjustment_reference,
                        "voided": False,
                    },
                    {"$setOnInsert": payment},
                    upsert=True,
                    session=session,
                )
                adjustment_created = upsert_result.upserted_id is not None

            booking_fields = {
                "total_amount": new_total,
                "complimentary_mode": data.mode,
                "complimentary_reason": data.reason.strip(),
                "complimentary_by": current_user.name,
                "complimentary_at": now,
                "complimentary_original_total": booking.get("complimentary_original_total", original_total),
                "is_complimentary": data.mode == "entire_stay",
                "is_partially_complimentary": data.mode != "entire_stay",
            }
            await db.bookings.update_one(
                {"id": booking_id, "tenant_id": tid},
                {"$set": booking_fields},
                session=session,
            )

    if affected_folio_id:
        await _run_post_commit_hook(
            lambda: _refresh_cached_folio_balance(tid, affected_folio_id),
            operation="complimentary_financial_adjustment_balance_refresh",
        )

    await _log_activity(
        tid,
        booking_id,
        "complimentary_plan_applied",
        current_user.name,
        {
            "mode": data.mode,
            "reason": data.reason.strip(),
            "business_date": business_date,
            "original_total": original_total,
            "new_total": new_total,
            "original_daily_rates": original_daily_rates,
            "zeroed_dates": sorted(zero_dates),
            "adjustment_dates": correction_dates,
            "adjustment_amount": correction_amount,
            "adjustment_reference": adjustment_reference,
            "adjustment_created": adjustment_created,
        },
    )

    return {
        "success": True,
        "booking_id": booking_id,
        "mode": data.mode,
        "new_total": new_total,
        "zeroed_dates": sorted(zero_dates),
        "adjustment_dates": correction_dates,
        "adjustment_amount": correction_amount,
        "adjustment_reference": adjustment_reference,
        "adjustment_created": adjustment_created,
    }


@router.post("/reservations/{booking_id}/mark-complimentary")
async def mark_reservation_complimentary(
    booking_id: str,
    data: ComplimentaryReservationRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("override_rate")),
):
    """Comp a stay before room revenue, payment or invoice has been posted.

    A complimentary stay is an audited commercial decision, not a payment.  We
    therefore retain the original price and reason on the booking while zeroing
    the *open* daily rates consumed by Night Audit.  Once financial documents
    exist, finance must issue an explicit adjustment instead of rewriting them.
    """
    _enforce_perm(current_user, "override_rate")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")

    await ensure_reservation_mutable(db, tid, booking)

    business_state = await ensure_business_date_initialized(db, tid)
    current_business_date = str(business_state["business_date"])[:10]
    check_in = _reservation_calendar_date(booking.get("check_in"))
    check_out = _reservation_calendar_date(booking.get("check_out"))
    if check_in is None or check_out is None or check_out <= check_in:
        raise HTTPException(status_code=409, detail="Rezervasyonun geçerli bir konaklama aralığı yok")

    stay_dates: list[str] = []
    current = check_in
    while current < check_out:
        stay_dates.append(current.isoformat())
        current += timedelta(days=1)

    closed_dates = [rate_date for rate_date in stay_dates if rate_date < current_business_date]
    if closed_dates:
        raise HTTPException(
            status_code=409,
            detail="Night Audit ile kapanmış geceleri olan rezervasyon comp yapılamaz; finansal comp/indirim fişi gerekir",
        )

    folios = [
        folio
        async for folio in db.folios.find(
            {"booking_id": booking_id, "tenant_id": tid},
            {"_id": 0, "id": 1},
        )
    ]
    folio_ids = [folio["id"] for folio in folios if folio.get("id")]
    active_charge_query = {
        **_booking_or_folio_scope_query(tid, booking_id, folio_ids),
        "voided": {"$ne": True},
    }
    if data.scope == "accommodation_only":
        active_charge_query["charge_category"] = "room"
    active_room_charge = await db.folio_charges.find_one(
        active_charge_query,
        {"_id": 0, "id": 1},
    )
    if active_room_charge:
        raise HTTPException(
            status_code=409,
            detail=(
                "Tahakkuk edilmiş ücret bulunan rezervasyon Full Comp yapılamaz; finansal comp/indirim fişi gerekir"
                if data.scope == "full"
                else "Tahakkuk edilmiş oda ücreti bulunan rezervasyon comp yapılamaz; finansal comp/indirim fişi gerekir"
            ),
        )

    payment_query = {
        **_booking_or_folio_scope_query(tid, booking_id, folio_ids),
        "voided": {"$ne": True},
        "amount": {"$gt": 0},
    }
    active_payment = await db.payments.find_one(payment_query, {"_id": 0, "id": 1})
    if active_payment:
        raise HTTPException(
            status_code=409,
            detail="Ödeme alınmış rezervasyon comp yapılamaz; iade veya finansal comp/indirim fişi gerekir",
        )

    invoice_query = {
        "tenant_id": tid,
        "status": {"$nin": ["draft", "cancelled", "voided"]},
        "$or": [{"booking_id": booking_id}],
    }
    if folio_ids:
        invoice_query["$or"].append({"folio_id": {"$in": folio_ids}})
    issued_invoice = await db.invoices.find_one(invoice_query, {"_id": 0, "id": 1})
    if issued_invoice:
        raise HTTPException(
            status_code=409,
            detail="Faturalanmış rezervasyon comp yapılamaz; iade/düzeltme belgesi gerekir",
        )

    existing_rows = [
        row
        async for row in db.daily_rates.find(
            {"booking_id": booking_id, "tenant_id": tid},
            {"_id": 0, "date": 1, "rate": 1},
        )
    ]
    existing_by_date: dict[str, dict] = {}
    for row in existing_rows:
        row_date = _reservation_calendar_date(row.get("date"))
        if row_date is None:
            raise HTTPException(status_code=409, detail="Geçersiz tarihli mevcut günlük fiyat kaydı bulundu; düzeltme gerekir")
        date_key = row_date.isoformat()
        if date_key in existing_by_date:
            raise HTTPException(status_code=409, detail=f"{date_key} için yinelenen günlük fiyat kaydı bulundu; düzeltme gerekir")
        existing_by_date[date_key] = row

    now = datetime.now(UTC).isoformat()
    original_total = round(
        float(booking.get("complimentary_original_total", booking.get("total_amount", 0)) or 0),
        2,
    )
    fallback_rate = round(original_total / len(stay_dates), 2)
    original_daily_rates = [
        {
            "date": rate_date,
            "rate": round(float(existing_by_date.get(rate_date, {}).get("rate", fallback_rate) or 0), 2),
        }
        for rate_date in stay_dates
    ]
    full_comp_extras = []
    if data.scope == "full":
        full_comp_extras = [
            row
            async for row in db.extra_charges.find(
                {"booking_id": booking_id, "tenant_id": tid, "voided": {"$ne": True}},
                {"_id": 0},
            )
        ]
    async with await db.client.start_session() as session:
        async with session.start_transaction():
            for rate_date in stay_dates:
                existing = existing_by_date.get(rate_date, {})
                try:
                    await db.daily_rates.update_one(
                        {
                            "booking_id": booking_id,
                            "tenant_id": tid,
                            "date": existing.get("date", rate_date),
                        },
                        {
                            "$set": {
                                "date": rate_date,
                                "rate": 0.0,
                                "daily_rate_key": f"{booking_id}:{rate_date}",
                                "is_complimentary": True,
                                "complimentary_reason": data.reason.strip(),
                                "updated_by": current_user.name,
                                "updated_at": now,
                            }
                        },
                        upsert=True,
                        session=session,
                    )
                except DuplicateKeyError as exc:
                    raise HTTPException(
                        status_code=409,
                        detail=f"{rate_date} için eşzamanlı günlük fiyat güncellemesi tespit edildi; lütfen yeniden deneyin",
                    ) from exc

            for charge in full_comp_extras:
                original_charge_total = round(
                    float(charge.get("total", charge.get("charge_amount", charge.get("amount", 0))) or 0),
                    2,
                )
                await db.extra_charges.update_one(
                    {"id": charge["id"], "booking_id": booking_id, "tenant_id": tid},
                    {
                        "$set": {
                            "amount": 0.0,
                            "charge_amount": 0.0,
                            "total": 0.0,
                            "is_complimentary": True,
                            "complimentary_scope": "full",
                            "complimentary_original_amount": charge.get("complimentary_original_amount", original_charge_total),
                            "updated_by": current_user.name,
                            "updated_at": now,
                        }
                    },
                    session=session,
                )

            await db.bookings.update_one(
                {"id": booking_id, "tenant_id": tid},
                {
                    "$set": {
                        "total_amount": 0.0,
                        "is_complimentary": True,
                        "complimentary_scope": data.scope,
                        "complimentary_reason": data.reason.strip(),
                        "complimentary_by": current_user.name,
                        "complimentary_at": now,
                        "complimentary_original_total": booking.get("complimentary_original_total", original_total),
                    }
                },
                session=session,
            )

    await _log_activity(
        tid,
        booking_id,
        "reservation_marked_complimentary",
        current_user.name,
        {
            "reason": data.reason.strip(),
            "original_total": original_total,
            "original_daily_rates": original_daily_rates,
            "affected_nights": len(stay_dates),
            "business_date": current_business_date,
            "scope": data.scope,
            "affected_extra_charges": len(full_comp_extras),
        },
    )

    # Comp işlemi tamamlandıktan sonra folyo bakiyesini sıfırla.
    # daily_rates ve extra_charges 0'landı; folio.balance önbelleği de
    # güncellenmezse "Kalan tahsilat" eski değeri göstermeye devam eder.
    for folio in folios:
        folio_id = folio.get("id")
        if folio_id:
            try:
                await _refresh_cached_folio_balance(tid, folio_id)
            except Exception:
                pass  # Bakiye yenileme başarısız olursa comp işlemi geri alınmaz

    return {
        "success": True,
        "booking_id": booking_id,
        "new_total": 0.0,
        "original_total": original_total,
        "affected_nights": len(stay_dates),
        "scope": data.scope,
        "affected_extra_charges": len(full_comp_extras),
    }


@router.post("/reservations/{booking_id}/reconcile-complimentary-total")
async def reconcile_complimentary_total(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("override_rate")),
):
    """Repair a legacy comp stay whose booking total drifted above zero.

    This does not alter posted financial history. If accommodation has been
    posted, paid, or invoiced, the operator must use a financial adjustment.
    """
    _enforce_perm(current_user, "override_rate")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    await ensure_reservation_mutable(db, tid, booking)
    if not booking.get("is_complimentary"):
        raise HTTPException(status_code=409, detail="Bu rezervasyon comp değil")
    old_total = round(float(booking.get("total_amount", 0) or 0), 2)
    if old_total <= 0:
        return {"success": True, "new_total": 0.0, "repaired": False}

    check_in = _reservation_calendar_date(booking.get("check_in"))
    check_out = _reservation_calendar_date(booking.get("check_out"))
    if check_in is None or check_out is None or check_out <= check_in:
        raise HTTPException(status_code=409, detail="Rezervasyonun geçerli konaklama tarihleri yok")
    stay_dates = {(check_in + timedelta(days=day)).isoformat() for day in range((check_out - check_in).days)}
    rate_rows = [
        row
        async for row in db.daily_rates.find(
            {"booking_id": booking_id, "tenant_id": tid},
            {"_id": 0, "date": 1, "rate": 1},
        )
    ]
    if not rate_rows:
        raise HTTPException(status_code=409, detail="Günlük fiyat kaydı yok; finans mutabakatı gerekir")
    recorded_dates = set()
    for row in rate_rows:
        rate_date = _reservation_calendar_date(row.get("date"))
        if rate_date is None or rate_date.isoformat() not in stay_dates or rate_date.isoformat() in recorded_dates or _money_cents(row.get("rate")) != 0:
            raise HTTPException(status_code=409, detail="Günlük fiyatlar comp konaklamayla uyuşmuyor; finans mutabakatı gerekir")
        recorded_dates.add(rate_date.isoformat())

    folios = [
        row
        async for row in db.folios.find(
            {"booking_id": booking_id, "tenant_id": tid},
            {"_id": 0, "id": 1},
        )
    ]
    folio_ids = [row["id"] for row in folios if row.get("id")]
    financial_scope = _booking_or_folio_scope_query(tid, booking_id, folio_ids)
    active_accommodation_charge = await db.folio_charges.find_one(
        {
            "$and": [
                financial_scope,
                {"voided": {"$ne": True}},
                {
                    "$or": [
                        {"charge_category": {"$in": ["room", "tax", "city_tax"]}},
                        {"charge_type": {"$in": ["room_charge", "tax"]}},
                        {"konaklama_vergisi": True},
                    ]
                },
            ]
        },
        {"_id": 0, "id": 1},
    )
    active_payment = await db.payments.find_one(
        {"$and": [financial_scope, {"voided": {"$ne": True}}, {"amount": {"$gt": 0}}]},
        {"_id": 0, "id": 1},
    )
    issued_invoice = await db.invoices.find_one(
        {
            "tenant_id": tid,
            "status": {"$nin": ["draft", "cancelled", "voided"]},
            "$or": [{"booking_id": booking_id}, {"folio_id": {"$in": folio_ids}}],
        },
        {"_id": 0, "id": 1},
    )
    if active_accommodation_charge or active_payment or issued_invoice:
        raise HTTPException(status_code=409, detail="Tahakkuk, ödeme veya fatura var; finansal düzeltme fişi gerekir")

    now = datetime.now(UTC).isoformat()
    async with await db.client.start_session() as session:
        async with session.start_transaction():
            # Recheck inside the write snapshot so a financial posting made
            # after the initial validation cannot be overlooked by this repair.
            if (
                await db.folio_charges.find_one(
                    {
                        "$and": [
                            financial_scope,
                            {"voided": {"$ne": True}},
                            {
                                "$or": [
                                    {"charge_category": {"$in": ["room", "tax", "city_tax"]}},
                                    {"charge_type": {"$in": ["room_charge", "tax"]}},
                                    {"konaklama_vergisi": True},
                                ]
                            },
                        ]
                    },
                    {"_id": 0, "id": 1},
                    session=session,
                )
                or await db.payments.find_one(
                    {"$and": [financial_scope, {"voided": {"$ne": True}}, {"amount": {"$gt": 0}}]},
                    {"_id": 0, "id": 1},
                    session=session,
                )
                or await db.invoices.find_one(
                    {
                        "tenant_id": tid,
                        "status": {"$nin": ["draft", "cancelled", "voided"]},
                        "$or": [{"booking_id": booking_id}, {"folio_id": {"$in": folio_ids}}],
                    },
                    {"_id": 0, "id": 1},
                    session=session,
                )
            ):
                raise HTTPException(status_code=409, detail="Finans kaydı değişti; finansal düzeltme fişi gerekir")
            for rate_date in sorted(stay_dates - recorded_dates):
                await db.daily_rates.update_one(
                    {"booking_id": booking_id, "tenant_id": tid, "date": rate_date},
                    {
                        "$set": {
                            "date": rate_date,
                            "rate": 0.0,
                            "daily_rate_key": f"{booking_id}:{rate_date}",
                            "is_complimentary": True,
                            "updated_by": current_user.name,
                            "updated_at": now,
                        }
                    },
                    upsert=True,
                    session=session,
                )
            result = await db.bookings.update_one(
                {"id": booking_id, "tenant_id": tid, "is_complimentary": True, "total_amount": booking.get("total_amount")},
                {"$set": {"total_amount": 0.0}},
                session=session,
            )
            if result.modified_count != 1:
                raise HTTPException(status_code=409, detail="Rezervasyon değişti; yenileyip tekrar deneyin")

    for folio_id in folio_ids:
        await _refresh_cached_folio_balance(tid, folio_id)
    await _log_activity(
        tid,
        booking_id,
        "complimentary_total_reconciled",
        current_user.name,
        {"old_total": old_total, "new_total": 0.0, "missing_zero_rate_dates": sorted(stay_dates - recorded_dates)},
    )
    await audit_log(
        actor_id=current_user.id,
        tenant_id=tid,
        property_id=tid,
        entity_type="reservation",
        entity_id=booking_id,
        action="complimentary_total_reconciled",
        metadata={"old_total": old_total, "new_total": 0.0, "actor_name": current_user.name},
    )
    return {"success": True, "new_total": 0.0, "repaired": True}


@router.post("/reservations/{booking_id}/apply-posted-stay-rate-correction")
async def apply_posted_stay_rate_correction(
    booking_id: str,
    data: PostedStayRateCorrectionRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("override_rate")),
):
    """Offset a closed-night pricing error without rewriting Night Audit rows."""
    _enforce_perm(current_user, "override_rate")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    check_in = _reservation_calendar_date(booking.get("check_in"))
    check_out = _reservation_calendar_date(booking.get("check_out"))
    if check_in is None or check_out is None or check_out <= check_in:
        raise HTTPException(status_code=409, detail="Rezervasyonun geçerli konaklama tarihleri yok")
    stay_dates = [(check_in + timedelta(days=offset)).isoformat() for offset in range((check_out - check_in).days)]
    folios = [row async for row in db.folios.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0, "id": 1, "status": 1, "currency": 1})]
    folio_ids = [row.get("id") for row in folios if row.get("id")]
    financial_scope = _booking_or_folio_scope_query(tid, booking_id, folio_ids)
    room_charges = [row async for row in db.folio_charges.find(
        {"$and": [financial_scope, {"voided": {"$ne": True}}, {"$or": [{"charge_type": "room_charge"}, {"charge_category": "room"}]}]},
        {"_id": 0},
    ) if is_base_room_charge(row)]
    charges_by_date: dict[str, float] = {}
    for charge in room_charges:
        charge_date = _room_charge_business_date(charge)
        if charge_date is None:
            raise HTTPException(status_code=409, detail="Tarihsiz oda tahakkuku var; manuel finans mutabakatı gerekir")
        date_key = charge_date.isoformat()
        if date_key in charges_by_date:
            raise HTTPException(status_code=409, detail=f"{date_key} için birden fazla oda tahakkuku var; manuel finans mutabakatı gerekir")
        charges_by_date[date_key] = round(float(charge.get("total", charge.get("amount", 0)) or 0), 2)
    if set(charges_by_date) != set(stay_dates) or any(value <= 0 for value in charges_by_date.values()):
        raise HTTPException(status_code=409, detail="Her konaklama gecesi için tek ve pozitif tahakkuk olmadan fiyat düzeltmesi yapılamaz")
    invoice_query = {"tenant_id": tid, "status": {"$nin": ["draft", "cancelled", "voided"]}, "$or": [{"booking_id": booking_id}]}
    if folio_ids:
        invoice_query["$or"].append({"folio_id": {"$in": folio_ids}})
    if await db.invoices.find_one(invoice_query, {"_id": 0, "id": 1}):
        raise HTTPException(status_code=409, detail="Fatura düzenlenmiş; fiyat düzeltmesi için iade/düzeltme belgesi gerekir")
    posted_total = round(sum(charges_by_date.values()), 2)
    prior_corrections = [row async for row in db.payments.find(
        {"$and": [financial_scope, {"voided": {"$ne": True}}, {"method": "discount"}, {"payment_type": "rate_correction"}]},
        {"_id": 0, "amount": 1},
    )]
    already_corrected = round(sum(float(row.get("amount", 0) or 0) for row in prior_corrections), 2)
    effective_total = round(posted_total - already_corrected, 2)
    target_total = round(float(data.target_total), 2)
    if target_total >= effective_total - 0.01:
        raise HTTPException(status_code=422, detail="Hedef tutar mevcut net tahakkuktan düşük olmalıdır; artırma için günlük fiyatı düzeltin")
    correction_amount = round(effective_total - target_total, 2)
    reference = "RATE-CORR-" + uuid.uuid5(uuid.NAMESPACE_URL, f"{tid}:{booking_id}:{target_total}").hex
    existing = await db.payments.find_one({"tenant_id": tid, "booking_id": booking_id, "reference": reference, "voided": False}, {"_id": 0, "id": 1})
    if existing:
        return {"success": True, "already_applied": True, "target_total": target_total, "adjustment_amount": correction_amount}
    now = datetime.now(UTC).isoformat()
    folio = next((row for row in folios if row.get("status") == "open"), None)
    if folio is None:
        raise HTTPException(status_code=409, detail="Açık misafir folyası bulunamadı; fiyat düzeltmesi yapılamaz")
    payment = {
        "id": str(uuid.uuid4()), "tenant_id": tid, "folio_id": folio["id"], "booking_id": booking_id,
        "amount": correction_amount, "currency": str(booking.get("currency") or folio.get("currency") or "TRY").upper(),
        "received_currency": str(booking.get("currency") or folio.get("currency") or "TRY").upper(), "received_amount": correction_amount,
        "exchange_rate": 1.0, "method": "discount", "payment_type": "rate_correction", "status": "paid", "reference": reference,
        "description": "Kapanmış gece fiyat düzeltmesi", "notes": data.reason.strip(), "processed_by": current_user.name,
        "processed_at": now, "voided": False, "posted_stay_total": posted_total, "target_total": target_total, "affected_dates": stay_dates,
    }
    await stamp_open_business_date(db, tid, payment)
    async with await db.client.start_session() as session:
        async with session.start_transaction():
            await db.payments.insert_one(payment, session=session)
            result = await db.bookings.update_one(
                {"id": booking_id, "tenant_id": tid},
                {"$set": {"total_amount": target_total, "financial_rate_correction_at": now, "financial_rate_correction_by": current_user.name, "financial_rate_correction_reason": data.reason.strip()}},
                session=session,
            )
            if result.modified_count != 1:
                raise HTTPException(status_code=409, detail="Rezervasyon değişti; ekranı yenileyip tekrar deneyin")
    await _refresh_cached_folio_balance(tid, folio["id"])
    metadata = {"posted_total": posted_total, "target_total": target_total, "adjustment_amount": correction_amount, "reason": data.reason.strip(), "reference": reference, "affected_dates": stay_dates}
    await _log_activity(tid, booking_id, "posted_stay_rate_correction_applied", current_user.name, metadata)
    await audit_log(actor_id=current_user.id, tenant_id=tid, property_id=tid, entity_type="reservation", entity_id=booking_id, action="posted_stay_rate_correction_applied", metadata=metadata)
    return {"success": True, "target_total": target_total, "adjustment_amount": correction_amount, "reference": reference}


@router.post("/reservations/{booking_id}/reconcile-posted-stay-total")
async def reconcile_posted_stay_total(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("override_rate")),
):
    """Align stale booking price metadata with a fully posted nightly folio.

    The audited folio rows are the source of truth and are never rewritten.
    This repair is deliberately unavailable for partial or ambiguous postings.
    """
    _enforce_perm(current_user, "override_rate")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    check_in = _reservation_calendar_date(booking.get("check_in"))
    check_out = _reservation_calendar_date(booking.get("check_out"))
    if check_in is None or check_out is None or check_out <= check_in:
        raise HTTPException(status_code=409, detail="Rezervasyonun geçerli konaklama tarihleri yok")
    stay_dates = [(check_in + timedelta(days=offset)).isoformat() for offset in range((check_out - check_in).days)]
    folios = [row async for row in db.folios.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0, "id": 1})]
    financial_scope = _booking_or_folio_scope_query(tid, booking_id, [row.get("id") for row in folios])
    existing_rate_correction = await db.payments.find_one(
        {
            "$and": [
                financial_scope,
                {"voided": {"$ne": True}},
                {"method": "discount"},
                {"payment_type": "rate_correction"},
            ]
        },
        {"_id": 0, "id": 1},
    )
    if existing_rate_correction:
        raise HTTPException(
            status_code=409,
            detail=(
                "Bu rezervasyonda onaylı bir fiyat düzeltmesi var. Eşitleme "
                "işlemi bu düzeltmeyi geri alabileceği için uygulanamaz."
            ),
        )
    room_charges = [
        row async for row in db.folio_charges.find(
            {
                "$and": [
                    financial_scope,
                    {"voided": {"$ne": True}},
                    {"$or": [{"charge_type": "room_charge"}, {"charge_category": "room"}]},
                ],
            },
            {"_id": 0},
        )
        if is_base_room_charge(row)
    ]
    rates_by_date: dict[str, float] = {}
    for charge in room_charges:
        charge_date = _room_charge_business_date(charge)
        if charge_date is None:
            raise HTTPException(status_code=409, detail="Tarihsiz oda tahakkuku var; manuel finans mutabakatı gerekir")
        date_key = charge_date.isoformat()
        if date_key in rates_by_date:
            raise HTTPException(status_code=409, detail=f"{date_key} için birden fazla oda tahakkuku var; manuel finans mutabakatı gerekir")
        rates_by_date[date_key] = round(float(charge.get("total", charge.get("amount", 0)) or 0), 2)
    if set(rates_by_date) != set(stay_dates) or any(value <= 0 for value in rates_by_date.values()):
        raise HTTPException(status_code=409, detail="Her konaklama gecesi için tek ve pozitif bir tahakkuk bulunmadan otomatik mutabakat yapılamaz")

    old_total = round(float(booking.get("total_amount", 0) or 0), 2)
    new_total = round(sum(rates_by_date.values()), 2)
    now = datetime.now(UTC).isoformat()
    async with await db.client.start_session() as session:
        async with session.start_transaction():
            result = await db.bookings.update_one(
                {"id": booking_id, "tenant_id": tid, "total_amount": booking.get("total_amount")},
                {"$set": {"total_amount": new_total, "base_rate": rates_by_date[stay_dates[-1]], "rate_per_night": rates_by_date[stay_dates[-1]], "updated_at": now}},
                session=session,
            )
            if result.modified_count != 1 and old_total != new_total:
                raise HTTPException(status_code=409, detail="Rezervasyon değişti; yenileyip tekrar deneyin")
            await db.daily_rates.delete_many({"booking_id": booking_id, "tenant_id": tid}, session=session)
            await db.daily_rates.insert_many(
                [
                    {
                        "id": str(uuid.uuid4()), "booking_id": booking_id, "tenant_id": tid,
                        "date": date_key, "rate": rates_by_date[date_key],
                        "daily_rate_key": f"{booking_id}:{date_key}", "updated_at": now,
                        "updated_by": current_user.name,
                    }
                    for date_key in stay_dates
                ],
                session=session,
            )
    await _log_activity(tid, booking_id, "posted_stay_total_reconciled", current_user.name, {"old_total": old_total, "new_total": new_total, "daily_rates": rates_by_date})
    await audit_log(actor_id=current_user.id, tenant_id=tid, property_id=tid, entity_type="reservation", entity_id=booking_id, action="posted_stay_total_reconciled", metadata={"old_total": old_total, "new_total": new_total, "actor_name": current_user.name})
    return {"success": True, "old_total": old_total, "new_total": new_total, "daily_rates": rates_by_date}


@router.put("/reservations/{booking_id}/daily-rates")
async def update_daily_rates(
    booking_id: str,
    data: DailyRateUpdate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("override_rate")),  # v97 DW
):
    """Update daily rates for a reservation. Requires override_rate permission."""
    _enforce_perm(current_user, "override_rate")  # Bug CP Round-3 — mirror rate-override-panel gate
    _ensure_hotel_context(current_user)

    tid = current_user.tenant_id

    from core.security import _is_super_admin
    from core.tenant_db import get_system_db, tenant_context

    if _is_super_admin(current_user):
        # Super admin: use system db (no tenant scoping) to find which tenant this booking belongs to
        sys_db = get_system_db()
        lookup = await sys_db.bookings.find_one({"id": booking_id}, {"tenant_id": 1})
        if lookup:
            tid = lookup.get("tenant_id", current_user.tenant_id)

    is_cross_tenant_update = tid != current_user.tenant_id
    new_total = 0.0
    with tenant_context(tid):
        booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
        if not booking:
            raise HTTPException(status_code=400, detail="Rezervasyon bulunamadı.")

        await ensure_reservation_mutable(db, tid, booking)

        if booking.get("is_complimentary") and any(rate.rate != 0 for rate in data.rates):
            raise HTTPException(
                status_code=422,
                detail="Comp rezervasyonun günlük konaklama fiyatları sıfır olmalıdır",
            )
        if not booking.get("is_complimentary") and any(rate.rate <= 0 for rate in data.rates):
            raise HTTPException(
                status_code=422,
                detail="Günlük fiyat yalnızca comp rezervasyonlarda sıfır olabilir",
            )

        business_state = await ensure_business_date_initialized(db, tid)
        current_business_date = str(business_state["business_date"])[:10]
        check_in = _reservation_calendar_date(booking.get("check_in"))
        check_out = _reservation_calendar_date(booking.get("check_out"))
        if check_in is None or check_out is None or check_out <= check_in:
            raise HTTPException(status_code=409, detail="Rezervasyonun geçerli bir konaklama aralığı yok")

        stay_dates: list[str] = []
        current = check_in
        while current < check_out:
            stay_dates.append(current.isoformat())
            current += timedelta(days=1)

        submitted_rates: dict[str, float] = {}
        for rate_entry in data.rates:
            rate_date = _reservation_calendar_date(rate_entry.date)
            if rate_date is None:
                raise HTTPException(status_code=422, detail=f"Geçersiz günlük fiyat tarihi: {rate_entry.date}")
            date_key = rate_date.isoformat()
            if date_key in submitted_rates:
                raise HTTPException(status_code=422, detail=f"{date_key} için birden fazla günlük fiyat gönderildi")
            submitted_rates[date_key] = round(float(rate_entry.rate), 2)

        expected_dates = set(stay_dates)
        if set(submitted_rates) != expected_dates:
            missing = sorted(expected_dates - set(submitted_rates))
            outside = sorted(set(submitted_rates) - expected_dates)
            detail = "Günlük fiyatlar check-in dahil, check-out hariç her geceyi tam olarak bir kez içermelidir"
            if missing:
                detail += f". Eksik: {', '.join(missing)}"
            if outside:
                detail += f". Aralık dışı: {', '.join(outside)}"
            raise HTTPException(status_code=422, detail=detail)

        existing_rate_rows = [
            row
            async for row in db.daily_rates.find(
                {"booking_id": booking_id, "tenant_id": tid},
                {"_id": 0, "date": 1, "rate": 1},
            )
        ]
        existing_rates: dict[str, dict] = {}
        for row in existing_rate_rows:
            rate_date = _reservation_calendar_date(row.get("date"))
            if rate_date is None:
                raise HTTPException(status_code=409, detail="Geçersiz tarihli mevcut günlük fiyat kaydı bulundu; düzeltme gerekir")
            date_key = rate_date.isoformat()
            if date_key in existing_rates:
                raise HTTPException(status_code=409, detail=f"{date_key} için yinelenen günlük fiyat kaydı bulundu; düzeltme gerekir")
            existing_rates[date_key] = row

        # Bug Fix: If daily_rates are missing in DB, they were generated on-the-fly for the frontend.
        # We must recreate them here to allow the frontend to submit the locked unchanged rates without triggering a 409.
        if not existing_rates:
            generated_rates = _allocate_daily_rates(booking.get("total_amount", 0), stay_dates)
            existing_rates = {
                date_key: {"date": date_key, "rate": rate}
                for date_key, rate in generated_rates.items()
            }

        for rate_date, rate in submitted_rates.items():
            if rate_date < current_business_date:
                existing = existing_rates.get(rate_date)
                if existing is None or _money_cents(existing.get("rate")) != _money_cents(rate):
                    raise HTTPException(
                        status_code=409,
                        detail=(f"{rate_date} iş günü Night Audit ile kapatıldığı için oda fiyatı değiştirilemez"),
                    )

        # Sync an already-posted room charge only. Future nights must remain
        # unposted: Night Audit reads daily_rates and posts them exactly once.
        # Night-Audit-closed days (rate_date < current_business_date) are skipped —
        # their charges are historical records and must not be modified.
        folio = await db.folios.find_one(
            {"booking_id": booking_id, "tenant_id": tid, "folio_type": "guest", "status": "open"},
            {"_id": 0, "id": 1},
        )
        rate_changed_dates = {rate_date for rate_date, rate in submitted_rates.items() if _money_cents(existing_rates.get(rate_date, {}).get("rate")) != _money_cents(rate)}
        posted_rate_mismatches = await _posted_room_charge_rate_mismatches(
            tid,
            booking_id,
            expected_rates_by_date=submitted_rates,
        )
        mismatched_dates = {row["date"] for row in posted_rate_mismatches}
        historical_mismatches = sorted(date_key for date_key in mismatched_dates if date_key < current_business_date)
        if historical_mismatches:
            raise HTTPException(
                status_code=409,
                detail=(f"Night Audit ile kapanmış oda tahakkuku günlük fiyatla uyuşmuyor; manuel finans mutabakatı gerekir ({', '.join(historical_mismatches)})"),
            )

        # A prepayment is not a reason to freeze an authorised rate override:
        # the payment remains intact and the reservation's remaining balance
        # is derived again from the new accommodation total. An issued invoice
        # is immutable and still requires a separate credit/correction flow.
        active_payment = None
        if folio and (rate_changed_dates or mismatched_dates):
            active_payment = await db.payments.find_one(
                {"tenant_id": tid, "folio_id": folio["id"], "voided": {"$ne": True}, "amount": {"$gt": 0}},
                {"_id": 0, "id": 1},
            )
            issued_invoice = await db.invoices.find_one(
                {"tenant_id": tid, "folio_id": folio["id"], "status": {"$nin": ["draft", "cancelled", "voided"]}},
                {"_id": 0, "id": 1},
            )
            if issued_invoice:
                raise HTTPException(
                    status_code=409,
                    detail="Düzenlenmiş faturası bulunan rezervasyonun fiyatı değiştirilemez; önce fatura iptal/düzeltme işlemi yapılmalıdır",
                )

        affected_folio_ids: set[str] = set()

        # Resolve tax rates once — same approach as Night Audit service.
        from core.channel_room_charge_pricing import calculate_room_charge

        accommodation_tax_rate = await get_accommodation_tax_rate(tid, booking.get("check_in"))

        async with await db.client.start_session() as session:
            async with session.start_transaction():
                for rate_date, rate in submitted_rates.items():
                    existing = existing_rates.get(rate_date, {})
                    try:
                        await db.daily_rates.update_one(
                            {"booking_id": booking_id, "tenant_id": tid, "date": existing.get("date", rate_date)},
                            {
                                "$set": {
                                    "date": rate_date,
                                    "rate": rate,
                                    # Partial unique index: new/touched rows are
                                    # protected without making a rollout fail on
                                    # an as-yet-unremediated legacy duplicate.
                                    "daily_rate_key": f"{booking_id}:{rate_date}",
                                    "updated_by": current_user.name,
                                    "updated_at": datetime.now(UTC).isoformat(),
                                }
                            },
                            upsert=True,
                            session=session,
                        )
                    except DuplicateKeyError as exc:
                        raise HTTPException(
                            status_code=409,
                            detail=f"{rate_date} için eşzamanlı günlük fiyat güncellemesi tespit edildi; lütfen yeniden deneyin",
                        ) from exc

                # The departure date is not a chargeable night. Remove legacy
                # checkout-day/out-of-range rows whenever the rate plan is
                # saved so they cannot inflate later totals.
                await db.daily_rates.delete_many(
                    {
                        "booking_id": booking_id,
                        "tenant_id": tid,
                        "date": {"$nin": list(submitted_rates)},
                    },
                    session=session,
                )

                # Recalculate total
                new_total = round(sum(submitted_rates.values()), 2)
                await db.bookings.update_one(
                    {"id": booking_id, "tenant_id": tid},
                    {"$set": {"total_amount": new_total}},
                    session=session,
                )

                for rate_date, rate in submitted_rates.items():
                    if rate_date < current_business_date:
                        # Closed by Night Audit — do not touch folio charges for this day.
                        continue

                    if rate_date not in rate_changed_dates and rate_date not in mismatched_dates:
                        # Amount unchanged — nothing to sync.
                        continue

                    # Find active room charges for this booking on this date
                    existing_room_charges = [
                        c
                        async for c in db.folio_charges.find(
                            {
                                "booking_id": booking_id,
                                "tenant_id": tid,
                                "charge_category": "room",
                                "voided": {"$ne": True},
                                "date": {"$gte": rate_date, "$lt": rate_date + "T99"},
                            },
                            {"_id": 0},
                            session=session,
                        )
                    ]

                    if not existing_room_charges:
                        continue
                    if len(existing_room_charges) != 1:
                        raise HTTPException(status_code=409, detail=f"{rate_date} için birden fazla aktif oda folyo satırı bulundu; manuel düzeltme gerekir")
                    if not folio or existing_room_charges[0].get("folio_id") != folio["id"]:
                        raise HTTPException(status_code=409, detail=f"{rate_date} oda ücreti açık misafir folyasında değil; manuel düzeltme gerekir")

                    old_charge = existing_room_charges[0]
                    await db.folio_charges.update_one(
                        {"id": old_charge["id"], "tenant_id": tid, "voided": {"$ne": True}},
                        {
                            "$set": {
                                "voided": True,
                                "voided_at": datetime.now(UTC).isoformat(),
                                "voided_by": current_user.name,
                                "void_reason": f"Günlük fiyat güncellendi: {old_charge.get('total', old_charge.get('amount', 0))} TL → {rate} TL",
                            }
                        },
                        session=session,
                    )
                    single_night_booking = {
                        **booking,
                        "total_amount": rate,
                        "provider_total_amount": None,
                        "total_price": None,
                        "check_in": rate_date,
                        "check_out": rate_date,  # same day → nights=1 inside _nightly_gross
                    }
                    pricing = calculate_room_charge(
                        single_night_booking,
                        rate_date,
                        vat_rate=0.10,
                        accommodation_tax_rate=accommodation_tax_rate,
                    )
                    if _money_cents(pricing["total"]) != _money_cents(rate):
                        raise HTTPException(
                            status_code=409,
                            detail=f"{rate_date} için oda tahakkuku günlük fiyatla mutabık oluşturulamadı",
                        )
                    new_charge = {
                        "id": str(uuid.uuid4()),
                        "tenant_id": tid,
                        "folio_id": old_charge["folio_id"],
                        "booking_id": booking_id,
                        "charge_category": "room",
                        "description": old_charge.get("description") or f"Room charge - {rate_date}",
                        "date": old_charge.get("date") or rate_date,
                        "quantity": 1,
                        "unit_price": pricing["unit_price"],
                        "amount": pricing["amount"],
                        "tax_rate": pricing["tax_rate"],
                        "tax_amount": pricing["tax_amount"],
                        "total": pricing["total"],
                        "tax_breakdown": pricing["tax_breakdown"],
                        "tax_inclusive": pricing["tax_inclusive"],
                        "posted_at": datetime.now(UTC).isoformat(),
                        "posted_by": current_user.name,
                        "reposted_from_charge_id": old_charge["id"],
                        "voided": False,
                    }
                    for field in ("business_date", "night_audit_date", "charge_type", "audit_id"):
                        if old_charge.get(field) is not None:
                            new_charge[field] = old_charge[field]
                    try:
                        await db.folio_charges.insert_one(new_charge, session=session)
                    except DuplicateKeyError as exc:
                        raise HTTPException(
                            status_code=409,
                            detail=f"{rate_date} oda tahakkuku başka bir işlem tarafından güncellendi; ekranı yenileyip tekrar deneyin",
                        ) from exc
                    affected_folio_ids.add(old_charge["folio_id"])

        # Recalculate folio balance for all affected folios (must be outside transaction to see committed charges)
        for folio_id in affected_folio_ids:
            await _refresh_cached_folio_balance(tid, folio_id)

        await _log_activity(
            tid,
            booking_id,
            "daily_rates_updated",
            current_user.name,
            {
                "rates_count": len(submitted_rates),
                "business_date": current_business_date,
                "folio_charges_synced": len(affected_folio_ids) > 0,
                "prepayment_preserved": bool(active_payment),
                "cross_tenant_update": is_cross_tenant_update,
                "original_actor_tenant": current_user.tenant_id,
            },
        )

    if is_cross_tenant_update:
        with tenant_context(current_user.tenant_id):
            await db.audit_logs.insert_one(
                {
                    "event_type": "super_admin_cross_tenant_daily_rates_updated",
                    "actor_id": current_user.id,
                    "actor_name": current_user.name,
                    "actor_tenant_id": current_user.tenant_id,
                    "target_tenant_id": tid,
                    "resource": f"booking:{booking_id}",
                    "rates_count": len(submitted_rates),
                    "new_total": new_total,
                    "tenant_id": current_user.tenant_id,
                    "created_at": datetime.now(UTC).isoformat(),
                }
            )

    return {"success": True, "new_total": round(new_total, 2)}


@router.put("/reservations/{booking_id}/update-guest")
async def update_reservation_guest(
    booking_id: str,
    data: GuestUpdate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Update guest information for a reservation."""
    _enforce_perm(current_user, "edit_booking")  # Bug CP Round-4
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    await ensure_reservation_mutable(db, tid, booking)

    if not booking.get("guest_id"):
        raise HTTPException(status_code=400, detail="Misafir bilgisi bulunamadı")

    updates = {k: v for k, v in data.model_dump().items() if v is not None}
    # User-facing field names captured BEFORE companions/encryption so the audit
    # log never records internal `_hash_*` / `_enc_*` / `*_lower` keys.
    _logged_fields = list(updates.keys())
    if updates:
        from routers.pms_guests import _encrypt_guest
        from security.search_ngram import (
            NGRAM_SOURCE_FIELDS,
            ngram_set_for_update_merged,
        )
        from security.search_normalize import normalized_set_for_update

        existing_guest = await db.guests.find_one(
            {"id": booking["guest_id"], "tenant_id": tid},
            {"_id": 0},
        )
        if updates.get("id_number"):
            from security.encrypted_lookup import decrypt_guest_doc

            ensure_valid_national_id(updates, decrypt_guest_doc(dict(existing_guest or {})))

        # Search companions are computed from the PLAINTEXT update BEFORE
        # encryption — name fields are NOT encrypted. name_lower keeps renames
        # prefix-searchable.
        _norm = normalized_set_for_update(updates, collection="guests")
        # Combined _ng_name must reflect ALL name fields, not just the changed
        # subset, or a name-only edit drops first/last-name infix trigrams.
        if any(f in updates for f in NGRAM_SOURCE_FIELDS.get("guests", [])):
            _norm.update(ngram_set_for_update_merged(existing_guest, updates, collection="guests"))
        # KVKK: encrypt PII fields at rest (email / phone / id_number) and write
        # their `_hash_<field>` blind-index tokens. Without this, editing a guest
        # from the reservation screen stored PII as PLAINTEXT and left encrypted
        # search unable to find them. `name` is not an encrypted field, so it
        # stays plaintext for the booking guest_name sync below.
        _plain_name = updates.get("name")
        updates = _encrypt_guest(updates)
        updates.update(_norm)

        # Detay ekranındaki düzenleme rezervasyona aittir. Aynı CRM misafir
        # kaydı birden fazla rezervasyona bağlıysa onu yerinde güncellemek,
        # diğer odadaki misafirin de adını/iletişimini değiştiriyordu. Bu
        # durumda yalnızca bu rezervasyon için bir kopya oluşturup ilişkiyi
        # yeni kayda taşıyoruz; diğer rezervasyonların misafiri değişmez.
        shared_guest_booking = await db.bookings.find_one(
            {
                "tenant_id": tid,
                "guest_id": booking["guest_id"],
                "id": {"$ne": booking_id},
                "status": {"$nin": ["cancelled", "no_show"]},
            },
            {"_id": 0, "id": 1},
        )
        if shared_guest_booking and existing_guest:
            isolated_guest_id = str(uuid.uuid4())
            isolated_guest = {
                **existing_guest,
                **updates,
                "id": isolated_guest_id,
                "tenant_id": tid,
                "created_at": datetime.now(UTC).isoformat(),
                "updated_at": datetime.now(UTC).isoformat(),
                "source": "reservation_guest_edit",
            }
            await db.guests.insert_one(isolated_guest)
            booking_updates = {"guest_id": isolated_guest_id}
            if _plain_name is not None:
                booking_updates.update(
                    {
                        "guest_name": _plain_name,
                        **normalized_set_for_update({"guest_name": _plain_name}, collection="bookings"),
                    }
                )
            await db.bookings.update_one(
                {"id": booking_id, "tenant_id": tid},
                {"$set": booking_updates},
            )
        else:
            await db.guests.update_one({"id": booking["guest_id"], "tenant_id": tid}, {"$set": updates})

            if _plain_name is not None:
                _bnorm = normalized_set_for_update({"guest_name": _plain_name}, collection="bookings")
                await db.bookings.update_one(
                    {"id": booking_id, "tenant_id": tid},
                    {"$set": {"guest_name": _plain_name, **_bnorm}},
                )

    await _log_activity(tid, booking_id, "guest_updated", current_user.name, {"fields": _logged_fields})

    return {"success": True}


# ── Cari Account Endpoints ──


class DemoSourceRemediationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    source_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(min_length=20, max_length=1000)
    confirmation: Literal["RECONSTRUCT_SYNTHETIC_DEMO_100001_ONLY"]

    @field_validator("reason")
    @classmethod
    def meaningful_demo_reason(cls, value):
        if len(value.strip()) < 20:
            raise ValueError("Demo yeniden-kurma gerekçesini girin")
        return value.strip()


@router.get("/demo-source-remediation/status")
async def demo_source_remediation_status(current_user: User = Depends(get_current_user)):
    from modules.pms_core.demo_source_remediation import NOTICE, POLICY, TENANT
    if current_user.tenant_id != TENANT:
        raise HTTPException(404, "Demo onarım kapsamı bulunamadı")
    receipt = await db.demo_source_remediations.find_one({"tenant_id": current_user.tenant_id, "id": POLICY}, {"_id": 0, "result": 1})
    return {"applied": bool(receipt), "policy_id": POLICY, "notice": NOTICE,
            "historical_source_verified": False, "audit_chain_valid": False,
            "result": (receipt or {}).get("result")}


@router.get("/demo-source-remediation/preview")
async def preview_demo_source_remediation(current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_city_ledger")), _admin=Depends(require_op("manage_night_audit"))):
    _enforce_perm(current_user, "manage_city_ledger")
    _enforce_perm(current_user, "manage_night_audit")
    _ensure_hotel_context(current_user)
    from modules.pms_core.demo_source_remediation import preview, public_plan
    return public_plan(await preview(db, current_user.tenant_id))


@router.post("/demo-source-remediation/apply")
async def apply_demo_source_remediation(data: DemoSourceRemediationIn, current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_city_ledger")), _admin=Depends(require_op("manage_night_audit"))):
    _enforce_perm(current_user, "manage_city_ledger")
    _enforce_perm(current_user, "manage_night_audit")
    _ensure_hotel_context(current_user)
    from core.database import client
    from modules.pms_core.demo_source_remediation import apply
    return await apply(db, client, current_user, data)


class DemoAccountingReviewIn(DemoSourceRemediationIn):
    confirmation: Literal["REVIEW_SYNTHETIC_DEMO_ACCOUNTING_100001_ONLY"]


class DemoCompReconstructionIn(DemoSourceRemediationIn):
    confirmation: Literal["DEFINE_SYNTHETIC_COMP_25_60_ONLY"]


@router.get("/demo-comp-reconstruction/preview")
async def preview_demo_comp_reconstruction(current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_city_ledger")), _admin=Depends(require_op("manage_night_audit"))):
    _enforce_perm(current_user, "manage_city_ledger")
    _enforce_perm(current_user, "manage_night_audit")
    _ensure_hotel_context(current_user)
    from modules.pms_core.demo_comp_reconstruction import preview, public_plan
    return public_plan(await preview(db, current_user.tenant_id))


@router.post("/demo-comp-reconstruction/apply")
async def apply_demo_comp_reconstruction(data: DemoCompReconstructionIn, current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_city_ledger")), _admin=Depends(require_op("manage_night_audit"))):
    _enforce_perm(current_user, "manage_city_ledger")
    _enforce_perm(current_user, "manage_night_audit")
    _ensure_hotel_context(current_user)
    from core.database import client
    from modules.pms_core.demo_comp_reconstruction import apply
    return await apply(db, client, current_user, data)


class DemoPresentationArchiveIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID
    source_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    reason: str = Field(min_length=20, max_length=1000)
    booking_ids: list[str] = Field(min_length=1, max_length=20)
    confirmation: Literal['ARCHIVE_REVIEWED_SYNTHETIC_DEMO_100001_ONLY']

    @field_validator('reason')
    @classmethod
    def meaningful_archive_reason(cls, value):
        if len(value.strip()) < 20:
            raise ValueError('Arşivleme gerekçesini açıkça yazın')
        return value.strip()


@router.get('/demo-presentation-archive/preview')
async def preview_demo_presentation_archive(current_user: User = Depends(get_current_user),
    _perm=Depends(require_op('manage_city_ledger')), _admin=Depends(require_op('manage_night_audit'))):
    _enforce_perm(current_user, 'manage_city_ledger')
    _enforce_perm(current_user, 'manage_night_audit')
    _ensure_hotel_context(current_user)
    from modules.pms_core.demo_presentation_archive import plan, public_plan
    return public_plan(await plan(db, current_user.tenant_id))


@router.post('/demo-presentation-archive/apply')
async def apply_demo_presentation_archive(data: DemoPresentationArchiveIn, current_user: User = Depends(get_current_user),
    _perm=Depends(require_op('manage_city_ledger')), _admin=Depends(require_op('manage_night_audit'))):
    _enforce_perm(current_user, 'manage_city_ledger')
    _enforce_perm(current_user, 'manage_night_audit')
    _ensure_hotel_context(current_user)
    from modules.pms_core.demo_presentation_archive import apply
    return await apply(db, current_user, data)


@router.get('/demo-presentation-archive/provider-cancellation-preview')
async def preview_demo_archive_provider_cancellation(current_user: User = Depends(get_current_user),
    _perm=Depends(require_op('manage_city_ledger')), _admin=Depends(require_op('manage_night_audit'))):
    _enforce_perm(current_user, 'manage_city_ledger')
    _enforce_perm(current_user, 'manage_night_audit')
    _ensure_hotel_context(current_user)
    from domains.channel_manager.providers.exely.archived_cancellation import preview
    return await preview(db, current_user.tenant_id)


@router.get("/demo-accounting-review/preview")
async def preview_demo_accounting_review(current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_city_ledger")), _admin=Depends(require_op("manage_night_audit"))):
    _enforce_perm(current_user, "manage_city_ledger")
    _enforce_perm(current_user, "manage_night_audit")
    _ensure_hotel_context(current_user)
    from modules.pms_core.demo_accounting_review import preview
    return await preview(db, current_user.tenant_id)


@router.post("/demo-accounting-review/apply")
async def apply_demo_accounting_review(data: DemoAccountingReviewIn, current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_city_ledger")), _admin=Depends(require_op("manage_night_audit"))):
    _enforce_perm(current_user, "manage_city_ledger")
    _enforce_perm(current_user, "manage_night_audit")
    _ensure_hotel_context(current_user)
    from core.database import client
    from modules.pms_core.demo_accounting_review import apply
    return await apply(db, client, current_user, data)


class AccountProjectionRepair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    source_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(min_length=10, max_length=2000)
    source_review_reference: str = Field(min_length=10, max_length=1000)
    confirm_sources_authoritative: Literal[True]

    @field_validator("reason", "source_review_reference")
    @classmethod
    def reviewed_text(cls, value):
        if len(value.strip()) < 10:
            raise ValueError("Anlamlı açıklama ve kaynak inceleme referansı gerekli")
        return value.strip()


@router.get("/account-projections/{source}/{account_id}/preview")
async def preview_account_projection(source: Literal["cari_accounts", "city_ledger_accounts"], account_id: str,
    current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_city_ledger"))):
    _enforce_perm(current_user, "manage_city_ledger")
    _ensure_hotel_context(current_user)
    from core.tenant_currency import get_tenant_currency
    from modules.pms_core.account_projection_repair import load_projection_preview

    currency, _ = await get_tenant_currency(current_user.tenant_id)
    _, preview = await load_projection_preview(db, current_user.tenant_id, source, account_id, fallback_currency=currency)
    return preview


@router.post("/account-projections/{source}/{account_id}/repair")
async def repair_account_projection(source: Literal["cari_accounts", "city_ledger_accounts"], account_id: str, data: AccountProjectionRepair,
    current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_city_ledger")),
    _admin=Depends(require_op("manage_night_audit"))):
    _enforce_perm(current_user, "manage_city_ledger")
    _enforce_perm(current_user, "manage_night_audit")
    _ensure_hotel_context(current_user)
    from core.database import client
    from core.tenant_currency import get_tenant_currency
    from modules.pms_core.account_projection_repair import repair_projection

    currency, _ = await get_tenant_currency(current_user.tenant_id)
    return await repair_projection(db, client, current_user, source, account_id, data, fallback_currency=currency)


@router.get("/cari-accounts")
async def list_cari_accounts(current_user: User = Depends(get_current_user)):
    """List all cari (account receivable) accounts, including city ledger accounts."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    accounts = []
    seen_account_ids = set()
    # Eski cari_accounts koleksiyonu
    async for acc in db.cari_accounts.find({"tenant_id": tid}).sort("name", 1):
        account_id = _canonical_cari_account_id(acc)
        if not account_id or account_id in seen_account_ids:
            continue
        seen_account_ids.add(account_id)
        normalized = {key: value for key, value in acc.items() if key != "_id"}
        normalized["id"] = account_id
        normalized["transfer_id"] = _cari_transfer_lookup_id(acc)
        normalized["name"] = _canonical_cari_account_name(acc)
        normalized["balance"] = _cari_balance(acc)
        normalized["account_source"] = "cari_accounts"
        accounts.append(normalized)

    # City Ledger hesaplarını da ekle (folyo dropdown'ında görünsün)
    async for acc in db.city_ledger_accounts.find({"tenant_id": tid, "is_active": {"$ne": False}}).sort("account_name", 1):
        account_id = _canonical_cari_account_id(acc)
        if not account_id or account_id in seen_account_ids:
            continue
        seen_account_ids.add(account_id)
        # cari_accounts formatıyla uyumlu hale getir
        accounts.append(
            {
                "id": account_id,
                "transfer_id": _cari_transfer_lookup_id(acc),
                "name": _canonical_cari_account_name(acc),
                "company_name": acc.get("company_name"),
                "account_type": "city_ledger",
                "account_source": "city_ledger_accounts",
                "currency": acc.get("currency"),
                "balance": acc.get("current_balance", 0),
                "credit_limit": acc.get("credit_limit", 0),
                "tenant_id": tid,
            }
        )

    return {"accounts": accounts}


@router.post("/cari-accounts")
async def create_cari_account(
    data: CariAccountCreate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v97 DW
):
    """Create a new cari account."""
    _enforce_perm(current_user, "post_payment")  # Bug CP Round-4 — financial setup
    _ensure_hotel_context(current_user)
    from core.tenant_currency import get_tenant_currency
    from modules.pms_core.report_money import currency_code

    tid = current_user.tenant_id
    code = data.currency
    if code is None:
        code, _ = await get_tenant_currency(tid)

    account = {
        "id": str(uuid.uuid4()),
        "tenant_id": tid,
        "name": data.name,
        "account_type": data.account_type,
        "company_id": data.company_id,
        "contact_person": data.contact_person,
        "contact_email": data.contact_email,
        "contact_phone": data.contact_phone,
        "credit_limit": data.credit_limit,
        "currency": currency_code(code),
        "payment_terms_days": data.payment_terms_days,
        "balance": 0.0,
        "current_balance": 0.0,
        "status": "active",
        "created_by": current_user.name,
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.cari_accounts.insert_one({**account})

    account.pop("_id", None)
    return {"success": True, "account": account}


@router.get("/cari-accounts/{account_id}/transactions")
async def get_cari_transactions(
    account_id: str,
    current_user: User = Depends(get_current_user),
):
    """Get transactions for a cari account."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    transactions = []
    async for t in db.cari_transactions.find({"cari_account_id": account_id, "tenant_id": tid}, {"_id": 0}).sort("created_at", -1):
        transactions.append(t)

    return {"transactions": transactions}


class CariReconciliation(BaseModel):
    amount: Decimal = Field(..., gt=0, le=1e9, max_digits=12, decimal_places=2, allow_inf_nan=False)
    currency: str | None = Field(None, min_length=2, max_length=3)
    request_id: UUID | None = None
    description: str | None = Field(None, max_length=2000)


@router.post("/cari-accounts/{account_id}/reconcile")
async def reconcile_cari_account(
    account_id: str,
    data: CariReconciliation,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v97 DW
):
    """Reconcile (mahsuplaştır) a cari account - record a payment/offset."""
    _enforce_perm(current_user, "post_payment")  # Bug CP Round-4
    _ensure_hotel_context(current_user)
    from core.booking_atomicity import with_resource_locks
    from core.report_cache import invalidate_receivable_report_caches
    from modules.pms_core.account_projection_repair import load_projection_preview
    from modules.pms_core.enterprise_billing import currency

    tid = current_user.tenant_id
    request_id = data.request_id or uuid.uuid4()
    transaction_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"cari-reconcile:{tid}:{account_id}:{request_id}"))
    expected_currency = currency(data.currency) if data.currency is not None else None
    description = data.description or "Mahsuplaştırma"
    txn_query = {"_id": transaction_id, "tenant_id": tid, "cari_account_id": account_id}

    async def commit(session):
        existing = await db.cari_transactions.find_one(txn_query, {"_id": 0}, session=session)
        if existing:
            if (Decimal(str(existing["amount"])) != data.amount or existing["description"] != description
                    or existing.get("expected_currency") != expected_currency):
                raise HTTPException(409, "İşlem anahtarı farklı bir cari mahsup için kullanılmış")
            return {"success": True, "transaction": existing, "replayed": True}

        account, preview = await load_projection_preview(
            db, tid, "cari_accounts", account_id, fallback_currency="", session=session,
        )
        if account.get("is_active") is False or str(account.get("status") or "active").lower() != "active" or account.get("deleted") or account.get("deleted_at"):
            raise HTTPException(422, "Yalnız aktif cari hesaplara mahsup işlenebilir")
        if not account.get("currency"):
            raise HTTPException(422, "Cari hesabın para birimini doğrulayın")
        code = currency(account["currency"])
        if expected_currency is not None and code != expected_currency:
            raise HTTPException(422, "Cari hesabın para birimi değişti. Hesapları yenileyin.")
        if not preview["repairable"] or preview["needs_repair"]:
            raise HTTPException(422, "Cari hesap bakiyesini kaynak hareketlerle uzlaştırın")
        current_balance = Decimal(str(preview["source_balance"]))
        if data.amount > current_balance:
            raise HTTPException(422, "Mahsuplaştırma tutarı cari bakiyeyi aşamaz")

        txn = {
            "id": transaction_id,
            "tenant_id": tid,
            "cari_account_id": account_id,
            "booking_id": None,
            "transaction_type": "payment",
            "amount": float(data.amount),
            "currency": code,
            "description": description,
            "posted_by": current_user.name or current_user.email,
            "actor_id": current_user.id,
            "created_at": datetime.now(UTC).isoformat(),
            "request_id": str(request_id),
            "expected_currency": expected_currency,
        }
        await stamp_open_business_date(db, tid, txn)
        new_balance = float(current_balance - data.amount)
        changed = await db.cari_accounts.update_one(
            {"_id": account["_id"], "tenant_id": tid},
            {"$set": {"balance": new_balance, "current_balance": new_balance}},
            session=session,
        )
        if changed.matched_count != 1:
            raise HTTPException(409, "Cari hesap değişti. Hesapları yenileyin.")
        await db.cari_transactions.insert_one({"_id": transaction_id, **txn}, session=session)
        return {"success": True, "transaction": txn, "replayed": False}

    result = await with_resource_locks(
        client=db.client, db=db, tenant_id=tid, locks_collection="reservation_financial_locks",
        resources=[("cari_account", account_id)], callback=commit,
    )
    try:
        invalidate_receivable_report_caches(tid)
    except Exception:
        logger.warning("Receivable cache refresh failed after committed cari reconciliation", exc_info=True)
    return result


@router.post("/cari-accounts/{account_id}/transfer-to-agency")
async def transfer_cari_to_agency(
    account_id: str,
    data: CariAgencyTransfer,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v97 DW
):
    """Transfer cari balance to an agency cari account."""
    _enforce_perm(current_user, "post_payment")  # Bug CP Round-4
    _ensure_hotel_context(current_user)

    if account_id == data.cari_account_id:
        raise HTTPException(status_code=422, detail="Kaynak ve hedef cari hesap farklı olmalı")

    from modules.pms_core.cari_agency_transfer import transfer_to_agency

    return await transfer_to_agency(db, current_user, account_id, data)


# ── Available Rooms Endpoint ──


@router.get("/available-rooms")
async def get_available_rooms(
    check_in: str = "",
    check_out: str = "",
    current_user: User = Depends(get_current_user),
):
    """Get available rooms for room change."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    all_rooms = []
    async for r in db.rooms.find({"tenant_id": tid}, {"_id": 0}).sort("room_number", 1):
        all_rooms.append(r)

    if not check_in or not check_out:
        return {"rooms": all_rooms}

    # Validate date format & ordering (her iki tarih varsa)
    try:
        from datetime import date as _date

        ci_d = _date.fromisoformat(check_in[:10])
        co_d = _date.fromisoformat(check_out[:10])
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="check_in ve check_out YYYY-MM-DD formatında olmalı")
    if co_d <= ci_d:
        raise HTTPException(status_code=422, detail="check_out tarihi check_in'den sonra olmalı")

    # Find bookings that overlap the date range
    occupied_room_ids = set()
    async for b in db.bookings.find(
        {
            "tenant_id": tid,
            "status": {"$nin": ["cancelled", "no_show", "checked_out"]},
        },
        {"_id": 0, "room_id": 1, "check_in": 1, "check_out": 1},
    ):
        b_ci = str(b.get("check_in", ""))[:10]
        b_co = str(b.get("check_out", ""))[:10]
        if b_ci < check_out and b_co > check_in:
            if b.get("room_id"):
                occupied_room_ids.add(b["room_id"])

    available = [r for r in all_rooms if r.get("id") not in occupied_room_ids]
    return {"rooms": available, "all_rooms": all_rooms}


# ── Group Booking Endpoints ──


@router.post("/group-bookings")
async def create_group_booking(
    data: GroupBookingCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Create a new group booking.

    İki mod desteklenir (ikisi aynı çağrıda birleştirilebilir):
      1) `booking_ids`  — mevcut bireysel rezervasyonları seç ve grupla.
      2) `new_bookings` — grup adıyla aynı anda N adet yeni rezervasyon
         yarat ve gruba bağla. Her satır için (yoksa) misafir kaydı
         placeholder e-posta ile açılır, sonra standart rezervasyon
         servisi (`CreateReservationService`) çağrılır.
    """
    _enforce_perm(current_user, "create_booking")  # Bug CP Round-4
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    if not data.group_name.strip():
        raise HTTPException(status_code=400, detail="Grup adı boş olamaz")

    # ── Aşama 1: TÜM girdileri yazma yapmadan önce doğrula ──
    # (Kısmi yazılmış grup oluşturmamak için).
    for idx, row in enumerate(data.new_bookings, start=1):
        if not row.guest_name.strip():
            raise HTTPException(status_code=400, detail=f"{idx}. satır: misafir adı zorunlu")
        if row.total_amount <= 0:
            raise HTTPException(status_code=400, detail=f"{idx}. satır ({row.guest_name}): geçerli bir tutar girin")
        try:
            ci_dt = datetime.fromisoformat(row.check_in.replace("Z", "+00:00"))
            co_dt = datetime.fromisoformat(row.check_out.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"{idx}. satır: tarih formatı geçersiz")
        if co_dt <= ci_dt:
            raise HTTPException(status_code=400, detail=f"{idx}. satır: çıkış tarihi giriş tarihinden sonra olmalı")

    # Tüm odaları toplu doğrula (tenant scope)
    requested_room_ids = list({r.room_id for r in data.new_bookings})
    if requested_room_ids:
        valid_room_ids = {r["id"] async for r in db.rooms.find({"id": {"$in": requested_room_ids}, "tenant_id": tid}, {"id": 1})}
        for idx, row in enumerate(data.new_bookings, start=1):
            if row.room_id not in valid_room_ids:
                raise HTTPException(status_code=404, detail=f"{idx}. satır: oda bulunamadı")

    # Mevcut booking_ids'i tenant kapsamında doğrula
    valid_existing_ids: list[str] = []
    if data.booking_ids:
        existing_docs = [
            document
            async for document in db.bookings.find(
                {"id": {"$in": list(set(data.booking_ids))}, "tenant_id": tid},
                {"_id": 0, "id": 1, "status": 1, "check_out": 1},
            )
        ]
        valid_existing_ids = [document["id"] for document in existing_docs]
        missing = set(data.booking_ids) - set(valid_existing_ids)
        if missing:
            raise HTTPException(
                status_code=404,
                detail=f"Bu rezervasyonlar bulunamadı veya yetkiniz yok: {', '.join(list(missing)[:3])}",
            )
        business_date = await ensure_business_date_initialized(db, tid)
        historical_ids = [document["id"] for document in existing_docs if reservation_is_historical(document, business_date["business_date"])]
        if historical_ids:
            raise HTTPException(
                status_code=409,
                detail=f"Geçmiş rezervasyonlar gruba eklenemez: {', '.join(historical_ids[:3])}",
            )

    if not data.new_bookings and not valid_existing_ids:
        raise HTTPException(status_code=400, detail="Grup için en az 1 rezervasyon gerekli")

    # ── Aşama 2: Yeni rezervasyonları yarat (failure'da geri al) ──
    created_guest_ids: list[str] = []
    new_booking_ids: list[str] = []
    try:
        for idx, row in enumerate(data.new_bookings, start=1):
            guest_id = str(uuid.uuid4())
            from security.guest_write import encrypt_guest_insert

            _guest_doc = encrypt_guest_insert(
                {
                    "id": guest_id,
                    "tenant_id": tid,
                    "name": row.guest_name.strip(),
                    "email": f"group-{guest_id[:8]}@placeholder.local",
                    "phone": "",
                    "id_number": "",
                    "vip_status": False,
                    "loyalty_points": 0,
                    "total_stays": 0,
                    "total_spend": 0.0,
                    "created_at": datetime.now(UTC).isoformat(),
                }
            )
            await db.guests.insert_one(_guest_doc)
            created_guest_ids.append(guest_id)

            booking_data = BookingCreate(
                guest_id=guest_id,
                room_id=row.room_id,
                check_in=row.check_in,
                check_out=row.check_out,
                adults=max(1, row.adults),
                children=max(0, row.children),
                guests_count=max(1, row.adults + row.children),
                total_amount=row.total_amount,
                channel="direct",
                source_channel="direct",
                origin="ui-group",
            )
            sub_request = _request_with_idempotency_key(request, str(uuid.uuid4()))
            result = await _create_reservation_service.create(booking_data, current_user, sub_request)
            bid = result.get("booking_id") or result.get("id") or (result.get("booking") or {}).get("id")
            if not bid:
                raise HTTPException(
                    status_code=500,
                    detail=f"{idx}. satır rezervasyon ID'si alınamadı",
                )
            new_booking_ids.append(bid)
    except Exception as exc:
        # Compensating: önceden yarattıklarını sil
        if new_booking_ids:
            await db.bookings.delete_many({"id": {"$in": new_booking_ids}, "tenant_id": tid})
        if created_guest_ids:
            await db.guests.delete_many({"id": {"$in": created_guest_ids}, "tenant_id": tid})
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(status_code=500, detail=f"Grup oluşturulurken hata: {exc}") from exc

    # Birleştir (tekrarlananları at, var olanları başa al)
    all_booking_ids = list(dict.fromkeys([*valid_existing_ids, *new_booking_ids]))

    # 3) Grubu oluştur
    group_id = str(uuid.uuid4())
    group = {
        "id": group_id,
        "tenant_id": tid,
        "group_name": data.group_name.strip(),
        "booking_ids": all_booking_ids,
        "status": "active",
        "total_rooms": len(all_booking_ids),
        "created_by": current_user.name,
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.group_bookings.insert_one({**group})

    # 4) Her bookinge group_booking_id damgala
    for bid in all_booking_ids:
        await db.bookings.update_one(
            {"id": bid, "tenant_id": tid},
            {"$set": {"group_booking_id": group_id}},
        )

    group.pop("_id", None)
    _invalidate_group_bookings_cache(tid)
    return {
        "success": True,
        "group": group,
        "created_booking_ids": new_booking_ids,
    }


async def _enrich_group_booking_rooms(bookings: list[dict], tenant_id: str) -> None:
    """Resolve the current assigned room without exposing another hotel's rooms."""
    room_ids = list({b["room_id"] for b in bookings if b.get("room_id")})
    rooms = {}
    if room_ids:
        rooms = {r["id"]: r async for r in db.rooms.find(
            {"tenant_id": tenant_id, "id": {"$in": room_ids}},
            {"_id": 0, "id": 1, "room_number": 1, "room_type": 1},
        )}
    for booking in bookings:
        room = rooms.get(booking.get("room_id"))
        # Do not retain a stale denormalized number after a room reassignment.
        booking["room_number"] = room.get("room_number") if room else None
        if room:
            booking["room_type"] = room.get("room_type")


@router.get("/group-bookings")
async def list_group_bookings(
    current_user: User = Depends(get_current_user),
    nocache: bool = False,
):
    """List all group bookings (single-query bucket; N+1 yok).

    Önceki sürüm her grup için ayrı bookings.find() yapıyordu (50 grup =
    50 sorgu). Şimdi tüm booking_ids tek bir $in sorgusunda çekilip
    Python tarafında group_id'ye göre bucket'lanır.
    """
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    cache_key = _gb_cache_key(tid)
    if not nocache:
        cached = _gb_cache.get(cache_key)
        if cached is not None:
            return cached

    # 1) Tüm grupları çek
    groups: list[dict] = []
    all_booking_ids: list[str] = []
    async for g in db.group_bookings.find({"tenant_id": tid}, {"_id": 0}).sort("created_at", -1):
        bids = g.get("booking_ids") or []
        all_booking_ids.extend(bids)
        groups.append(g)

    # 2) Tüm bookings'i tek $in sorgusunda al
    bookings_by_id: dict[str, dict] = {}
    if all_booking_ids:
        async for b in db.bookings.find({"id": {"$in": all_booking_ids}, "tenant_id": tid}, {"_id": 0}):
            bookings_by_id[b["id"]] = b

    await _enrich_group_booking_rooms(list(bookings_by_id.values()), tid)

    # 3) Bucket: her gruba kendi rezervasyonlarını ata + toplamları hesapla
    for g in groups:
        bks = [bookings_by_id[bid] for bid in (g.get("booking_ids") or []) if bid in bookings_by_id]
        g["bookings"] = bks
        g["total_amount"] = sum(b.get("total_amount", 0) for b in bks)
        g["total_paid"] = sum(b.get("paid_amount", 0) for b in bks)

    payload = {"groups": groups}
    _gb_cache.set(cache_key, payload, ttl=_GROUP_BOOKINGS_CACHE_TTL)
    return payload


@router.get("/group-bookings/{group_id}")
async def get_group_booking_detail(
    group_id: str,
    current_user: User = Depends(get_current_user),
):
    """Get detailed group booking info."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    group = await db.group_bookings.find_one({"id": group_id, "tenant_id": tid}, {"_id": 0})
    if not group:
        raise HTTPException(status_code=404, detail="Grup rezervasyon bulunamadi")

    from security.encrypted_lookup import decrypt_booking_doc, decrypt_guest_doc

    bookings_list = []
    async for b in db.bookings.find({"id": {"$in": group.get("booking_ids", [])}, "tenant_id": tid}, {"_id": 0}):
        # PII at-rest: decrypt the booking (guest_email/guest_phone) and the joined
        # guest doc before returning so clients never receive AES envelopes or
        # internal blind-index tokens.
        b = decrypt_booking_doc(b)
        guest = None
        if b.get("guest_id"):
            guest = decrypt_guest_doc(await db.guests.find_one({"id": b["guest_id"], "tenant_id": tid}, {"_id": 0}))
        b["guest_detail"] = guest
        bookings_list.append(b)

    await _enrich_group_booking_rooms(bookings_list, tid)
    group["bookings"] = bookings_list
    group["total_amount"] = sum(b.get("total_amount", 0) for b in bookings_list)
    group["total_paid"] = sum(b.get("paid_amount", 0) for b in bookings_list)
    return group


@router.post("/group-bookings/{group_id}/add-room")
async def add_room_to_group(
    group_id: str,
    data: GroupBookingAddRoom,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Add a booking/room to a group."""
    _enforce_perm(current_user, "create_booking")  # Bug CP Round-4
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    group = await db.group_bookings.find_one({"id": group_id, "tenant_id": tid}, {"_id": 0})
    if not group:
        raise HTTPException(status_code=404, detail="Grup bulunamadi")

    booking = await db.bookings.find_one({"id": data.booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadi")
    await ensure_reservation_mutable(db, tid, booking)

    existing_ids = group.get("booking_ids", [])
    if data.booking_id not in existing_ids:
        existing_ids.append(data.booking_id)
        await db.group_bookings.update_one(
            {"id": group_id, "tenant_id": tid},
            {"$set": {"booking_ids": existing_ids, "total_rooms": len(existing_ids)}},
        )
        await db.bookings.update_one(
            {"id": data.booking_id, "tenant_id": tid},
            {"$set": {"group_booking_id": group_id}},
        )

    _invalidate_group_bookings_cache(tid)
    return {"success": True}


@router.post("/group-bookings/{group_id}/check-in-all")
async def group_check_in_all(
    group_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Check-in all reservations in a group — each via atomic transaction."""
    _enforce_perm(current_user, "checkin")  # Bug CP Round-4
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    group = await db.group_bookings.find_one({"id": group_id, "tenant_id": tid}, {"_id": 0})
    if not group:
        raise HTTPException(status_code=404, detail="Grup bulunamadi")

    from core.atomic_checkin_checkout import CheckInError, check_in_booking_atomic
    from routers.webhook_retry_service import schedule_emit_reservation_updated

    group_booking_ids = list(dict.fromkeys(group.get("booking_ids") or []))
    group_bookings = {
        item["id"]: item
        async for item in db.bookings.find(
            {"id": {"$in": group_booking_ids}, "tenant_id": tid},
            {"_id": 0, "id": 1, "status": 1, "check_out": 1},
        )
    }
    business_date = await ensure_business_date_initialized(db, tid)
    checked_in = 0
    already_checked_in = 0
    errors = []
    for bid in group_booking_ids:
        booking = group_bookings.get(bid)
        if not booking:
            errors.append({"booking_id": bid, "error": "Bağlı rezervasyon bulunamadı"})
            continue
        if booking.get("status") == "checked_in":
            already_checked_in += 1
            continue
        if reservation_is_historical(booking, business_date["business_date"]):
            errors.append({"booking_id": bid, "error": "Geçmiş rezervasyon salt okunurdur"})
            continue
        try:
            await check_in_booking_atomic(
                booking_id=bid,
                tenant_id=tid,
                actor_id=current_user.id,
                actor_name=current_user.name,
            )
            checked_in += 1
            # Acente webhook: grup içinden tek tek emit (her booking ayrı agency olabilir)
            schedule_emit_reservation_updated(tid, bid, "checked_in", {"group_id": group_id})
        except CheckInError as e:
            if await db.bookings.find_one({"id": bid, "tenant_id": tid, "status": "checked_in"}, {"_id": 1}):
                already_checked_in += 1
            else:
                errors.append({"booking_id": bid, "error": str(e)})

    _invalidate_group_bookings_cache(tid)
    return {"success": True, "checked_in_count": checked_in, "already_checked_in_count": already_checked_in, "errors": errors}


@router.post("/group-bookings/{group_id}/check-out-all")
async def group_check_out_all(
    group_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Check-out all reservations in a group — each via atomic transaction."""
    _enforce_perm(current_user, "checkout")  # Bug CP Round-4
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    group = await db.group_bookings.find_one({"id": group_id, "tenant_id": tid}, {"_id": 0})
    if not group:
        raise HTTPException(status_code=404, detail="Grup bulunamadi")

    from core.atomic_checkin_checkout import CheckOutError, UnsettledGroupPayers, check_out_booking_atomic
    from routers.webhook_retry_service import schedule_emit_reservation_updated

    group_booking_ids = list(group.get("booking_ids", []))
    group_bookings = {
        item["id"]: item
        async for item in db.bookings.find(
            {"id": {"$in": group_booking_ids}, "tenant_id": tid},
            {"_id": 0, "id": 1, "status": 1, "check_out": 1},
        )
    }
    business_date = await ensure_business_date_initialized(db, tid)
    checked_out = 0
    already_checked_out = 0
    errors = []
    for bid in group_booking_ids:
        booking = group_bookings.get(bid)
        if not booking:
            errors.append({"booking_id": bid, "error": "Gruba bağlı rezervasyon bulunamadı"})
            continue
        if booking.get("status") == "checked_out":
            already_checked_out += 1
            continue
        if reservation_is_historical(booking, business_date["business_date"]):
            errors.append({"booking_id": bid, "error": "Geçmiş rezervasyon salt okunurdur"})
            continue
        try:
            await check_out_booking_atomic(
                booking_id=bid,
                tenant_id=tid,
                actor_id=current_user.id,
                actor_name=current_user.name,
                require_settled_payers=True,
            )
            checked_out += 1
            # Acente webhook: grup içinden tek tek emit (her booking ayrı agency olabilir)
            schedule_emit_reservation_updated(tid, bid, "checked_out", {"group_id": group_id})
        except UnsettledGroupPayers as e:
            errors.append({"booking_id": bid, "error": str(e), "folios": e.folios})
        except CheckOutError as e:
            if await db.bookings.find_one({"id": bid, "tenant_id": tid, "status": "checked_out"}, {"_id": 1}):
                already_checked_out += 1
            else:
                errors.append({"booking_id": bid, "error": str(e)})

    _invalidate_group_bookings_cache(tid)
    return {"success": True, "checked_out_count": checked_out,
            "already_checked_out_count": already_checked_out, "errors": errors}


# ── Communication Log Endpoints ──


@router.post("/reservations/{booking_id}/communication")
async def add_communication_log(
    booking_id: str,
    data: CommunicationLogCreate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v97 DW
):
    """Add a communication log entry for a reservation."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    log_entry = {
        "id": str(uuid.uuid4()),
        "tenant_id": tid,
        "booking_id": booking_id,
        "channel": data.channel,
        "direction": data.direction,
        "subject": data.subject,
        "content": data.content,
        "recipient": data.recipient,
        "sent_by": current_user.name,
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db.communication_logs.insert_one({**log_entry})

    await _log_activity(
        tid,
        booking_id,
        "communication_logged",
        current_user.name,
        {
            "channel": data.channel,
            "direction": data.direction,
        },
    )

    log_entry.pop("_id", None)
    return {"success": True, "log": log_entry}


@router.get("/reservations/{booking_id}/communication")
async def get_communication_logs(
    booking_id: str,
    current_user: User = Depends(get_current_user),
):
    """Get communication log for a reservation."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    logs = []
    async for entry in db.communication_logs.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0}).sort("created_at", -1):
        logs.append(entry)

    return {"logs": logs}


# ── Deposit Management Endpoints ──


@router.get("/reservations/{booking_id}/deposits")
async def get_deposits(
    booking_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_folio")),  # depozito misafir ödeme verisidir
):
    """Get deposits for a reservation."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    deposits = []
    async for d in db.deposits.find({"booking_id": booking_id, "tenant_id": tid}, {"_id": 0}).sort("created_at", -1):
        deposits.append(d)

    return {"deposits": deposits}


@router.post("/reservations/{booking_id}/refund-deposit")
async def refund_deposit(
    booking_id: str,
    data: DepositRefund,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),  # v97 DW
):
    """Refund a deposit."""
    _enforce_perm(current_user, "post_payment")  # Bug CP Round-3 — refund treated as payment-class mutation
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id
    key, digest = _deposit_intent(data, tid, booking_id, "refund")
    prior = await _replay_deposit(db, tid, key, digest)
    if prior:
        await _run_post_commit_hook(lambda: _refresh_deposit_reports(tid), operation="deposit_refund_replay_reports")
        await _run_post_commit_hook(lambda: _refresh_cached_folio_balance(tid, prior["payment"]["folio_id"]), operation="deposit_refund_replay_balance")
        return prior

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadi")

    deposit = await db.deposits.find_one(
        {
            "id": data.deposit_id,
            "booking_id": booking_id,
            "tenant_id": tid,
        },
        {"_id": 0},
    )
    if not deposit:
        raise HTTPException(status_code=404, detail="Depozito bulunamadi")
    if deposit.get("status") == "refunded":
        raise HTTPException(status_code=400, detail="Depozito tamamen iade edilmis")

    _deposit_amount, _refunded_before, refundable_amount = _deposit_remaining(deposit)
    if refundable_amount <= 0:
        raise HTTPException(status_code=400, detail="Depozito tamamen iade edilmis")
    if data.refund_amount > refundable_amount:
        raise HTTPException(
            status_code=400,
            detail="Iade tutari kalan depozito bakiyesinden buyuk olamaz",
        )

    dedup = await claim_short_window_dedup(
        db,
        tenant_id=tid,
        scope=f"deposit_refund:booking:{booking_id}:deposit:{data.deposit_id}",
        fingerprint=f"{round(float(data.refund_amount), 2)}|{data.refund_method}",
    )
    if dedup["status"] == "duplicate":
        raise HTTPException(
            status_code=409,
            detail="Olası çift iade: aynı işlem saniyeler içinde tekrar gönderildi",
        )
    dedup_lock_id = dedup["lock_id"]

    now = datetime.now(UTC).isoformat()
    refund_id = str(uuid.uuid4())
    payment_id = str(uuid.uuid4())

    async def _commit(session):
        prior = await _replay_deposit(db, tid, key, digest, session=session)
        if prior:
            return prior
        current_booking = await db.bookings.find_one(
            {"id": booking_id, "tenant_id": tid},
            {"_id": 0},
            session=session,
        )
        if not current_booking:
            raise HTTPException(status_code=404, detail="Rezervasyon bulunamadi")

        current_deposit = await db.deposits.find_one(
            {"id": data.deposit_id, "booking_id": booking_id, "tenant_id": tid},
            {"_id": 0},
            session=session,
        )
        if not current_deposit:
            raise HTTPException(status_code=404, detail="Depozito bulunamadi")
        if current_deposit.get("status") == "refunded":
            raise HTTPException(status_code=400, detail="Depozito tamamen iade edilmis")

        current_amount, current_refunded, current_refundable = _deposit_remaining(current_deposit)
        if current_refundable <= 0:
            raise HTTPException(status_code=400, detail="Depozito tamamen iade edilmis")
        if data.refund_amount > current_refundable:
            raise HTTPException(
                status_code=400,
                detail="Iade tutari kalan depozito bakiyesinden buyuk olamaz",
            )

        if not current_deposit.get("folio_id"):
            # Legacy rows may omit the window, but must never silently choose
            # one of several open folios for a refund.
            from modules.pms_core.folio_selection import select_booking_folio

            await select_booking_folio(db, tid, booking_id, session=session)
        folio = await _ensure_reservation_folio(
            tid,
            current_booking,
            preferred_folio_id=current_deposit.get("folio_id"),
            session=session,
        )
        currency = str(
            current_deposit.get("currency")
            or current_booking.get("currency")
            or folio.get("currency")
            or ""
        ).upper()

        from modules.pms_core.enterprise_billing import require_cent_currency
        currency = require_cent_currency(currency)
        if folio.get("currency") and require_cent_currency(folio["currency"]) != currency:
            raise HTTPException(409, "Depozito iadesi ve kaynak folyo para birimleri uyuşmuyor")

        refund = {
            "id": refund_id,
            "payment_id": payment_id,
            "folio_id": folio["id"],
            "tenant_id": tid,
            "booking_id": booking_id,
            "deposit_id": data.deposit_id,
            "refund_amount": data.refund_amount,
            "currency": currency,
            "refund_method": data.refund_method,
            "reason": data.reason,
            "status": "refunded",
            "refunded_by": current_user.name,
            "refunded_at": now,
        }
        await db.deposit_refunds.insert_one({**refund}, session=session)

        payment = {
            "id": payment_id,
            "tenant_id": tid,
            "folio_id": folio["id"],
            "booking_id": booking_id,
            "deposit_id": data.deposit_id,
            "deposit_refund_id": refund_id,
            "amount": -round(data.refund_amount, 2),
            "currency": currency,
            "method": data.refund_method,
            "payment_type": "refund",
            "status": "refunded",
            "reference": f"deposit-refund:{refund_id}",
            "notes": data.reason,
            "processed_by": current_user.name,
            "processed_at": now,
            "voided": False,
        }
        await stamp_open_business_date(db, tid, payment)
        cash_snapshot, refunded_reporting_total = _deposit_cashier_snapshot(payment, source=current_deposit,
            refunded_total=round(current_refunded + data.refund_amount, 2))
        await db.payments.insert_one({**payment}, session=session)
        await _append_deposit_cashier(current_user, payment, cash_snapshot, session=session)

        refunded_total = round(current_refunded + data.refund_amount, 2)
        remaining = round(max(0.0, current_amount - refunded_total), 2)
        new_status = "refunded" if remaining == 0 else "partially_refunded"
        await db.deposits.update_one(
            {
                "id": data.deposit_id,
                "booking_id": booking_id,
                "tenant_id": tid,
            },
            {"$set": {"status": new_status, "refunded_amount": refunded_total,
                "refunded_reporting_amount": refunded_reporting_total}},
            session=session,
        )

        paid_amount = round(
            max(
                0.0,
                float(current_booking.get("paid_amount", 0) or 0) - data.refund_amount,
            ),
            2,
        )
        await db.bookings.update_one(
            {"id": booking_id, "tenant_id": tid},
            {"$set": {"paid_amount": paid_amount}},
            session=session,
        )

        refund.pop("_id", None)
        payment.pop("_id", None)
        result = {
            "success": True,
            "replayed": False,
            "refund": refund,
            "payment": payment,
            "remaining_amount": remaining,
        }
        await _remember_deposit(db, current_user, key, digest, booking_id, "refunded", result, session=session)
        return result

    try:
        result = await _run_reservation_financial_transaction(
            tenant_id=tid,
            booking_id=booking_id,
            resources=[("deposit", data.deposit_id)],
            callback=_commit,
        )
    except DuplicateKeyError:
        await _release_dedup_safely(dedup_lock_id, operation="refund_deposit")
        raise HTTPException(
            status_code=409,
            detail="Depozito iadesi eşzamanlı veya tekrarlanan işlem nedeniyle tamamlanamadı",
        ) from None
    except Exception as exc:
        await _release_dedup_safely(dedup_lock_id, operation="refund_deposit")
        from core.booking_atomicity import is_replica_set_unavailable
        if is_replica_set_unavailable(exc):
            raise HTTPException(503, "Depozito iadesi için Mongo transaction desteği gerekli") from exc
        raise

    await _run_post_commit_hook(lambda: _refresh_deposit_reports(tid), operation="refund_deposit_reports")
    await _run_post_commit_hook(
        lambda: _refresh_cached_folio_balance(tid, result["payment"]["folio_id"]),
        operation="refund_deposit_folio_balance",
    )
    if result.get("replayed"):
        return result

    await _run_post_commit_hook(
        lambda: _log_activity(
            tid,
            booking_id,
            "deposit_refunded",
            current_user.name,
            {
                "deposit_id": data.deposit_id,
                "refund_amount": data.refund_amount,
                "currency": result["payment"]["currency"],
            },
        ),
        operation="refund_deposit_activity",
    )

    async def _emit_webhook():
        from routers.webhook_retry_service import schedule_emit_reservation_updated

        schedule_emit_reservation_updated(
            tid,
            booking_id,
            "payment_refunded",
            {
                "payment_id": result["payment"]["id"],
                "amount": data.refund_amount,
                "currency": result["payment"]["currency"],
                "method": data.refund_method,
                "payment_type": "refund",
            },
        )

    await _run_post_commit_hook(
        _emit_webhook,
        operation="refund_deposit_webhook",
    )
    return result


@router.get("/deposits/all")
async def list_all_deposits(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_folio")),  # personel ve kat hizmetleri okuyamaz
):
    """List all deposits across all reservations."""
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    from core.guest_name_utils import canonical_guest_name, display_guest_name

    deposits = await db.deposits.find({"tenant_id": tid}, {"_id": 0}).sort("created_at", -1).to_list(5000)
    booking_ids = list({d.get("booking_id") for d in deposits if d.get("booking_id")})
    bookings = await db.bookings.find(
        {"id": {"$in": booking_ids}, "tenant_id": tid},
        {"_id": 0, "id": 1, "guest_id": 1, "guest_name": 1, "room_number": 1, "check_in": 1, "check_out": 1, "currency": 1},
    ).to_list(len(booking_ids) or 1)
    bookings_by_id = {booking.get("id"): booking for booking in bookings}

    guest_ids = list({booking.get("guest_id") for booking in bookings if booking.get("guest_id")})
    guests = await db.guests.find(
        {"id": {"$in": guest_ids}, "tenant_id": tid},
        {"_id": 0, "id": 1, "name": 1, "full_name": 1, "first_name": 1, "last_name": 1},
    ).to_list(len(guest_ids) or 1)
    guests_by_id = {guest.get("id"): guest for guest in guests}

    for deposit in deposits:
        booking = bookings_by_id.get(deposit.get("booking_id"))
        if not booking:
            deposit["guest_name"] = display_guest_name(deposit.get("guest_name"), None)
            deposit["currency"] = str(deposit.get("currency") or "TRY").upper()
            continue

        guest_id = booking.get("guest_id")
        guest_name = canonical_guest_name(guests_by_id.get(guest_id)) or booking.get("guest_name")
        deposit["guest_name"] = display_guest_name(guest_name, guest_id)
        deposit["room_number"] = booking.get("room_number")
        # Legacy deposit rows did not persist currency. Enrich them from
        # their reservation so foreign-currency deposits are never shown
        # or aggregated as TRY.
        deposit["currency"] = str(deposit.get("currency") or booking.get("currency") or "TRY").upper()

    return {"deposits": deposits}


class ReservationGuestCreate(BaseModel):
    """Guest fields accepted when linking another occupant to a reservation."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=2, max_length=200)
    email: str = Field("", max_length=320)
    phone: str = Field("", max_length=40)
    id_type: str = Field("tc_kimlik", max_length=40)
    id_number: str = Field("", max_length=80)
    nationality: str = Field("TR", max_length=80)
    date_of_birth: str = Field("", max_length=20)
    gender: str = Field("", max_length=40)
    address: str = Field("", max_length=1000)
    city: str = Field("", max_length=160)
    country: str = Field("", max_length=160)
    notes: str = Field("", max_length=2000)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = " ".join(value.strip().split())
        if len(cleaned) < 2:
            raise ValueError("Misafir adı en az 2 karakter olmalıdır")
        return cleaned

    @field_validator(
        "email",
        "phone",
        "id_type",
        "id_number",
        "nationality",
        "date_of_birth",
        "gender",
        "address",
        "city",
        "country",
        "notes",
    )
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()


@router.post("/reservations/{booking_id}/guests")
async def add_reservation_guest(
    booking_id: str,
    data: ReservationGuestCreate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
):
    _enforce_perm(current_user, "edit_booking")
    _ensure_hotel_context(current_user)
    tid = current_user.tenant_id

    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    await ensure_reservation_mutable(db, tid, booking)

    from routers.pms_guests import _encrypt_guest

    candidate = data.model_dump()
    if candidate.get("id_type") == "passport" and candidate.get("id_number"):
        candidate["passport_number"] = candidate["id_number"]

    existing_guest = await find_existing_guest_by_identity(db.guests, tid, candidate)
    created = existing_guest is None
    if existing_guest:
        ensure_document_owner_matches(existing_guest, candidate)
        guest_id = existing_guest["id"]
    else:
        ensure_valid_national_id(candidate)
        guest_id = f"GST-{uuid.uuid4().hex[:8].upper()}"
        guest = {
            **candidate,
            "id": guest_id,
            "tenant_id": tid,
            "created_at": datetime.now(UTC).isoformat(),
            "total_stays": 0,
            "total_spend": 0.0,
        }
        from security.search_normalize import normalized_set_for_update

        normalized = normalized_set_for_update(guest, collection="guests")
        guest = _encrypt_guest(guest)
        guest.update(normalized)
        await db.guests.insert_one(guest)

    already_linked = guest_id == booking.get("guest_id") or bool(
        await db.booking_guests.find_one(
            {"tenant_id": tid, "booking_id": booking_id, "guest_id": guest_id},
            {"_id": 0, "id": 1},
        )
    )
    if already_linked:
        return {
            "status": "ok",
            "guest_id": guest_id,
            "created": created,
            "linked": False,
            "already_linked": True,
        }

    await db.booking_guests.insert_one(
        {
            "id": f"BG-{uuid.uuid4().hex[:8].upper()}",
            "tenant_id": tid,
            "booking_id": booking_id,
            "guest_id": guest_id,
            "created_at": datetime.now(UTC).isoformat(),
        }
    )

    # Oda zaten giriş yaptıysa sonradan eklenen kişi de ayrı bir yasal KBS
    # kaydıdır. Ana rezervasyonun daha önce bildirilmiş olması bu misafiri
    # kapsamaz; kişi bazlı kuyruk anahtarıyla otomatik bildirimi başlat.
    if booking.get("status") == "checked_in":
        from core.kbs_auto_enqueue import auto_enqueue_kbs

        await auto_enqueue_kbs(
            tid,
            booking_id,
            action="checkin",
            actor=f"user:reservation_guest_added:{current_user.id}",
            target_guest_id=guest_id,
        )

    return {
        "status": "ok",
        "guest_id": guest_id,
        "created": created,
        "linked": True,
        "already_linked": False,
    }


@router.delete("/reservations/{booking_id}/guests/{guest_id}")
async def unlink_reservation_guest(
    booking_id: str,
    guest_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
):
    _enforce_perm(current_user, "edit_booking")
    tid = current_user.tenant_id
    booking = await db.bookings.find_one({"id": booking_id, "tenant_id": tid}, {"_id": 0})
    if not booking:
        raise HTTPException(status_code=404, detail="Rezervasyon bulunamadı")
    await ensure_reservation_mutable(db, tid, booking)

    if guest_id == booking.get("guest_id"):
        await db.bookings.update_one({"id": booking_id, "tenant_id": tid}, {"$set": {"guest_id": None}})
    else:
        await db.booking_guests.delete_many({"booking_id": booking_id, "tenant_id": tid, "guest_id": guest_id})
    return {"status": "ok"}


@router.post("/{booking_id}/guests/{guest_id}/checkout", response_model=dict, include_in_schema=False)
@router.post(
    "/reservations/{booking_id}/guests/{guest_id}/checkout",
    response_model=dict,
    summary="Checkout a specific guest",
    description="Marks a specific guest as checked out and enqueues a KBS checkout job.",
)
async def checkout_reservation_guest(
    booking_id: str,
    guest_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
):
    _enforce_perm(current_user, "checkout")
    _ensure_hotel_context(current_user)
    tenant_id = current_user.tenant_id

    from core.kbs_auto_enqueue import auto_enqueue_kbs

    checkout_date = await record_individual_departure(db, tenant_id, booking_id, guest_id)
    await auto_enqueue_kbs(tenant_id, booking_id, action="checkout", actor="user:manual_guest_checkout", target_guest_id=guest_id)

    return {"status": "ok", "checkout_date": checkout_date}
