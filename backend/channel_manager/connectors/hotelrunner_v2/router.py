"""
HotelRunner v2 — API Router
==============================

Exposes v2 connector operations via REST API.
All endpoints are under /api/channel/hotelrunner-v2/

Ops endpoints:
  GET  /status           → connector health + metrics
  GET  /trace/{res_id}   → reservation timeline trace
  POST /test-connection   → connection test
  POST /pull-reservations → manual pull
  POST /ingest            → manual ingest single reservation
  POST /push-ari          → manual ARI push
  POST /reconcile         → trigger reconciliation
  GET  /reconciliation/history → past runs
  GET  /reconciliation/drifts  → recent drifts
  GET  /flags             → get feature flags
  PUT  /flags             → update feature flags
  GET  /metrics           → metrics summary
  GET  /dlq               → dead letter queue entries
  GET  /readiness-score   → write readiness score (0-100)
  POST /observation/snapshot → collect daily observation snapshot
  GET  /observation/history  → observation snapshots (7 days)
  GET  /observation/report   → daily observation report
  GET  /observation/thresholds → alert threshold definitions
  GET  /transition/plan      → full write path transition plan
  GET  /transition/status    → current phase + readiness
  GET  /transition/history   → transition log
  POST /dry-run/ari-push     → dry-run ARI push (no real write)
  POST /dry-run/confirm-delivery → dry-run confirm delivery
  POST /dry-run/chain        → dry-run create/modify/cancel chain
  POST /dry-run/simulate-failure → trigger failure scenario
  GET  /dry-run/results      → dry-run execution history
  GET  /dry-run/stats        → dry-run success rate & failure breakdown
  GET  /dry-run/write-criteria → write enable criteria check
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from channel_manager.connectors.hotelrunner_v2.errors import HRv2ConfigurationError
from core.security import get_current_user
from models.schemas import User, UserRole
from modules.pms_core.role_permission_service import require_op  # v88 DW

logger = logging.getLogger("hrv2.router")


# v106 Bug DAB (architect adversarial #7): all hotelrunner_v2 endpoints accept
# `tenant_id` from Query(...) and most had NO auth dependency at all
# → anonymous cross-tenant data leak (status/trace/metrics/dlq/ops/transition)
# AND anonymous cross-tenant write triggers (pull-reservations/ingest/push-ari/
# reconcile/dlq retry/observation snapshot/dry-run/automation trigger/flags).
# Router-level enforcement: every request must (a) be authenticated and
# (b) the tenant_id query param must match current_user.tenant_id (super-admin
# bypass for system-wide ops). One dependency = 38 endpoints hardened.
async def _enforce_auth_and_tenant_match(
    tenant_id: str | None = Query(None),
    current_user: User = Depends(get_current_user),
) -> User:
    # Default: kullanıcının kendi tenant'ı (super_admin dahil).
    if not tenant_id:
        tenant_id = current_user.tenant_id
    is_super = current_user.role == UserRole.SUPER_ADMIN or "super_admin" in (getattr(current_user, "roles", None) or [])
    if not is_super and current_user.tenant_id != tenant_id:
        raise HTTPException(
            status_code=403,
            detail="Cross-tenant access denied",
        )
    return current_user


# Helper: route imzalarındaki `tenant_id: str = Depends(_resolved_tenant)` yerine
# `tenant_id: str = Depends(_resolved_tenant)` kullanılır. Boş geçilirse
# kullanıcının kendi tenant'ına düşer (Tur 2 fix).
async def _resolved_tenant(
    tenant_id: str | None = Query(None),
    current_user: User = Depends(get_current_user),
) -> str:
    return tenant_id or current_user.tenant_id


router = APIRouter(
    prefix="/api/channel/hotelrunner-v2",
    tags=["HotelRunner v2 Connector"],
    dependencies=[Depends(_enforce_auth_and_tenant_match)],
)


# ── Status & Health ───────────────────────────────────────────────────


@router.get("/status")
async def get_connector_status(
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default", description="Property ID"),
):
    """Get connector health status, flags, and metrics."""
    try:
        from channel_manager.connectors.hotelrunner_v2.service import HotelRunnerV2Service

        svc = await HotelRunnerV2Service.create(tenant_id, property_id)
        return await svc.get_status()
    except Exception as e:
        # Even if credentials fail, return flags + metrics
        from channel_manager.connectors.hotelrunner_v2.feature_flags import get_flags
        from channel_manager.connectors.hotelrunner_v2.metrics import get_summary

        flags = await get_flags(tenant_id)
        summary = await get_summary(tenant_id)
        return {
            "tenant_id": tenant_id,
            "property_id": property_id,
            "provider": "hotelrunner_v2",
            "connected": False,
            "connection_error": str(e),
            "feature_flags": flags,
            "metrics_24h": summary,
        }


@router.get("/trace/{reservation_id}")
async def get_reservation_trace(
    reservation_id: str,
    tenant_id: str = Depends(_resolved_tenant),
):
    """Get full timeline trace for a reservation."""
    from core.database import db

    _NO_ID = {"_id": 0}

    # Raw events
    raw_events = (
        await db["raw_channel_events"]
        .find(
            {"tenant_id": tenant_id, "external_reservation_id": reservation_id},
            _NO_ID,
        )
        .sort("received_at", 1)
        .to_list(100)
    )

    # Lineage
    lineage = await db["reservation_lineage"].find_one(
        {"tenant_id": tenant_id, "external_reservation_id": reservation_id},
        _NO_ID,
    )

    # Outbox entries
    from security.query_safety import safe_search_term

    _rid = safe_search_term(reservation_id) or "a^"  # regex-impossible sentinel
    outbox = (
        await db["connector_outbox"]
        .find(
            {"tenant_id": tenant_id, "correlation_id": {"$regex": _rid}},
            _NO_ID,
        )
        .sort("created_at", 1)
        .to_list(50)
    )

    # DLQ entries
    dlq = (
        await db["connector_dlq"]
        .find(
            {"tenant_id": tenant_id, "correlation_id": {"$regex": _rid}},
            _NO_ID,
        )
        .to_list(10)
    )

    return {
        "reservation_id": reservation_id,
        "raw_events": raw_events,
        "lineage": lineage,
        "outbox_entries": outbox,
        "dlq_entries": dlq,
    }


# ── Connection Test ───────────────────────────────────────────────────


@router.post("/test-connection")
async def test_connection(
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
    _perm=Depends(require_op("manage_channel_connectors")),  # v88 DW
):
    """Test HotelRunner connection."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.service import HotelRunnerV2Service

    try:
        svc = await HotelRunnerV2Service.create(tenant_id, property_id)
        return await svc.test_connection()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ── Reservation Operations ────────────────────────────────────────────


@router.post("/pull-reservations")
async def pull_reservations(
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
    undelivered: bool = Query(True),
    from_date: str | None = Query(None, description="YYYY-MM-DD (max 30 days before)"),
    from_last_update_date: str | None = Query(None, description="YYYY-MM-DD"),
    modified: bool | None = Query(None, description="Only modified reservations"),
    booked: bool | None = Query(None, description="Only new reservations"),
    reservation_number: str | None = Query(None, description="Specific HR or channel code"),
):
    """Pull reservations from HotelRunner."""
    from channel_manager.connectors.hotelrunner_v2.feature_flags import is_enabled

    if not await is_enabled(tenant_id):
        raise HTTPException(status_code=403, detail="Connector not enabled for this tenant")

    from channel_manager.connectors.hotelrunner_v2.service import HotelRunnerV2Service

    svc = await HotelRunnerV2Service.create(tenant_id, property_id)
    return await svc.pull_reservations(
        undelivered=undelivered,
        from_date=from_date,
        from_last_update_date=from_last_update_date,
        modified=modified,
        booked=booked,
        reservation_number=reservation_number,
    )


@router.post("/confirm-delivery")
async def confirm_delivery(
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
    message_uid: str = Query(..., description="message_uid from reservation"),
    pms_number: str | None = Query(None),
):
    """Confirm reservation delivery to HotelRunner."""
    from channel_manager.connectors.hotelrunner_v2.service import HotelRunnerV2Service

    svc = await HotelRunnerV2Service.create(tenant_id, property_id)
    return await svc.confirm_delivery(message_uid, pms_number=pms_number)


@router.get("/verify-transaction/{transaction_id}")
async def verify_transaction(
    transaction_id: str,
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
):
    """Check ARI push transaction status via HotelRunner."""
    from channel_manager.connectors.hotelrunner_v2.service import HotelRunnerV2Service

    try:
        svc = await HotelRunnerV2Service.create(tenant_id, property_id)
    except HRv2ConfigurationError as exc:
        raise HTTPException(
            status_code=exc.status_hint,
            detail="Bu tesisin HotelRunner bağlantı bilgilerini tamamlayıp yeniden deneyin.",
        ) from exc
    return await svc.verify_transaction(transaction_id)


@router.post("/ingest")
async def ingest_reservation(
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
    payload: dict[str, Any] = Body(...),
):
    """Ingest a single reservation (webhook or manual)."""
    from channel_manager.connectors.hotelrunner_v2.feature_flags import is_enabled

    if not await is_enabled(tenant_id):
        raise HTTPException(status_code=403, detail="Connector not enabled for this tenant")

    from channel_manager.connectors.hotelrunner_v2.service import HotelRunnerV2Service

    svc = await HotelRunnerV2Service.create(tenant_id, property_id)
    return await svc.ingest_reservation(payload, received_via="api")


# ── ARI Push ──────────────────────────────────────────────────────────


@router.post("/push-ari")
async def push_ari(
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
    body: dict[str, Any] = Body(...),
    _perm=Depends(require_op("manage_channel_connectors")),
):
    """Push ARI update (availability/rate/restriction)."""
    from channel_manager.connectors.hotelrunner_v2.feature_flags import is_enabled

    if not await is_enabled(tenant_id):
        raise HTTPException(status_code=403, detail="Connector not enabled for this tenant")

    from channel_manager.connectors.hotelrunner_v2.service import HotelRunnerV2Service

    svc = await HotelRunnerV2Service.create(tenant_id, property_id)
    return await svc.push_ari(
        inv_code=body.get("inv_code") or body.get("room_code", ""),
        start_date=body.get("start_date", ""),
        end_date=body.get("end_date", ""),
        availability=body.get("availability"),
        price=body.get("price"),
        stop_sale=body.get("stop_sale"),
        min_stay=body.get("min_stay"),
        max_stay=body.get("max_stay"),
        cta=body.get("cta"),
        ctd=body.get("ctd"),
        days=body.get("days"),
        channel_codes=body.get("channel_codes"),
        verify=body.get("verify", True),
    )


# ── Reconciliation ────────────────────────────────────────────────────


@router.post("/reconcile")
async def trigger_reconciliation(
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
    since_hours: int = Query(24),
    auto_fix: bool = Query(False),
):
    """Trigger reconciliation run."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.reconciliation import run_reconciliation

    return await run_reconciliation(tenant_id, property_id, since_hours=since_hours, auto_fix=auto_fix)


@router.get("/reconciliation/history")
async def reconciliation_history(
    tenant_id: str = Depends(_resolved_tenant),
    limit: int = Query(20),
):
    from channel_manager.connectors.hotelrunner_v2.reconciliation import get_reconciliation_history

    return await get_reconciliation_history(tenant_id, limit=limit)


@router.get("/reconciliation/drifts")
async def reconciliation_drifts(
    tenant_id: str = Depends(_resolved_tenant),
    limit: int = Query(50),
):
    from channel_manager.connectors.hotelrunner_v2.reconciliation import get_recent_drifts

    return await get_recent_drifts(tenant_id, limit=limit)


# ── Feature Flags ─────────────────────────────────────────────────────


@router.get("/flags")
async def get_flags_endpoint(tenant_id: str = Depends(_resolved_tenant)):
    from channel_manager.connectors.hotelrunner_v2.feature_flags import get_flags

    return await get_flags(tenant_id)


@router.put("/flags")
async def update_flags(
    tenant_id: str = Depends(_resolved_tenant),
    body: dict[str, Any] = Body(...),
    _perm=Depends(require_op("manage_channel_connectors")),
):
    from channel_manager.connectors.hotelrunner_v2.feature_flags import set_flags

    return await set_flags(tenant_id, body)


async def _live_activation_snapshot(tenant_id: str) -> dict[str, Any]:
    """Build the fail-closed, tenant-scoped ARI activation snapshot.

    This helper is deliberately read-only.  It verifies that every PMS room
    type has exactly one HotelRunner inventory mapping (multiple rate plans for
    the same inventory are valid), that all mapping write scopes are enabled,
    and that no old outbox work can be released when the gate opens.
    """
    from channel_manager.connectors.hotelrunner_v2.dry_run import check_write_enable_criteria
    from channel_manager.connectors.hotelrunner_v2.feature_flags import get_flags
    from core.database import db
    from domains.channel_manager.providers.hotelrunner.production_safety import safe_runtime_state

    connection = await db.hotelrunner_connections.find_one(
        {"tenant_id": tenant_id, "is_active": True},
        {"_id": 0, "environment": 1, "property_name": 1},
    )
    mappings = await db.hotelrunner_room_mappings.find(
        {"tenant_id": tenant_id},
        {
            "_id": 0,
            "pms_room_type": 1,
            "hr_inv_code": 1,
            "sync_availability": 1,
            "sync_price": 1,
            "sync_restrictions": 1,
        },
    ).to_list(200)
    pms_room_types = {value for value in await db.rooms.distinct("room_type", {"tenant_id": tenant_id}) if value}

    inventories_by_pms: dict[str, set[str]] = {}
    disabled_scopes = 0
    for mapping in mappings:
        pms_type = str(mapping.get("pms_room_type") or "").strip()
        inventory = str(mapping.get("hr_inv_code") or "").strip()
        if pms_type and inventory:
            inventories_by_pms.setdefault(pms_type, set()).add(inventory)
        if not all(mapping.get(field, False) for field in ("sync_availability", "sync_price", "sync_restrictions")):
            disabled_scopes += 1

    missing_room_types = sorted(pms_room_types - set(inventories_by_pms))
    ambiguous_room_types = sorted(room_type for room_type, inventory_codes in inventories_by_pms.items() if len(inventory_codes) != 1)
    mapping_ready = bool(pms_room_types) and not missing_room_types and not ambiguous_room_types and disabled_scopes == 0

    queued_count = await db.outbox_events.count_documents(
        {
            "tenant_id": tenant_id,
            "status": {"$in": ["pending", "processing", "retry"]},
        }
    )
    criteria = await check_write_enable_criteria(tenant_id)
    runtime = safe_runtime_state()
    flags = await get_flags(tenant_id)
    production_connection = bool(connection) and str(connection.get("environment") or "").lower() in {
        "production",
        "live",
    }

    return {
        "tenant_id": tenant_id,
        "connection_ready": production_connection,
        "property_name": (connection or {}).get("property_name"),
        "mapping_ready": mapping_ready,
        "mapping_count": len(mappings),
        "pms_room_type_count": len(pms_room_types),
        "missing_room_types": missing_room_types,
        "ambiguous_room_types": ambiguous_room_types,
        "disabled_mapping_scopes": disabled_scopes,
        "queued_write_count": queued_count,
        "queue_ready": queued_count == 0,
        "write_criteria": criteria,
        "runtime": runtime,
        "feature_flags": flags,
        "ready_to_activate": bool(production_connection and mapping_ready and queued_count == 0 and criteria.get("all_criteria_met", False) and runtime.get("ari_write_allowed", False)),
    }


@router.get("/live-activation/status")
async def get_live_activation_status(tenant_id: str = Depends(_resolved_tenant)):
    """Return the complete read-only activation gate for one tenant."""
    return await _live_activation_snapshot(tenant_id)


@router.post("/live-activation/enable")
async def enable_live_ari(
    tenant_id: str = Depends(_resolved_tenant),
    body: dict[str, Any] = Body(...),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_channel_connectors")),
):
    """Enable tenant ARI writes only after every production gate passes.

    The endpoint itself performs no HotelRunner mutation.  It runs one
    read-only connection probe, records an immutable audit event, and flips
    tenant flags.  The global production kill switch remains independently
    controlled by the protected cutover workflow.
    """
    if body.get("confirmation") != "ENABLE_HOTELRUNNER_ARI_WRITE":
        raise HTTPException(status_code=400, detail="LIVE_ARI_CONFIRMATION_REQUIRED")

    snapshot = await _live_activation_snapshot(tenant_id)
    if not snapshot["ready_to_activate"]:
        raise HTTPException(status_code=409, detail={"code": "LIVE_ARI_PREREQUISITES_NOT_MET", "snapshot": snapshot})

    # Final credential/provider reachability probe is GET-only.
    from domains.channel_manager.providers.hotelrunner.factory import get_provider

    provider, _connection = await get_provider(tenant_id)
    probe = await provider.test_connection()
    if not probe.success:
        raise HTTPException(status_code=409, detail="HOTELRUNNER_CONNECTION_PROBE_FAILED")

    from channel_manager.connectors.hotelrunner_v2.feature_flags import get_flags, set_flags
    from core.database import db
    from shared_kernel.audit_helper import audit_log

    previous_flags = await get_flags(tenant_id)
    updates = {
        "connector_enabled": True,
        "shadow_mode": False,
        "write_enabled": True,
        "dry_run_mode": False,
        "limited_scope": True,
        "reconciliation_enabled": True,
        "auto_fix_enabled": False,
    }
    try:
        flags = await set_flags(tenant_id, updates)
        await db.connector_flags.update_one(
            {"tenant_id": tenant_id, "provider": "hotelrunner"},
            {
                "$set": {
                    **updates,
                    "updated_at": datetime.now(UTC).isoformat(),
                    "updated_by": current_user.name,
                }
            },
            upsert=True,
        )
    except Exception:
        # Best-effort rollback keeps the canonical flag collection fail-closed.
        await set_flags(
            tenant_id,
            {key: previous_flags.get(key) for key in updates if key in previous_flags},
        )
        raise

    await audit_log(
        actor_id=str(getattr(current_user, "id", "") or ""),
        tenant_id=tenant_id,
        entity_type="channel_connector",
        entity_id="hotelrunner_v2",
        action="HOTELRUNNER_ARI_LIVE_ENABLED",
        metadata={
            "limited_scope": True,
            "mapping_count": snapshot["mapping_count"],
            "criteria_met": snapshot["write_criteria"].get("met_count"),
            "provider_write_count": 0,
        },
    )
    return {
        "enabled": True,
        "mode": "live",
        "limited_scope": True,
        "provider_write_count": 0,
        "feature_flags": flags,
    }


# ── Metrics ───────────────────────────────────────────────────────────


@router.get("/metrics")
async def get_metrics(
    tenant_id: str = Depends(_resolved_tenant),
    hours: int = Query(24),
):
    from channel_manager.connectors.hotelrunner_v2.metrics import get_summary

    return await get_summary(tenant_id, hours=hours)


# ── Dead Letter Queue ─────────────────────────────────────────────────


@router.get("/dlq")
async def get_dlq(
    tenant_id: str = Depends(_resolved_tenant),
    limit: int = Query(50),
):
    from core.database import db

    entries = (
        await db["connector_dlq"]
        .find(
            {"tenant_id": tenant_id, "provider": "hotelrunner"},
            {"_id": 0},
        )
        .sort("created_at", -1)
        .to_list(limit)
    )
    return {"entries": entries, "count": len(entries)}


@router.post("/dlq/{dlq_id}/retry")
async def retry_dlq_entry(
    dlq_id: str,
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
    _perm=Depends(require_op("manage_channel_connectors")),
):
    """Fail closed for legacy ARI DLQ writes with unknown delivery outcome."""
    del property_id
    from core.database import db

    entry = await db["connector_dlq"].find_one({"id": dlq_id, "tenant_id": tenant_id}, {"_id": 0})
    if not entry:
        raise HTTPException(status_code=404, detail="DLQ entry not found")

    operation = entry.get("operation", "")

    if operation == "ari_push":
        raise HTTPException(
            status_code=409,
            detail="ARI_DLQ_RETRY_REQUIRES_RECONCILIATION",
        )

    raise HTTPException(status_code=400, detail=f"Unknown operation: {operation}")


# ── Ops Dashboard (Aggregated) ────────────────────────────────────────


@router.get("/ops-dashboard")
async def get_ops_dashboard(
    tenant_id: str | None = Query(None),
    property_id: str = Query("default"),
    current_user=Depends(get_current_user),
):
    if not tenant_id:
        tenant_id = current_user.tenant_id
    """
    Aggregated endpoint for the Ops Dashboard Frontend.
    Returns provider health, sync overview, failure visibility,
    recent events, readiness score — all in one call.
    """
    from channel_manager.connectors.hotelrunner_v2.feature_flags import get_flags
    from channel_manager.connectors.hotelrunner_v2.metrics import get_last_sync, get_summary
    from channel_manager.connectors.hotelrunner_v2.readiness import calculate_readiness_score
    from channel_manager.connectors.hotelrunner_v2.reconciliation import (
        get_recent_drifts,
        get_reconciliation_history,
    )
    from channel_manager.connectors.hotelrunner_v2.transition import get_current_phase
    from core.database import db as _db
    from core.tenant_db import set_tenant_context

    # Override tenant context to match the requested tenant_id
    # (middleware may have set a different tenant from JWT)
    set_tenant_context(tenant_id)

    now_iso = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()

    # Perf: 15 bağımsız alt-sistem çağrısı önceden sıralıydı (~RTT × 15).
    # Tek asyncio.gather ile paralel — toplam latency en yavaş çağrıya iner.
    from channel_manager.connectors.hotelrunner_v2.dry_run import (
        check_write_enable_criteria,
        get_dry_run_stats,
    )
    from channel_manager.connectors.hotelrunner_v2.shadow_automation import (
        get_automation_status,
        get_trend_data,
    )

    async def _dlq_entries():
        return (
            await _db["connector_dlq"]
            .find(
                {"tenant_id": tenant_id, "provider": "hotelrunner"},
                {"_id": 0},
            )
            .sort("created_at", -1)
            .to_list(10)
        )

    async def _dlq_count():
        return await _db["connector_dlq"].count_documents(
            {"tenant_id": tenant_id, "provider": "hotelrunner"},
        )

    async def _drift_count():
        return await _db["connector_reconciliation_drifts"].count_documents(
            {"tenant_id": tenant_id, "provider": "hotelrunner_v2"},
        )

    async def _recent_events():
        return (
            await _db["connector_metrics"]
            .find(
                {"tenant_id": tenant_id, "provider": "hotelrunner_v2"},
                {"_id": 0},
            )
            .sort("recorded_at", -1)
            .to_list(10)
        )

    (
        flags,
        metrics,
        last_sync,
        dlq_entries,
        dlq_count,
        drifts,
        drift_count,
        recon_history,
        recent_events,
        readiness,
        phase_state,
        dry_run_stats,
        write_criteria,
        automation_status,
        automation_trends,
    ) = await asyncio.gather(
        get_flags(tenant_id),
        get_summary(tenant_id, hours=24),
        get_last_sync(tenant_id),
        _dlq_entries(),
        _dlq_count(),
        get_recent_drifts(tenant_id, limit=10),
        _drift_count(),
        get_reconciliation_history(tenant_id, limit=1),
        _recent_events(),
        calculate_readiness_score(tenant_id),
        get_current_phase(tenant_id),
        get_dry_run_stats(tenant_id),
        check_write_enable_criteria(tenant_id),
        get_automation_status(tenant_id),
        get_trend_data(tenant_id, hours=168),
    )
    last_recon = recon_history[0] if recon_history else None

    # Retry count (failed operations in last 24h)
    retry_count = metrics.get("operations", {}).get("pull_reservations", {}).get("failed", 0)
    for op_data in metrics.get("operations", {}).values():
        retry_count = max(retry_count, op_data.get("failed", 0))
    total_retry = sum(op_data.get("failed", 0) for op_data in metrics.get("operations", {}).values())

    # 9. Latency (average across all ops)
    latencies = [op_data.get("avg_latency_ms", 0) for op_data in metrics.get("operations", {}).values() if op_data.get("avg_latency_ms", 0) > 0]
    avg_latency = round(sum(latencies) / len(latencies), 1) if latencies else 0

    # 10. Per-endpoint health from metrics
    ops = metrics.get("operations", {})

    def _endpoint_health(op_name):
        op = ops.get(op_name, {})
        if not op:
            return "unknown"
        if op.get("failed", 0) > 0 and op.get("success", 0) == 0:
            return "error"
        if op.get("total", 0) > 0 and op.get("success", 0) > 0:
            sr = op.get("success_rate", 0)
            if sr >= 90:
                return "healthy"
            if sr >= 50:
                return "degraded"
            return "error"
        return "unknown"

    return {
        "generated_at": now_iso,
        "tenant_id": tenant_id,
        "property_id": property_id,
        # Provider Health
        "provider_health": {
            "provider": "HotelRunner",
            "connector_version": "v2",
            "auth_status": _endpoint_health("test_connection"),
            "reservations_api": _endpoint_health("pull_reservations"),
            "rooms_api": _endpoint_health("test_connection"),
            "channels_api": _endpoint_health("test_connection"),
            "shadow_mode": flags.get("shadow_mode", True),
            "write_path": "enabled" if flags.get("write_enabled", False) and not flags.get("shadow_mode", True) else "disabled",
            "connector_enabled": flags.get("connector_enabled", False),
        },
        # Feature Flags
        "feature_flags": flags,
        # Sync Overview
        "sync_overview": {
            "last_pull_timestamp": last_sync.get("recorded_at") if last_sync else None,
            "last_pull_operation": last_sync.get("operation") if last_sync else None,
            "last_pull_success": last_sync.get("success") if last_sync else None,
            "drift_count": drift_count,
            "last_reconciliation": {
                "run_id": last_recon.get("id") if last_recon else None,
                "timestamp": last_recon.get("created_at") if last_recon else None,
                "mismatch_count": last_recon.get("mismatch_count", 0) if last_recon else 0,
                "duration_ms": last_recon.get("duration_ms", 0) if last_recon else 0,
            },
        },
        # Metrics
        "metrics_24h": metrics,
        "avg_latency_ms": avg_latency,
        "total_retry_count": total_retry,
        # DLQ
        "dlq": {
            "count": dlq_count,
            "recent_entries": dlq_entries,
        },
        # Failure Visibility
        "error_taxonomy": metrics.get("error_taxonomy", {}),
        # Recent Events
        "recent_events": recent_events,
        # Recent Drifts
        "recent_drifts": drifts,
        # Write Readiness Score
        "readiness": readiness,
        # Transition Phase
        "transition": {
            "current_phase": phase_state.get("current_phase", "shadow"),
            "phase_started_at": phase_state.get("phase_started_at"),
            "phase_day": phase_state.get("phase_day", 0),
        },
        # Dry-Run Stats
        "dry_run": {
            "total_runs": dry_run_stats.get("total_runs", 0),
            "success_rate": dry_run_stats.get("overall_success_rate", 0),
            "total_success": dry_run_stats.get("total_success", 0),
            "total_failed": dry_run_stats.get("total_failed", 0),
            "failure_breakdown": dry_run_stats.get("failure_breakdown", {}),
            "last_result": dry_run_stats.get("last_result"),
            "last_chain": dry_run_stats.get("last_chain"),
            "operations": dry_run_stats.get("operations", {}),
        },
        # Write Enable Criteria
        "write_criteria": {
            "all_met": write_criteria.get("all_criteria_met", False),
            "met_count": write_criteria.get("met_count", 0),
            "total_criteria": write_criteria.get("total_criteria", 0),
            "criteria": write_criteria.get("criteria", []),
        },
        # Shadow Automation
        "automation": {
            "status": automation_status,
            "trends": {
                "readiness_trend": automation_trends.get("readiness_trend", []),
                "drift_trend": automation_trends.get("drift_trend", []),
                "latency_trend": automation_trends.get("latency_trend", []),
                "failure_trend": automation_trends.get("failure_trend", []),
                "data_points": automation_trends.get("data_points", 0),
            },
        },
    }


# ── Write Readiness Score ─────────────────────────────────────────────


@router.get("/readiness-score")
async def get_readiness_score(
    tenant_id: str = Depends(_resolved_tenant),
    hours: int = Query(24),
):
    """Calculate the Write Readiness Score (0-100)."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.readiness import calculate_readiness_score

    return await calculate_readiness_score(tenant_id, hours=hours)


# ── Shadow Observation ─────────────────────────────────────────────────


@router.post("/observation/snapshot")
async def collect_observation_snapshot(
    tenant_id: str = Depends(_resolved_tenant),
):
    """Collect a daily observation snapshot (metrics, alerts, consistency)."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.observation import collect_daily_snapshot

    return await collect_daily_snapshot(tenant_id)


@router.get("/observation/history")
async def get_observation_history_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
    days: int = Query(7),
):
    """Get observation snapshot history (last N days)."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.observation import get_observation_history

    return await get_observation_history(tenant_id, days=days)


@router.get("/observation/report")
async def get_observation_report(
    tenant_id: str = Depends(_resolved_tenant),
):
    """Generate a daily observation report with trends."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.observation import generate_daily_report

    return await generate_daily_report(tenant_id)


@router.get("/observation/thresholds")
async def get_alert_thresholds_endpoint():
    """Return alert threshold definitions."""
    from channel_manager.connectors.hotelrunner_v2.observation import get_alert_thresholds

    return await get_alert_thresholds()


# ── Transition Plan ─────────────────────────────────────────────────


@router.get("/transition/plan")
async def get_transition_plan_endpoint():
    """Get the full write path transition plan."""
    from channel_manager.connectors.hotelrunner_v2.transition import get_transition_plan

    return await get_transition_plan()


@router.get("/transition/status")
async def get_transition_status(
    tenant_id: str = Depends(_resolved_tenant),
):
    """Get current transition phase + readiness for next phase."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.transition import get_phase_status

    return await get_phase_status(tenant_id)


@router.get("/transition/history")
async def get_transition_history_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
    limit: int = Query(20),
):
    """Get transition history log."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.transition import get_transition_history

    return await get_transition_history(tenant_id, limit=limit)


# ── Dry-Run Write Path ────────────────────────────────────────────────


@router.post("/dry-run/ari-push")
async def dry_run_ari_push_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
    body: dict[str, Any] = Body(...),
):
    """
    Dry-run ARI push: production path'in birebir kopyasi, side-effect yok.
    Payload, outbox, verification — hepsi calisir. Gercek HTTP yok.
    """
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.dry_run import dry_run_ari_push

    return await dry_run_ari_push(
        tenant_id,
        property_id,
        inv_code=body.get("inv_code", ""),
        start_date=body.get("start_date", ""),
        end_date=body.get("end_date", ""),
        availability=body.get("availability"),
        price=body.get("price"),
        stop_sale=body.get("stop_sale"),
        min_stay=body.get("min_stay"),
        cta=body.get("cta"),
        ctd=body.get("ctd"),
        days=body.get("days"),
        channel_codes=body.get("channel_codes"),
        simulate_failure=body.get("simulate_failure"),
        verify=body.get("verify", True),
    )


@router.post("/dry-run/confirm-delivery")
async def dry_run_confirm_delivery_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
    body: dict[str, Any] = Body(...),
):
    """Dry-run confirm delivery: NO-OP PUT, payload captured."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.dry_run import dry_run_confirm_delivery

    return await dry_run_confirm_delivery(
        tenant_id,
        property_id,
        message_uid=body.get("message_uid", ""),
        pms_number=body.get("pms_number"),
        simulate_failure=body.get("simulate_failure"),
    )


@router.post("/dry-run/chain")
async def dry_run_chain_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
    body: dict[str, Any] = Body(default={}),
):
    """
    Tam create -> modify -> cancel zinciri calistir (dry-run).
    Her adim icin ayri failure simulation belirlenebilir.
    """
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.dry_run import dry_run_chain

    return await dry_run_chain(
        tenant_id,
        property_id,
        simulate_failures=body.get("simulate_failures"),
    )


@router.post("/dry-run/simulate-failure")
async def dry_run_simulate_failure_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
    property_id: str = Query("default"),
    body: dict[str, Any] = Body(...),
):
    """
    Belirli bir failure senaryosu tetikle:
    - timeout, validation_error, rate_limit
    """
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.dry_run import dry_run_ari_push

    failure_type = body.get("failure_type", "timeout")
    return await dry_run_ari_push(
        tenant_id,
        property_id,
        inv_code=body.get("inv_code", "HR:FAIL-TEST"),
        start_date=body.get("start_date", "2026-04-01"),
        end_date=body.get("end_date", "2026-04-05"),
        availability=body.get("availability", 5),
        simulate_failure=failure_type,
        verify=False,
    )


@router.get("/dry-run/results")
async def get_dry_run_results_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
    limit: int = Query(50),
    operation: str | None = Query(None),
):
    """Dry-run execution history."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.dry_run import get_dry_run_results

    results = await get_dry_run_results(tenant_id, limit=limit, operation=operation)
    return {"results": results, "count": len(results)}


@router.get("/dry-run/stats")
async def get_dry_run_stats_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
):
    """Dry-run success rate, failure breakdown, chain status."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.dry_run import get_dry_run_stats

    return await get_dry_run_stats(tenant_id)


@router.get("/dry-run/write-criteria")
async def get_write_criteria_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
):
    """Write enable criteria check — tum kriterler saglanmadan write acilmaz."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.dry_run import check_write_enable_criteria

    return await check_write_enable_criteria(tenant_id)


# ── Shadow Automation ──────────────────────────────────────────────────


@router.get("/automation/status")
async def get_automation_status_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
):
    """Shadow automation durumu ve son aktivite."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.shadow_automation import get_automation_status

    return await get_automation_status(tenant_id)


@router.post("/automation/trigger")
async def trigger_snapshot_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
):
    """Manuel olarak 6-saatlik snapshot tetikle."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.shadow_automation import run_periodic_snapshot

    return await run_periodic_snapshot(tenant_id)


@router.get("/automation/trends")
async def get_trend_data_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
    hours: int = Query(168, description="Trend periyodu (saat)"),
):
    """Dashboard trend paneli verisi (readiness, drift, latency, failure)."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.shadow_automation import get_trend_data

    return await get_trend_data(tenant_id, hours=hours)


@router.get("/automation/alerts")
async def get_automation_alerts_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
    limit: int = Query(50),
    severity: str | None = Query(None, description="critical veya warn"),
):
    """Otomasyon alert gecmisi."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.shadow_automation import get_alert_history

    alerts = await get_alert_history(tenant_id, limit=limit, severity=severity)
    return {"alerts": alerts, "count": len(alerts)}


@router.post("/automation/alerts/acknowledge")
async def acknowledge_alert_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
    body: dict[str, Any] = Body(...),
):
    """Alert'i onayla (acknowledge)."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.shadow_automation import acknowledge_alert

    return await acknowledge_alert(
        tenant_id,
        rule_id=body.get("rule_id", ""),
        snapshot_time=body.get("snapshot_time", ""),
    )


@router.get("/automation/daily-summaries")
async def get_daily_summaries_endpoint(
    tenant_id: str = Depends(_resolved_tenant),
    limit: int = Query(30),
):
    """Gunluk ozet gecmisi."""
    from core.tenant_db import set_tenant_context

    set_tenant_context(tenant_id)
    from channel_manager.connectors.hotelrunner_v2.shadow_automation import get_daily_summaries

    summaries = await get_daily_summaries(tenant_id, limit=limit)
    return {"summaries": summaries, "count": len(summaries)}
