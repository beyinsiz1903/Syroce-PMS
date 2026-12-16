"""Phase E — Outbox + Event Bus + Persistence."""

import logging

from bootstrap.release_workers import start_when_active
from core.database import _raw_db

logger = logging.getLogger(__name__)


async def phase_e_outbox_and_eventbus(app):
    # OTA-002: Outbox Pattern indexes
    try:
        from core.outbox_service import ensure_outbox_indexes

        await ensure_outbox_indexes(_raw_db)
        logger.info("Outbox pattern indexes ensured (OTA-002)")
    except Exception as e:
        logger.warning(f"Outbox index creation error: {e}")

    # DATA-001: Import bridge indexes + worker
    try:
        from core.import_bridge_service import ensure_import_indexes

        await ensure_import_indexes()
        logger.info("Import bridge indexes ensured (DATA-001)")
    except Exception as e:
        logger.warning(f"Import bridge index creation error: {e}")

    # Channel Manager v2 indexes
    try:
        from channel_manager.infrastructure.indexes import create_cm_indexes

        await create_cm_indexes()
        logger.info("✅ Channel Manager v2 indexes created")
    except Exception as e:
        logger.warning(f"Channel Manager v2 indexes warning: {e}")

    # Event Bus
    try:
        from modules.event_bus.abstraction import event_bus

        await event_bus.initialize()
        logger.info(f"✅ Event Bus initialized in {event_bus.mode.upper()} mode")
    except Exception as e:
        logger.warning(f"Event Bus initialization warning: {e}")

    # Persistence indexes
    try:
        from modules.persistence_repositories import ensure_all_indexes

        await ensure_all_indexes()
        logger.info("✅ Persistence repository indexes ensured")
    except Exception as e:
        logger.warning(f"Persistence indexes warning: {e}")
    await start_when_active(app, _start_outbox_workers)


async def _start_outbox_workers(app):
    from core.agency_completion import worker as agency_completion_worker
    await agency_completion_worker.start()
    app.state.agency_completion_worker = agency_completion_worker

    # OTA-002: Start production outbox worker
    try:
        from core.outbox_worker import outbox_ota_worker

        await outbox_ota_worker.start()
        app.state.outbox_ota_worker = outbox_ota_worker
        logger.info("OTA Outbox Worker started (guaranteed delivery)")
    except Exception as e:
        logger.warning(f"OTA Outbox Worker startup warning: {e}")

    try:
        from core.import_retry_worker import import_retry_worker

        await import_retry_worker.start()
        app.state.import_retry_worker = import_retry_worker
        logger.info("Import Retry Worker started (DATA-001)")
    except Exception as e:
        logger.warning(f"Import Retry Worker startup warning: {e}")

    # Legacy outbox lifecycle worker
    try:
        from shared_kernel.outbox_lifecycle import outbox_lifecycle_worker

        await outbox_lifecycle_worker.start()
        app.state.outbox_lifecycle_worker = outbox_lifecycle_worker
        logger.info("Legacy outbox lifecycle worker started")
    except Exception as e:
        logger.warning(f"Outbox lifecycle worker startup warning: {e}")

    # Af-sadakat outbound dispatcher loop
    try:
        import asyncio as _asyncio_afs

        from core.afsadakat_outbound import dispatch_pending_loop as _afs_loop

        app.state.afsadakat_dispatcher_task = _asyncio_afs.create_task(_afs_loop(), name="afsadakat-outbound-dispatcher")
        logger.info("✅ Af-sadakat outbound dispatcher started")
    except Exception as e:
        logger.warning(f"Af-sadakat outbound dispatcher warning: {e}")

    # Nilvera Workers Startup
    from core.integrations.nilvera.config import get_nilvera_config

    try:
        from core.integrations.incoming_invoice_sync_worker import incoming_invoice_sync_worker
        from core.integrations.invoice_dispatch_worker import invoice_dispatch_worker
        from core.integrations.invoice_lifecycle_worker import invoice_lifecycle_worker
        from core.integrations.invoice_reconciliation_worker import invoice_reconciliation_worker
        from core.integrations.invoice_status_worker import invoice_status_worker

        nilvera_workers = [
            invoice_dispatch_worker,
            invoice_status_worker,
            invoice_reconciliation_worker,
            invoice_lifecycle_worker,
            incoming_invoice_sync_worker,
        ]

        cfg = get_nilvera_config()
        if cfg.enabled:
            started_workers = []
            try:
                for worker in nilvera_workers:
                    worker.configure(enabled=True)
                    await worker.start()
                    started_workers.append(worker)
                logger.info("✅ All Nilvera Workers started successfully")
            except Exception as e:
                logger.error(f"❌ Nilvera Worker startup failed: {type(e).__name__}")
                # Atomic Rollback
                for worker in reversed(started_workers):
                    try:
                        await worker.stop()
                    except Exception:
                        logger.error("NILVERA_WORKER_STARTUP_ROLLBACK_FAILED")
                raise
        else:
            for worker in nilvera_workers:
                worker.configure(enabled=False)
            logger.info("Nilvera Workers are DISABLED by configuration.")

        app.state.invoice_dispatch_worker = invoice_dispatch_worker
        app.state.invoice_status_worker = invoice_status_worker
        app.state.invoice_reconciliation_worker = invoice_reconciliation_worker
        app.state.invoice_lifecycle_worker = invoice_lifecycle_worker
        app.state.incoming_invoice_sync_worker = incoming_invoice_sync_worker
    except Exception as e:
        if type(e).__name__ != "ValueError":  # Config parsing error usually raises ValueError
            logger.error(f"❌ Failed to initialize Nilvera integration: {type(e).__name__}")
        raise
