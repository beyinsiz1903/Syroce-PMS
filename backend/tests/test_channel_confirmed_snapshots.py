from types import SimpleNamespace
from unittest.mock import AsyncMock

from channel_manager.application import inventory_sync_service as sync
from channel_manager.connectors.hotelrunner_v2.xml_parser import parse_response_status
from channel_manager.domain.models.connector_account import ConnectorProvider
from channel_manager.domain.models.sync import SyncDirection, SyncEvent, SyncJobStatus, SyncType


def test_channel_xml_requires_an_explicit_success_without_errors():
    assert parse_response_status("<OTA_HotelAvailNotifRS/>")["success"] is False
    assert parse_response_status("<OTA_HotelAvailNotifRS><Success/><Errors/></OTA_HotelAvailNotifRS>")["success"] is False
    assert parse_response_status(
        '<OTA_HotelAvailNotifRS xmlns="http://www.opentravel.org/OTA/2003/05"><Success/></OTA_HotelAvailNotifRS>',
    )["success"] is True


async def test_only_confirmed_channel_batches_update_snapshots(monkeypatch):
    repo = SimpleNamespace(
        update_sync_event=AsyncMock(), create_push_receipt=AsyncMock(),
        upsert_sync_snapshot=AsyncMock(),
    )
    service = sync.InventorySyncService(repo)
    monkeypatch.setattr(service, "_audit_event", AsyncMock())
    monkeypatch.setattr(sync.HotelRunnerAuth, "from_credentials", lambda _: None)
    sender = SimpleNamespace(
        push_availability=AsyncMock(side_effect=[
            {"success": True, "errors": []},
            {"success": False, "errors": ["rejected"]},
            {"success": True, "errors": []},
        ]),
        push_rates=AsyncMock(return_value={"success": True, "errors": []}),
        close=AsyncMock(),
    )
    monkeypatch.setattr(sync, "HotelRunnerClient", lambda **_: sender)
    connector = SimpleNamespace(
        tenant_id="tenant", id="connector", provider=ConnectorProvider.HOTELRUNNER, credentials={},
    )

    def event(room_code, change_type="availability_changed", **update):
        return SyncEvent(
            job_id="job", tenant_id="tenant", connector_id="connector",
            direction=SyncDirection.PUSH, status=SyncJobStatus.PENDING,
            sync_type=SyncType.RATES if change_type == "rate_changed" else SyncType.INVENTORY,
            request_payload={"updates": [{
                "room_type_id": room_code, "room_type_code": room_code, "date_start": "2026-12-16",
                "date_end": "2026-12-16", "change_type": change_type, "new_value": 5, **update,
            }]},
        )

    first, second = event("room-a"), event("room-b")
    assert await service._dispatch_events(connector, [first, second]) == (1, 1, 0)
    assert [args.args[0]["room_type_id"] for args in repo.upsert_sync_snapshot.await_args_list] == ["room-a"]
    assert repo.create_push_receipt.await_count == 1
    assert repo.update_sync_event.await_args.args[1]["status"] == "failed"

    await service._dispatch_single_event(connector, second)
    await service._dispatch_single_event(connector, event("room-b", "rate_changed", rate_plan_code="BAR", currency="EUR"))
    await service._dispatch_single_event(connector, event("room-b", "rate_changed", rate_plan_code="ADV", currency="EUR"))
    assert repo.create_push_receipt.await_count == 4
    rates = [
        next(key for key in doc.args[0] if key.startswith("confirmed_rates."))
        for doc in repo.upsert_sync_snapshot.await_args_list[-2:]
    ]
    assert rates[0] != rates[1]
