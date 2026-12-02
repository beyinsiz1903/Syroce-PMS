"""Room board must reconcile to physical inventory, never virtual folio rooms."""
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from routers import housekeeping


async def board(monkeypatch, rows):
    cursor = SimpleNamespace(to_list=AsyncMock(return_value=rows))
    rooms = SimpleNamespace(find=Mock(return_value=cursor))
    monkeypatch.setattr(housekeeping, "db", SimpleNamespace(rooms=rooms))
    result = await inspect.unwrap(housekeeping.get_room_status_board)(current_user=SimpleNamespace(tenant_id="inventory-tenant"))
    rooms.find.assert_called_once_with({"tenant_id": "inventory-tenant"}, {"_id": 0})
    cursor.to_list.assert_awaited_once_with(None)
    return result


@pytest.mark.asyncio
async def test_room_board_excludes_virtual_and_inactive_rooms(monkeypatch):
    rows = [
        {"id": "a", "status": "available", "is_active": True},
        {"id": "b", "status": "occupied"},
        {"id": "c", "status": "dirty", "is_virtual": False},
        {"id": "paymaster", "status": "available", "is_virtual": True},
        {"id": "closed", "status": "dirty", "is_active": False},
    ]
    result = await board(monkeypatch, rows)
    assert [r["id"] for r in result["rooms"]] == ["a", "b", "c"]
    assert result["inventory_basis"] == "active_physical_rooms"
    assert result["total_rooms"] == sum(result["status_counts"].values()) == 3


@pytest.mark.asyncio
async def test_unknown_room_status_remains_visible_not_a_server_error(monkeypatch):
    result = await board(monkeypatch, [
        {"id": "missing"}, {"id": "blank", "status": " "},
        {"id": "other", "status": "out_of_service"}, {"id": "casing", "status": " OCCUPIED "},
    ])
    assert result["status_counts"]["unknown"] == 2
    assert result["status_counts"]["out_of_service"] == 1
    assert result["status_counts"]["occupied"] == 1
    assert result["total_rooms"] == sum(result["status_counts"].values()) == 4


@pytest.mark.asyncio
async def test_large_room_inventory_is_not_silently_truncated(monkeypatch):
    result = await board(monkeypatch, [{"id": str(i), "status": "available"} for i in range(1003)])
    assert result["total_rooms"] == result["status_counts"]["available"] == 1003


@pytest.mark.asyncio
async def test_empty_physical_inventory_is_a_real_zero(monkeypatch):
    result = await board(monkeypatch, [{"id": "virtual", "is_virtual": True, "status": "available"}])
    assert result["total_rooms"] == 0 and result["rooms"] == []
    assert sum(result["status_counts"].values()) == 0


@pytest.mark.asyncio
async def test_detailed_report_reconciles_with_board_and_uses_only_physical_room_details(monkeypatch):
    user = SimpleNamespace(tenant_id="inventory-tenant")
    rows = ([{"id": str(i), "room_number": str(i), "status": "dirty"} for i in range(27)]
            + [{"id": str(i), "room_number": str(i), "status": "occupied"} for i in range(27, 31)]
            + [{"id": "virtual-" + str(i), "status": "available", "is_virtual": True} for i in range(7)]
            + [{"id": "inactive", "status": "inspected", "is_active": False}])
    room_rows = SimpleNamespace(to_list=AsyncMock(return_value=rows))
    booking_rows = SimpleNamespace(to_list=AsyncMock(return_value=[
        {"room_id": "27", "guest_id": "house-guest", "dnd_status": True},
        {"room_id": "inactive", "guest_id": "offline-guest", "dnd_status": True},
    ]))
    room_find = Mock(return_value=room_rows)
    booking_find = Mock(return_value=booking_rows)
    guest_lookup = AsyncMock(return_value={"name": "QA Guest"})
    monkeypatch.setattr(housekeeping, "db", SimpleNamespace(
        rooms=SimpleNamespace(find=room_find), bookings=SimpleNamespace(find=booking_find),
        guests=SimpleNamespace(find_one=guest_lookup),
    ))

    inventory = await inspect.unwrap(housekeeping.get_room_status_board)(current_user=user)
    report = await inspect.unwrap(housekeeping.get_room_status_report)(current_user=user)
    assert report["summary"] == inventory["summary"] == {
        "total_rooms": 31, "occupied": 4, "vacant_clean": 0, "vacant_dirty": 27,
        "out_of_order": 0, "out_of_service": 0,
    }
    assert report["inventory_basis"] == inventory["inventory_basis"] == "active_physical_rooms"
    assert [entry["room"] for entry in report["dnd_rooms"]] == ["27"]
    guest_lookup.assert_awaited_once_with({"tenant_id": user.tenant_id, "id": "house-guest"}, {"_id": 0})
    criteria = booking_find.call_args.args[0]
    assert criteria["tenant_id"] == user.tenant_id
    assert set(criteria["room_id"]["$in"]) == {str(i) for i in range(31)}
    assert "in_house" in criteria["status"]["$in"]
    booking_rows.to_list.assert_awaited_once_with(None)


@pytest.mark.asyncio
async def test_summary_handles_inspected_rooms_and_both_out_of_service_labels(monkeypatch):
    statuses = ["available", " INSPECTED ", "out_of_service", "maintenance", " OUT_OF_ORDER "]
    result = await board(monkeypatch, [{"id": str(i), "status": status} for i, status in enumerate(statuses)])
    assert result["summary"] == {"total_rooms": 5, "occupied": 0, "vacant_clean": 2,
                                 "vacant_dirty": 0, "out_of_order": 1, "out_of_service": 2}
