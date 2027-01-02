"""
Atomic Check-in / Check-out — Transaction Safety
=================================================
Single entry point for ALL check-in and check-out operations.

Uses MongoDB transactions to guarantee:
  - Booking status, room status, folio, housekeeping, audit, and outbox
    are updated atomically — ALL succeed or ALL roll back.

Every code path that performs a check-in or check-out MUST call these functions.
Direct db.bookings.update_one({status: "checked_in/checked_out"}) is FORBIDDEN
outside this module.
"""

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from pymongo import ReadPreference
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core.business_date_transition_guard import enforce_business_date_transition
from core.database import client, db
from core.document_numbers import next_document_number
from core.tenant_db import tenant_context
from modules.pms_core.report_money import currency_code
from modules.pms_core.room_occupancy import vacate_room
from shared_kernel.audit_helper import audit_log

logger = logging.getLogger("core.atomic_checkin_checkout")

CHECKIN_ELIGIBLE_STATUSES = ["confirmed", "guaranteed", "pending"]
ROOM_BLOCKED_STATUSES = ["out_of_order", "out_of_service", "maintenance"]


class CheckInError(Exception):
    """Raised when check-in fails validation."""


class CheckOutError(Exception):
    """Raised when check-out fails validation."""


class UnsettledGroupPayers(CheckOutError):
    def __init__(self, folios: list[dict[str, Any]]):
        super().__init__("Ödeyen folyolarında kapatılmamış bakiye var")
        self.folios = folios


# ═══════════════════════════════════════════════════════════
#  CHECK-IN (ATOMIC)
# ═══════════════════════════════════════════════════════════


async def check_in_booking_atomic(
    booking_id: str,
    tenant_id: str,
    actor_id: str,
    actor_name: str = "",
    override_reason: str | None = None,
    extra_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Atomically check in a booking.

    Inside ONE transaction:
      1. Validate booking exists & status eligible
      2. Validate room not blocked
      3. Ensure folio exists (create if missing)
      4. Update booking → checked_in
      5. Update room → occupied
      6. Insert audit log
      7. Insert outbox event

    Returns dict with success info.
    Raises CheckInError on validation failure (no partial state).
    """
    now = datetime.now(UTC)
    now_iso = now.isoformat()

    from core.kbs_readiness import booking_readiness

    if await db.kbs_cloud_configs.find_one({'tenant_id': tenant_id, 'id': 'kbs_cloud_jandarma'}, {'_id': 1}):
        readiness = await booking_readiness(db, tenant_id, booking_id)
        if not readiness['ready']:
            raise CheckInError('KBS kimlik bilgilerini ve tüm konaklayanları girişten önce tamamlayın.')

    import os

    async def _txn(session):
        # ── 1. Load & validate booking ──
        booking = await db.bookings.find_one(
            {"id": booking_id, "tenant_id": tenant_id},
            {"_id": 0},
            session=session,
        )
        if not booking:
            raise CheckInError("Booking not found")

        current_status = booking.get("status", "")
        if current_status not in CHECKIN_ELIGIBLE_STATUSES:
            raise CheckInError(f"Cannot check in booking with status '{current_status}'. Eligible statuses: {CHECKIN_ELIGIBLE_STATUSES}")

        # Business date is the operational clock. Wall-clock time must not
        # allow a future arrival to be checked in while night audit is still
        # on an earlier business date. Room override_reason does not bypass
        # this date guard; early-arrival overrides require a separate flow.
        await enforce_business_date_transition(
            db,
            tenant_id=tenant_id,
            booking=booking,
            operation="check_in",
            error_cls=CheckInError,
            session=session,
        )

        room_id = booking.get("room_id")
        if not room_id:
            raise CheckInError("No room assigned to this booking")

        # ── 2. Validate room ──
        room = await db.rooms.find_one(
            {"id": room_id, "tenant_id": tenant_id},
            {"_id": 0},
            session=session,
        )
        if not room:
            raise CheckInError("Assigned room not found")

        room_status = room.get("status", "")
        allowed_room_statuses = {"available", "inspected", "clean"}
        if room_status in ROOM_BLOCKED_STATUSES:
            raise CheckInError(f"Room {room.get('room_number')} is {room_status} and cannot be used for check-in")
        if room_status not in allowed_room_statuses and not override_reason:
            raise CheckInError(f"Room {room.get('room_number')} is not ready (status: {room_status}). Provide override_reason to force check-in.")

        # ── 3. Ensure folio exists ──
        folio = await db.folios.find_one(
            {"booking_id": booking_id, "tenant_id": tenant_id},
            {"_id": 0},
            session=session,
        )
        if not folio:
            folio_id = str(uuid.uuid4())
            # Reserved outside the transaction: parallel check-ins must not block each other.
            folio_number = f"F-{now.year}-{await next_document_number(db, tenant_id, 'folios', 'folio_number'):05d}"
            folio_doc = {
                "id": folio_id,
                "tenant_id": tenant_id,
                "booking_id": booking_id,
                "folio_number": folio_number,
                "folio_type": "guest",
                "currency": currency_code(booking.get("currency")),
                "status": "open",
                "guest_id": booking.get("guest_id"),
                "balance": 0.0,
                "created_at": now_iso,
            }
            await db.folios.insert_one(folio_doc, session=session)
            logger.info("Auto-created folio %s for booking %s", folio_id, booking_id)

        # ── 4. Update booking → checked_in ──
        booking_update = {
            "status": "checked_in",
            "checked_in_at": now_iso,
            "messaging_pending.checked_in": now_iso,
            "checked_in_by": actor_name or actor_id,
            "updated_at": now_iso,
        }
        if override_reason:
            booking_update["check_in_override_reason"] = override_reason
        if extra_fields:
            booking_update.update(extra_fields)

        await db.bookings.update_one(
            {"id": booking_id, "tenant_id": tenant_id},
            {"$set": booking_update},
            session=session,
        )

        # ── 5. Update room → occupied (atomic CAS — F8A tur-22 / CI #37
        #        P0 fix: line-104 pre-check is TOCTOU vs the unconditional
        #        update_one that used to live here; concurrent OOO/maintenance
        #        marks could change room.status between find_one and
        #        update_one, leading to walk-in/check-in succeeding on a
        #        blocked room and returning success=true with a fresh booking
        #        — overbook + maintenance-risk. CAS filter requires status
        #        to STILL be in the allowed set at write time; if not,
        #        modified_count==0 → raise CheckInError → transaction
        #        rollback → no booking persisted, no audit, no outbox).
        if override_reason:
            # Override path: any non-blocked status is acceptable.
            cas_status_filter = {"$nin": ROOM_BLOCKED_STATUSES}
        else:
            cas_status_filter = {"$in": list(allowed_room_statuses)}
        room_update_result = await db.rooms.update_one(
            {
                "id": room_id,
                "tenant_id": tenant_id,
                "status": cas_status_filter,
            },
            {"$set": {"status": "occupied", "current_booking_id": booking_id}},
            session=session,
        )
        if room_update_result.modified_count == 0:
            raise CheckInError(f"Room {room.get('room_number')} status changed during check-in (concurrent state mutation; check-in aborted to prevent overbook)")

        # ── 6. Audit log ──
        await audit_log(
            actor_id=actor_id,
            tenant_id=tenant_id,
            entity_type="booking",
            entity_id=booking_id,
            action="check_in_completed",
            metadata={
                "room_id": room_id,
                "room_number": room.get("room_number"),
                "override_reason": override_reason,
            },
            session=session,
        )

        # ── 7. Outbox event ──
        outbox_doc = {
            "id": str(uuid.uuid4()),
            "event_id": str(uuid.uuid4()),
            "event_type": "guest.checked_in.v1",
            "tenant_id": tenant_id,
            "payload": {
                "booking_id": booking_id,
                "room_id": room_id,
                "guest_id": booking.get("guest_id"),
                "checked_in_at": now_iso,
            },
            "status": "pending",
            "created_at": now_iso,
            "retry_count": 0,
        }
        await db.outbox_events.insert_one(outbox_doc, session=session)

        return {"room_id": room_id, "room_number": room.get("room_number")}

    with tenant_context(tenant_id):
        if os.environ.get("MONGO_DISABLE_TRANSACTIONS") == "1":
            txn_result = await _txn(None)
        else:
            async with await client.start_session() as session:
                txn_result = await session.with_transaction(
                    _txn,
                    read_concern=ReadConcern("snapshot"),
                    write_concern=WriteConcern("majority"),
                    read_preference=ReadPreference.PRIMARY,
                )

    room_id = txn_result["room_id"]
    room_number = txn_result["room_number"]

    logger.info(
        "Atomic check-in completed: booking=%s room=%s actor=%s",
        booking_id,
        room_id,
        actor_id,
    )

    kbs_queued = False
    # KBS auto-enqueue (transaction sonrası, non-blocking).
    # Hata olursa log'lar; check-in başarısız olmaz.
    try:
        from core.kbs_auto_enqueue import auto_enqueue_kbs

        kbs_queued = bool(await auto_enqueue_kbs(
            tenant_id,
            booking_id,
            action="checkin",
            actor=f"system:checkin:{actor_id}",
        ))
    except Exception as e:
        logger.warning("KBS auto-enqueue (checkin) failed: %s", e)

    from core.kbs_readiness import checkin_notice

    return {
        "success": True,
        "booking_id": booking_id,
        "room_id": room_id,
        "room_number": room_number,
        "checked_in_at": now_iso,
        "kbs_queued": kbs_queued,
        **await checkin_notice(db, tenant_id, booking_id),
    }


# ═══════════════════════════════════════════════════════════
#  CHECK-OUT (ATOMIC)
# ═══════════════════════════════════════════════════════════


async def check_out_booking_atomic(
    booking_id: str,
    tenant_id: str,
    actor_id: str,
    actor_name: str = "",
    force: bool = False,
    extra_fields: dict[str, Any] | None = None,
    *,
    require_settled_payers: bool = False,
) -> dict[str, Any]:
    """
    Atomically check out a booking.

    Inside ONE transaction:
      1. Validate booking exists & status = checked_in
      2. Load folio & validate balance (unless force=True)
      3. Update booking → checked_out
      4. Update room → dirty
      5. Close folio
      6. Create housekeeping task (deduplicated)
      7. Insert audit log
      8. Insert outbox event

    Returns dict with success info.
    Raises CheckOutError on validation failure (no partial state).
    """
    now = datetime.now(UTC)
    now_iso = now.isoformat()

    import os

    async def _txn(session):
        # ── 1. Load & validate booking ──
        booking = await db.bookings.find_one(
            {"id": booking_id, "tenant_id": tenant_id},
            {"_id": 0},
            session=session,
        )
        if not booking:
            raise CheckOutError("Booking not found")

        current_status = booking.get("status", "")
        if current_status != "checked_in":
            raise CheckOutError(f"Cannot check out booking with status '{current_status}'. Only 'checked_in' bookings can be checked out.")

        # force=True remains a folio-balance override only. It must not turn
        # into an implicit early-departure override; the PMS business date
        # still has to reach the scheduled checkout date.
        await enforce_business_date_transition(
            db,
            tenant_id=tenant_id,
            booking=booking,
            operation="check_out",
            error_cls=CheckOutError,
            session=session,
        )

        room_id = booking.get("room_id")

        if require_settled_payers:
            # Same transaction and per-booking lock as folio transfers.
            await db.reservation_financial_locks.update_one(
                {"tenant_id": tenant_id, "kind": "booking", "resource_id": booking_id},
                {"$set": {"touched_at": now_iso}}, upsert=True, session=session,
            )

        # ── 2. Folio balance validation ──
        # NOTE: Balance is read from db.folio_ledger (canonical source) using the
        # same aggregation as FolioLedgerService.compute_balance(), but with
        # session=session so it participates in the atomic transaction.
        # The old guard queried legacy folio_charges/payments collections which are
        # no longer populated in the new ledger architecture, causing the guard to
        # silently pass (balance always 0.0).
        if not force:
            folios = await db.folios.find(
                {"booking_id": booking_id, "tenant_id": tenant_id, "status": "open"},
                {"_id": 0},
                session=session,
            ).to_list(10)

            for folio in folios:
                ledger_pipeline = [
                    {
                        "$match": {
                            "tenant_id": tenant_id,
                            "folio_id": folio["id"],
                        }
                    },
                    {
                        "$group": {
                            "_id": None,
                            "total": {"$sum": "$amount"},
                        }
                    },
                ]
                rows = await db.folio_ledger.aggregate(
                    ledger_pipeline,
                    session=session,
                ).to_list(1)
                balance = round(float(rows[0]["total"]), 2) if rows else 0.0

                if balance > 0.01:
                    raise CheckOutError(f"Folio {folio.get('folio_number')} has unpaid balance of {balance}. Use force=True to override.")

        # Complete the confirmed room revenue only after the existing
        # balance guard passes.  This preserves the atomic no-side-effect
        # guarantee when checkout is rejected for an unpaid folio.
        from core.folio_checkout_reconciliation import reconcile_unposted_room_charge

        try:
            await reconcile_unposted_room_charge(
                db,
                tenant_id=tenant_id,
                booking=booking,
                posted_by=f"checkout:{actor_name or actor_id}",
                session=session,
                prefer_primary_folio=require_settled_payers,
            )
            if require_settled_payers:
                from core.group_checkout_settlement import unsettled_group_windows

                issues = await unsettled_group_windows(db, tenant_id, booking, session)
                if issues:
                    raise UnsettledGroupPayers(issues)
                from routers.reservation_detail import _reservation_outstanding_balance

                if await _reservation_outstanding_balance(tenant_id, booking, session=session, database=db) >= 0.01:
                    raise CheckOutError("Rezervasyonda ödeyene bağlanmamış açık bakiye var")
        except ValueError as exc:
            raise CheckOutError(str(exc)) from exc

        # ── 3. Update booking → checked_out ──
        booking_update = {
            "status": "checked_out",
            "checked_out_at": now_iso,
            "messaging_pending.checked_out": now_iso,
            "checked_out_by": actor_name or actor_id,
            "updated_at": now_iso,
        }
        if extra_fields:
            booking_update.update(extra_fields)

        await db.bookings.update_one(
            {"id": booking_id, "tenant_id": tenant_id},
            {"$set": booking_update},
            session=session,
        )

        # ── 4. Update room → dirty ──
        if room_id:
            await vacate_room(
                db,
                tenant_id,
                room_id,
                booking_id,
                {
                    "housekeeping_status": "dirty",
                    "housekeeping_updated_at": now_iso,
                    "housekeeping_updated_by": f"Sistem (Check-out by {actor_name or actor_id})",
                },
                session=session,
            )

        # ── 5. Close open folios ──
        await db.folios.update_many(
            {"booking_id": booking_id, "tenant_id": tenant_id, "status": "open"},
            {"$set": {"status": "closed", "closed_at": now_iso, **({"balance": 0.0} if require_settled_payers else {})}},
            session=session,
        )

        # ── 5b. Release room_night_locks (F8A tur-21 perf: inline single
        #        round-trip inside transaction; replaces post-commit
        #        release_booking_nights helper which did 3 RTs and
        #        regressed force-checkout latency from ~700ms to ~2000ms,
        #        causing CI #36 02-B 180s timeout. Atomic with state
        #        transition; audit captured in step-7 metadata below).
        locks_release_result = await db.room_night_locks.delete_many(
            {"tenant_id": tenant_id, "booking_id": booking_id},
            session=session,
        )
        released_locks_count = locks_release_result.deleted_count

        # ── 6. Create housekeeping task (deduplicated) ──
        if room_id:
            existing_hk = await db.housekeeping_tasks.find_one(
                {
                    "tenant_id": tenant_id,
                    "booking_id": booking_id,
                    "task_type": "checkout_cleaning",
                    "status": {"$nin": ["cancelled"]},
                },
                {"_id": 0, "id": 1},
                session=session,
            )
            if not existing_hk:
                hk_doc = {
                    "id": str(uuid.uuid4()),
                    "tenant_id": tenant_id,
                    "room_id": room_id,
                    "booking_id": booking_id,
                    "task_type": "checkout_cleaning",
                    "status": "pending",
                    "priority": "high",
                    "created_at": now_iso,
                    "created_by": "system",
                    "notes": f"Auto-created on checkout of booking {booking_id}",
                }
                await db.housekeeping_tasks.insert_one(hk_doc, session=session)

        # ── 7. Audit log ──
        await audit_log(
            actor_id=actor_id,
            tenant_id=tenant_id,
            entity_type="booking",
            entity_id=booking_id,
            action="check_out_completed",
            metadata={
                "room_id": room_id,
                "forced": force,
                "released_locks_count": released_locks_count,
            },
            session=session,
        )

        # ── 8. Outbox event ──
        outbox_doc = {
            "id": str(uuid.uuid4()),
            "event_id": str(uuid.uuid4()),
            "event_type": "guest.checked_out.v1",
            "tenant_id": tenant_id,
            "payload": {
                "booking_id": booking_id,
                "room_id": room_id,
                "guest_id": booking.get("guest_id"),
                "checked_out_at": now_iso,
            },
            "status": "pending",
            "created_at": now_iso,
            "retry_count": 0,
        }
        await db.outbox_events.insert_one(outbox_doc, session=session)

        return {"room_id": room_id, "guest_id": booking.get("guest_id")}

    with tenant_context(tenant_id):
        if os.environ.get("MONGO_DISABLE_TRANSACTIONS") == "1":
            if require_settled_payers:
                raise CheckOutError("Toplu çıkış için güvenli finansal işlem desteği gerekli")
            txn_result = await _txn(None)
        else:
            async with await client.start_session() as session:
                txn_result = await session.with_transaction(
                    _txn,
                    read_concern=ReadConcern("snapshot"),
                    write_concern=WriteConcern("majority"),
                    read_preference=ReadPreference.PRIMARY,
                )

    room_id = txn_result["room_id"]
    guest_id = txn_result["guest_id"]

    # Af-sadakat marketplace integration: outbound olay (transaction sonrası)
    try:
        from core.afsadakat_outbound import EV_GUEST_CHECKED_OUT, emit_event

        await emit_event(
            tenant_id,
            EV_GUEST_CHECKED_OUT,
            {
                "booking_id": booking_id,
                "room_id": room_id,
                "guest_id": guest_id,
                "checked_out_at": now_iso,
                "actor_id": actor_id,
            },
        )
    except Exception:
        pass

    kbs_queued = False
    # KBS auto-enqueue (transaction sonrası, non-blocking).
    try:
        from core.kbs_auto_enqueue import auto_enqueue_kbs

        kbs_queued = bool(await auto_enqueue_kbs(
            tenant_id,
            booking_id,
            action="checkout",
            actor=f"system:checkout:{actor_id}",
        ))
    except Exception as e:
        logger.warning("KBS auto-enqueue (checkout) failed: %s", e)

    logger.info(
        "Atomic check-out completed: booking=%s room=%s actor=%s forced=%s",
        booking_id,
        room_id,
        actor_id,
        force,
    )
    return {
        "success": True,
        "booking_id": booking_id,
        "room_id": room_id,
        "checked_out_at": now_iso,
        "kbs_queued": kbs_queued,
    }


# ═══════════════════════════════════════════════════════════
#  INDEX CREATION
# ═══════════════════════════════════════════════════════════


async def ensure_checkin_checkout_indexes() -> None:
    """Create indexes required for safe check-in/check-out operations."""
    indexes = [
        {
            "collection": "bookings",
            "keys": [("tenant_id", 1), ("id", 1)],
            "name": "idx_booking_tenant_id",
            "kwargs": {"unique": True},
        },
        # Atlas Performance Advisor (2026-06-14): folios (tenant_id, booking_id)
        # = idx_folio_tenant_booking KALDIRILDI. (tenant_id, booking_id) tam
        # olarak idx_folio_booking_status (tenant_id, booking_id, status)
        # prefix'idir; check-in/out lookup'ları superset index ile servis edilir.
        # Redundant (non-unique) idi; d_perf.py redundant-drop listesine eklendi.
        {
            "collection": "housekeeping_tasks",
            "keys": [("tenant_id", 1), ("booking_id", 1), ("task_type", 1), ("status", 1)],
            "name": "idx_hk_task_dedup",
            "kwargs": {},
        },
        {
            "collection": "outbox_events",
            "keys": [("tenant_id", 1), ("status", 1), ("created_at", 1)],
            "name": "idx_outbox_tenant_status",
            "kwargs": {},
        },
    ]
    for idx in indexes:
        try:
            coll = db[idx["collection"]]
            await coll.create_index(idx["keys"], name=idx["name"], background=True, **idx["kwargs"])
        except Exception as e:
            if "IndexOptionsConflict" in str(e) or "already exists" in str(e):
                logger.info("Index %s already exists, skipping", idx["name"])
            else:
                logger.warning("Index creation failed for %s: %s", idx["name"], e)
    logger.info("Check-in/check-out indexes ensured")
