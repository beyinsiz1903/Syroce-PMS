"""
Infrastructure Hardening Router — API endpoints for all infrastructure
hardening components: containers, Redis cluster, workers, secrets,
backups, observability, scaling, and unified dashboard data.
"""

from fastapi import APIRouter, BackgroundTasks, Depends, Query

from core.security import get_current_user
from models.schemas import User
from modules.pms_core.role_permission_service import require_op  # v90 DW

router = APIRouter(prefix="/api/infra", tags=["infrastructure-hardening"])


# ── Unified Dashboard Summary ──────────────────────────────────────


@router.get("/summary")
async def get_infrastructure_summary(current_user: User = Depends(get_current_user)):
    """Complete infrastructure hardening dashboard data."""
    from infra.backup_manager import backup_manager
    from infra.cloud_observability import cloud_metrics, otel_tracer, sentry_integration
    from infra.distributed_lock import lock_manager
    from infra.horizontal_scaling import scaling_manager
    from infra.redis_cluster import redis_cluster
    from infra.secrets_manager import secrets_manager
    from infra.worker_queue import worker_queue_manager

    redis_health = await redis_cluster.health_check()
    secrets_health = await secrets_manager.health_check()
    scaling_summary = await scaling_manager.get_scaling_summary()

    return {
        "redis_cluster": {
            "mode": redis_cluster.mode,
            "connected": redis_cluster.connected,
            "health": redis_health,
            "metrics": redis_cluster.get_metrics(),
        },
        "distributed_locks": lock_manager.get_metrics(),
        "worker_queues": worker_queue_manager.get_worker_summary(),
        "secrets": secrets_health,
        "backup": backup_manager.get_status(),
        "observability": {
            "otel": otel_tracer.get_status(),
            "sentry": sentry_integration.get_status(),
            "cloud_metrics": cloud_metrics.get_summary(),
        },
        "scaling": scaling_summary,
        "container": _get_container_info(),
    }


# ── Redis Cluster ──────────────────────────────────────────────────


@router.get("/redis/health")
async def redis_health(current_user: User = Depends(get_current_user)):
    from infra.redis_cluster import redis_cluster

    return await redis_cluster.health_check()


@router.get("/redis/metrics")
async def redis_metrics(current_user: User = Depends(get_current_user)):
    from infra.redis_cluster import redis_cluster

    return redis_cluster.get_metrics()


@router.get("/redis/locks")
async def redis_locks(current_user: User = Depends(get_current_user)):
    from infra.distributed_lock import lock_manager

    return {
        "metrics": lock_manager.get_metrics(),
        "active_locks": lock_manager.get_active_locks(),
    }


# ── Worker Queues ──────────────────────────────────────────────────


@router.get("/workers/summary")
async def worker_summary(current_user: User = Depends(get_current_user)):
    from infra.worker_queue import worker_queue_manager

    return worker_queue_manager.get_worker_summary()


@router.get("/workers/queues")
async def worker_queues(current_user: User = Depends(get_current_user)):
    from infra.worker_queue import worker_queue_manager

    return worker_queue_manager.get_queue_status()


@router.get("/workers/failures")
async def worker_failures(
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    from infra.worker_queue import worker_queue_manager

    return worker_queue_manager.get_failure_archive(limit)


@router.get("/workers/stuck")
async def worker_stuck_tasks(current_user: User = Depends(get_current_user)):
    from infra.worker_queue import worker_queue_manager

    return worker_queue_manager.get_stuck_task_candidates()


# ── Secrets Management ─────────────────────────────────────────────


@router.get("/secrets/health")
async def secrets_health(current_user: User = Depends(get_current_user)):
    from infra.secrets_manager import secrets_manager

    return await secrets_manager.health_check()


@router.get("/secrets/audit")
async def secrets_audit(
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    from infra.secrets_manager import secrets_manager

    return {
        "access_log": secrets_manager.get_access_log(limit),
        "metrics": secrets_manager.get_metrics(),
    }


# ── Backup & DR ────────────────────────────────────────────────────


@router.get("/backup/status")
async def backup_status(current_user: User = Depends(get_current_user)):
    from infra.backup_manager import backup_manager

    return backup_manager.get_status()


@router.get("/backup/history")
async def backup_history(
    limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
):
    from infra.backup_manager import backup_manager

    return backup_manager.get_history(limit)


@router.post("/backup/trigger")
async def trigger_backup(
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v90 DW
):
    from infra.backup_manager import backup_manager

    background_tasks.add_task(backup_manager.create_backup, "manual")
    return {"status": "backup_triggered", "message": "Backup started in background"}


@router.post("/backup/test-restore/{backup_id}")
async def test_restore(
    backup_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v90 DW
):
    from infra.backup_manager import backup_manager

    return await backup_manager.test_restore(backup_id)


@router.post("/backup/cleanup")
async def cleanup_backups(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # v90 DW
):
    from infra.backup_manager import backup_manager

    return await backup_manager.cleanup_old_backups()


# ── Cloud Observability ────────────────────────────────────────────


@router.get("/observability/status")
async def observability_status(current_user: User = Depends(get_current_user)):
    from infra.cloud_observability import cloud_metrics, otel_tracer, sentry_integration

    return {
        "otel": otel_tracer.get_status(),
        "sentry": sentry_integration.get_status(),
        "metrics_summary": cloud_metrics.get_summary(),
    }


@router.get("/observability/metrics")
async def observability_cloud_metrics(current_user: User = Depends(get_current_user)):
    from infra.cloud_observability import cloud_metrics

    return cloud_metrics.get_summary()


# ── Horizontal Scaling ─────────────────────────────────────────────


@router.get("/scaling/summary")
async def scaling_summary(current_user: User = Depends(get_current_user)):
    from infra.horizontal_scaling import scaling_manager

    return await scaling_manager.get_scaling_summary()


@router.get("/scaling/instances")
async def scaling_instances(current_user: User = Depends(get_current_user)):
    from infra.horizontal_scaling import scaling_manager

    return await scaling_manager.get_active_instances()


@router.get("/scaling/stateless-check")
async def stateless_check(current_user: User = Depends(get_current_user)):
    from infra.horizontal_scaling import scaling_manager

    return scaling_manager.stateless_validation()


@router.get("/scaling/readiness")
async def scaling_readiness():
    """Load balancer readiness probe (no auth required)."""
    from infra.horizontal_scaling import scaling_manager

    return scaling_manager.readiness_check()


# ── Container Info ─────────────────────────────────────────────────


@router.get("/container/info")
async def container_info(current_user: User = Depends(get_current_user)):
    return _get_container_info()


def _get_container_info() -> dict:
    """Detect container environment information."""
    import os
    import platform

    is_docker = os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")
    is_k8s = bool(os.environ.get("KUBERNETES_SERVICE_HOST"))

    return {
        "is_containerized": is_docker or is_k8s,
        "is_kubernetes": is_k8s,
        "hostname": platform.node(),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "instance_id": os.environ.get("INSTANCE_ID", "unknown"),
        "environment_vars_present": {
            "MONGO_URL": bool(os.environ.get("MONGO_URL")),
            "REDIS_URL": bool(os.environ.get("REDIS_URL")),
            "SENTRY_DSN": bool(os.environ.get("SENTRY_DSN")),
            "OTEL_EXPORTER_ENDPOINT": bool(os.environ.get("OTEL_EXPORTER_ENDPOINT")),
            "SECRETS_PROVIDER": os.environ.get("SECRETS_PROVIDER", "env"),
            "BACKUP_ENABLED": os.environ.get("BACKUP_ENABLED", "false"),
        },
    }


@router.post("/backup/verify-evidence")
async def refresh_backup_evidence(
    current_user: User = Depends(get_current_user),
):
    """Refresh managed snapshot metadata without creating or restoring a backup."""
    import asyncio
    import os
    from pathlib import Path

    from fastapi import HTTPException

    # Global provider credentials must not be exercised by ordinary hotel roles.
    if getattr(current_user.role, "value", current_user.role) != "super_admin":
        raise HTTPException(403, detail="Yedek kanıtını yalnız platform yöneticisi yenileyebilir.")

    from infra.atlas_backup_check import _get_mongo_uri, get_atlas_backup_status
    from infra.backup_manager import backup_manager
    from infra.digitalocean_backup_check import is_digitalocean_uri, verify_digitalocean_backup
    from scripts import verify_atlas_backup

    uri = _get_mongo_uri()
    if is_digitalocean_uri(uri):
        evidence = await asyncio.to_thread(verify_digitalocean_backup, uri, refresh=True)
        if evidence["reason"] == "configuration_incomplete":
            raise HTTPException(409, detail="DigitalOcean yedek doğrulama ayarları sunucuda eksik.")
        verified = evidence["verified"]
        return {
            "status": "verified" if verified else "unverified",
            "attempt_verified": verified,
            "last_known_verification": {**evidence, "source": "digitalocean"},
            "message": "Aktarım sonrası DigitalOcean yedeği doğrulandı." if verified
            else "Aktarım sonrası güncel DigitalOcean yedeği doğrulanamadı.",
        }

    if not get_atlas_backup_status()["atlas_managed"]:
        return {"status": "not_applicable", "attempt_verified": False,
                "message": "Bu bağlantı Atlas tarafından yönetilmiyor; yerel yedek kanıtını inceleyin."}
    if not verify_atlas_backup._has_atlas_keys():
        raise HTTPException(409, detail="Atlas snapshot doğrulama anahtarları sunucuda tanımlı değil.")
    destination = Path(os.environ.get("ATLAS_BACKUP_SIDECAR") or ".local/atlas_backup_verified.json")
    if destination.name != "atlas_backup_verified.json" or destination.is_symlink() or (destination.exists() and not destination.is_file()):
        raise HTTPException(409, detail="Yedek kanıt dosyasının güvenli hedefi doğrulanamadı.")
    # Existing verifier uses GET-only Atlas Admin API calls and logs no keys.
    code = await asyncio.to_thread(verify_atlas_backup.main,
        ["--require-keys", "--quiet", "--sidecar", str(destination)])
    known = backup_manager.get_status().get("verification", {})
    verified = code == 0 and known.get("verified") is True
    return {"status": "verified" if verified else "unverified", "attempt_verified": verified,
            "verifier_exit_code": code, "last_known_verification": known,
            "message": "Güncel snapshot kanıtı doğrulandı." if verified else "Yeni doğrulama güncel yedek kanıtını onaylamadı."}
