from datetime import UTC, datetime, timedelta

import httpx
import pytest

from infra import digitalocean_backup_check as backup
from infra.atlas_backup_check import resolve_backup_check

CLUSTER = "ab6609ef-48fc-4f24-b2ca-abcff0c9074f"
HOST = "private-pms.mongo.ondigitalocean.com"
URI = f"mongodb+srv://{HOST}/"
TOKEN = "fixture-token"


@pytest.fixture
def check_environment(monkeypatch):
    monkeypatch.setattr(backup, "_cache", None)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("MONGO_URL", URI)
    monkeypatch.setenv("DIGITALOCEAN_BACKUP_CLUSTER_ID", CLUSTER)
    monkeypatch.setenv("DIGITALOCEAN_BACKUP_API_TOKEN", TOKEN)
    now = datetime.now(UTC)
    monkeypatch.setenv("DIGITALOCEAN_BACKUP_DATA_IMPORTED_AT", (now - timedelta(hours=6)).isoformat())
    return now


def mock_provider(monkeypatch, snapshots, *, hostname=HOST, backup_status=200):
    client_type = httpx.Client
    calls = []

    def response(request):
        calls.append(request.url.path)
        assert request.method == "GET"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if request.url.path.endswith("/backups"):
            return httpx.Response(backup_status, json={"backups": snapshots})
        assert request.url.path == f"/v2/databases/{CLUSTER}"
        return httpx.Response(200, json={"database": {
            "status": "online", "engine": "mongodb", "private_connection": {"host": hostname}
        }})

    def create_client(**options):
        return client_type(transport=httpx.MockTransport(response), **options)

    monkeypatch.setattr(backup.httpx, "Client", create_client)
    return calls


def snapshot(now, age_hours, size=1.2):
    return {"created_at": (now - timedelta(hours=age_hours)).isoformat(), "size_gigabytes": size}


def test_only_recent_completed_backup_after_import_passes(monkeypatch, check_environment):
    now = check_environment
    mock_provider(monkeypatch, [snapshot(now, 9), snapshot(now, -1), snapshot(now, 1, 0), snapshot(now, 4)])

    payload, score = resolve_backup_check({"enabled": False})

    assert payload["status"] == "digitalocean_managed"
    assert payload["digitalocean"]["snapshot_created_at"] == snapshot(now, 4)["created_at"]
    assert score == 1.0


def test_fresh_snapshot_before_import_fails_readiness(monkeypatch, check_environment):
    mock_provider(monkeypatch, [snapshot(check_environment, 7, 0.00024)])

    payload, score = resolve_backup_check({"enabled": True})

    assert payload["status"] == "digitalocean_backup_unverified"
    assert payload["digitalocean"]["reason"] == "backup_predates_import"
    assert score == 0.0


@pytest.mark.parametrize(
    ("hostname", "http_status", "reason"),
    [("other.mongo.ondigitalocean.com", 200, "cluster_mismatch"), (HOST, 403, "provider_http_403")],
)
def test_wrong_cluster_or_rejected_token_fails(monkeypatch, check_environment, hostname, http_status, reason):
    calls = mock_provider(monkeypatch, [snapshot(check_environment, 4)], hostname=hostname, backup_status=http_status)
    check = backup.verify_digitalocean_backup(URI)
    assert check["verified"] is False
    assert check["reason"] == reason
    assert len(calls) == (2 if hostname == HOST else 1)
    assert TOKEN not in repr(check)


def test_cache_rechecks_import_and_manual_refresh(monkeypatch, check_environment):
    now = check_environment
    snapshots = [snapshot(now, 4)]
    calls = mock_provider(monkeypatch, snapshots)
    assert backup.verify_digitalocean_backup(URI)["verified"]
    monkeypatch.setenv("DIGITALOCEAN_BACKUP_DATA_IMPORTED_AT", (now - timedelta(hours=3)).isoformat())

    assert backup.verify_digitalocean_backup(URI)["reason"] == "backup_predates_import"
    assert len(calls) == 2
    snapshots.append(snapshot(now, 2))
    assert backup.verify_digitalocean_backup(URI, refresh=True)["verified"]
    assert len(calls) == 4


def test_old_snapshot_is_stale(monkeypatch, check_environment):
    now = check_environment
    monkeypatch.setenv("DIGITALOCEAN_BACKUP_DATA_IMPORTED_AT", (now - timedelta(days=2)).isoformat())
    mock_provider(monkeypatch, [snapshot(now, 27)])
    assert backup.verify_digitalocean_backup(URI)["reason"] == "stale_backup"
