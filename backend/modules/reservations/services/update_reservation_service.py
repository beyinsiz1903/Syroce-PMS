import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, Request, status

from core.database import db
from core.occupancy_pricing import find_occupancy_rule
from core.reservation_mutability import ensure_reservation_mutable
from modules.pms_core.room_occupancy import enforce_room_capacity
from modules.reservations.events import RESERVATION_MODIFIED_EVENT
from modules.reservations.repository import ReservationsRepository
from shared_kernel.audit_helper import audit_log
from shared_kernel.event_envelope import build_event_envelope
from shared_kernel.idempotency import ensure_idempotent_request
from shared_kernel.tenancy_context import build_property_context, build_tenant_context

logger = logging.getLogger(__name__)

DEFAULT_EMPTY_FIELDS = {
    "source_channel": "direct",
    "origin": "ui",
    "hold_status": "none",
    "allocation_source": "manual",
}


def _reservation_activity_action(changes: dict[str, dict[str, Any]]) -> str:
    """Choose an operator-facing label for a structured reservation change."""
    if {"check_in", "check_out"} & set(changes):
        return "stay_dates_updated"
    return "reservation_modified"


def _operator_room_conflict_message(conflict_type: str) -> str:
    """Return a safe, actionable message without exposing internal IDs."""
    if conflict_type == "ooo":
        return "Hedef oda arıza nedeniyle kullanım dışı. Başka bir oda seçin."
    if conflict_type == "oos":
        return "Hedef oda servis dışı. Başka bir oda seçin."
    if conflict_type == "maintenance":
        return "Hedef oda bakımda. Başka bir oda seçin."
    return "Hedef oda seçilen gece için başka bir rezervasyonla dolu. İki rezervasyonu karşılıklı değiştirmek için kartı doğrudan diğer rezervasyon kartının üzerine bırakın."


ALLOWED_FIELDS = {
    "room_id",
    "guest_id",
    "total_amount",
    "status",
    "adults",
    "children",
    "check_in",
    "check_out",
    "special_requests",
    "company_id",
    "rate_plan",
    "source_channel",
    "origin",
    "hold_status",
    "allocation_source",
    "children_ages",
    "guests_count",
    "contracted_rate",
    "rate_type",
    "market_segment",
}


class UpdateReservationService:
    def __init__(self, repository: ReservationsRepository | None = None):
        self.repository = repository or ReservationsRepository()

    async def update(
        self,
        booking_id: str,
        booking_data: dict[str, Any],
        current_user,
        request: Request,
    ) -> dict[str, Any]:
        tenant_context = build_tenant_context(current_user, request)
        property_context = build_property_context(current_user, request)
        self._enforce_property_scope(tenant_context.tenant_id, property_context.property_id)

        correlation_id = request.headers.get("x-correlation-id") or str(uuid.uuid4())
        idempotency_key = ensure_idempotent_request(request, required=True)
        normalized_payload = self._normalize_payload(booking_data)
        if "stay_rates" in booking_data:
            from modules.reservations.services.stay_rate_update import parse_stay_rates

            normalized_payload["stay_rates"] = parse_stay_rates(booking_data, current_user)
            normalized_payload["total_amount"] = float(booking_data["total_amount"])
        request_hash = self._build_request_hash(tenant_context.tenant_id, booking_id, normalized_payload)

        lock = await self.repository.acquire_idempotency_lock(
            tenant_id=tenant_context.tenant_id,
            scope="reservation.modify",
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            correlation_id=correlation_id,
        )

        if lock["status"] == "existing":
            existing = lock["document"]
            if existing.get("request_hash") != request_hash:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key already used with a different payload",
                )
            if existing.get("status") == "completed" and existing.get("response_body"):
                return existing["response_body"]
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Reservation modify request is already in progress",
            )

        try:
            existing_booking = await self.repository.get_booking_for_tenant(tenant_context.tenant_id, booking_id)
            if not existing_booking:
                raise HTTPException(status_code=404, detail="Booking not found")

            await ensure_reservation_mutable(
                db,
                tenant_context.tenant_id,
                existing_booking,
            )

            from modules.reservations.services.price_authority import authorize_plain_edit, authorize_stay_rates

            if normalized_payload.get("stay_rates") is not None:
                await authorize_stay_rates(db, current_user, existing_booking, normalized_payload, normalized_payload["stay_rates"])
            else:
                authorize_plain_edit(current_user, existing_booking, normalized_payload)

            await self._validate_date_changes(
                tenant_id=tenant_context.tenant_id,
                existing_booking=existing_booking,
                booking_data=normalized_payload,
            )

            update_data = await self._build_update_data(
                tenant_id=tenant_context.tenant_id,
                booking_id=booking_id,
                existing_booking=existing_booking,
                booking_data=normalized_payload,
            )

            stay_rates = normalized_payload.get("stay_rates")
            if stay_rates is not None:
                from modules.reservations.services.stay_rate_update import update_priced_stay

                await update_priced_stay(db, existing_booking, update_data, stay_rates, current_user.name)
            if not update_data:
                response = dict(existing_booking)
                response.pop("_id", None)
                await self.repository.complete_idempotency_lock(lock["lock_id"], booking_id, response)
                return response

            room_changed = update_data.get("room_id") and update_data["room_id"] != existing_booking.get("room_id")
            effective_status = update_data.get("status", existing_booking.get("status"))
            old_status = existing_booking.get("status")
            new_status = update_data.get("status")

            # ── If status is transitioning to checked_in → use atomic check-in ──
            if new_status == "checked_in" and old_status != "checked_in":
                from core.atomic_checkin_checkout import CheckInError, check_in_booking_atomic

                status_fields = {k: v for k, v in update_data.items() if k != "status"}
                try:
                    await check_in_booking_atomic(
                        booking_id=booking_id,
                        tenant_id=tenant_context.tenant_id,
                        actor_id=str(getattr(current_user, "id", "system")),
                        actor_name=str(getattr(current_user, "name", "system")),
                        extra_fields={k: v for k, v in status_fields.items() if k not in ("room_id",)},
                    )
                except CheckInError as e:
                    raise HTTPException(status_code=400, detail=str(e))
                # Remove status/room keys from update_data so they aren't double-written
                update_data.pop("status", None)
                # Handle room change if also requested
                if room_changed:
                    update_data.pop("room_id", None)

            # ── If status is transitioning to checked_out → use atomic check-out ──
            elif new_status == "checked_out" and old_status != "checked_out":
                from core.atomic_checkin_checkout import CheckOutError, check_out_booking_atomic

                try:
                    await check_out_booking_atomic(
                        booking_id=booking_id,
                        tenant_id=tenant_context.tenant_id,
                        actor_id=str(getattr(current_user, "id", "system")),
                        actor_name=str(getattr(current_user, "name", "system")),
                        force=True,
                    )
                except CheckOutError as e:
                    raise HTTPException(status_code=400, detail=str(e))
                update_data.pop("status", None)

            else:
                # Physical room state is updated only after the booking write
                # succeeds. Mutating it here would strand rooms on an
                # optimistic-lock conflict.
                pass

            # Keep room-night locks aligned with room/date edits. Run this
            # after transition-specific payload normalization (a combined
            # check-in request may intentionally remove room_id) but before
            # the booking write so conflicts fail closed.
            allocation_reassigned = False
            stay_changed = any(field in update_data for field in ("room_id", "check_in", "check_out"))
            if stay_rates is None and stay_changed and effective_status not in ("cancelled", "no_show", "checked_out"):
                effective_room_id = update_data.get("room_id", existing_booking.get("room_id"))
                if effective_room_id:
                    from core.atomic_booking import BookingConflictError, assign_room_atomic

                    try:
                        await assign_room_atomic(
                            tenant_id=tenant_context.tenant_id,
                            booking_id=booking_id,
                            room_id=effective_room_id,
                            check_in=update_data.get("check_in", existing_booking.get("check_in")),
                            check_out=update_data.get("check_out", existing_booking.get("check_out")),
                            correlation_id=correlation_id,
                        )
                        allocation_reassigned = True
                    except BookingConflictError as exc:
                        raise HTTPException(
                            status_code=status.HTTP_409_CONFLICT,
                            detail=_operator_room_conflict_message(exc.conflict_type),
                        ) from exc

            async def restore_original_allocation() -> None:
                if not allocation_reassigned or not existing_booking.get("room_id"):
                    return
                try:
                    from core.atomic_booking import assign_room_atomic

                    await assign_room_atomic(
                        tenant_id=tenant_context.tenant_id,
                        booking_id=booking_id,
                        room_id=existing_booking["room_id"],
                        check_in=existing_booking["check_in"],
                        check_out=existing_booking["check_out"],
                        correlation_id=f"{correlation_id}:rollback",
                    )
                except Exception as rollback_exc:
                    logger.critical(
                        "Reservation allocation rollback failed booking=%s: %s",
                        booking_id,
                        rollback_exc,
                    )

            # Apply remaining field updates with optimistic locking (INV-4)
            if new_status in ("confirmed", "guaranteed") and old_status not in ("confirmed", "guaranteed"):
                update_data["messaging_pending.booking_confirmed"] = datetime.now(UTC).isoformat()
            if update_data and stay_rates is None:
                expected_version = existing_booking.get("_version")
                try:
                    version_ok = await self.repository.update_booking(
                        tenant_context.tenant_id,
                        booking_id,
                        update_data,
                        expected_version=expected_version,
                    )
                except Exception:
                    await restore_original_allocation()
                    raise
                if not version_ok:
                    await restore_original_allocation()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Concurrent modification detected. Please retry.",
                    )
            updated_booking = await self.repository.get_booking_for_tenant(tenant_context.tenant_id, booking_id)

            if not updated_booking:
                raise HTTPException(status_code=500, detail="Booking update failed")

            # Release inventory only after the cancellation/no-show write is
            # durable. Otherwise an optimistic-lock failure could leave an
            # active reservation without its room-night protection.
            if new_status in ("cancelled", "no_show") and old_status not in ("cancelled", "no_show"):
                try:
                    from core.atomic_booking import release_booking_nights

                    await release_booking_nights(
                        tenant_context.tenant_id,
                        booking_id,
                        reason=f"{new_status}:update_service",
                        correlation_id=correlation_id,
                    )
                except Exception as release_exc:
                    logger.exception(
                        "Reservation lock release failed booking=%s: %s",
                        booking_id,
                        release_exc,
                    )

            actual_room_changed = updated_booking.get("room_id") != existing_booking.get("room_id")
            if actual_room_changed:
                old_room_id = existing_booking.get("room_id")
                if old_room_id:
                    # Eski oda yalnız bu rezervasyon oradaysa boşaltılır.
                    # Gelecek tarihli bir rezervasyonu takvimde taşımak,
                    # odada konaklayan başka misafiri "boş" göstermemeli.
                    await self.repository.release_room_if_held_by(
                        tenant_context.tenant_id,
                        old_room_id,
                        booking_id,
                        "dirty" if effective_status == "checked_in" else "available",
                    )
                if effective_status == "checked_in":
                    await self.repository.update_room_for_tenant(
                        tenant_context.tenant_id,
                        updated_booking["room_id"],
                        {"status": "occupied", "current_booking_id": booking_id},
                    )

            changes = {
                field: {
                    "from": existing_booking.get(field),
                    "to": updated_booking.get(field),
                }
                for field in update_data
                if existing_booking.get(field) != updated_booking.get(field)
            }

            if changes:
                activity_action = _reservation_activity_action(changes)
                activity_details = {
                    "changed_fields": list(changes.keys()),
                    "changes": changes,
                    "source": "PMS",
                    "correlation_id": correlation_id,
                    "actor_id": current_user.id,
                    "actor_role": tenant_context.role,
                }
                event_envelope = build_event_envelope(
                    event_type=RESERVATION_MODIFIED_EVENT,
                    tenant_id=tenant_context.tenant_id,
                    correlation_id=correlation_id,
                    payload={
                        "reservation_id": booking_id,
                        "room_id": updated_booking.get("room_id"),
                        "guest_id": updated_booking.get("guest_id"),
                        "check_in": updated_booking.get("check_in"),
                        "check_out": updated_booking.get("check_out"),
                        "status": updated_booking.get("status"),
                        "changed_fields": list(changes.keys()),
                        "changes": changes,
                        "actor_reference": {
                            "actor_id": current_user.id,
                            "actor_name": current_user.name,
                            "actor_role": tenant_context.role,
                        },
                        "source": "semantic_reservations_service",
                    },
                ).model_dump()
                outbox_doc = {
                    **event_envelope,
                    "property_id": property_context.property_id or tenant_context.tenant_id,
                    "reservation_id": booking_id,
                    "status": "pending",
                    "modified_at": event_envelope["timestamp"],
                    "created_at": event_envelope["timestamp"],
                }
                await self.repository.insert_outbox_event(outbox_doc)

                await audit_log(
                    actor_id=current_user.id,
                    tenant_id=tenant_context.tenant_id,
                    property_id=property_context.property_id or tenant_context.tenant_id,
                    entity_type="reservation",
                    entity_id=booking_id,
                    action="reservation_modified",
                    correlation_id=correlation_id,
                    metadata={
                        "activity_action": activity_action,
                        "changed_fields": list(changes.keys()),
                        "changes": changes,
                        "room_id": updated_booking.get("room_id"),
                        "guest_id": updated_booking.get("guest_id"),
                        "source": "PMS",
                        "actor_name": current_user.name,
                        "actor_role": tenant_context.role,
                    },
                )

                # The full-detail screen reads reservation_activity_log.  Keep
                # this operator-facing timeline in sync with the immutable
                # audit log, including the exact before/after values.
                await db.reservation_activity_log.insert_one(
                    {
                        "id": str(uuid.uuid4()),
                        "tenant_id": tenant_context.tenant_id,
                        "booking_id": booking_id,
                        "action": activity_action,
                        "actor": current_user.name,
                        "details": activity_details,
                        "correlation_id": correlation_id,
                        "created_at": event_envelope["timestamp"],
                    }
                )

                # Af-sadakat marketplace integration: outbound olay (best-effort)
                try:
                    from core.afsadakat_outbound import (
                        EV_RESERVATION_CANCELLED,
                        EV_RESERVATION_UPDATED,
                        emit_event,
                    )

                    _is_cancel = new_status in ("cancelled", "no_show") and old_status not in ("cancelled", "no_show")
                    await emit_event(
                        tenant_context.tenant_id,
                        EV_RESERVATION_CANCELLED if _is_cancel else EV_RESERVATION_UPDATED,
                        {
                            "booking_id": booking_id,
                            "guest_id": updated_booking.get("guest_id"),
                            "room_id": updated_booking.get("room_id"),
                            "check_in": updated_booking.get("check_in"),
                            "check_out": updated_booking.get("check_out"),
                            "status": updated_booking.get("status"),
                            "changed_fields": list(changes.keys()),
                            "changes": changes,
                        },
                    )
                except Exception:
                    pass

                # CapX B2B Network: cancel/no_show transition push (best-effort)
                if new_status in ("cancelled", "no_show") and old_status not in ("cancelled", "no_show"):
                    try:
                        from integrations.capx import (
                            fire_and_forget,
                            push_booking_lifecycle_event,
                        )

                        fire_and_forget(
                            push_booking_lifecycle_event(
                                booking_id=booking_id,
                                status=new_status,
                                tenant_id=tenant_context.tenant_id,
                                guest_name=updated_booking.get("guest_name"),
                                check_in=updated_booking.get("check_in", ""),
                                check_out=updated_booking.get("check_out", ""),
                                amount=updated_booking.get("total_amount"),
                                currency=updated_booking.get("currency", "TRY"),
                            )
                        )
                    except Exception:
                        pass

            # Channel availability auto-sync: müsaitlik güncelle ve kanallara push et
            _avail_sync_fields = {"status", "room_id", "check_in", "check_out"}
            if changes and _avail_sync_fields & set(changes.keys()):
                try:
                    import asyncio

                    from domains.channel_manager.availability_auto_sync import sync_availability_after_booking

                    # Güncel booking tarihlerini sync et
                    asyncio.create_task(
                        sync_availability_after_booking(
                            tenant_id=tenant_context.tenant_id,
                            room_id=updated_booking.get("room_id", ""),
                            check_in=updated_booking.get("check_in", ""),
                            check_out=updated_booking.get("check_out", ""),
                        )
                    )
                    # Oda veya tarih değiştiyse eski oda/tarih için de sync et
                    old_room = existing_booking.get("room_id", "")
                    old_ci = existing_booking.get("check_in", "")
                    old_co = existing_booking.get("check_out", "")
                    new_room = updated_booking.get("room_id", "")
                    new_ci = updated_booking.get("check_in", "")
                    new_co = updated_booking.get("check_out", "")
                    if old_room != new_room or old_ci != new_ci or old_co != new_co:
                        asyncio.create_task(
                            sync_availability_after_booking(
                                tenant_id=tenant_context.tenant_id,
                                room_id=old_room,
                                check_in=old_ci,
                                check_out=old_co,
                            )
                        )
                except Exception:
                    pass

            response = dict(updated_booking)
            response.pop("_id", None)

            # ── Messaging Automation: fire event on status change ──
            if new_status and new_status != old_status:
                try:
                    from modules.messaging.automation import fire_booking_event

                    event_map = {
                        "confirmed": "booking_confirmed",
                        "checked_in": "checked_in",
                        "checked_out": "checked_out",
                    }
                    event_type = event_map.get(new_status)
                    if event_type:
                        await fire_booking_event(tenant_context.tenant_id, event_type, response)
                except Exception as msg_err:
                    logger.warning(f"Messaging automation fire failed: {msg_err}")

            await self.repository.complete_idempotency_lock(lock["lock_id"], booking_id, response)
            return response
        except HTTPException as exc:
            await self.repository.fail_idempotency_lock(
                lock["lock_id"],
                exc.detail if isinstance(exc.detail, str) else str(exc.detail),
            )
            raise
        except Exception as exc:
            await self.repository.fail_idempotency_lock(lock["lock_id"], str(exc))
            raise

    async def _build_update_data(
        self,
        tenant_id: str,
        booking_id: str,
        existing_booking: dict[str, Any],
        booking_data: dict[str, Any],
    ) -> dict[str, Any]:
        update_data: dict[str, Any] = {}

        if existing_booking.get("is_complimentary") and "total_amount" in booking_data:
            try:
                requested_total = float(booking_data["total_amount"])
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="Geçersiz rezervasyon tutarı") from exc
            if requested_total != 0:
                raise HTTPException(
                    status_code=422,
                    detail="Comp rezervasyona konaklama ücreti yazılamaz; önce comp durumunu kaldırın",
                )

        if "guest_id" in booking_data and booking_data["guest_id"] != existing_booking.get("guest_id"):
            guest = await self.repository.get_guest_for_tenant(tenant_id, booking_data["guest_id"])
            if not guest:
                raise HTTPException(status_code=404, detail="Guest not found")

        if "room_id" in booking_data and booking_data["room_id"] != existing_booking.get("room_id"):
            room = await self.repository.get_room_for_tenant(tenant_id, booking_data["room_id"])
            if not room:
                raise HTTPException(status_code=404, detail="Room not found")
            booking_data["room_number"] = room.get("room_number")

        for field, value in booking_data.items():
            if field not in ALLOWED_FIELDS and field != "room_number":
                continue
            if existing_booking.get(field) != value:
                update_data[field] = value

        if update_data.get("room_id") == existing_booking.get("room_id"):
            update_data.pop("room_id", None)
            update_data.pop("room_number", None)

        # Misafir sayisi tutarliligi: adults veya children degisince guests_count'u
        # (ve varsa legacy n alanini) sunucu tarafinda yeniden tureterek istemci
        # gonderiminden bagimsiz tek noktada garanti et.
        if "adults" in update_data or "children" in update_data:
            effective_adults = update_data.get("adults", existing_booking.get("adults") or 0) or 0
            effective_children = update_data.get("children", existing_booking.get("children") or 0) or 0
            derived_guests_count = max(1, effective_adults + effective_children)
            previous_adults = existing_booking.get("adults") or 0
            previous_total = previous_adults + (existing_booking.get("children") or 0)
            if effective_adults > previous_adults or effective_adults + effective_children > previous_total:
                target_room_id = update_data.get("room_id") or existing_booking.get("room_id")
                target_room = await self.repository.get_room_for_tenant(tenant_id, target_room_id) if target_room_id else None
                if target_room:
                    enforce_room_capacity(target_room, effective_adults, effective_children,
                        await find_occupancy_rule(db, tenant_id, target_room))
            if existing_booking.get("guests_count") != derived_guests_count:
                update_data["guests_count"] = derived_guests_count
            else:
                # Istemci yanlis bir guests_count gondermisse, dogru degere geri al.
                update_data.pop("guests_count", None)
            # Legacy n alani yalnizca dokumanda zaten varsa senkron tutulur;
            # boylece yeni dokumanlar bu legacy alanla kirletilmez.
            if "n" in existing_booking and existing_booking.get("n") != derived_guests_count:
                update_data["n"] = derived_guests_count

        if not update_data:
            return {}

        return update_data

    async def _validate_date_changes(
        self,
        *,
        tenant_id: str,
        existing_booking: dict[str, Any],
        booking_data: dict[str, Any],
    ) -> None:
        """Block calendar backdating and immutable operational history edits."""
        date_fields = {field for field in ("check_in", "check_out") if field in booking_data}
        if not date_fields:
            return

        def parsed_date(value: Any, label: str):
            try:
                return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
            except (TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Gecersiz {label} tarihi",
                ) from exc

        old_check_in = parsed_date(existing_booking.get("check_in"), "giris")
        old_check_out = parsed_date(existing_booking.get("check_out"), "cikis")
        new_check_in = parsed_date(booking_data.get("check_in", existing_booking.get("check_in")), "giris")
        new_check_out = parsed_date(booking_data.get("check_out", existing_booking.get("check_out")), "cikis")
        check_in_changed = "check_in" in booking_data and new_check_in != old_check_in
        check_out_changed = "check_out" in booking_data and new_check_out != old_check_out

        if new_check_out <= new_check_in:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cikis tarihi giris tarihinden sonra olmalidir",
            )

        current_status = (existing_booking.get("status") or "").lower()
        if check_in_changed and current_status == "checked_in":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=("Giris yapilmis rezervasyonun giris tarihi takvimden degistirilemez. Oda degisikligi veya konaklama uzatma islemini kullanin."),
            )
        if (check_in_changed or check_out_changed) and current_status == "checked_out":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cikis yapilmis rezervasyonun konaklama tarihleri degistirilemez",
            )

        if check_in_changed:
            settings = await self.repository.get_calendar_settings_for_tenant(tenant_id)
            timezone_name = settings.get("timezone") or "Europe/Istanbul"
            try:
                local_today = datetime.now(ZoneInfo(timezone_name)).date()
            except ZoneInfoNotFoundError:
                local_today = datetime.now(UTC).date()
            try:
                business_date = parsed_date(settings.get("business_date") or local_today.isoformat(), "PMS is gunu")
            except HTTPException:
                # The current calendar day remains the safe lower bound when
                # legacy tenant settings contain a malformed business date.
                business_date = local_today
            effective_min_date = min(business_date, local_today)
            if new_check_in < effective_min_date:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Gecmis tarihe rezervasyon tasinamaz (minimum: {effective_min_date.isoformat()})",
                )

    def _normalize_payload(self, booking_data: dict[str, Any]) -> dict[str, Any]:
        normalized: dict[str, Any] = {}
        for field in ALLOWED_FIELDS:
            if field not in booking_data:
                continue

            value = booking_data[field]
            if field in {"check_in", "check_out"}:
                normalized[field] = self._normalize_datetime_value(value)
                continue

            if field in DEFAULT_EMPTY_FIELDS and not value:
                normalized[field] = DEFAULT_EMPTY_FIELDS[field]
                continue

            normalized[field] = value

        return normalized

    def _normalize_datetime_value(self, raw_value: Any) -> Any:
        if not isinstance(raw_value, str):
            return raw_value
        parsed = datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.isoformat()

    def _build_request_hash(self, tenant_id: str, booking_id: str, payload: dict[str, Any]) -> str:
        serialized = json.dumps(
            {
                "tenant_id": tenant_id,
                "booking_id": booking_id,
                "payload": payload,
            },
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def _enforce_property_scope(self, tenant_id: str, property_id: str | None) -> None:
        if property_id and property_id != tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Property scope mismatch",
            )
