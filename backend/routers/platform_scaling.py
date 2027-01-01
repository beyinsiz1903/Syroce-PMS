"""
Platform Scaling Router - Unified API for all enterprise scaling modules:
- Real-Time Event Architecture
- Multi-Property Platform
- Revenue ML
- Competitive Set Analysis
"""

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field

from core.cache import cached
from core.security import get_current_user, hash_password
from core.tenant_db import get_system_db
from models.enums import UserRole
from models.schemas import User
from modules.platform_scaling.chain_reservation import ChainBookingCreate, ChainBookingQuote, create_chain_booking, preview_chain_booking
from modules.platform_scaling.competitive_analysis import (
    ADRAdjustmentEngine,
    CompetitiveSetDashboard,
    CompetitorPriceTracker,
    MarketPositioning,
)
from modules.platform_scaling.event_architecture import EnhancedEventBus
from modules.platform_scaling.multi_property_platform import (
    CentralReservationService,
    CentralRevenueManagement,
    GlobalAlertSystem,
)
from modules.platform_scaling.revenue_ml import (
    BookingProbabilityModel,
    CancellationPredictionModel,
    DemandForecastingModel,
    RateElasticityModel,
    RevenueMLDashboard,
)
from modules.pms_core.chain_access import resolve_chain_properties, tenant_id_from_document
from modules.pms_core.role_permission_service import (
    RolePermissionService,
    require_module_role,  # v101 DW
    require_op,  # v73 Bug DI
)
from security.encrypted_lookup import build_user_email_query, decrypt_user_doc, encrypt_user_doc

router = APIRouter(prefix="/api/platform", tags=["platform-scaling"])

# Service instances
event_bus = EnhancedEventBus()
crs = CentralReservationService()
crm = CentralRevenueManagement()
alerts = GlobalAlertSystem()
demand_model = DemandForecastingModel()
elasticity_model = RateElasticityModel()
booking_prob = BookingProbabilityModel()
cancellation_model = CancellationPredictionModel()
ml_dashboard = RevenueMLDashboard()
comp_tracker = CompetitorPriceTracker()
market_pos = MarketPositioning()
adr_engine = ADRAdjustmentEngine()
comp_dashboard = CompetitiveSetDashboard()


# ═══════════════════════════════════════════════════════════
# REQUEST MODELS
# ═══════════════════════════════════════════════════════════


class PublishEventReq(BaseModel):
    event_type: str
    payload: dict
    property_id: str | None = None
    priority: str | None = None


class MarkNotificationsReadReq(BaseModel):
    notification_ids: list[str]


class AcknowledgeEventReq(BaseModel):
    event_id: str
    note: str | None = None


class CrossPropertySearchReq(BaseModel):
    check_in: str
    check_out: str
    room_type: str | None = None
    guests: int = Field(2, ge=1, le=100)


class TransferReservationReq(BaseModel):
    booking_id: str
    target_property_id: str
    target_room_type: str | None = None
    reason: str | None = None
    financial_handling: Literal["reject", "retain_and_settle"] = "reject"


class ReconcileTransferSettlementReq(BaseModel):
    method: Literal["bank_transfer", "intercompany_netting", "manual_journal"]
    reference: str = Field(min_length=2, max_length=120)
    note: str | None = Field(default=None, max_length=500)


class ReverseTransferReq(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class GlobalRateAdjustReq(BaseModel):
    adjustment_pct: float
    room_type: str | None = None


class ChainTeamMemberReq(BaseModel):
    property_id: str
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    role: UserRole = UserRole.SUPERVISOR
    phone: str | None = Field(default=None, max_length=40)


CHAIN_TEAM_ROLES = {
    UserRole.ADMIN,
    UserRole.SUPERVISOR,
    UserRole.FRONT_DESK,
    UserRole.HOUSEKEEPING,
    UserRole.FINANCE,
    UserRole.PROCUREMENT,
    UserRole.SALES,
    UserRole.MAINTENANCE_TECHNICIAN,
    UserRole.REVENUE_MANAGER,
    UserRole.WAITER,
    UserRole.KITCHEN,
    UserRole.SPA_STAFF,
    UserRole.HR_MANAGER,
    UserRole.NIGHT_AUDITOR,
    UserRole.STAFF,
}


class BookingProbReq(BaseModel):
    check_in: str
    check_out: str
    source: str = "direct"
    room_type: str = "Standard"
    rate: float = 0


class AddCompetitorReq(BaseModel):
    name: str
    star_rating: int = 4
    room_types: list[str] | None = None
    location: str | None = None


class RecordCompRateReq(BaseModel):
    competitor_id: str
    room_type: str
    rate: float
    date: str
    source: str = "manual"


class BulkCompRatesReq(BaseModel):
    rates: list[dict]


class ApplyADRReq(BaseModel):
    room_type: str
    new_rate: float


# ═══════════════════════════════════════════════════════════
# 1. REAL-TIME EVENT ARCHITECTURE
# ═══════════════════════════════════════════════════════════


@router.post("/events/publish")
async def api_publish_event(
    req: PublishEventReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v98 DW
):
    """Publish a platform-level event."""
    result = await event_bus.publish_event(current_user.tenant_id, req.event_type, req.payload, current_user.id, req.property_id, req.priority)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.get("/events/stream")
async def api_event_stream(
    limit: int = 100,
    event_type: str | None = None,
    priority: str | None = None,
    property_id: str | None = None,
    since: str | None = None,
    current_user: User = Depends(get_current_user),
):
    """Get platform event stream."""
    return await event_bus.get_event_stream(current_user.tenant_id, limit, event_type, priority, property_id, since)


@router.get("/events/notifications")
async def api_notifications(
    role: str | None = None,
    unread_only: bool = False,
    limit: int = 50,
    current_user: User = Depends(get_current_user),
):
    """Get notifications for a role."""
    return await event_bus.get_notifications(current_user.tenant_id, role, unread_only, limit)


@router.post("/events/notifications/read")
async def api_mark_read(req: MarkNotificationsReadReq, current_user: User = Depends(get_current_user)):
    """Mark notifications as read."""
    return await event_bus.mark_notifications_read(current_user.tenant_id, req.notification_ids)


@router.post("/events/acknowledge")
async def api_ack_event(
    req: AcknowledgeEventReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v98 DW
):
    """Acknowledge a platform event."""
    result = await event_bus.acknowledge_event(current_user.tenant_id, req.event_id, current_user.id, req.note)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.get("/events/analytics")
async def api_event_analytics(hours: int = 24, current_user: User = Depends(get_current_user)):
    """Get event analytics."""
    return await event_bus.get_event_analytics(current_user.tenant_id, hours)


@router.get("/events/escalation-queue")
async def api_escalation_queue(current_user: User = Depends(get_current_user)):
    """Get events requiring escalation."""
    return await event_bus.get_escalation_queue(current_user.tenant_id)


@router.get("/events/gateway-stats")
async def api_gateway_stats(current_user: User = Depends(get_current_user)):
    """Get WebSocket gateway statistics."""
    return event_bus.gateway.get_gateway_stats()


# ═══════════════════════════════════════════════════════════
# 2. MULTI-PROPERTY PLATFORM
# ═══════════════════════════════════════════════════════════


@router.get("/multi-property/portfolio")
async def api_portfolio_overview(current_user: User = Depends(get_current_user)):
    """Get portfolio-wide overview."""
    return await crs.get_portfolio_overview(current_user)


@router.get("/multi-property/team")
async def api_chain_team(current_user: User = Depends(get_current_user)):
    """List users across the authenticated headquarters' verified chain."""
    if current_user.role not in (UserRole.ADMIN, UserRole.SUPER_ADMIN):
        raise HTTPException(status_code=403, detail="Zincir kullanıcılarını yalnızca yönetici görüntüleyebilir")

    _, properties = await resolve_chain_properties(current_user, require_headquarters=True)
    property_map = {
        tenant_id_from_document(prop): prop.get("property_name") or prop.get("hotel_name") or prop.get("name")
        for prop in properties
        if tenant_id_from_document(prop)
    }
    sysdb = get_system_db()
    users_raw = await sysdb.users.find(
        {"tenant_id": {"$in": list(property_map)}},
        {"_id": 0, "hashed_password": 0, "password_hash": 0, "password": 0},
    ).to_list(1000)
    users = []
    for raw in users_raw:
        user = decrypt_user_doc(raw)
        user["property_name"] = property_map.get(user.get("tenant_id"), user.get("tenant_id"))
        users.append(user)
    users.sort(key=lambda item: (item.get("property_name") or "", item.get("name") or ""))
    return {
        "properties": [
            {"property_id": pid, "property_name": name or pid}
            for pid, name in property_map.items()
        ],
        "users": users,
        "allowed_roles": sorted(role.value for role in CHAIN_TEAM_ROLES),
    }


@router.post("/multi-property/team", status_code=201)
async def api_create_chain_team_member(
    req: ChainTeamMemberReq,
    current_user: User = Depends(get_current_user),
):
    """Create a user in one verified sibling property without widening its tenant scope."""
    if current_user.role not in (UserRole.ADMIN, UserRole.SUPER_ADMIN):
        raise HTTPException(status_code=403, detail="Zincir kullanıcısı oluşturmak için yönetici yetkisi gerekli")
    if req.role not in CHAIN_TEAM_ROLES:
        raise HTTPException(status_code=400, detail="Bu rol tesis kullanıcısı için kullanılamaz")

    _, properties = await resolve_chain_properties(current_user, require_headquarters=True)
    allowed_ids = {tenant_id_from_document(prop) for prop in properties}
    if req.property_id not in allowed_ids:
        raise HTTPException(status_code=403, detail="Hedef tesis bu zincire bağlı değil")

    sysdb = get_system_db()
    if await sysdb.users.find_one(build_user_email_query(str(req.email))):
        raise HTTPException(status_code=409, detail="Bu e-posta adresi zaten kayıtlı")

    now = datetime.now(UTC).isoformat()
    user_id = str(uuid.uuid4())
    new_user = encrypt_user_doc(
        {
            "id": user_id,
            "tenant_id": req.property_id,
            "email": str(req.email).lower(),
            "name": req.name.strip(),
            "phone": (req.phone or "").strip(),
            "role": req.role.value,
            "is_active": True,
            "hashed_password": hash_password(req.password),
            "created_at": now,
            "created_by": current_user.id,
            "created_via": "chain_headquarters",
        }
    )
    await sysdb.users.insert_one(new_user)
    return {"success": True, "user_id": user_id, "property_id": req.property_id}


@router.post("/multi-property/search-availability")
async def api_cross_property_search(
    req: CrossPropertySearchReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v101 DW
):
    """Search availability across all properties."""
    return await crs.search_availability_cross_property(current_user, req.check_in, req.check_out, req.room_type, req.guests)


@router.post("/multi-property/reservation-quote")
async def api_chain_booking_quote(
    body: ChainBookingQuote,
    user: User = Depends(get_current_user),
    _permission=Depends(require_op("create_booking")),
):
    return await preview_chain_booking(user, body)


@router.post("/multi-property/reservations", status_code=201)
async def api_create_chain_booking(
    body: ChainBookingCreate,
    request: Request,
    user: User = Depends(get_current_user),
    _permission=Depends(require_op("create_booking")),
):
    return await create_chain_booking(user, body, request)


@router.post("/multi-property/transfer-reservation")
async def api_transfer_reservation(
    req: TransferReservationReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),  # v101 DW
):
    """Transfer reservation to another property."""
    if req.financial_handling == "retain_and_settle":
        # Keeping money in the source hotel creates a real inter-property
        # payable/receivable.  A normal front-desk transfer must not be able to
        # choose that accounting policy without payment authority.
        RolePermissionService().enforce_user_permission(current_user, "post_payment")
    result = await crs.transfer_reservation(
        current_user,
        req.booking_id,
        req.target_property_id,
        req.reason,
        req.target_room_type,
        req.financial_handling,
    )
    if not result.get("success"):
        if result.get("error_code") == "financial_handling_required":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": result["error_code"],
                    "message": result.get("error"),
                    "payment_totals": result.get("payment_totals") or {},
                },
            )
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/multi-property/transfers/{transfer_id}/reverse")
async def api_reverse_transfer(
    transfer_id: str,
    req: ReverseTransferReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_module_role("frontdesk")),
):
    """Reverse an eligible transfer; changed stays must be transferred anew."""
    # Reversal can void an open inter-property receivable/payable.  Require
    # payment authority even when the original transfer did not retain funds,
    # so a front-desk role cannot mutate the financial trail.
    RolePermissionService().enforce_user_permission(current_user, "post_payment")
    result = await crs.reverse_transfer(current_user, transfer_id, req.reason)
    if not result.get("success"):
        raise HTTPException(status_code=409, detail=result.get("error"))
    return result


async def _transfer_scope(current_user: User) -> tuple[set[str], bool]:
    """Chain members plus whether the caller is the central office."""
    try:
        _, properties = await resolve_chain_properties(current_user, require_headquarters=True)
        headquarters = True
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        _, properties = await resolve_chain_properties(current_user, require_headquarters=False)
        headquarters = False
    return {tenant_id_from_document(prop) for prop in properties if tenant_id_from_document(prop)}, headquarters


@router.get("/multi-property/transfers")
async def api_chain_transfers(
    limit: int = 100,
    current_user: User = Depends(get_current_user),
):
    """Return the chain's transfer trail; a member hotel sees only its own."""
    allowed_ids, is_headquarters = await _transfer_scope(current_user)
    safe_limit = max(1, min(limit, 500))
    sysdb = get_system_db()
    transfers = await (
        sysdb.reservation_transfers.find(
            {
                "source_property": {"$in": list(allowed_ids)},
                "target_property": {"$in": list(allowed_ids)},
                **({} if is_headquarters else {"$or": [{"source_property": current_user.tenant_id}, {"target_property": current_user.tenant_id}]}),
            },
            {"_id": 0, "original_booking": 0},
        )
        .sort("transferred_at", -1)
        .limit(safe_limit)
        .to_list(safe_limit)
    )
    settlements = await sysdb.chain_transfer_settlements.find(
        {"transfer_id": {"$in": [row.get("id") for row in transfers if row.get("id")]}},
        {"_id": 0},
    ).to_list(safe_limit)
    settlement_by_transfer = {row.get("transfer_id"): row for row in settlements}
    for transfer in transfers:
        transfer["settlement"] = settlement_by_transfer.get(transfer.get("id"))
    return {"count": len(transfers), "transfers": transfers}


@router.post("/multi-property/transfer-settlements/{settlement_id}/reconcile")
async def api_reconcile_transfer_settlement(
    settlement_id: str,
    req: ReconcileTransferSettlementReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("post_payment")),
):
    """Close a chain transfer payable/receivable with an auditable reference."""
    allowed_ids, is_headquarters = await _transfer_scope(current_user)
    sysdb = get_system_db()
    settlement = await sysdb.chain_transfer_settlements.find_one(
        {
            "id": settlement_id,
            "source_property_id": {"$in": list(allowed_ids)},
            "target_property_id": {"$in": list(allowed_ids)},
        },
        {"_id": 0},
    )
    if not settlement:
        raise HTTPException(status_code=404, detail="Zincir içi mahsuplaşma kaydı bulunamadı")
    # Only the hotel owed the money, or the central office, may confirm receipt.
    if not is_headquarters and settlement.get("target_property_id") != current_user.tenant_id:
        raise HTTPException(status_code=403, detail="Mahsuplaşmayı yalnız alacaklı tesis veya zincir merkezi kapatabilir")
    if settlement.get("status") != "open":
        raise HTTPException(status_code=409, detail="Bu mahsuplaşma daha önce kapatılmış")

    now = datetime.now(UTC).isoformat()
    reconciliation = {
        "method": req.method,
        "reference": req.reference.strip(),
        "note": (req.note or "").strip(),
        "reconciled_by": current_user.id,
        "reconciled_at": now,
    }
    result = await sysdb.chain_transfer_settlements.update_one(
        {"id": settlement_id, "status": "open"},
        {
            "$set": {
                "status": "reconciled",
                "accounting_status": "reconciled",
                "reconciliation": reconciliation,
                "updated_at": now,
            }
        },
    )
    if result.modified_count != 1:
        raise HTTPException(status_code=409, detail="Mahsuplaşma bu sırada başka bir kullanıcı tarafından kapatıldı")
    await sysdb.reservation_transfers.update_one(
        {"id": settlement.get("transfer_id")},
        {"$set": {"settlement_status": "reconciled", "updated_at": now}},
    )

    gl = None
    if req.method == "bank_transfer":
        from core.integrations.operational_gl_bridge import post_chain_settlement_to_gl
        from modules.pms_core.report_period import hotel_zone

        zone = await hotel_zone(sysdb, settlement["target_property_id"])
        gl = await post_chain_settlement_to_gl(
            sysdb, settlement, reference=reconciliation["reference"], date=datetime.now(zone).date().isoformat(), actor=current_user.id)
        await sysdb.chain_transfer_settlements.update_one({"id": settlement_id}, {"$set": {"gl": gl}})

    activity_details = {
        "settlement_id": settlement_id,
        "transfer_id": settlement.get("transfer_id"),
        "transfer_reference": settlement.get("transfer_reference") or settlement.get("transfer_id"),
        **reconciliation,
        "currency_lines": settlement.get("currency_lines") or [],
    }
    for tenant_id, booking_id in (
        (settlement.get("source_property_id"), settlement.get("source_booking_id")),
        (settlement.get("target_property_id"), settlement.get("target_booking_id")),
    ):
        if tenant_id and booking_id:
            await sysdb.reservation_activity_log.insert_one(
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": tenant_id,
                    "booking_id": booking_id,
                    "action": "property_transfer_settlement_reconciled",
                    "actor": getattr(current_user, "name", None) or getattr(current_user, "email", None) or current_user.id,
                    "details": activity_details,
                    "created_at": now,
                }
            )

    # A reconciliation is an accounting event for both properties. Surface it
    # in both finance inboxes as well as in the immutable reservation trail;
    # otherwise the target property can remain unaware that its receivable is
    # closed until it manually opens the general ledger.
    transfer_reference = activity_details["transfer_reference"]
    notifications = []
    for tenant_id, counterparty_name in (
        (settlement.get("source_property_id"), settlement.get("target_property_name")),
        (settlement.get("target_property_id"), settlement.get("source_property_name")),
    ):
        if tenant_id:
            notifications.append(
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": tenant_id,
                    "user_id": None,
                    "type": "chain_transfer_settlement_reconciled",
                    "title": "Zincir içi mahsuplaşma tamamlandı",
                    "message": f"{counterparty_name or 'Karşı tesis'} ile {transfer_reference} referanslı transfer mutabakatı kapatıldı.",
                    "priority": "normal",
                    "target_roles": ["admin", "finance"],
                    "read": False,
                    "action_url": "/app/general-ledger",
                    "related_entity": "chain_transfer_settlement",
                    "related_id": settlement_id,
                    "metadata": activity_details,
                    "created_at": now,
                }
            )
    try:
        for notification in notifications:
            await sysdb.notifications.insert_one(notification)
    except Exception:
        # Reconciliation remains authoritative once posted. Keep its ledger
        # state intact if a non-financial inbox write fails.
        import logging
        logging.getLogger(__name__).exception("Transfer settlement notification write failed settlement=%s", settlement_id)

    return {
        "success": True,
        "settlement_id": settlement_id,
        "transfer_reference": transfer_reference,
        "status": "reconciled",
        "reconciliation": reconciliation,
        "gl": gl,
    }


@router.get("/multi-property/revenue")
async def api_portfolio_revenue(days: int = 30, current_user: User = Depends(get_current_user)):
    """Get portfolio-wide revenue metrics."""
    return await crm.get_portfolio_revenue(current_user, days)


@router.post("/multi-property/global-rate-adjust")
async def api_global_rate_adjust(
    req: GlobalRateAdjustReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),  # v101 DW
):
    """Apply global rate adjustment across all properties."""
    return await crm.apply_global_rate_adjustment(current_user, req.adjustment_pct, req.room_type)


@router.get("/multi-property/alerts")
async def api_global_alerts(current_user: User = Depends(get_current_user)):
    """Get global alerts across all properties."""
    return await alerts.get_global_alerts(current_user)


@router.get("/multi-property/dashboard")
async def api_multi_property_dashboard(current_user: User = Depends(get_current_user)):
    """Get comprehensive multi-property dashboard."""
    return await alerts.get_multi_property_dashboard(current_user)


# ═══════════════════════════════════════════════════════════
# 3. REVENUE ML
# ═══════════════════════════════════════════════════════════


@router.get("/ml/demand-forecast")
async def api_demand_forecast(days: int = 30, current_user: User = Depends(get_current_user)):
    """Get ML demand forecast."""
    if days > 90:
        raise HTTPException(status_code=400, detail="Max 90 days")
    return await demand_model.forecast_demand(current_user.tenant_id, days)


@router.get("/ml/rate-elasticity")
async def api_rate_elasticity(room_type: str | None = None, current_user: User = Depends(get_current_user)):
    """Analyze rate elasticity."""
    return await elasticity_model.analyze_elasticity(current_user.tenant_id, room_type)


@router.get("/ml/optimal-prices")
async def api_optimal_prices(current_user: User = Depends(get_current_user)):
    """Get optimal price points per room type."""
    return await elasticity_model.get_optimal_price_points(current_user.tenant_id)


@router.post("/ml/booking-probability")
async def api_booking_probability(
    req: BookingProbReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),  # v97 DW
):
    """Predict booking conversion probability."""
    return await booking_prob.predict_conversion(current_user.tenant_id, req.check_in, req.check_out, req.source, req.room_type, req.rate)


@router.get("/ml/conversion-rates")
async def api_conversion_rates(current_user: User = Depends(get_current_user)):
    """Get portfolio conversion rates by source."""
    return await booking_prob.get_portfolio_conversion_rates(current_user.tenant_id)


@router.get("/ml/cancellation-risk/{booking_id}")
async def api_cancellation_risk(booking_id: str, current_user: User = Depends(get_current_user)):
    """Predict cancellation risk for a booking."""
    result = await cancellation_model.predict_cancellation_risk(current_user.tenant_id, booking_id)
    if not result.get("booking_id") and result.get("error"):
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/ml/at-risk-bookings")
async def api_at_risk_bookings(min_risk: float = 0.3, current_user: User = Depends(get_current_user)):
    """Get bookings with high cancellation risk."""
    return await cancellation_model.get_at_risk_bookings(current_user.tenant_id, min_risk)


@router.get("/ml/dashboard")
@cached(ttl=180, key_prefix="ml_dashboard")
async def api_ml_dashboard(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_executive_reports")),  # v73 Bug DI: ML aggregate
):
    """Get comprehensive Revenue ML dashboard."""
    return await ml_dashboard.get_ml_dashboard(current_user.tenant_id)


# ═══════════════════════════════════════════════════════════
# 4. COMPETITIVE SET ANALYSIS
# ═══════════════════════════════════════════════════════════


@router.post("/competitive/add-competitor")
async def api_add_competitor(
    req: AddCompetitorReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),  # v101 DW
):
    """Add a competitor to the comp set."""
    return await comp_tracker.add_competitor(current_user.tenant_id, req.name, req.star_rating, req.room_types, req.location)


@router.get("/competitive/competitors")
async def api_get_competitors(current_user: User = Depends(get_current_user)):
    """Get all competitors in the comp set."""
    return await comp_tracker.get_competitors(current_user.tenant_id)


@router.post("/competitive/record-rate")
async def api_record_rate(
    req: RecordCompRateReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),  # v101 DW
):
    """Record a competitor rate."""
    return await comp_tracker.record_competitor_rate(current_user.tenant_id, req.competitor_id, req.room_type, req.rate, req.date, req.source)


@router.post("/competitive/bulk-rates")
async def api_bulk_rates(
    req: BulkCompRatesReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v96 DW
):
    """Bulk import competitor rates."""
    return await comp_tracker.bulk_record_rates(current_user.tenant_id, req.rates)


@router.get("/competitive/rates")
async def api_comp_rates(
    target_date: str | None = None,
    competitor_id: str | None = None,
    current_user: User = Depends(get_current_user),
):
    """Get competitor rates."""
    return await comp_tracker.get_competitor_rates(current_user.tenant_id, target_date, competitor_id)


@router.get("/competitive/market-position")
async def api_market_position(room_type: str = "Standard", current_user: User = Depends(get_current_user)):
    """Get market position analysis."""
    return await market_pos.get_market_position(current_user.tenant_id, room_type)


@router.get("/competitive/rate-parity")
async def api_rate_parity(current_user: User = Depends(get_current_user)):
    """Check rate parity across comp set."""
    return await market_pos.get_rate_parity_check(current_user.tenant_id)


@router.get("/competitive/adr-suggestions")
async def api_adr_suggestions(current_user: User = Depends(get_current_user)):
    """Get ADR adjustment suggestions."""
    return await adr_engine.get_adr_suggestions(current_user.tenant_id)


@router.post("/competitive/apply-adr")
async def api_apply_adr(
    req: ApplyADRReq,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_rates")),  # v101 DW
):
    """Apply ADR adjustment."""
    return await adr_engine.apply_suggestion(current_user.tenant_id, req.room_type, req.new_rate, current_user.id)


@router.get("/competitive/dashboard")
async def api_comp_dashboard(current_user: User = Depends(get_current_user)):
    """Get comprehensive competitive analysis dashboard."""
    return await comp_dashboard.get_dashboard(current_user.tenant_id)
