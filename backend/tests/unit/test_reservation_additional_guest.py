from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.mark.parametrize("prefix", ["/api/pms/reservations", "/api/pms"])
def test_front_desk_can_checkout_a_linked_guest(monkeypatch, prefix):
    from core import kbs_auto_enqueue
    from models.schemas import UserRole
    from routers import reservation_detail

    bookings = SimpleNamespace(
        find_one=AsyncMock(return_value={"guest_id": "primary-guest", "status": "checked_in"}),
    )
    links = SimpleNamespace(find_one=AsyncMock(return_value={"id": "link-1"}), update_one=AsyncMock())
    enqueue = AsyncMock()
    monkeypatch.setattr(reservation_detail, "db", SimpleNamespace(bookings=bookings, booking_guests=links))
    monkeypatch.setattr(kbs_auto_enqueue, "auto_enqueue_kbs", enqueue)

    app = FastAPI()
    app.include_router(reservation_detail.router)
    app.dependency_overrides[reservation_detail.get_current_user] = lambda: SimpleNamespace(
        tenant_id="tenant-1", role=UserRole.FRONT_DESK,
    )

    with TestClient(app) as client:
        response = client.post(f"{prefix}/booking-1/guests/companion-guest/checkout")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ok"
    links.update_one.assert_awaited_once_with(
        {"tenant_id": "tenant-1", "booking_id": "booking-1", "guest_id": "companion-guest"},
        {"$set": {"checkout_date": response.json()["checkout_date"]}},
    )
    enqueue.assert_awaited_once_with(
        "tenant-1", "booking-1", action="checkout", actor="user:manual_guest_checkout",
        target_guest_id="companion-guest",
    )


@pytest.mark.asyncio
async def test_additional_guest_reuses_canonical_identity_and_links_once(monkeypatch):
    from routers import reservation_detail

    bookings = SimpleNamespace(
        find_one=AsyncMock(
            return_value={
                "id": "booking-1",
                "tenant_id": "tenant-1",
                "guest_id": "primary-guest",
                "status": "checked_in",
                "check_out": "2026-08-31T12:00:00",
            }
        )
    )
    guests = SimpleNamespace(insert_one=AsyncMock())
    booking_guests = SimpleNamespace(
        find_one=AsyncMock(return_value=None),
        insert_one=AsyncMock(),
    )
    monkeypatch.setattr(
        reservation_detail,
        "db",
        SimpleNamespace(bookings=bookings, guests=guests, booking_guests=booking_guests),
    )
    monkeypatch.setattr(reservation_detail, "_enforce_perm", lambda *_args: None)
    monkeypatch.setattr(reservation_detail, "_ensure_hotel_context", lambda *_args: None)
    monkeypatch.setattr(reservation_detail, "ensure_reservation_mutable", AsyncMock())
    monkeypatch.setattr(
        reservation_detail,
        "find_existing_guest_by_identity",
        AsyncMock(return_value={"id": "existing-guest", "id_number": "12345678901"}),
    )

    result = await reservation_detail.add_reservation_guest(
        "booking-1",
        reservation_detail.ReservationGuestCreate(
            name="  Ayşe Yılmaz  ",
            id_number="12345678901",
            nationality="TR",
        ),
        current_user=SimpleNamespace(tenant_id="tenant-1", role="admin", id="user-1", name="Resepsiyon"),
        _perm=None,
    )

    assert result == {
        "status": "ok",
        "guest_id": "existing-guest",
        "created": False,
        "linked": True,
        "already_linked": False,
    }
    guests.insert_one.assert_not_awaited()
    booking_guests.insert_one.assert_awaited_once()


@pytest.mark.asyncio
async def test_additional_guest_link_is_idempotent(monkeypatch):
    from routers import reservation_detail

    monkeypatch.setattr(
        reservation_detail,
        "db",
        SimpleNamespace(
            bookings=SimpleNamespace(
                find_one=AsyncMock(
                    return_value={
                        "id": "booking-1",
                        "guest_id": "primary-guest",
                        "status": "checked_in",
                        "check_out": "2026-08-31T12:00:00",
                    }
                )
            ),
            guests=SimpleNamespace(insert_one=AsyncMock()),
            booking_guests=SimpleNamespace(
                find_one=AsyncMock(return_value={"id": "link-1"}),
                insert_one=AsyncMock(),
            ),
        ),
    )
    monkeypatch.setattr(reservation_detail, "_enforce_perm", lambda *_args: None)
    monkeypatch.setattr(reservation_detail, "_ensure_hotel_context", lambda *_args: None)
    monkeypatch.setattr(reservation_detail, "ensure_reservation_mutable", AsyncMock())
    monkeypatch.setattr(
        reservation_detail,
        "find_existing_guest_by_identity",
        AsyncMock(return_value={"id": "existing-guest"}),
    )

    result = await reservation_detail.add_reservation_guest(
        "booking-1",
        reservation_detail.ReservationGuestCreate(name="Ayşe Yılmaz", id_number="12345678901", nationality="TR"),
        current_user=SimpleNamespace(tenant_id="tenant-1", role="admin", id="user-1", name="Resepsiyon"),
        _perm=None,
    )

    assert result["already_linked"] is True
    assert result["linked"] is False
    reservation_detail.db.booking_guests.insert_one.assert_not_awaited()
