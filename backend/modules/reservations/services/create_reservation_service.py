import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, Request, status

logger = logging.getLogger(__name__)

from core.guest_name_utils import canonical_guest_name
from core.occupancy_pricing import (
    OccupancyPricingError,
    calculate_occupancy_quote,
    find_occupancy_rule,
)
from core.utils import generate_folio_number, generate_qr_code, generate_time_based_qr_token
from models.enums import FolioType
from models.schemas import BookingCreate, Folio, RateOverrideLog
from modules.pms_core.room_occupancy import enforce_room_capacity
from modules.reservations.repository import ReservationsRepository
from shared_kernel.audit_helper import audit_log
from shared_kernel.idempotency import ensure_idempotent_request
from shared_kernel.tenancy_context import build_property_context, build_tenant_context


class CreateReservationService:
    def __init__(self, repository: ReservationsRepository | None = None):
        self.repository = repository or ReservationsRepository()

    async def create(self, booking_data: BookingCreate, current_user, request: Request) -> dict[str, Any]:
        tenant_context = build_tenant_context(current_user, request)
        property_context = build_property_context(current_user, request)
        self._enforce_property_scope(tenant_context.tenant_id, property_context.property_id)

        if booking_data.is_complimentary:
            from modules.pms_core.role_permission_service import RolePermissionService

            role = getattr(current_user.role, "value", current_user.role)
            RolePermissionService().enforce_permission(
                role,
                "override_rate",
                getattr(current_user, "permissions", None),
            )

        correlation_id = request.headers.get("x-correlation-id") or str(uuid.uuid4())
        idempotency_key = ensure_idempotent_request(request, required=True)
        request_hash = self._build_request_hash(tenant_context.tenant_id, booking_data)

        lock = await self.repository.acquire_idempotency_lock(
            tenant_id=tenant_context.tenant_id,
            scope="reservation.create",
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
                detail="Reservation create request is already in progress",
            )

        try:
            room = await self.repository.get_room_for_tenant(tenant_context.tenant_id, booking_data.room_id)
            if not room:
                raise HTTPException(status_code=404, detail="Room not found")

            guest = await self.repository.get_guest_for_tenant(tenant_context.tenant_id, booking_data.guest_id)
            if not guest:
                raise HTTPException(status_code=404, detail="Guest not found")
            # Keep the reservation's display/search snapshot aligned with the
            # one guest-name field the receptionist actually enters.  KBS and
            # other downstream integrations must not see an empty legacy
            # ``bookings.guest_name`` for a newly created reservation.
            guest_name = canonical_guest_name(guest)
            if booking_data.whatsapp_consent:
                from core.database import db
                from modules.messaging.form_consent import record_booking_consent

                await record_booking_consent(db, tenant_context.tenant_id, booking_data.guest_id, current_user.id, True, booking_data.whatsapp_consent_phone)

            try:
                check_in_dt = datetime.fromisoformat(booking_data.check_in.replace('Z', '+00:00'))
                check_out_dt = datetime.fromisoformat(booking_data.check_out.replace('Z', '+00:00'))
            except (ValueError, AttributeError, TypeError) as _e:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Gecersiz tarih formati: {_e}",
                )

            # Same-day stays exist only as day use.
            same_day_use = (
                check_out_dt.date() == check_in_dt.date()
                and booking_data.rate_type is not None
                and getattr(booking_data.rate_type, "value", booking_data.rate_type) == "day_use"
            )
            if check_out_dt.date() <= check_in_dt.date() and not same_day_use:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Çıkış tarihi giriş tarihinden sonra olmalıdır",
                )

            # Geçmiş tarih kontrolü — bugün veya business_date'den hangisi ilerdeyse onu kullan
            from core.database import db as _db
            tenant_settings = await _db.tenant_settings.find_one(
                {"tenant_id": tenant_context.tenant_id}, {"_id": 0}
            )
            business_date_str = (tenant_settings or {}).get(
                "business_date", datetime.now(UTC).date().isoformat()
            )
            today_str = datetime.now(UTC).date().isoformat()
            # Gun sonu yapilmadiysa PMS hala dunde; gece gec gelen misafir
            # dun girisli rezervasyon yapabilmeli. Bu nedenle alt sinir =
            # min(business_date, today) — yani PMS'in bulundugu gun.
            effective_min_date = min(business_date_str, today_str)
            effective_min_dt = datetime.fromisoformat(effective_min_date + "T00:00:00+00:00")
            if check_in_dt.replace(tzinfo=UTC) < effective_min_dt:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Gecmis tarihe rezervasyon yapilamaz (minimum: {effective_min_date})"
                )
            enforce_room_capacity(
                room,
                booking_data.adults,
                booking_data.children,
                await find_occupancy_rule(_db, tenant_context.tenant_id, room),
            )
            booking_id = str(uuid.uuid4())
            now_ts = datetime.now(UTC)

            pricing_quote = None
            pricing_rule = None
            if booking_data.apply_occupancy_pricing:
                if booking_data.base_rate is None:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Kisi bazli fiyatlandirma icin gecelik taban fiyat zorunludur",
                    )
                pricing_rule = await find_occupancy_rule(
                    _db,
                    tenant_context.tenant_id,
                    room,
                )
                if not pricing_rule or pricing_rule.get("pricing_type") != "per_person":
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Oda tipi icin etkin kisi bazli fiyatlandirma kurali bulunamadi",
                    )
                if len(booking_data.children_ages) != booking_data.children:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Her cocuk icin yas bilgisi girilmelidir",
                    )
                try:
                    pricing_quote = calculate_occupancy_quote(
                        base_nightly_rate=booking_data.base_rate,
                        nights=(check_out_dt.date() - check_in_dt.date()).days,
                        adults=booking_data.adults,
                        children_ages=booking_data.children_ages,
                        rule=pricing_rule,
                    )
                except OccupancyPricingError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=str(exc),
                    ) from exc

            commercial_total = round(
                float(pricing_quote['total_amount'] if pricing_quote else booking_data.total_amount),
                2,
            )
            revenue_quote = None
            if booking_data.apply_revenue_pricing:
                from modules.pms_core.revenue_booking_quote import accept_quote

                revenue_quote = await accept_quote(_db, tenant_context.tenant_id, booking_data.room_id,
                    booking_data.check_in, booking_data.check_out, booking_data.currency,
                    commercial_total, booking_data.revenue_quote_hash)
            booking_dict = {
                'id': booking_id,
                'tenant_id': tenant_context.tenant_id,
                'guest_id': booking_data.guest_id,
                'guest_name': guest_name,
                'room_id': booking_data.room_id,
                'check_in': check_in_dt.isoformat(),
                'check_out': check_out_dt.isoformat(),
                'adults': booking_data.adults,
                'children': booking_data.children,
                'children_ages': booking_data.children_ages,
                'guests_count': booking_data.guests_count,
                'total_amount': 0.0 if booking_data.is_complimentary else commercial_total,
                'currency': booking_data.currency,
                'base_rate': booking_data.base_rate,
                'rate_per_night': pricing_quote['nightly_total'] if pricing_quote else None,
                'apply_occupancy_pricing': bool(pricing_quote),
                'pricing_rule_version': pricing_quote['pricing_version'] if pricing_quote else None,
                'pricing_breakdown': pricing_quote,
                'pricing_rule_snapshot': pricing_rule,
                **({'pricing_source': 'revenue_controls', 'revenue_quote_snapshot': revenue_quote} if revenue_quote else {}),
                'paid_amount': 0.0,
                'status': getattr(booking_data, 'status', None) or 'confirmed',
                'channel': booking_data.channel.value if booking_data.channel else 'direct',
                'rate_plan': booking_data.rate_plan or 'Standard',
                'special_requests': booking_data.special_requests,
                'source_channel': booking_data.source_channel or 'direct',
                'origin': booking_data.origin or 'ui',
                'hold_status': booking_data.hold_status or 'none',
                'allocation_source': booking_data.allocation_source or 'manual',
                'company_id': booking_data.company_id,
                'contracted_rate': booking_data.contracted_rate.value if booking_data.contracted_rate else None,
                'rate_type': booking_data.rate_type.value if booking_data.rate_type else None,
                'market_segment': booking_data.market_segment.value if booking_data.market_segment else None,
                'cancellation_policy': booking_data.cancellation_policy.value if booking_data.cancellation_policy else None,
                'billing_address': booking_data.billing_address,
                'billing_tax_number': booking_data.billing_tax_number,
                'billing_contact_person': booking_data.billing_contact_person,
                'ota_channel': booking_data.ota_channel.value if booking_data.ota_channel else None,
                'ota_confirmation': booking_data.ota_confirmation,
                'ota_reference_id': booking_data.ota_reference_id,
                'commission_pct': booking_data.commission_pct,
                'created_at': now_ts.isoformat(),
                '_version': 1,
            }
            if booking_data.is_complimentary:
                booking_dict.update(
                    {
                        'is_complimentary': True,
                        'complimentary_scope': booking_data.complimentary_scope,
                        'complimentary_reason': booking_data.complimentary_reason,
                        'complimentary_original_total': commercial_total,
                        'complimentary_by': current_user.name,
                        'complimentary_at': now_ts.isoformat(),
                    }
                )

            if (
                not booking_data.is_complimentary
                and not pricing_quote
                and booking_data.base_rate
                and booking_data.base_rate != booking_data.total_amount
                and booking_data.override_reason
            ):
                override_log = RateOverrideLog(
                    tenant_id=tenant_context.tenant_id,
                    booking_id=booking_id,
                    user_id=current_user.id,
                    user_name=current_user.name,
                    base_rate=booking_data.base_rate,
                    new_rate=booking_data.total_amount,
                    override_reason=booking_data.override_reason,
                )
                override_dict = override_log.model_dump()
                override_dict['timestamp'] = override_dict['timestamp'].isoformat()
                await self.repository.insert_rate_override_log(override_dict)

            qr_token = generate_time_based_qr_token(booking_id, expiry_hours=72)
            qr_data = f"booking:{booking_id}:token:{qr_token}"
            booking_dict['qr_code'] = generate_qr_code(qr_data)
            booking_dict['qr_code_data'] = qr_token
            await self.repository.insert_booking(tenant_context.tenant_id, booking_dict)
            folio_number = await generate_folio_number(tenant_context.tenant_id)
            folio = Folio(
                tenant_id=tenant_context.tenant_id,
                booking_id=booking_id,
                folio_number=folio_number,
                folio_type=FolioType.GUEST,
                guest_id=booking_data.guest_id,
                currency=booking_data.currency,
            )
            folio_dict = folio.model_dump()
            folio_dict['created_at'] = folio_dict['created_at'].isoformat()
            await self.repository.insert_folio(folio_dict)

            # OTA-002: Enqueue outbox event for guaranteed delivery
            # No more fire-and-forget cm_push_event — the outbox worker handles dispatch
            from core.database import db as _outbox_db
            from core.outbox_service import BOOKING_CREATED, enqueue_outbox_event

            await enqueue_outbox_event(
                _outbox_db,
                tenant_id=tenant_context.tenant_id,
                event_type=BOOKING_CREATED,
                entity_type="booking",
                entity_id=booking_id,
                property_id=property_context.property_id or tenant_context.tenant_id,
                correlation_id=correlation_id,
                payload={
                    "booking_id": booking_id,
                    "guest_id": booking_data.guest_id,
                    "room_id": booking_data.room_id,
                    "check_in": booking_dict['check_in'],
                    "check_out": booking_dict['check_out'],
                    "status": booking_dict.get('status', 'confirmed'),
                    "property_id": property_context.property_id or tenant_context.tenant_id,
                    "source_channel": booking_data.source_channel or "direct",
                    "origin": booking_data.origin or "ui",
                },
            )

            # Af-sadakat marketplace integration: outbound olay (best-effort)
            try:
                from core.afsadakat_outbound import (
                    EV_RESERVATION_CREATED,
                    emit_event,
                )
                await emit_event(
                    tenant_context.tenant_id,
                    EV_RESERVATION_CREATED,
                    {
                        "booking_id": booking_id,
                        "guest_id": booking_data.guest_id,
                        "room_id": booking_data.room_id,
                        "check_in": booking_dict["check_in"],
                        "check_out": booking_dict["check_out"],
                        "status": booking_dict.get("status", "confirmed"),
                        "total_amount": booking_dict.get("total_amount"),
                        "source_channel": booking_data.source_channel or "direct",
                    },
                )
            except Exception:
                pass

            # CapX B2B Network: outbound booking event (best-effort, fire-and-forget)
            try:
                from integrations.capx import (
                    fire_and_forget,
                    push_booking_lifecycle_event,
                )
                fire_and_forget(push_booking_lifecycle_event(
                    booking_id=booking_id,
                    status=booking_dict.get("status", "confirmed"),
                    tenant_id=tenant_context.tenant_id,
                    guest_name=booking_dict.get("guest_name"),
                    check_in=booking_dict.get("check_in", ""),
                    check_out=booking_dict.get("check_out", ""),
                    amount=booking_dict.get("total_amount"),
                    currency=booking_dict.get("currency", "TRY"),
                ))
            except Exception:
                pass

            await audit_log(
                actor_id=current_user.id,
                tenant_id=tenant_context.tenant_id,
                property_id=property_context.property_id or tenant_context.tenant_id,
                entity_type="reservation",
                entity_id=booking_id,
                action="reservation_created",
                correlation_id=correlation_id,
                metadata={
                    "room_id": booking_data.room_id,
                    "guest_id": booking_data.guest_id,
                    "check_in": booking_dict['check_in'],
                    "check_out": booking_dict['check_out'],
                    "is_complimentary": booking_data.is_complimentary,
                    "complimentary_scope": booking_data.complimentary_scope,
                    "complimentary_original_total": commercial_total if booking_data.is_complimentary else None,
                },
            )

            # Usage metering
            try:
                from core.metering import UsageEventType, record_usage
                await record_usage(tenant_context.tenant_id, UsageEventType.RESERVATION_CREATED)
            except Exception:
                pass

            # Channel availability auto-sync: arka planda müsaitlik güncelle ve kanallara push et
            try:
                import asyncio

                from domains.channel_manager.availability_auto_sync import sync_availability_after_booking
                asyncio.create_task(sync_availability_after_booking(
                    tenant_id=tenant_context.tenant_id,
                    room_id=booking_data.room_id,
                    check_in=booking_dict['check_in'],
                    check_out=booking_dict['check_out'],
                ))
            except Exception:
                pass

            # ── Messaging Automation: trigger confirmation message on booking create ──
            try:
                booking_status = booking_dict.get("status", "confirmed")
                if booking_status in ("confirmed", "guaranteed"):
                    from modules.messaging.automation import fire_booking_event

                    await fire_booking_event(tenant_context.tenant_id, "booking_confirmed", dict(booking_dict))
            except Exception as msg_err:
                logger.warning(f"Messaging automation fire on create failed: {msg_err}")

            response_body = dict(booking_dict)
            response_body.pop('_id', None)
            await self.repository.complete_idempotency_lock(lock["lock_id"], booking_id, response_body)
            return response_body
        except HTTPException as exc:
            await self.repository.fail_idempotency_lock(lock["lock_id"], exc.detail if isinstance(exc.detail, str) else str(exc.detail))
            raise
        except Exception as exc:
            from core.atomic_booking import BookingConflictError
            if isinstance(exc, BookingConflictError):
                await self.repository.fail_idempotency_lock(lock["lock_id"], str(exc))
                # F8N — Structured 409: client gets actionable conflict info.
                # Backward compatible: existing clients reading `detail` as a
                # string keep working because FastAPI serialises dict detail
                # and the message is preserved under `detail.message`.
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "message": str(exc),
                        "conflicting_booking_id": getattr(exc, "conflicting_booking_id", None),
                        "conflict_type": getattr(exc, "conflict_type", "booking"),
                        "conflict_window": {
                            "room_id": booking_data.room_id,
                            "check_in": booking_data.check_in,
                            "check_out": booking_data.check_out,
                        },
                    },
                )
            await self.repository.fail_idempotency_lock(lock["lock_id"], str(exc))
            raise

    def _build_request_hash(self, tenant_id: str, booking_data: BookingCreate) -> str:
        payload = booking_data.model_dump(mode="json")
        serialized = json.dumps({"tenant_id": tenant_id, "payload": payload}, sort_keys=True, default=str)
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def _enforce_property_scope(self, tenant_id: str, property_id: str | None) -> None:
        if property_id and property_id != tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Property scope mismatch",
            )
