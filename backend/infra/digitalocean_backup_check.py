"""Verify that a DigitalOcean managed MongoDB snapshot covers the imported data."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from hashlib import sha256
from math import isfinite
from urllib.parse import urlsplit
from uuid import UUID

import httpx

_API = "https://api.digitalocean.com/v2/databases"
_HOST_SUFFIX = ".mongo.ondigitalocean.com"
_MAX_AGE_HOURS = 26
_CACHE_TTL_SECONDS = 300
_cache = None


def _host(uri: str) -> str:
    try:
        return (urlsplit(uri).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def is_digitalocean_uri(uri: str) -> bool:
    return _host(uri).endswith(_HOST_SUFFIX)


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else None


def _fetch_snapshot(
    cluster_id: str, token: str, hostname: str, now: datetime
) -> tuple[datetime | None, str | None]:
    with httpx.Client(
        base_url=f"{_API}/",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        timeout=5.0,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        response = client.get(cluster_id)
        response.raise_for_status()
        cluster = response.json()["database"]
        connection_hosts = {
            (cluster.get(key) or {}).get("host")
            for key in ("connection", "private_connection")
        }
        if cluster.get("engine") != "mongodb" or hostname not in connection_hosts:
            return None, "cluster_mismatch"
        if cluster.get("status") != "online":
            return None, "cluster_not_online"
        response = client.get(f"{cluster_id}/backups")
        response.raise_for_status()
        backups = response.json()["backups"]
        if not isinstance(backups, list):
            return None, "invalid_provider_response"

    timestamps = []
    for snapshot in backups:
        if not isinstance(snapshot, dict):
            continue
        size = snapshot.get("size_gigabytes")
        created = _timestamp(snapshot.get("created_at"))
        if (
            type(size) in (int, float)
            and isfinite(size)
            and size > 0
            and created is not None
            and created <= now
        ):
            timestamps.append(created)
    return (max(timestamps), None) if timestamps else (None, "no_completed_backup")


def verify_digitalocean_backup(uri: str, *, refresh: bool = False) -> dict:
    """Return only redacted provider evidence. Cache source facts, not readiness."""
    hostname = _host(uri)
    token = os.environ.get("DIGITALOCEAN_BACKUP_API_TOKEN", "").strip()
    imported_at = _timestamp(os.environ.get("DIGITALOCEAN_BACKUP_DATA_IMPORTED_AT"))
    try:
        cluster_id = str(UUID(os.environ.get("DIGITALOCEAN_BACKUP_CLUSTER_ID", "")))
    except ValueError:
        cluster_id = None
    now = datetime.now(UTC)
    if not (is_digitalocean_uri(uri) and cluster_id and token and imported_at and imported_at <= now):
        return {"verified": False, "reason": "configuration_incomplete"}

    global _cache
    cache_key = (cluster_id, hostname, sha256(token.encode()).digest())
    mono_now = time.monotonic()
    cached = _cache
    if not refresh and cached and cached[0] == cache_key and mono_now - cached[1] < _CACHE_TTL_SECONDS:
        _, _, verified_at, latest, reason = cached
    else:
        try:
            latest, reason = _fetch_snapshot(cluster_id, token, hostname, now)
        except httpx.HTTPStatusError as exc:
            latest, reason = None, f"provider_http_{exc.response.status_code}"
        except (httpx.RequestError, ValueError, KeyError, TypeError, AttributeError):
            latest, reason = None, "provider_unavailable"
        verified_at = now
        _cache = (cache_key, mono_now, verified_at, latest, reason)

    if latest is None:
        return {"verified": False, "reason": reason, "verified_at": verified_at.isoformat()}
    age_hours = (now - latest).total_seconds() / 3600
    if latest < imported_at:
        reason = "backup_predates_import"
    elif age_hours > _MAX_AGE_HOURS:
        reason = "stale_backup"
    return {
        "verified": reason is None,
        "reason": reason,
        "verified_at": verified_at.isoformat(),
        "snapshot_created_at": latest.isoformat(),
        "snapshot_age_hours": age_hours,
        "retention_days": 7,
    }
