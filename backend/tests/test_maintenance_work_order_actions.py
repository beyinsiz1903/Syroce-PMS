import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from domains.pms import maintenance_router as maintenance


def _client(monkeypatch, database):
    monkeypatch.setattr(maintenance, "db", database)
    # These tests exercise the board's write path, which needs a maintenance manager.
    monkeypatch.setattr(maintenance, "_can_manage_work_orders", lambda _user: True)
    app = FastAPI()
    app.include_router(maintenance.router)
    app.dependency_overrides[maintenance.get_current_user] = lambda: SimpleNamespace(
        tenant_id="demo", role="housekeeping", id="operator",
    )
    return TestClient(app)


def test_work_order_status_cannot_overwrite_a_newer_status(monkeypatch):
    updated = SimpleNamespace(matched_count=1, modified_count=1)
    conflict = SimpleNamespace(matched_count=0, modified_count=0)
    update_one = AsyncMock(side_effect=[updated, conflict])
    client = _client(monkeypatch, SimpleNamespace(maintenance_work_orders=SimpleNamespace(update_one=update_one)))

    assert client.patch("/api/maintenance/work-orders/room-fault", params={
        "status": "in_progress", "expected_status": "open",
    }).json() == {"updated": True, "room_released": False}
    assert client.patch("/api/maintenance/work-orders/room-fault", params={
        "status": "completed", "expected_status": "open",
    }).status_code == 409
    assert update_one.await_args_list[0].args[0] == {"tenant_id": "demo", "id": "room-fault", "status": "open"}


def test_work_order_media_validates_files_and_scopes_reads_to_the_order(monkeypatch):
    files = SimpleNamespace(insert_one=AsyncMock(), find_one=AsyncMock())
    orders = SimpleNamespace(find_one=AsyncMock(return_value={"_id": "room-fault"}))
    client = _client(monkeypatch, SimpleNamespace(maintenance_work_orders=orders, maintenance_work_order_media=files))

    image = io.BytesIO()
    Image.new("RGB", (10, 10), "blue").save(image, format="PNG")
    endpoint = "/api/maintenance/work-orders/room-fault/media"
    response = client.post(endpoint, files={"file": ("photo.png", image.getvalue(), "image/png")},
                           data={"media_type": "photo", "photo_type": "before"})

    assert response.status_code == 201
    item = response.json()
    assert item["metadata"] == {"photo_type": "before"}
    stored = files.insert_one.await_args.args[0]
    assert stored["tenant_id"] == "demo" and stored["entity_id"] == "room-fault"
    assert stored["content"] == image.getvalue()
    assert "content" not in item

    files.find_one.return_value = stored
    response = client.get(f"{endpoint}/{item['id']}")
    assert response.content == image.getvalue()
    assert response.headers["content-type"] == "image/png"
    assert files.find_one.await_args.args[0] == {"tenant_id": "demo", "entity_id": "room-fault", "id": item["id"]}

    files.find_one.return_value = None
    assert client.get(f"/api/maintenance/work-orders/another/media/{item['id']}").status_code == 404
    assert files.find_one.await_args.args[0]["entity_id"] == "another"
    assert client.post(endpoint, files={"file": ("wrong.png", b"invalid", "image/png")}).status_code == 400
    assert files.insert_one.await_count == 1

    files.find = Mock(return_value=Mock(sort=Mock(return_value=SimpleNamespace(to_list=AsyncMock(return_value=[item])))))
    legacy = Mock(return_value=Mock(sort=Mock(return_value=SimpleNamespace(to_list=AsyncMock(return_value=[])))))
    maintenance.db.media_files = SimpleNamespace(find=legacy)
    assert client.get(endpoint).json() == {"items": [item]}
    assert "content" not in files.find.call_args.args[1]
    assert legacy.call_args.args[0] == {"tenant_id": "demo", "entity_id": "room-fault", "module": "maintenance"}
