"""
NA-001 / NA-002: Night Audit Hardening — Financial Close Engine
================================================================
State-machine driven night audit with:
  - Run-level orchestration (night_audit_runs)
  - Item-level transactional posting (night_audit_run_items)
  - Idempotent duplicate prevention (unique indexes on folio_charges)
  - Business date roll ONLY after verified successful close
  - Stale run detection, resume, and abort capabilities

Stages: validating → candidate_build → posting_charges → reconciling → rolling_date → completed
Status: pending → running → (blocked | failed | completed | partial_recovery_required)

"Date roll is a result, not a starting point."
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from datetime import date as dt_date
from typing import Any
from zoneinfo import ZoneInfo

from pymongo import ReadPreference
from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core.business_date_service import ensure_business_date_initialized
from core.channel_mapping_issues import load_mapping_issues, mapping_close_blocker
from core.channel_room_charge_pricing import calculate_room_charge
from core.database import client, db

logger = logging.getLogger("core.night_audit_hardened")

# ── Constants ──────────────────────────────────────────────────
STALE_THRESHOLD_SECONDS = 900  # 15 min without heartbeat = stale
DEFAULT_PROPERTY = "default"
DEFAULT_CURRENCY = "TRY"
VAT_RATE = 0.10
# Yalnız config okunamazsa kullanılacak yasal genel oran. Tenant'ın tarihli
# ayarı normal akışta tek doğruluk kaynağıdır.
ACCOMMODATION_TAX_RATE = 0.02

# Status
S_RUNNING = "running"
S_BLOCKED = "blocked"
S_FAILED = "failed"
S_COMPLETED = "completed"
S_PARTIAL = "partial_recovery_required"

# Stage
ST_VALIDATING = "validating"
ST_CANDIDATE = "candidate_build"
ST_POSTING = "posting_charges"
ST_RECONCILING = "reconciling"
ST_ROLLING = "rolling_date"
ST_COMPLETED = "completed"

# Item status
IS_PENDING = "pending"
IS_POSTED = "posted"
IS_SKIPPED = "skipped"
IS_FAILED = "failed"


def _now():
    return datetime.now(UTC)


def _now_iso():
    return _now().isoformat()


def _next_date(d: str) -> str:
    return (dt_date.fromisoformat(d) + timedelta(days=1)).isoformat()


def _money_breakdown(items: list[dict], field: str) -> dict[str, float]:
    totals: dict[str, float] = {}
    for item in items:
        currency = str(item.get("currency") or DEFAULT_CURRENCY).strip().upper()
        if len(currency) != 3 or not currency.isalpha():
            currency = DEFAULT_CURRENCY
        totals[currency] = totals.get(currency, 0.0) + float(item.get(field) or 0)
    return {code: round(amount, 2) for code, amount in sorted(totals.items()) if round(amount, 2) != 0}


def _normalize_booking_date(value: Any) -> dt_date | None:
    """Normalize date-only and ISO timestamp booking fields without string ordering."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, dt_date):
        return value
    if not isinstance(value, str):
        return None

    candidate = value.strip()
    if len(candidate) < 10:
        return None
    try:
        return dt_date.fromisoformat(candidate[:10])
    except ValueError:
        return None


def _partition_due_bookings(
    bookings: list[dict[str, Any]],
    field_name: str,
    business_date: str,
    *,
    include_business_date: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    target_date = dt_date.fromisoformat(business_date)
    due: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    for booking in bookings:
        normalized = _normalize_booking_date(booking.get(field_name))
        if normalized is None:
            invalid.append(booking)
        elif normalized < target_date or (include_business_date and normalized == target_date):
            due.append(booking)
    return due, invalid


AUTO_NO_SHOW_SCOPES = {"off", "non_guaranteed", "all"}


def early_close_allowed(bd: str, local_now: datetime, early_close_from: str | None) -> bool:
    """The hotel may close today's business date from ``early_close_from`` (HH:MM, local).

    Only today's date, never a future one, and only once the local clock has
    reached that time. Unset or malformed means the default: after midnight.
    """
    if not early_close_from or bd != local_now.date().isoformat():
        return False
    try:
        hour, minute = (int(part) for part in str(early_close_from).split(":"))
    except ValueError:
        return False
    if not (18 <= hour <= 23 and 0 <= minute <= 59):
        return False
    return (local_now.hour, local_now.minute) >= (hour, minute)


def auto_no_show_covers(booking: dict[str, Any], scope: str | None) -> bool:
    """Whether the hotel lets the audit mark this unarrived booking as no-show."""
    if scope == "all":
        return True
    if scope == "non_guaranteed":
        return str(booking.get("status") or "").lower() != "guaranteed"
    return False


async def _auto_no_show_scope(tenant_id: str) -> str:
    schedule_collection = getattr(db, "night_audit_schedules", None)
    if schedule_collection is None:
        return "off"
    doc = await schedule_collection.find_one({"tenant_id": tenant_id}, {"_id": 0, "auto_no_show": 1}) or {}
    scope = doc.get("auto_no_show")
    return scope if scope in AUTO_NO_SHOW_SCOPES else "off"


def _split_pending_arrivals(
    bookings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    with_room = [booking for booking in bookings if booking.get("room_id")]
    without_room = [booking for booking in bookings if not booking.get("room_id")]
    return with_room, without_room


def _partition_stays_for_business_date(
    bookings: list[dict[str, Any]],
    business_date: str,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Classify checked-in stays against one business date.

    A room charge belongs only to ``check_in <= business_date < check_out``.
    Keeping this rule in one helper prevents future imported/demo check-ins
    from being billed during business-date catch-up.
    """
    target = dt_date.fromisoformat(business_date)
    active: list[dict[str, Any]] = []
    future: list[dict[str, Any]] = []
    ended: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    for booking in bookings:
        check_in = _normalize_booking_date(booking.get("check_in"))
        check_out = _normalize_booking_date(booking.get("check_out"))
        if check_in is None or check_out is None or check_out <= check_in:
            invalid.append(booking)
        elif check_in > target:
            future.append(booking)
        elif check_out <= target:
            ended.append(booking)
        else:
            active.append(booking)
    return active, future, ended, invalid


async def _load_bookings_for_date_check(
    tenant_id: str,
    statuses: list[str],
) -> list[dict[str, Any]]:
    return await db.bookings.find(
        {
            "tenant_id": tenant_id,
            "status": {"$in": statuses},
        },
        {
            "_id": 0,
            "id": 1,
            "tenant_id": 1,
            "guest_id": 1,
            "guest_name": 1,
            "room_id": 1,
            "room_no": 1,
            "check_in": 1,
            "check_out": 1,
            "status": 1,
            "confirmation_code": 1,
        },
    ).to_list(None)


# ═══════════════════════════════════════════════════════════════
#  INDEX SETUP
# ═══════════════════════════════════════════════════════════════


async def ensure_night_audit_indexes():
    """Create all required indexes for the hardened night audit."""
    # Night-audit dedup MUST NOT cover POS/minibar/service rows: a booking can
    # receive multiple checks (and multiple product lines) on the same day.
    # Install the narrowed guard BEFORE removing its legacy broad predecessor;
    # room/no-show concurrency protection is never absent during the upgrade.
    legacy_charge_dedup_name = "idx_folio_charges_na_dedup"
    charge_dedup_name = "idx_folio_charges_na_active_v2"
    charge_dedup_keys = [("tenant_id", 1), ("booking_id", 1), ("business_date", 1), ("charge_type", 1)]
    charge_dedup_filter = {
        "business_date": {"$exists": True},
        "charge_type": {"$in": ["room_charge", "no_show_fee"]},
        "voided": False,
    }
    await db.folio_charges.create_index(charge_dedup_keys, name=charge_dedup_name,
        unique=True, partialFilterExpression=charge_dedup_filter)
    charge_indexes = await db.folio_charges.index_information()
    if legacy_charge_dedup_name in charge_indexes:
        try:
            await db.folio_charges.drop_index(legacy_charge_dedup_name)
        except Exception as exc:
            # Another application process may have finished the same upgrade.
            if getattr(exc, 'code', None) != 27:
                raise
        logger.info("Replaced broad folio dedup with room/no-show-only index")

    # Establish the audit namespace before concurrent posting transactions.
    # Otherwise two first-time closes can race to create the same collection.
    await db["pms_audit_trail"].create_index(
        [("tenant_id", 1), ("entity_id", 1), ("timestamp", -1)],
        name="idx_audit_entity",
        background=True,
    )
    idx_defs = [
        (
            "night_audit_runs",
            [("tenant_id", 1), ("property_id", 1), ("business_date", 1)],
            "idx_na_runs_unique_date",
            {"unique": True, "partialFilterExpression": {"property_id": {"$exists": True}}},
        ),
        (
            "night_audit_runs",
            [("tenant_id", 1), ("status", 1), ("started_at", -1)],
            "idx_na_runs_status",
            {},
        ),
        (
            "night_audit_runs",
            [("status", 1), ("last_heartbeat_at", 1)],
            "idx_na_runs_heartbeat",
            {},
        ),
        (
            "night_audit_run_items",
            [("run_id", 1), ("status", 1), ("created_at", 1)],
            "idx_na_items_run_status",
            {},
        ),
        (
            "night_audit_run_items",
            [("tenant_id", 1), ("booking_id", 1), ("posting_date", 1), ("posting_type", 1)],
            "idx_na_items_booking_dedup",
            {},
        ),
        (
            # Run-level concurrency lock for the pms-core night audit engine:
            # at most one active (released=False) lock per (tenant, business_date).
            # Makes NightAuditEngine._acquire_lock's upsert atomic so two
            # simultaneous runs cannot both post room charges.
            "night_audit_locks",
            [("tenant_id", 1), ("business_date", 1)],
            "idx_na_locks_active_unique",
            {"unique": True, "partialFilterExpression": {"released": False}},
        ),
        (
            "pending_task_snapshots",
            [("tenant_id", 1), ("snapshot_date", 1)],
            "idx_pending_task_snapshots_unique",
            {"unique": True},
        ),
    ]
    for coll, keys, name, kwargs in idx_defs:
        try:
            await db[coll].create_index(keys, name=name, background=True, **kwargs)
        except Exception as e:
            if "already exists" not in str(e) and "IndexOptionsConflict" not in str(e):
                logger.warning("Index %s on %s failed: %s", name, coll, e)
    logger.info("Night audit hardening indexes ensured (NA-001/NA-002)")


# ═══════════════════════════════════════════════════════════════
#  INTERNAL HELPERS
# ═══════════════════════════════════════════════════════════════


async def _set_stage(run_id: str, stage: str, extra: dict = None):
    update = {"stage": stage, "last_heartbeat_at": _now_iso(), "updated_at": _now_iso()}
    if extra:
        update.update(extra)
    await db.night_audit_runs.update_one({"id": run_id}, {"$set": update})


async def _fail_run(run_id: str, stage: str, msg: str, status: str = S_FAILED):
    existing = await db.night_audit_runs.find_one({"id": run_id}, {"_id": 0, "errors": 1})
    errors = (existing or {}).get("errors", [])
    errors.append(msg)
    await db.night_audit_runs.update_one(
        {"id": run_id},
        {
            "$set": {
                "status": status,
                "stage": stage,
                "errors": errors,
                "updated_at": _now_iso(),
                "completed_at": _now_iso(),
            }
        },
    )


async def _heartbeat(run_id: str):
    await db.night_audit_runs.update_one(
        {"id": run_id},
        {"$set": {"last_heartbeat_at": _now_iso()}},
    )


# ═══════════════════════════════════════════════════════════════
#  1. START NIGHT AUDIT
# ═══════════════════════════════════════════════════════════════


async def start_night_audit(
    tenant_id: str,
    property_id: str = None,
    business_date: str = None,
    trigger_source: str = "manual",
    actor: dict = None,
    skip_validations: bool = False,
    dry_run: bool = False,
    force_rerun: bool = False,
    reason: str | None = None,
) -> dict[str, Any]:
    """
    Main entry point. Creates a run, validates, builds candidates,
    posts charges transactionally, reconciles, and rolls business date.

    Modal toggle bayraklari:
    - skip_validations: ön kontrolleri atla (ön açık folio/overdue check-out/pending arrival uyarılarını yok say).
    - dry_run: aday seti olustur ama gercek folio_charges/balance/booking guncellemesi yapma; tarih rollanmaz.
    - force_rerun: ayni is gunu icin mevcut completed/failed run varsa yeni run aç (idempotency yine folio_charges unique index ile korunur).
    """
    prop_id = property_id or DEFAULT_PROPERTY
    # Bug fix: business_date verilmediginde takvim tarihine dusulmemeli; otelin
    # acik is gunu (tenant_settings.business_date) kullanilmali. Aksi halde gece
    # denetimi gercek is gununden farkli bir tarihi kapatir ve tarih ileri sicrar.
    if business_date:
        bd = business_date
    else:
        bd = (await ensure_business_date_initialized(db, tenant_id))["business_date"]

    # This guard lives in the engine (rather than only in the HTTP router) so
    # manual requests and Celery's scheduled path have identical date-close
    # safety. A final close of the local calendar's current day would advance
    # the PMS date early; a dry run is the only safe same-day operation.
    if not dry_run:
        schedule_collection = getattr(db, "night_audit_schedules", None)
        schedule = (
            await schedule_collection.find_one(
                {"tenant_id": tenant_id},
                {"_id": 0, "timezone": 1, "early_close_from": 1},
            )
            if schedule_collection is not None
            else None
        )
        timezone_name = (schedule or {}).get("timezone") or "Europe/Istanbul"
        try:
            local_now = datetime.now(ZoneInfo(timezone_name))
        except Exception:  # invalid legacy timezone must not make a close unsafe
            local_now = datetime.now(ZoneInfo("Europe/Istanbul"))
        local_today = local_now.date().isoformat()
        if bd >= local_today and not early_close_allowed(bd, local_now, (schedule or {}).get("early_close_from")):
            return {
                "success": False,
                "code": "BUSINESS_DATE_NOT_READY",
                "error": (
                    f"Açık iş günü {bd}. Bugünün günü kapanmadan canlı denetim çalıştırılamaz; "
                    "simülasyon kullanın veya yerel tarih bir sonraki güne geçtiğinde tekrar deneyin."
                ),
                "current_business_date": bd,
                "local_calendar_date": local_today,
            }
    actor = actor or {}
    run_id = str(uuid.uuid4())
    now = _now_iso()

    run_doc = {
        "id": run_id,
        "tenant_id": tenant_id,
        "property_id": prop_id,
        "business_date": bd,
        "status": S_RUNNING,
        "stage": ST_VALIDATING,
        "trigger_source": trigger_source,
        "started_by": actor,
        "lock_token": str(uuid.uuid4()),
        "candidate_count": 0,
        "processed_count": 0,
        "failed_count": 0,
        "skipped_count": 0,
        "warnings": [],
        "errors": [],
        "skip_validations": skip_validations,
        "dry_run": dry_run,
        "force_rerun": force_rerun,
        "reason": reason,
        "started_at": now,
        "completed_at": None,
        "last_heartbeat_at": now,
        "created_at": now,
        "updated_at": now,
    }

    # ── Create run (unique index prevents duplicate) ──
    try:
        await db.night_audit_runs.insert_one({**run_doc})
    except DuplicateKeyError:
        if force_rerun:
            # Tamamlanmis veya basarisiz onceki run icin acik kapi: eski run'i
            # 'rerun_superseded' olarak isaretle ve yeni run icin yeniden insert dene.
            existing = await db.night_audit_runs.find_one(
                {"tenant_id": tenant_id, "property_id": prop_id, "business_date": bd},
                {"_id": 0, "id": 1, "status": 1},
            )
            if existing and existing["status"] in (S_COMPLETED, S_FAILED, S_PARTIAL, S_BLOCKED, "rerun_superseded", "dry_run_completed"):
                # property_id'yi unset ediyoruz cunku unique index partial filter
                # `property_id: {$exists: true}` icerir — boylece supersede edilen
                # eski run unique constraint'ten cikar, yeni insert calisir.
                # Orijinal property_id'yi superseded_property_id'ye tasiyoruz.
                await db.night_audit_runs.update_one(
                    {"id": existing["id"]},
                    {
                        "$set": {
                            "status": "rerun_superseded",
                            "updated_at": _now_iso(),
                            "superseded_by": run_id,
                            "superseded_at": _now_iso(),
                            "superseded_property_id": prop_id,
                        },
                        "$unset": {"property_id": ""},
                    },
                )
                try:
                    await db.night_audit_runs.insert_one({**run_doc})
                except DuplicateKeyError:
                    return await _handle_duplicate_run(tenant_id, prop_id, bd)
            else:
                return await _handle_duplicate_run(tenant_id, prop_id, bd)
        else:
            dup = await _handle_duplicate_run(tenant_id, prop_id, bd)
            # Dry-run kayitlari otomatik supersede edildi → tek seferlik retry insert.
            if dup.get("code") == "RETRY":
                try:
                    await db.night_audit_runs.insert_one({**run_doc})
                except DuplicateKeyError:
                    return await _handle_duplicate_run(tenant_id, prop_id, bd)
            else:
                return dup

    run_doc.pop("_id", None)

    # ── Execute pipeline stages ──
    return await _execute_pipeline(
        run_id,
        tenant_id,
        prop_id,
        bd,
        skip_validations=skip_validations,
        dry_run=dry_run,
    )


async def _execute_pipeline(
    run_id: str,
    tenant_id: str,
    prop_id: str,
    bd: str,
    skip_validations: bool = False,
    dry_run: bool = False,
) -> dict:
    """Execute the full night audit pipeline for a run."""

    simulation_blockers: list[str] = []
    simulation_warnings: list[str] = []

    # Mapping quarantine is not an arrival/no-show decision. It is a data
    # integrity barrier even when an operator elects to skip normal checks.
    if skip_validations:
        try:
            mapping_blocker = mapping_close_blocker(await load_mapping_issues(tenant_id, bd, database=db))
        except Exception as exc:
            await _fail_run(run_id, ST_VALIDATING, f"Mapping validation error: {exc}")
            return {"success": False, "code": "VALIDATION_ERROR", "run_id": run_id}
        if mapping_blocker and not dry_run:
            await db.night_audit_runs.update_one({"id": run_id, "tenant_id": tenant_id}, {"$set": {
                "status": S_BLOCKED, "stage": ST_VALIDATING, "errors": [mapping_blocker["message"]],
                "updated_at": _now_iso(), "completed_at": _now_iso(),
            }})
            return {"success": False, "code": "VALIDATION_BLOCKED", "run_id": run_id, "blockers": [mapping_blocker["message"]]}
        if mapping_blocker:
            simulation_blockers.append(mapping_blocker["message"])

    # ── Stage: Validate ──
    if not skip_validations:
        try:
            validation = await _validate_preconditions(tenant_id, prop_id, bd)
            if validation["blocking_errors"]:
                simulation_blockers = validation["blocking_errors"]
                simulation_warnings = validation["warnings"]
                await db.night_audit_runs.update_one(
                    {"id": run_id},
                    {
                        "$set": {
                            "status": S_RUNNING if dry_run else S_BLOCKED,
                            "stage": ST_VALIDATING,
                            "errors": validation["blocking_errors"],
                            "warnings": validation["warnings"],
                            "updated_at": _now_iso(),
                            "completed_at": None if dry_run else _now_iso(),
                        }
                    },
                )
                if not dry_run:
                    return {"success": False, "error": "Pre-audit validation failed", "code": "VALIDATION_BLOCKED", "run_id": run_id, "blockers": validation["blocking_errors"]}
            if validation["warnings"]:
                simulation_warnings = validation["warnings"]
                await db.night_audit_runs.update_one(
                    {"id": run_id},
                    {"$set": {"warnings": validation["warnings"]}},
                )
        except Exception as e:
            await _fail_run(run_id, ST_VALIDATING, f"Validation error: {e}")
            return {"success": False, "error": str(e), "code": "VALIDATION_ERROR", "run_id": run_id}
    else:
        await db.night_audit_runs.update_one(
            {"id": run_id},
            {"$set": {"warnings": ["Validations skipped by operator"]}},
        )

    # ── Stage: Build candidates ──
    try:
        await _set_stage(run_id, ST_CANDIDATE)
        candidate_count = await _build_candidate_set(tenant_id, prop_id, bd, run_id)
        await db.night_audit_runs.update_one(
            {"id": run_id},
            {"$set": {"candidate_count": candidate_count}},
        )
    except Exception as e:
        await _fail_run(run_id, ST_CANDIDATE, f"Candidate build error: {e}")
        return {"success": False, "error": str(e), "code": "CANDIDATE_ERROR", "run_id": run_id}

    # ── Dry run: aday seti olusturuldu, gercek post yapilmadan ozet don ──
    if dry_run:
        try:
            simulation_blockers.extend(await _room_routing_blockers(tenant_id, run_id))
        except Exception as exc:
            await _fail_run(run_id, ST_VALIDATING, f"Room routing validation error: {exc}")
            return {"success": False, "code": "VALIDATION_ERROR", "run_id": run_id}
        # Simülasyon, canlı denetimle aynı aday ve fiyat hesaplarını kullanır;
        # folyo/rezervasyon/oda veya iş günü üzerinde hiçbir değişiklik yapmaz.
        # Operatöre yalnızca adet değil, beklenen finansal etkiyi de döndür.
        items = await db.night_audit_run_items.find(
            {"run_id": run_id},
            {"_id": 0},
        ).to_list(20_000)
        pending_items = [item for item in items if item.get("status") == IS_PENDING]
        skipped_items = [item for item in items if item.get("status") == IS_SKIPPED]
        room_items = [item for item in pending_items if item.get("posting_type") == "room_charge"]
        no_show_items = [item for item in pending_items if item.get("posting_type") == "no_show"]
        pending = len(pending_items)
        skipped = len(skipped_items)
        projected_room_revenue_by_currency = _money_breakdown(room_items, "amount")
        projected_tax_by_currency = _money_breakdown(room_items, "tax_amount")
        projected_total_by_currency = _money_breakdown(pending_items, "total")
        # An unconverted USD + EUR + TRY scalar is not a monetary total.
        projected_room_revenue = next(iter(projected_room_revenue_by_currency.values()), 0) if len(projected_room_revenue_by_currency) <= 1 else None
        projected_tax = next(iter(projected_tax_by_currency.values()), 0) if len(projected_tax_by_currency) <= 1 else None
        projected_total = next(iter(projected_total_by_currency.values()), 0) if len(projected_total_by_currency) <= 1 else None
        room_ids = list({item.get("room_id") for item in items if item.get("room_id")})
        room_docs = await db.rooms.find(
            {"tenant_id": tenant_id, "id": {"$in": room_ids}},
            {"_id": 0, "id": 1, "room_number": 1, "room_no": 1},
        ).to_list(len(room_ids) or 1)
        room_numbers = {
            room["id"]: room.get("room_number") or room.get("room_no")
            for room in room_docs
        }
        await db.night_audit_runs.update_one(
            {"id": run_id},
            {
                "$set": {
                    "status": "dry_run_completed",
                    "stage": ST_COMPLETED,
                    "processed_count": 0,
                    "failed_count": 0,
                    "skipped_count": skipped,
                    "total_room_revenue_by_currency": projected_room_revenue_by_currency,
                    "total_tax_amount_by_currency": projected_tax_by_currency,
                    "projected_total_by_currency": projected_total_by_currency,
                    "errors": simulation_blockers,
                    "completed_at": _now_iso(),
                    "updated_at": _now_iso(),
                }
            },
        )
        run = await db.night_audit_runs.find_one({"id": run_id}, {"_id": 0})
        return {
            "success": True,
            "dry_run": True,
            "business_date": bd,
            "status": "dry_run_completed",
            "rooms_processed": len([item for item in items if item.get("posting_type") == "room_charge"]),
            "charges_posted": len(room_items),
            "no_shows_processed": len(no_show_items),
            "total_room_revenue": projected_room_revenue,
            "total_room_revenue_by_currency": projected_room_revenue_by_currency,
            "total_tax_amount": projected_tax,
            "total_tax_amount_by_currency": projected_tax_by_currency,
            "projected_total": projected_total,
            "projected_total_by_currency": projected_total_by_currency,
            "would_post": pending,
            "would_skip": skipped,
            "candidate_details": [
                {
                    "booking_id": item.get("booking_id"),
                    "room_id": item.get("room_id"),
                    "room_no": room_numbers.get(item.get("room_id")),
                    "posting_type": item.get("posting_type"),
                    "status": item.get("status"),
                    "reason": item.get("reason"),
                    "amount": round(float(item.get("amount") or 0), 2),
                    "tax_amount": round(float(item.get("tax_amount") or 0), 2),
                    "total": round(float(item.get("total") or 0), 2),
                    "currency": item.get("currency") or DEFAULT_CURRENCY,
                }
                for item in items
            ],
            "blockers": simulation_blockers,
            "warnings": simulation_warnings,
            "run": run,
        }

    # ── Stage: Post charges ──
    return await _posting_and_close(run_id, tenant_id, bd)


async def _handle_duplicate_run(tenant_id: str, prop_id: str, bd: str) -> dict:
    existing = await db.night_audit_runs.find_one(
        {"tenant_id": tenant_id, "property_id": prop_id, "business_date": bd},
        {"_id": 0},
    )
    if not existing:
        return {"success": False, "error": "Concurrent insert conflict", "code": "CONFLICT"}

    st = existing["status"]
    if st == "dry_run_completed" or (existing.get("dry_run") and st in (S_BLOCKED, S_FAILED, S_PARTIAL)):
        # Dry-run kayitlari finansal yan etki uretmedigi icin otomatik supersede edilir;
        # bu sayede operator dry-run sonrasi gercek run'i ayrica force_rerun
        # gerektirmeden baslatabilir. Eski kayit unique index disina cikarilir.
        await db.night_audit_runs.update_one(
            {"id": existing["id"]},
            {
                "$set": {
                    "status": "rerun_superseded",
                    "updated_at": _now_iso(),
                    "superseded_at": _now_iso(),
                    "superseded_property_id": prop_id,
                    "supersede_reason": "auto_after_dry_run_terminal_state",
                },
                "$unset": {"property_id": ""},
            },
        )
        return {"success": False, "error": "RETRY_AFTER_DRY_RUN_SUPERSEDE", "code": "RETRY"}
    if st == S_COMPLETED:
        return {"success": False, "error": f"Night audit already completed for {bd}", "code": "ALREADY_COMPLETED", "run": existing}
    if st == S_BLOCKED:
        return {"success": False, "error": f"Night audit blocked for {bd}. Resolve issues first.", "code": "BLOCKED", "run": existing}
    if st == S_RUNNING:
        hb = existing.get("last_heartbeat_at")
        if hb:
            hb_dt = datetime.fromisoformat(hb)
            if hb_dt.tzinfo is None:
                hb_dt = hb_dt.replace(tzinfo=UTC)
            age = (_now() - hb_dt).total_seconds()
            if age > STALE_THRESHOLD_SECONDS:
                await _fail_run(existing["id"], existing.get("stage", ST_POSTING), f"Stale run detected ({int(age)}s). Marked for recovery.", S_PARTIAL)
                return {"success": False, "error": "Stale run detected, marked for recovery", "code": "STALE_RECOVERED", "run_id": existing["id"]}
        return {"success": False, "error": "Night audit already running", "code": "ALREADY_RUNNING", "run_id": existing["id"]}
    if st in (S_FAILED, S_PARTIAL):
        return {"success": False, "error": f"Previous run in {st}. Use resume endpoint.", "code": "NEEDS_RESUME", "run_id": existing["id"]}
    return {"success": False, "error": f"Unexpected state: {st}", "code": "UNEXPECTED"}


async def _post_close_accounting(tenant_id: str, bd: str, run_id: str):
    """Persist expected operator action separately from unexpected failures."""
    from core.integrations.operational_gl_bridge import SourceValuationRequired, post_night_audit_daily_to_gl

    try:
        await post_night_audit_daily_to_gl(db, tenant_id, bd, run_id=run_id, actor="night_audit")
    except SourceValuationRequired as exc:
        logger.warning("Night audit requires source valuation run=%s: %s", run_id, exc)
        await db.night_audit_runs.update_one({"tenant_id": tenant_id, "id": run_id},
            {"$set": {"gl_bridge_status": "valuation_required", "gl_bridge_error": str(exc)[:500]}})
    except Exception as exc:
        logger.exception("Night audit GL bridge failed for run=%s: %s", run_id, exc)
        await db.night_audit_runs.update_one({"tenant_id": tenant_id, "id": run_id},
            {"$set": {"gl_bridge_status": "failed", "gl_bridge_error": str(exc)[:500]}})


async def _room_routing_blockers(tenant_id: str, run_id: str) -> list[str]:
    """Check all pending room charges before the first financial write."""
    from fastapi import HTTPException

    from modules.pms_core.automatic_folio_routing import resolve_routing_target

    if not await db.folio_routing.find_one(
        {"tenant_id": tenant_id, "active": True, "apply_to_future": True}, {"_id": 1},
    ):
        return []
    items = await db.night_audit_run_items.find(
        {"tenant_id": tenant_id, "run_id": run_id, "posting_type": "room_charge", "status": IS_PENDING},
        {"_id": 0, "folio_id": 1, "booking_id": 1, "posting_date": 1, "currency": 1},
    ).to_list(None)
    folio_ids = {item["folio_id"] for item in items if item.get("folio_id")}
    if not folio_ids:
        return []
    rules_by_folio = {}
    async for rule in db.folio_routing.find({
        "tenant_id": tenant_id, "source_folio_id": {"$in": list(folio_ids)}, "active": True, "apply_to_future": True,
    }):
        rules_by_folio.setdefault(rule["source_folio_id"], []).append(rule)
    reasons = {}
    for item in items:
        rules = rules_by_folio.get(item.get("folio_id"))
        if not rules:
            continue
        charge = {**item, "business_date": item["posting_date"], "charge_category": "room", "charge_type": "room_charge"}
        try:
            await resolve_routing_target(db, tenant_id, charge, rules=rules)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            reasons[str(exc.detail)] = reasons.get(str(exc.detail), 0) + 1
    return [f"{count} oda tahakkuku yönlendirilemedi. {reason}" for reason, count in sorted(reasons.items())]


async def _posting_and_close(run_id: str, tenant_id: str, bd: str) -> dict:
    """Post charges, reconcile, and roll date. Shared by start and resume."""
    try:
        mapping_blocker = mapping_close_blocker(await load_mapping_issues(tenant_id, bd, database=db))
        blockers = [mapping_blocker["message"]] if mapping_blocker else await _room_routing_blockers(tenant_id, run_id)
    except Exception as exc:
        await _fail_run(run_id, ST_VALIDATING, f"Pre-posting validation error: {exc}")
        return {"success": False, "code": "VALIDATION_ERROR", "run_id": run_id}
    if blockers:
        await db.night_audit_runs.update_one({"id": run_id, "tenant_id": tenant_id}, {"$set": {
            "status": S_BLOCKED, "stage": ST_VALIDATING, "errors": blockers,
            "updated_at": _now_iso(), "completed_at": _now_iso(),
        }})
        return {"success": False, "code": "VALIDATION_BLOCKED", "run_id": run_id, "blockers": blockers}
    # ── Stage: Post charges ──
    try:
        await _set_stage(run_id, ST_POSTING)
        posted, failed, skipped = await _post_charges(tenant_id, run_id)
        await db.night_audit_runs.update_one(
            {"id": run_id},
            {
                "$set": {
                    "processed_count": posted,
                    "failed_count": failed,
                    "skipped_count": skipped,
                }
            },
        )
    except Exception as e:
        await _fail_run(run_id, ST_POSTING, f"Posting error: {e}")
        return {"success": False, "error": str(e), "code": "POSTING_ERROR", "run_id": run_id}

    # ── Stage: Reconcile ──
    try:
        await _set_stage(run_id, ST_RECONCILING)
        recon = await _reconcile(run_id)
        if not recon["passed"]:
            st = S_PARTIAL if recon.get("has_failed_items") else S_FAILED
            await _fail_run(run_id, ST_RECONCILING, recon.get("reason", "Reconciliation failed"), st)
            return {"success": False, "error": "Reconciliation failed", "code": "RECONCILIATION_FAILED", "run_id": run_id, "details": recon}
    except Exception as e:
        await _fail_run(run_id, ST_RECONCILING, f"Reconciliation error: {e}")
        return {"success": False, "error": str(e), "code": "RECONCILIATION_ERROR", "run_id": run_id}

    # Archives are evidence for reports. A reporting outage must not strand
    # a reconciled close; the report explicitly exposes absent evidence.
    try:
        from modules.pms_core.report_close_snapshots import capture_close_reports

        await asyncio.wait_for(capture_close_reports(db, tenant_id, bd, run_id), timeout=15)
    except Exception:
        logger.warning("Closing report archive unavailable for run %s", run_id, exc_info=True)

    # ── Stage: Roll business date ──
    try:
        await _set_stage(run_id, ST_ROLLING)
        await _roll_business_date(tenant_id, bd, run_id)
    except Exception as e:
        await _fail_run(run_id, ST_ROLLING, f"Date roll error: {e}")
        return {"success": False, "error": str(e), "code": "DATE_ROLL_ERROR", "run_id": run_id}

    # ── Complete ──
    posted_items = await db.night_audit_run_items.find(
        {"run_id": run_id, "status": IS_POSTED},
        {"_id": 0, "posting_type": 1, "amount": 1, "tax_amount": 1, "total": 1, "currency": 1},
    ).to_list(20_000)
    posted_room_items = [item for item in posted_items if item.get("posting_type") == "room_charge"]
    await db.night_audit_runs.update_one(
        {"id": run_id},
        {
            "$set": {
                "status": S_COMPLETED,
                "stage": ST_COMPLETED,
                "completed_at": _now_iso(),
                "updated_at": _now_iso(),
                "total_room_revenue_by_currency": _money_breakdown(posted_room_items, "amount"),
                "total_tax_amount_by_currency": _money_breakdown(posted_room_items, "tax_amount"),
                "projected_total_by_currency": _money_breakdown(posted_items, "total"),
            }
        },
    )

    # Stayover rooms need service on the new business day. Best-effort: a
    # housekeeping hiccup must never undo a reconciled close.
    try:
        marked = await mark_stayover_rooms_dirty(tenant_id, run_id)
        if marked:
            await db.night_audit_runs.update_one({"id": run_id}, {"$set": {"stayover_rooms_marked_dirty": marked}})
    except Exception as exc:
        logger.warning("stayover dirty marking skipped for tenant=%s: %s", tenant_id, exc)

    # Accounting is a downstream, idempotent bridge. The operational close is
    # never rolled back after room charges reconcile, but any GL failure is
    # persisted visibly on the run for finance to retry.
    await _post_close_accounting(tenant_id, bd, run_id)

    # Record the daily high/urgent pending-task backlog snapshot so the GM
    # dashboard can show a real day-over-day delta for pending tasks. The
    # backlog is point-in-time only (no per-date history), so the night audit —
    # the scheduled per-day per-tenant worker — is the natural place to capture
    # it. Best-effort: never let a snapshot failure affect the close result.
    try:
        from domains.pms.dashboard_router.snapshots import (
            record_pending_task_snapshot,
        )

        await record_pending_task_snapshot(tenant_id, db)
    except Exception as exc:
        logger.warning("pending-task snapshot skipped for tenant=%s: %s", tenant_id, exc)

    final = await db.night_audit_runs.find_one({"id": run_id}, {"_id": 0})
    return {"success": True, "run": final}


# ═══════════════════════════════════════════════════════════════
#  2. VALIDATION
# ═══════════════════════════════════════════════════════════════


async def _validate_preconditions(
    tenant_id: str,
    property_id: str,
    bd: str,
) -> dict[str, Any]:
    """Validate preconditions before posting. Returns blocking errors and warnings."""
    blocking: list[str] = []
    warnings: list[str] = []

    # 1. No running/blocked/partial audit for this tenant
    active = await db.night_audit_runs.find_one(
        {
            "tenant_id": tenant_id,
            "status": {"$in": [S_RUNNING, S_BLOCKED, S_PARTIAL]},
            "business_date": {"$ne": bd},
        },
        {"_id": 0, "id": 1, "business_date": 1, "status": 1},
    )
    if active:
        blocking.append(f"Active audit run exists for different date {active['business_date']} (status: {active['status']}, id: {active['id']})")

    # Only stays active on this business date may block posting. A booking can
    # be in checked_in state with a future stay date because of imported/demo
    # data; charging or requiring a folio for it before check-in would create
    # revenue on the wrong business date.
    checked_in_for_stay = await _load_bookings_for_date_check(tenant_id, ["checked_in"])
    active_stays, future_stays, _ended_stays, invalid_stays = _partition_stays_for_business_date(
        checked_in_for_stay,
        bd,
    )

    # 2. Active checked-in bookings without room assignment
    orphans = sum(1 for booking in active_stays if not booking.get("room_id"))
    if orphans > 0:
        blocking.append(f"{orphans} checked-in booking(s) without room assignment")

    # 3. Checked-in bookings must have at least one open folio
    # N+1 fix: per-booking find_one yerine iki toplu sorgu
    active_ids = [booking["id"] for booking in active_stays if booking.get("id")]
    checked_in = []
    if active_ids:
        checked_in = await db.bookings.find(
            {"tenant_id": tenant_id, "id": {"$in": active_ids}},
            {"_id": 0, "id": 1, "folio_id": 1, "guest_name": 1},
        ).to_list(2000)

    if checked_in:
        explicit_folio_ids = [bk.get("folio_id") for bk in checked_in if bk.get("folio_id")]
        booking_ids_no_folio = [bk["id"] for bk in checked_in if not bk.get("folio_id")]

        valid_folio_id_set: set = set()
        if explicit_folio_ids:
            async for f in db.folios.find(
                {"id": {"$in": explicit_folio_ids}, "tenant_id": tenant_id, "status": "open"},
                {"_id": 0, "id": 1},
            ):
                valid_folio_id_set.add(f["id"])

        booking_with_open_folio_set: set = set()
        if booking_ids_no_folio:
            async for f in db.folios.find(
                {"booking_id": {"$in": booking_ids_no_folio}, "tenant_id": tenant_id, "status": "open"},
                {"_id": 0, "booking_id": 1},
            ):
                booking_with_open_folio_set.add(f["booking_id"])

        missing_folio_count = 0
        for bk in checked_in:
            fid = bk.get("folio_id")
            if fid:
                if fid not in valid_folio_id_set:
                    missing_folio_count += 1
            else:
                if bk["id"] not in booking_with_open_folio_set:
                    missing_folio_count += 1

        if missing_folio_count > 0:
            blocking.append(f"{missing_folio_count} checked-in booking(s) without an open folio")

    # 4. BLOCKING: overdue check-outs (still checked_in past their check_out date)
    # Bu misafirler ya cikis yapmali ya da konaklama uzatilmali; sessizce ek bir gece
    # yazilmasi musafire fazla fatura ve veri tutarsizligi yaratir.
    checked_in_for_dates = await _load_bookings_for_date_check(tenant_id, ["checked_in"])
    overdue_checkouts, invalid_checkouts = _partition_due_bookings(
        checked_in_for_dates,
        "check_out",
        bd,
        # The checkout date is a departure boundary, not an occupied night.
        # A guest whose checkout is the business date must already be checked
        # out (or extended) before that date can be closed.
        include_business_date=True,
    )
    if overdue_checkouts:
        blocking.append(f"{len(overdue_checkouts)} rezervasyonun cikis tarihi gectigi halde hala 'checked-in'. Gece denetiminden once cikis yapin veya konaklamayi uzatin.")
    if invalid_checkouts:
        blocking.append(f"{len(invalid_checkouts)} checked-in rezervasyonda gecerli cikis tarihi yok. Gece denetiminden once rezervasyon tarihlerini duzeltin.")
    if invalid_stays:
        blocking.append(f"{len(invalid_stays)} checked-in rezervasyonda gecerli konaklama tarih araligi yok. Gece denetiminden once giris/cikis tarihlerini duzeltin.")
    if future_stays:
        warnings.append(f"{len(future_stays)} checked-in rezervasyonun giris tarihi is gununden sonra; bu rezervasyonlar oda masrafi adaylarina dahil edilmedi.")

    # 5. BLOCKING: pending arrivals (confirmed/guaranteed but never checked in by audit time)
    # Staff resolve outstanding arrivals before the normal close.
    arrival_candidates = await _load_bookings_for_date_check(
        tenant_id,
        ["confirmed", "guaranteed"],
    )
    pending_arrivals, invalid_arrivals = _partition_due_bookings(
        arrival_candidates,
        "check_in",
        bd,
    )
    auto_scope = await _auto_no_show_scope(tenant_id)
    auto_no_shows = [booking for booking in pending_arrivals if auto_no_show_covers(booking, auto_scope)]
    if auto_no_shows:
        warnings.append(
            f"{len(auto_no_shows)} bekleyen geliş otel ayarı gereği bu denetimde no-show olarak işlenecek "
            "(rezervasyondaki no-show ücreti varsa folyoya yansır)."
        )
    auto_ids = {booking.get("id") for booking in auto_no_shows}
    pending_with_room, pending_without_room = _split_pending_arrivals(
        [booking for booking in pending_arrivals if booking.get("id") not in auto_ids]
    )
    if pending_with_room:
        blocking.append(
            f"{len(pending_with_room)} rezervasyonun giriş tarihi geçtiği halde check-in yapılmadı. "
            "Hazırlık sekmesindeki Bekleyen geliş listesinden rezervasyonları açın ve "
            "doğrulanan duruma göre check-in, no-show veya iptal işlemini uygulayın."
        )
    if pending_without_room:
        blocking.append(f"{len(pending_without_room)} bekleyen geliste oda atamasi yok. Check-in veya no-show kararindan once oda atayin, rezervasyonu iptal edin ya da manuel no-show isaretleyin.")
    if invalid_arrivals:
        blocking.append(f"{len(invalid_arrivals)} confirmed/guaranteed rezervasyonda gecerli giris tarihi yok. Gece denetiminden once rezervasyon tarihlerini duzeltin.")

    # 6. Warning: open POS transactions
    try:
        open_pos = await db.pos_transactions.count_documents({"tenant_id": tenant_id, "status": "open"})
        if open_pos > 0:
            warnings.append(f"{open_pos} unposted POS transaction(s)")
    except Exception:
        pass

    # 7. Warning: housekeeping in progress
    try:
        hk = await db.housekeeping_tasks.count_documents({"tenant_id": tenant_id, "status": "in_progress"})
        if hk > 0:
            warnings.append(f"{hk} housekeeping task(s) still in progress")
    except Exception:
        pass

    mapping_blocker = mapping_close_blocker(await load_mapping_issues(tenant_id, bd, database=db))
    if mapping_blocker:
        blocking.append(mapping_blocker["message"])

    return {"blocking_errors": blocking, "warnings": warnings}


# ═══════════════════════════════════════════════════════════════
#  3. CANDIDATE SET GENERATION
# ═══════════════════════════════════════════════════════════════


async def _build_candidate_set(
    tenant_id: str,
    property_id: str,
    bd: str,
    run_id: str,
) -> int:
    """Build the posting candidate set and persist to night_audit_run_items."""
    now = _now_iso()
    items: list[dict] = []

    try:
        from routers.finance.konaklama_vergisi_core import get_accommodation_tax_rate

        accommodation_tax_rate = float(await get_accommodation_tax_rate(tenant_id, bd))
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "hardened night audit tax config unavailable tenant=%s date=%s: %s",
            tenant_id,
            bd,
            exc,
        )
        accommodation_tax_rate = ACCOMMODATION_TAX_RATE

    # ── Room charges for checked-in stayover guests ──
    # N+1 fix: tum bookings'i once topla, sonra folio + folio_charges idempotency icin tek sorgu
    all_checked_in = await db.bookings.find(
        {"tenant_id": tenant_id, "status": "checked_in"},
        {
            "_id": 0,
            "id": 1,
            "room_id": 1,
            "folio_id": 1,
            "room_rate": 1,
            "rate": 1,
            "total_amount": 1,
            "provider_total_amount": 1,
            "pricing_tax_inclusive": 1,
            "pricing_source": 1,
            "booking_source": 1,
            "source": 1,
            "origin": 1,
            "created_by": 1,
            "check_in": 1,
            "check_out": 1,
            "guest_name": 1,
            "currency": 1,
            "is_complimentary": 1,
            "complimentary_scope": 1,
            "migration_cutover_date": 1,
        },
    ).to_list(5000)
    bookings_list, _future, _ended, _invalid = _partition_stays_for_business_date(
        all_checked_in,
        bd,
    )

    booking_ids_no_folio = [b["id"] for b in bookings_list if not b.get("folio_id")]
    folio_by_booking: dict = {}
    if booking_ids_no_folio:
        async for f in db.folios.find(
            {"booking_id": {"$in": booking_ids_no_folio}, "tenant_id": tenant_id, "status": "open"},
            {"_id": 0, "id": 1, "booking_id": 1},
        ):
            folio_by_booking[f["booking_id"]] = f["id"]

    all_booking_ids = [b["id"] for b in bookings_list]
    already_posted_set: set = set()
    daily_rates_by_booking: dict = {}
    if all_booking_ids:
        async for c in db.folio_charges.find(
            {"tenant_id": tenant_id, "booking_id": {"$in": all_booking_ids}, "business_date": bd, "charge_type": "room_charge"},
            {"_id": 0, "booking_id": 1},
        ):
            already_posted_set.add(c["booking_id"])

        async for r in db.daily_rates.find(
            {
                "booking_id": {"$in": all_booking_ids},
                "tenant_id": tenant_id,
                "date": {"$gte": bd, "$lt": bd + "T99"},
            },
            {"_id": 0, "booking_id": 1, "rate": 1},
        ).sort([("updated_at", -1), ("id", -1), ("_id", -1)]):
            # The daily-rate endpoint rejects duplicates. If legacy data still
            # has them, use the most recently updated record deterministically
            # rather than depending on Mongo's natural cursor order.
            daily_rates_by_booking.setdefault(r["booking_id"], float(r["rate"]))

    for booking in bookings_list:
        booking_id = booking["id"]

        pricing = calculate_room_charge(
            booking,
            bd,
            vat_rate=VAT_RATE,
            accommodation_tax_rate=accommodation_tax_rate,
            explicit_daily_rate=daily_rates_by_booking.get(booking_id),
        )
        rate = pricing["amount"]

        # Resolve folio
        folio_id = booking.get("folio_id") or folio_by_booking.get(booking_id)

        # Determine item status
        item_status = IS_PENDING
        reason = None
        if booking.get("is_complimentary"):
            item_status = IS_SKIPPED
            reason = "complimentary_accommodation"
        elif rate <= 0:
            item_status = IS_SKIPPED
            reason = "zero_or_missing_rate"
        elif not folio_id:
            item_status = IS_SKIPPED
            reason = "no_open_folio"

        # Check if already posted for this business_date (idempotency)
        if item_status == IS_PENDING and booking_id in already_posted_set:
            item_status = IS_SKIPPED
            reason = "already_posted_for_business_date"

        vat = pricing["tax_breakdown"]["vat"]
        acc_tax = pricing["tax_breakdown"]["accommodation_tax"]
        total = pricing["total"]

        items.append(
            {
                "id": str(uuid.uuid4()),
                "run_id": run_id,
                "tenant_id": tenant_id,
                "booking_id": booking_id,
                "folio_id": folio_id,
                "room_id": booking.get("room_id"),
                "posting_type": "room_charge",
                "posting_date": bd,
                "amount": rate,
                "tax_amount": pricing["tax_amount"],
                "tax_rate": pricing["tax_rate"],
                "total": total,
                "tax_breakdown": {"vat": vat, "accommodation_tax": acc_tax},
                "tax_inclusive": pricing["tax_inclusive"],
                "currency": booking.get("currency") or DEFAULT_CURRENCY,
                "status": item_status,
                "reason": reason,
                "journal_entry_id": None,
                "created_at": now,
                "updated_at": now,
            }
        )

    # ── No-show candidates ──
    no_show_cursor = db.bookings.find(
        {
            "tenant_id": tenant_id,
            "status": {"$in": ["confirmed", "guaranteed"]},
            # Arrivals are stored as "YYYY-MM-DD" or "YYYY-MM-DDTHH:MM..."; "$lte bd"
            # missed every same-day arrival stored with a time. Everything that
            # sorts before the next day is due, matching the readiness check.
            "check_in": {"$lt": (dt_date.fromisoformat(bd) + timedelta(days=1)).isoformat()},
        },
        {"_id": 0, "id": 1, "room_id": 1, "folio_id": 1, "guest_name": 1, "cancellation_policy": 1, "currency": 1},
    )
    async for booking in no_show_cursor:
        # Only if check_in date has passed (today or before)
        no_show_fee = (booking.get("cancellation_policy") or {}).get("no_show_fee", 0)
        items.append(
            {
                "id": str(uuid.uuid4()),
                "run_id": run_id,
                "tenant_id": tenant_id,
                "booking_id": booking["id"],
                "folio_id": booking.get("folio_id"),
                "room_id": booking.get("room_id"),
                "posting_type": "no_show",
                "posting_date": bd,
                "amount": no_show_fee,
                "tax_amount": 0,
                "total": no_show_fee,
                "tax_breakdown": {},
                "currency": booking.get("currency") or DEFAULT_CURRENCY,
                "status": IS_PENDING,
                "reason": None,
                "journal_entry_id": None,
                "created_at": now,
                "updated_at": now,
            }
        )

    if items:
        await db.night_audit_run_items.insert_many([{**it} for it in items])
    return len(items)


# ═══════════════════════════════════════════════════════════════
#  4. TRANSACTIONAL POSTING
# ═══════════════════════════════════════════════════════════════


async def _post_charges(tenant_id: str, run_id: str) -> tuple[int, int, int]:
    """Post all pending items transactionally. Returns (posted, failed, skipped).

    Performance: items run with bounded concurrency (asyncio.gather) so 30 in-house
    transactions complete in ~3s wall time instead of 30s sequential. Each item
    keeps its own MongoDB transaction for atomicity, and the unique index on
    folio_charges still guarantees idempotency under parallel load.
    """
    posted = 0
    failed = 0

    items: list[dict] = await db.night_audit_run_items.find(
        {"run_id": run_id, "status": IS_PENDING},
        {"_id": 0},
    ).to_list(20000)

    if not items:
        skipped = await db.night_audit_run_items.count_documents(
            {"run_id": run_id, "status": IS_SKIPPED},
        )
        return 0, 0, skipped

    # Bounded concurrency: 8 paralel transaction makul yuk altinda hizli ve guvenli
    sem = asyncio.Semaphore(8)
    heartbeat_counter = {"n": 0}

    async def _run_one(item: dict) -> bool:
        async with sem:
            if item["posting_type"] == "room_charge":
                ok = await _post_room_charge_item(tenant_id, item, run_id)
            elif item["posting_type"] == "no_show":
                ok = await _post_no_show_item(tenant_id, item, run_id)
            else:
                ok = False
            heartbeat_counter["n"] += 1
            if heartbeat_counter["n"] % 20 == 0:
                try:
                    await _heartbeat(run_id)
                except Exception:
                    pass
            return ok

    results = await asyncio.gather(*(_run_one(it) for it in items), return_exceptions=True)
    for r in results:
        if isinstance(r, Exception):
            failed += 1
        elif r:
            posted += 1
        else:
            failed += 1

    # Count skipped
    skipped = await db.night_audit_run_items.count_documents(
        {"run_id": run_id, "status": IS_SKIPPED},
    )
    return posted, failed, skipped


async def _run_posting_transaction(post):
    # MongoDB retries transient conflicts and uncertain commits using the
    # same transaction callback. Durable side effects stay inside the session.
    async with await client.start_session() as session:
        return await session.with_transaction(
            post,
            read_concern=ReadConcern("snapshot"),
            write_concern=WriteConcern("majority"),
            read_preference=ReadPreference.PRIMARY,
        )


async def _post_room_charge_item(tenant_id: str, item: dict, run_id: str) -> bool:
    """Post a single room charge within a MongoDB transaction."""
    item_id = item["id"]
    charge_id = str(uuid.uuid4())
    journal_id = str(uuid.uuid4())
    now = _now_iso()

    async def post(session):
        # 1. Claim item atomically
        claimed = await db.night_audit_run_items.find_one_and_update(
            {"id": item_id, "status": IS_PENDING},
            {"$set": {"status": "processing", "updated_at": now}},
            session=session,
        )
        if not claimed:
            return False  # Already claimed or processed

        # 2. Insert folio charge (unique index prevents duplicate)
        charge_doc = {
            "id": charge_id,
            "tenant_id": tenant_id,
            "folio_id": item["folio_id"],
            "booking_id": item["booking_id"],
            "charge_category": "room",
            "charge_type": "room_charge",
            "description": f"Room charge - {item['posting_date']}",
            "unit_price": item["amount"],
            "quantity": 1,
            "amount": item["amount"],
            "tax_rate": item.get(
                "tax_rate",
                round((VAT_RATE + ACCOMMODATION_TAX_RATE) * 100, 1),
            ),
            "tax_amount": item["tax_amount"],
            "tax_breakdown": item.get("tax_breakdown", {}),
            "tax_inclusive": bool(item.get("tax_inclusive")),
            "total": item["total"],
            "currency": item.get("currency", DEFAULT_CURRENCY),
            "business_date": item["posting_date"],
            "date": now,
            "night_audit_date": item["posting_date"],
            "posted_by": "night_audit",
            "run_id": run_id,
            "run_item_id": item_id,
            "voided": False,
            "created_at": now,
        }
        from modules.pms_core.automatic_folio_routing import route_new_charge

        await route_new_charge(db, tenant_id, charge_doc, session=session)
        await db.folio_charges.insert_one({**charge_doc}, session=session)

        # 3. Update folio balance
        if charge_doc["folio_id"]:
            await db.folios.update_one(
                {"id": charge_doc["folio_id"], "tenant_id": tenant_id},
                {"$inc": {"balance": item["total"]}},
                session=session,
            )

        # Room posting changes the reservation's posted balance just
        # like SPA/minibar/POS posting. Commit the derived booking
        # projection with the charge; failure must roll back both.
        from core.booking_payment_state import refresh_booking_payment_state
        await refresh_booking_payment_state(db, tenant_id, item["booking_id"], session=session, strict=True)

        # 4. Journal / audit entry
        await db.pms_audit_trail.insert_one(
            {
                "id": journal_id,
                "tenant_id": tenant_id,
                "entity_type": "folio_charge",
                "entity_id": charge_id,
                "action": "night_audit_room_charge",
                "performed_by": "night_audit",
                "metadata": {
                    "run_id": run_id,
                    "booking_id": item["booking_id"],
                    "folio_id": item["folio_id"],
                    "amount": item["total"],
                    "business_date": item["posting_date"],
                },
                "timestamp": now,
            },
            session=session,
        )

        # 5. Mark item posted
        await db.night_audit_run_items.update_one(
            {"id": item_id},
            {
                "$set": {
                    "status": IS_POSTED,
                    "journal_entry_id": journal_id,
                    "posted_folio_id": charge_doc["folio_id"],
                    "updated_at": now,
                }
            },
            session=session,
        )

        return True

    try:
        return await _run_posting_transaction(post)

    except DuplicateKeyError:
        # Charge already exists — mark as skipped (idempotent)
        await db.night_audit_run_items.update_one(
            {"id": item_id},
            {"$set": {"status": IS_SKIPPED, "reason": "duplicate_charge_prevented", "updated_at": _now_iso()}},
        )
        return True  # Not a failure, just already posted

    except Exception as e:
        logger.error("Room charge posting failed for item %s: %s", item_id, e)
        await db.night_audit_run_items.update_one(
            {"id": item_id},
            {"$set": {"status": IS_FAILED, "reason": str(e)[:500], "updated_at": _now_iso()}},
        )
        return False


async def _post_no_show_item(tenant_id: str, item: dict, run_id: str) -> bool:
    """Post a no-show entry: update booking status and optionally charge fee."""
    item_id = item["id"]
    now = _now_iso()

    async def post(session):
        # Claim item
        claimed = await db.night_audit_run_items.find_one_and_update(
            {"id": item_id, "status": IS_PENDING},
            {"$set": {"status": "processing", "updated_at": now}},
            session=session,
        )
        if not claimed:
            return False

        # Mark booking as no-show
        await db.bookings.update_one(
            {"id": item["booking_id"], "tenant_id": tenant_id},
            {
                "$set": {
                    "status": "no_show",
                    "no_show_date": now,
                    "no_show_processed_by": "night_audit",
                }
            },
            session=session,
        )

        # Release room
        if item.get("room_id"):
            await db.rooms.update_one(
                {"id": item["room_id"], "tenant_id": tenant_id},
                {"$set": {"status": "available", "current_booking_id": None}},
                session=session,
            )

        # Post no-show fee if applicable
        if item["amount"] > 0 and item.get("folio_id"):
            fee_id = str(uuid.uuid4())
            await db.folio_charges.insert_one(
                {
                    "id": fee_id,
                    "tenant_id": tenant_id,
                    "folio_id": item["folio_id"],
                    "booking_id": item["booking_id"],
                    "charge_category": "no_show_fee",
                    "charge_type": "no_show_fee",
                    "description": f"No-show fee - {item['posting_date']}",
                    "amount": item["amount"],
                    "total": item["amount"],
                    "tax_amount": 0,
                    "business_date": item["posting_date"],
                    "date": now,
                    "posted_by": "night_audit",
                    "run_id": run_id,
                    "run_item_id": item_id,
                    "voided": False,
                    "created_at": now,
                },
                session=session,
            )

        # Mark item posted
        await db.night_audit_run_items.update_one(
            {"id": item_id},
            {"$set": {"status": IS_POSTED, "updated_at": now}},
            session=session,
        )

        return True

    try:
        posted = await _run_posting_transaction(post)
        if posted:
            # Same as a manual no-show: a terminal booking must not keep its
            # room-night locks, or the rest of the stay stays unsellable.
            try:
                from core.atomic_booking import release_booking_nights

                await release_booking_nights(tenant_id, item["booking_id"], reason="no_show:night_audit")
            except Exception as release_error:
                logger.warning("Failed to release night locks for audit no-show %s: %s", item["booking_id"], release_error)
        return posted

    except Exception as e:
        logger.error("No-show posting failed for item %s: %s", item_id, e)
        await db.night_audit_run_items.update_one(
            {"id": item_id},
            {"$set": {"status": IS_FAILED, "reason": str(e)[:500], "updated_at": _now_iso()}},
        )
        return False


# ═══════════════════════════════════════════════════════════════
#  5. RECONCILIATION
# ═══════════════════════════════════════════════════════════════


async def _reconcile(run_id: str) -> dict[str, Any]:
    """Verify posting integrity before rolling the date."""
    total = await db.night_audit_run_items.count_documents({"run_id": run_id})
    posted = await db.night_audit_run_items.count_documents({"run_id": run_id, "status": IS_POSTED})
    skipped = await db.night_audit_run_items.count_documents({"run_id": run_id, "status": IS_SKIPPED})
    failed_count = await db.night_audit_run_items.count_documents({"run_id": run_id, "status": IS_FAILED})
    pending = await db.night_audit_run_items.count_documents({"run_id": run_id, "status": IS_PENDING})
    processing = await db.night_audit_run_items.count_documents({"run_id": run_id, "status": "processing"})

    if failed_count > 0:
        return {
            "passed": False,
            "has_failed_items": True,
            "reason": f"{failed_count} item(s) failed posting",
            "total": total,
            "posted": posted,
            "skipped": skipped,
            "failed": failed_count,
            "pending": pending,
        }
    if pending > 0 or processing > 0:
        return {
            "passed": False,
            "has_failed_items": False,
            "reason": f"{pending} pending, {processing} processing items remain",
            "total": total,
            "posted": posted,
            "skipped": skipped,
            "pending": pending,
        }

    return {
        "passed": True,
        "total": total,
        "posted": posted,
        "skipped": skipped,
        "failed": 0,
    }


# ═══════════════════════════════════════════════════════════════
#  6. BUSINESS DATE ROLL
# ═══════════════════════════════════════════════════════════════


async def _roll_business_date(tenant_id: str, current_bd: str, run_id: str):
    """Advance the business date. Only called after successful reconciliation."""
    # Recheck on resume and before date roll: an inbox event may have arrived
    # after the initial validation. Never reclassify it as an automatic no-show.
    mapping_blocker = mapping_close_blocker(await load_mapping_issues(tenant_id, current_bd, database=db))
    if mapping_blocker:
        raise ValueError(mapping_blocker["message"])
    next_bd = _next_date(current_bd)
    run = (
        await db.night_audit_runs.find_one(
            {"tenant_id": tenant_id, "id": run_id},
            {"_id": 0, "trigger_source": 1, "started_by": 1},
        )
        or {}
    )
    actor = run.get("started_by") or {}
    await db.tenant_settings.update_one(
        {"tenant_id": tenant_id},
        {
            "$set": {
                "business_date": next_bd,
                "previous_business_date": current_bd,
                "business_date_updated_at": _now_iso(),
                "business_date_update_source": "night_audit",
                "business_date_updated_by": actor.get("id") or actor.get("email") or "system",
                "business_date_audit_run_id": run_id,
                "business_date_trigger_source": run.get("trigger_source") or "manual",
            }
        },
        upsert=True,
    )
    logger.info("Business date rolled: %s → %s (tenant: %s)", current_bd, next_bd, tenant_id)


STAYOVER_DIRTY_FROM = ["clean", "inspected", None, ""]


async def mark_stayover_rooms_dirty(tenant_id: str, run_id: str) -> int:
    """Gece denetiminden sonra konaklayan misafirin odasını kirliye çeker.

    Yalnız temizlik durumu değişir; satış/doluluk durumu (``status``) ve oda
    sahipliği (``current_booking_id``) olduğu gibi kalır. Otel ayarlarında
    ``night_audit_mark_stayovers_dirty`` false ise hiçbir şey yapılmaz.
    """
    settings = await db.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "night_audit_mark_stayovers_dirty": 1}) or {}
    if settings.get("night_audit_mark_stayovers_dirty") is False:
        return 0
    rooms = await db.rooms.find(
        {"tenant_id": tenant_id, "status": "occupied", "current_booking_id": {"$nin": [None, ""]}},
        {"_id": 0, "id": 1, "current_booking_id": 1, "housekeeping_status": 1},
    ).to_list(5000)
    if not rooms:
        return 0
    booking_ids = [room["current_booking_id"] for room in rooms]
    in_house = {
        row["id"]
        async for row in db.bookings.find(
            {"tenant_id": tenant_id, "id": {"$in": booking_ids}, "status": {"$in": ["checked_in", "in_house"]}},
            {"_id": 0, "id": 1},
        )
    }
    now = _now_iso()
    marked = 0
    for room in rooms:
        if room["current_booking_id"] not in in_house:
            continue
        result = await db.rooms.update_one(
            {
                "tenant_id": tenant_id,
                "id": room["id"],
                "status": "occupied",
                "current_booking_id": room["current_booking_id"],
                "housekeeping_status": {"$in": STAYOVER_DIRTY_FROM},
            },
            {
                "$set": {
                    "housekeeping_status": "dirty",
                    "hk_status": "dirty",
                    "housekeeping_updated_at": now,
                    "housekeeping_updated_by": "night_audit",
                    "stayover_dirty_run_id": run_id,
                    "updated_at": now,
                }
            },
        )
        marked += result.modified_count
    if marked:
        try:
            from routers.housekeeping import _invalidate_hk_caches

            _invalidate_hk_caches(tenant_id)
        except Exception:  # pragma: no cover - cache is advisory
            logger.debug("housekeeping cache invalidation skipped", exc_info=True)
    return marked


# ═══════════════════════════════════════════════════════════════
#  7. RESUME
# ═══════════════════════════════════════════════════════════════


async def resume_night_audit(
    tenant_id: str,
    run_id: str,
    actor: dict = None,
) -> dict[str, Any]:
    """
    Resume a failed/partial_recovery run.
    Resets failed items to pending and re-enters the posting pipeline.
    """
    run = await db.night_audit_runs.find_one(
        {"id": run_id, "tenant_id": tenant_id},
        {"_id": 0},
    )
    if not run:
        return {"success": False, "error": "Run not found", "code": "NOT_FOUND"}
    if run["status"] not in (S_FAILED, S_PARTIAL, S_BLOCKED):
        return {"success": False, "error": f"Run status is {run['status']}, cannot resume", "code": "INVALID_STATE"}
    if run.get("dry_run"):
        return {
            "success": False,
            "error": "Dry-run audits cannot be resumed; abort this run and start a new audit",
            "code": "DRY_RUN_NOT_RESUMABLE",
        }

    # Reset failed items to pending
    await db.night_audit_run_items.update_many(
        {"run_id": run_id, "status": IS_FAILED},
        {"$set": {"status": IS_PENDING, "reason": None, "updated_at": _now_iso()}},
    )

    # If blocked, re-run validation first
    if run["status"] == S_BLOCKED:
        bd = run["business_date"]
        prop_id = run.get("property_id", DEFAULT_PROPERTY)
        await db.night_audit_runs.update_one(
            {"id": run_id},
            {
                "$set": {
                    "status": S_RUNNING,
                    "stage": ST_VALIDATING,
                    "errors": [],
                    "updated_at": _now_iso(),
                    "completed_at": None,
                    "last_heartbeat_at": _now_iso(),
                }
            },
        )
        validation = await _validate_preconditions(tenant_id, prop_id, bd)
        if validation["blocking_errors"]:
            await db.night_audit_runs.update_one(
                {"id": run_id},
                {
                    "$set": {
                        "status": S_BLOCKED,
                        "errors": validation["blocking_errors"],
                        "updated_at": _now_iso(),
                        "completed_at": _now_iso(),
                    }
                },
            )
            return {"success": False, "error": "Still blocked", "code": "STILL_BLOCKED", "blockers": validation["blocking_errors"]}

    # Re-enter pipeline at posting stage
    await db.night_audit_runs.update_one(
        {"id": run_id},
        {
            "$set": {
                "status": S_RUNNING,
                "errors": [],
                "updated_at": _now_iso(),
                "completed_at": None,
                "last_heartbeat_at": _now_iso(),
            }
        },
    )

    return await _posting_and_close(run_id, tenant_id, run["business_date"])


# ═══════════════════════════════════════════════════════════════
#  8. ABORT
# ═══════════════════════════════════════════════════════════════


async def abort_night_audit(
    tenant_id: str,
    run_id: str,
    actor: dict = None,
) -> dict[str, Any]:
    """Abort a running/blocked/partial run. Does NOT roll back posted charges."""
    run = await db.night_audit_runs.find_one(
        {"id": run_id, "tenant_id": tenant_id},
        {"_id": 0},
    )
    if not run:
        return {"success": False, "error": "Run not found", "code": "NOT_FOUND"}
    if run["status"] == S_COMPLETED:
        return {"success": False, "error": "Cannot abort a completed run", "code": "ALREADY_COMPLETED"}

    await db.night_audit_runs.update_one(
        {"id": run_id},
        {
            "$set": {
                "status": S_FAILED,
                "updated_at": _now_iso(),
                "completed_at": _now_iso(),
                "errors": run.get("errors", []) + [f"Aborted by {(actor or {}).get('id', 'unknown')}"],
            }
        },
    )

    # Cancel pending items
    await db.night_audit_run_items.update_many(
        {"run_id": run_id, "status": {"$in": [IS_PENDING, "processing"]}},
        {"$set": {"status": IS_SKIPPED, "reason": "run_aborted", "updated_at": _now_iso()}},
    )

    return {"success": True, "message": "Run aborted", "run_id": run_id}


# ═══════════════════════════════════════════════════════════════
#  8b. PRE-AUDIT PREVIEW (Hazirlik / Genel Bakis)
# ═══════════════════════════════════════════════════════════════


async def _sample_bookings(query: dict, limit: int = 25) -> list[dict]:
    """Engelleyici/uyari listeleri icin orneklem rezervasyonlar (Duzelt linki).

    `guest_name` ve `room_no` bookings dokumaninda bos olabilir (ayri
    guests/rooms koleksiyonlarinda tutulur). Bos olanlari toplu lookup ile
    doldurarak UI'da UUID yerine gercek isim/oda no goster.
    """
    cursor = db.bookings.find(
        query,
        {
            "_id": 0,
            "id": 1,
            "guest_id": 1,
            "guest_name": 1,
            "room_id": 1,
            "room_no": 1,
            "check_in": 1,
            "check_out": 1,
            "status": 1,
            "confirmation_code": 1,
        },
    ).limit(limit)
    items = [b async for b in cursor]

    # Tenant scoping: lookup'lar SADECE caller'in kendi tenant'inda kalmali.
    # query.tenant_id yoksa (regex/karmasik filter) lookup'lari atla — sizinti
    # riskini almaktansa misafir adi gostermemeyi tercih et.
    tenant_id = query.get("tenant_id") if isinstance(query.get("tenant_id"), str) else None
    if not tenant_id:
        return items

    # guests/rooms koleksiyonlari OTORITE — bookings.guest_name eski sync
    # artigi olabilir. Tum guest_id/room_id'ler icin lookup yap, gercek
    # isim/oda no varsa booking field'ini override et.
    missing_guest_ids = {b["guest_id"] for b in items if b.get("guest_id")}
    missing_room_ids = {b["room_id"] for b in items if b.get("room_id")}

    from core.guest_name_utils import is_placeholder_guest_name

    guest_map: dict = {}
    if missing_guest_ids:
        async for g in db.guests.find(
            {"tenant_id": tenant_id, "id": {"$in": list(missing_guest_ids)}},
            {"_id": 0, "id": 1, "name": 1, "first_name": 1, "last_name": 1},
        ):
            full = g.get("name") or " ".join(filter(None, [g.get("first_name"), g.get("last_name")])).strip()
            # Placeholder ("C4", "V4 Refund") guest_map'e KOYMA — booking field'i
            # _sample_bookings sonrasinda display_guest_name fallback'i alir.
            if full and not is_placeholder_guest_name(full):
                guest_map[g["id"]] = full

    room_map: dict = {}
    if missing_room_ids:
        async for r in db.rooms.find(
            {"tenant_id": tenant_id, "id": {"$in": list(missing_room_ids)}},
            {"_id": 0, "id": 1, "room_number": 1, "room_no": 1},
        ):
            room_map[r["id"]] = r.get("room_number") or r.get("room_no")

    from core.guest_name_utils import display_guest_name

    for b in items:
        # guests/rooms her zaman OTORITE — bookings.guest_name eski sync
        # artigi olabilir ("V4 Refund" gibi). Lookup basarisizsa orijinal kalir.
        if b.get("guest_id") in guest_map:
            b["guest_name"] = guest_map[b["guest_id"]]
        else:
            # Hem guest doc'ta hem booking'de placeholder/bos varsa
            # "Misafir <ID8>" fallback uygula.
            b["guest_name"] = display_guest_name(b.get("guest_name"), b.get("guest_id"))
        if b.get("room_id") in room_map and room_map[b["room_id"]]:
            b["room_no"] = room_map[b["room_id"]]

    return items


async def _sample_classified_bookings(
    tenant_id: str,
    bookings: list[dict[str, Any]],
    limit: int = 25,
) -> list[dict]:
    booking_ids = [booking.get("id") for booking in bookings if booking.get("id")]
    if not booking_ids:
        return []
    return await _sample_bookings(
        {
            "tenant_id": tenant_id,
            "id": {"$in": booking_ids[:limit]},
        },
        limit=limit,
    )


from cache_manager import cached as _na_cached  # local import to avoid cycles at module top


@_na_cached(ttl=30, key_prefix="na_preview")
async def build_audit_preview(tenant_id: str, property_id: str | None = None) -> dict:
    """Gece denetimi 'Hazirlik' ekrani icin yapisal ozet.

    HotelRunner'in Genel Bakis sayfasinin mantigi: gece denetimini baslatmadan
    once kullanici neyi yapip neyi yapmadigini gorur, sorunlu rezervasyonlara
    direkt atlar (action=edit_booking + booking_id).

    Doner:
      business_date / calendar_date / date_drift_days
      blockers[] : engelleyici sorunlar (kategori, mesaj, sayi, ornek 25 kayit)
      warnings[] : engellemeyen uyarilar
      rooms      : oda durumlari ozeti
      guests     : misafir hareketleri ozeti
      last_run   : son night_audit_run (varsa) — UI Son Denetim Ozeti'ni dolu tutmak icin
    """
    prop_id = property_id or DEFAULT_PROPERTY

    settings = await db.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0})
    # Match the normal run router's Türkiye calendar guard after 21:00 UTC.
    # Business date remains authoritative and is never timezone-shifted.
    cal = _now().astimezone(ZoneInfo("Europe/Istanbul")).date().isoformat()
    bd = (settings or {}).get("business_date") or cal
    drift = (dt_date.fromisoformat(cal) - dt_date.fromisoformat(bd)).days

    blockers: list[dict] = []
    warnings: list[dict] = []

    # 1) Baska bir is gunu icin running/blocked/partial run var mi?
    active = await db.night_audit_runs.find_one(
        {
            "tenant_id": tenant_id,
            "status": {"$in": [S_RUNNING, S_BLOCKED, S_PARTIAL]},
            "business_date": {"$ne": bd},
        },
        {"_id": 0, "id": 1, "business_date": 1, "status": 1},
    )
    if active:
        blockers.append(
            {
                "category": "active_run_other_date",
                "label": "Baska tarih icin aktif denetim var",
                "message": (f"Farkli is gunu ({active['business_date']}, durum: {active['status']}) icin acik bir denetim mevcut. Once o denetimi tamamlayin/iptal edin."),
                "count": 1,
                "items": [{"run_id": active["id"], "business_date": active["business_date"], "status": active["status"]}],
                "action": "open_run",
            }
        )

    checked_in_for_stay = await _load_bookings_for_date_check(tenant_id, ["checked_in"])
    active_stays, future_stays, _ended_stays, invalid_stays = _partition_stays_for_business_date(
        checked_in_for_stay,
        bd,
    )

    # 2) Oda atamasi olmayan aktif checked-in rezervasyonlar
    orphan_bookings = [booking for booking in active_stays if not booking.get("room_id")]
    orphans_count = len(orphan_bookings)
    if orphans_count > 0:
        blockers.append(
            {
                "category": "checked_in_no_room",
                "label": "Oda atanmamis check-in",
                "message": f"{orphans_count} check-in misafire oda atanmamis.",
                "count": orphans_count,
                "items": await _sample_classified_bookings(tenant_id, orphan_bookings),
                "action": "edit_booking",
            }
        )

    # 3) Acik folio'su olmayan checked-in rezervasyonlar
    active_ids = [booking["id"] for booking in active_stays if booking.get("id")]
    checked_in = []
    if active_ids:
        checked_in = await db.bookings.find(
            {"tenant_id": tenant_id, "id": {"$in": active_ids}},
            {"_id": 0, "id": 1, "folio_id": 1, "guest_name": 1, "room_no": 1, "check_in": 1, "check_out": 1},
        ).to_list(2000)
    if checked_in:
        explicit_folio_ids = [bk.get("folio_id") for bk in checked_in if bk.get("folio_id")]
        booking_ids_no_folio = [bk["id"] for bk in checked_in if not bk.get("folio_id")]

        valid_folio_id_set: set = set()
        if explicit_folio_ids:
            async for f in db.folios.find(
                {"id": {"$in": explicit_folio_ids}, "tenant_id": tenant_id, "status": "open"},
                {"_id": 0, "id": 1},
            ):
                valid_folio_id_set.add(f["id"])

        booking_with_open_folio_set: set = set()
        if booking_ids_no_folio:
            async for f in db.folios.find(
                {"booking_id": {"$in": booking_ids_no_folio}, "tenant_id": tenant_id, "status": "open"},
                {"_id": 0, "booking_id": 1},
            ):
                booking_with_open_folio_set.add(f["booking_id"])

        missing = [bk for bk in checked_in if (bk.get("folio_id") and bk["folio_id"] not in valid_folio_id_set) or (not bk.get("folio_id") and bk["id"] not in booking_with_open_folio_set)]
        if missing:
            blockers.append(
                {
                    "category": "checked_in_no_open_folio",
                    "label": "Acik folyosuz check-in",
                    "message": f"{len(missing)} check-in misafirin acik bir folyosu yok.",
                    "count": len(missing),
                    "items": [
                        {
                            "id": bk["id"],
                            "guest_name": bk.get("guest_name"),
                            "room_no": bk.get("room_no"),
                            "check_in": bk.get("check_in"),
                            "check_out": bk.get("check_out"),
                        }
                        for bk in missing[:25]
                    ],
                    "action": "edit_booking",
                }
            )

    # 4) Cikis tarihi gecmis ama hala checked_in. Date-only ve ISO timestamp
    # alanlari ayni takvim gunune normalize edilir; string siralamasi kullanilmaz.
    checked_in_for_dates = await _load_bookings_for_date_check(tenant_id, ["checked_in"])
    overdue_bookings, invalid_checkouts = _partition_due_bookings(
        checked_in_for_dates,
        "check_out",
        bd,
        include_business_date=True,
    )
    if overdue_bookings:
        blockers.append(
            {
                "category": "overdue_checkouts",
                "label": "Gec cikis (overdue)",
                "message": (f"{len(overdue_bookings)} rezervasyonun cikis tarihi gectigi halde hala 'checked-in'. Cikis yapin veya konaklamayi uzatin."),
                "count": len(overdue_bookings),
                "items": await _sample_classified_bookings(tenant_id, overdue_bookings),
                "action": "checkout_or_extend",
            }
        )
    if invalid_stays:
        blockers.append(
            {
                "category": "invalid_checked_in_stay_dates",
                "label": "Gecersiz check-in tarih araligi",
                "message": f"{len(invalid_stays)} check-in rezervasyonun giris/cikis tarih araligi gecersiz.",
                "count": len(invalid_stays),
                "items": await _sample_classified_bookings(tenant_id, invalid_stays),
                "action": "edit_booking",
            }
        )
    if future_stays:
        warnings.append(
            {
                "category": "future_checked_in_stays",
                "label": "Gelecek tarihli check-in kaydi",
                "message": (f"{len(future_stays)} check-in rezervasyonun giris tarihi is gununden sonra. Bu kayitlar bugunun oda masrafina dahil edilmeyecek."),
                "count": len(future_stays),
                "items": await _sample_classified_bookings(tenant_id, future_stays),
                "action": "edit_booking",
            }
        )

    # 5) Gelis tarihi gecmis confirmed/guaranteed (no-check-in). Oda atamasi
    # olmayanlar check-in eylemine yonlendirilmez; ayri veri butunlugu blocker'i olur.
    arrival_candidates = await _load_bookings_for_date_check(
        tenant_id,
        ["confirmed", "guaranteed"],
    )
    pending_arrivals, invalid_arrivals = _partition_due_bookings(
        arrival_candidates,
        "check_in",
        bd,
    )
    auto_scope = await _auto_no_show_scope(tenant_id)
    auto_no_shows = [booking for booking in pending_arrivals if auto_no_show_covers(booking, auto_scope)]
    if auto_no_shows:
        warnings.append(
            {
                "category": "auto_no_show",
                "label": "Otomatik no-show",
                "message": (
                    f"{len(auto_no_shows)} bekleyen geliş otel ayarı gereği gece denetiminde no-show olarak işlenecek."
                ),
                "count": len(auto_no_shows),
                "items": await _sample_classified_bookings(tenant_id, auto_no_shows),
            }
        )
    auto_ids = {booking.get("id") for booking in auto_no_shows}
    pending_with_room, pending_without_room = _split_pending_arrivals(
        [booking for booking in pending_arrivals if booking.get("id") not in auto_ids]
    )
    if pending_with_room:
        blockers.append(
            {
                "category": "pending_arrivals",
                "label": "Bekleyen geliş (no-check-in)",
                "message": (f"{len(pending_with_room)} rezervasyonun giris tarihi gectigi halde check-in yapilmadi. Check-in yapin, no-show isaretleyin veya iptal edin."),
                "count": len(pending_with_room),
                "items": await _sample_classified_bookings(tenant_id, pending_with_room),
                "action": "checkin_or_no_show",
            }
        )
    if pending_without_room:
        blockers.append(
            {
                "category": "pending_arrivals_no_room",
                "label": "Oda atamasi gereken bekleyen gelis",
                "message": (f"{len(pending_without_room)} bekleyen geliste oda atamasi yok. Check-in oncesinde oda atayin; gerekirse no-show veya iptal karari verin."),
                "count": len(pending_without_room),
                "items": await _sample_classified_bookings(tenant_id, pending_without_room),
                "action": "assign_room",
            }
        )
    invalid_date_bookings = invalid_checkouts + invalid_arrivals
    if invalid_date_bookings:
        blockers.append(
            {
                "category": "invalid_reservation_dates",
                "label": "Gecersiz rezervasyon tarihleri",
                "message": (f"{len(invalid_date_bookings)} aktif rezervasyonda gecerli giris/cikis tarihi yok. Gece denetiminden once tarihleri duzeltin."),
                "count": len(invalid_date_bookings),
                "items": await _sample_classified_bookings(tenant_id, invalid_date_bookings),
                "action": "edit_booking",
            }
        )

    mapping_issues = await load_mapping_issues(tenant_id, bd, database=db)
    mapping_blocker = mapping_close_blocker(mapping_issues)
    if mapping_blocker:
        blockers.append(mapping_blocker)
    future_mapping = [item for item in mapping_issues if not item["blocks_close"]]
    if future_mapping:
        warnings.append({"category": "future_channel_mapping", "label": "Gelecek kanal rezervasyonu eşleştirmesi",
                         "message": f"{len(future_mapping)} gelecek tarihli kanal rezervasyonu henüz PMS'e kabul edilmedi.",
                         "count": len(future_mapping), "items": future_mapping[:25], "action": "review_channel_mapping"})

    # 6) Devam eden housekeeping (uyari, engellemez)
    inprog_hk = await db.housekeeping_tasks.count_documents(
        {
            "tenant_id": tenant_id,
            "status": {"$in": ["in_progress", "started"]},
        }
    )
    if inprog_hk > 0:
        warnings.append(
            {
                "category": "housekeeping_in_progress",
                "label": "Devam eden kat hizmetleri",
                "message": f"{inprog_hk} oda kat hizmetleri devam ediyor.",
                "count": inprog_hk,
            }
        )

    # 7) Acik POS / SPA siparişleri (varsa)
    try:
        open_pos = await db.pos_orders.count_documents(
            {
                "tenant_id": tenant_id,
                "status": {"$in": ["open", "pending"]},
            }
        )
        if open_pos > 0:
            warnings.append(
                {
                    "category": "pos_open_orders",
                    "label": "Acik POS siparişleri",
                    "message": f"{open_pos} POS siparişi hala acik (folyoya henüz yansimamis olabilir).",
                    "count": open_pos,
                }
            )
    except Exception:
        pass

    # 8) Oda ve hareket özeti. Dashboard/AI/Night Audit aynı açık iş günü,
    # aktif envanter ve rezervasyon-overlap sözleşmesini kullanır.
    from modules.pms_core.operational_snapshot_service import build_operational_snapshot

    operational = await build_operational_snapshot(
        tenant_id,
        business_date=bd,
        database=db,
    )
    room_status_counts = operational["room_status"]
    rooms_summary = {
        "total": operational["total_rooms"],
        "occupied": operational["occupied_rooms"],
        "available": room_status_counts.get("available", 0) + room_status_counts.get("clean", 0),
        "dirty": room_status_counts.get("dirty", 0),
        "out_of_order": room_status_counts.get("out_of_order", 0) + room_status_counts.get("ooo", 0),
        "blocked": room_status_counts.get("blocked", 0),
    }

    # 9) Misafir hareketleri ozeti
    in_house = operational["in_house_stays"]
    # The snapshot counts only open stays. The person closing the day also needs
    # the guests who already arrived and left on it.
    from modules.pms_core.stay_night_metrics import load_day_movements

    movements = await load_day_movements(db, tenant_id, dt_date.fromisoformat(bd[:10]))
    cancellations_today = await db.bookings.count_documents(
        {
            "tenant_id": tenant_id,
            "status": "cancelled",
            "$or": [{"cancelled_at": {"$regex": f"^{bd}"}}, {"updated_at": {"$regex": f"^{bd}"}}],
        }
    )
    guests_summary = {
        "in_house": in_house,
        "arriving_today": movements["arrivals"],
        "departing_today": movements["departures"],
        "cancellations_today": cancellations_today,
    }

    # 10) Bu is gunu icin son run (UI Son Denetim Ozeti'ni doldurmak icin)
    last_run = await db.night_audit_runs.find_one(
        {"tenant_id": tenant_id, "property_id": prop_id, "business_date": bd},
        {"_id": 0},
        sort=[("started_at", -1)],
    )

    return {
        "business_date": bd,
        "calendar_date": cal,
        "date_drift_days": drift,
        "ready": len(blockers) == 0,
        "blockers": blockers,
        "warnings": warnings,
        "rooms": rooms_summary,
        "guests": guests_summary,
        "last_run": last_run,
    }


# ═══════════════════════════════════════════════════════════════
#  9. QUERIES
# ═══════════════════════════════════════════════════════════════


async def get_run_status(tenant_id: str, property_id: str = None) -> dict:
    """Get current night audit status for a tenant."""
    prop_id = property_id or DEFAULT_PROPERTY
    settings = await db.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0})
    bd = (settings or {}).get("business_date", _now().date().isoformat())

    latest_run = await db.night_audit_runs.find_one(
        {"tenant_id": tenant_id, "property_id": prop_id},
        {"_id": 0},
        sort=[("started_at", -1)],
    )

    running_count = await db.night_audit_runs.count_documents(
        {"tenant_id": tenant_id, "status": S_RUNNING},
    )
    blocked_count = await db.night_audit_runs.count_documents(
        {"tenant_id": tenant_id, "status": S_BLOCKED},
    )
    partial_count = await db.night_audit_runs.count_documents(
        {"tenant_id": tenant_id, "status": S_PARTIAL},
    )

    return {
        "current_business_date": bd,
        "latest_run": latest_run,
        "running_count": running_count,
        "blocked_count": blocked_count,
        "partial_recovery_count": partial_count,
    }


async def get_runs(
    tenant_id: str,
    limit: int = 20,
    skip: int = 0,
    status_filter: str = None,
    start_date: str = None,
    end_date: str = None,
) -> dict:
    """List night audit runs for a tenant."""
    query: dict[str, Any] = {"tenant_id": tenant_id}
    if status_filter:
        query["status"] = status_filter
    if start_date or end_date:
        query["business_date"] = {}
        if start_date:
            query["business_date"]["$gte"] = start_date
        if end_date:
            query["business_date"]["$lte"] = end_date
    runs = (
        await db.night_audit_runs.find(
            query,
            {"_id": 0, "lock_token": 0},
        )
        .sort([("started_at", -1), ("id", -1)])
        .skip(skip)
        .limit(limit)
        .to_list(limit)
    )
    total = await db.night_audit_runs.count_documents(query)
    return {"runs": runs, "total": total, "limit": limit, "skip": skip}


async def get_run_detail(tenant_id: str, run_id: str) -> dict | None:
    """Get a specific run by ID."""
    return await db.night_audit_runs.find_one(
        {"id": run_id, "tenant_id": tenant_id},
        {"_id": 0},
    )


async def get_run_items(
    tenant_id: str,
    run_id: str,
    status_filter: str = None,
    limit: int = 100,
    skip: int = 0,
) -> dict:
    """List items for a specific run."""
    query: dict[str, Any] = {"run_id": run_id, "tenant_id": tenant_id}
    if status_filter:
        query["status"] = status_filter
    items = (
        await db.night_audit_run_items.find(
            query,
            {"_id": 0},
        )
        .sort("created_at", 1)
        .skip(skip)
        .limit(limit)
        .to_list(limit)
    )
    total = await db.night_audit_run_items.count_documents(query)
    return {"items": items, "total": total, "limit": limit, "skip": skip}


async def detect_stale_runs() -> list[dict]:
    """Find runs that appear stuck (running but heartbeat expired)."""
    cutoff = (_now() - timedelta(seconds=STALE_THRESHOLD_SECONDS)).isoformat()
    stale = await db.night_audit_runs.find(
        {"status": S_RUNNING, "last_heartbeat_at": {"$lt": cutoff}},
        {"_id": 0},
    ).to_list(100)
    return stale


async def get_health_metrics() -> dict[str, Any]:
    """Provide metrics for /health/deep endpoint."""
    try:
        # Get any tenant's last successful close
        last_completed = await db.night_audit_runs.find_one(
            {"status": S_COMPLETED},
            {"_id": 0, "completed_at": 1, "business_date": 1, "tenant_id": 1},
            sort=[("completed_at", -1)],
        )
        running = await db.night_audit_runs.count_documents({"status": S_RUNNING})
        blocked = await db.night_audit_runs.count_documents({"status": S_BLOCKED})
        partial = await db.night_audit_runs.count_documents({"status": S_PARTIAL})
        failed = await db.night_audit_runs.count_documents({"status": S_FAILED})
        stale = await detect_stale_runs()

        # Current business date (from first tenant)
        settings = await db.tenant_settings.find_one({}, {"_id": 0, "business_date": 1})

        return {
            "current_business_date": (settings or {}).get("business_date"),
            "last_successful_close_at": last_completed.get("completed_at") if last_completed else None,
            "last_completed_date": last_completed.get("business_date") if last_completed else None,
            "running_count": running,
            "blocked_count": blocked,
            "partial_recovery_count": partial,
            "failed_count": failed,
            "stale_running_count": len(stale),
        }
    except Exception as e:
        return {"error": str(e)}
