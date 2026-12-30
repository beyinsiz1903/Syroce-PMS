"""Auto-tier upgrade: mixed date formats must not fail and bonuses are paid once."""

from types import SimpleNamespace

import pytest

from channel_manager.domain.models.connector_account import ConnectorAccount, ConnectorStatus
from domains.ai.router import ops


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_args):
        return self

    def __aiter__(self):
        async def rows():
            for row in self.rows:
                yield dict(row)

        return rows()


class _Guests:
    def __init__(self, guest):
        self.guest = guest

    def find(self, _query):
        return _Cursor([self.guest])

    async def count_documents(self, _query):
        return 1

    async def update_one(self, query, update):
        assert query["tenant_id"] == "h1"
        if isinstance(update, dict):
            self.guest.update(update["$set"])
            return SimpleNamespace(modified_count=1)
        key = query["loyalty_ai_awards"]["$ne"]
        awards = self.guest.setdefault("loyalty_ai_awards", [])
        if key in awards:
            return SimpleNamespace(modified_count=0)
        awards.append(key)
        points = update[0]["$set"]["loyalty_points"]["$add"][1]
        self.guest["loyalty_points"] = (self.guest.get("loyalty_points") or 0) + points
        return SimpleNamespace(modified_count=1)


class _Alerts:
    async def insert_one(self, _doc):
        return None


def _run_db(monkeypatch, guest, bookings):
    guests = _Guests(guest)
    monkeypatch.setattr(ops, "db", SimpleNamespace(guests=guests, bookings=SimpleNamespace(find=lambda _q: _Cursor(bookings)), alerts=_Alerts()))
    return guests


@pytest.mark.asyncio
async def test_bonus_is_paid_once_and_mixed_dates_work(monkeypatch):
    guest = {"id": "g1", "name": "Deneme", "loyalty_points": None}
    bookings = [
        {"id": "b1", "channel": "booking_com", "status": "checked_out", "check_in": "2026-10-01", "check_out": "2026-10-03"},
        {"id": "b2", "channel": "direct", "status": "confirmed", "check_in": "2026-11-01T14:00:00+00:00", "check_out": "2026-11-03T11:00:00+00:00"},
    ]
    _run_db(monkeypatch, guest, bookings)
    user = SimpleNamespace(tenant_id="h1")

    first = await ops.auto_loyalty_tier_upgrade(current_user=user, _perm=None)
    second = await ops.auto_loyalty_tier_upgrade(current_user=user, _perm=None)

    assert first["summary"] == {"ota_conversions": 1, "tier_upgrades": 0, "frequency_bonuses": 1}
    assert second["upgrades_applied"] == 0
    assert guest["loyalty_points"] == 800


@pytest.mark.asyncio
async def test_cancelled_booking_earns_nothing(monkeypatch):
    guest = {"id": "g1", "name": "Deneme", "loyalty_points": 0}
    bookings = [
        {"id": "b1", "channel": "booking_com", "status": "checked_out", "check_in": "2026-10-01", "check_out": "2026-10-03"},
        {"id": "b2", "channel": "direct", "status": "cancelled", "check_in": "2026-11-01", "check_out": "2026-11-03"},
    ]
    _run_db(monkeypatch, guest, bookings)

    result = await ops.auto_loyalty_tier_upgrade(current_user=SimpleNamespace(tenant_id="h1"), _perm=None)

    assert result["upgrades_applied"] == 0
    assert guest["loyalty_points"] == 0


def test_old_inactive_connector_record_loads_as_disabled():
    connector = ConnectorAccount.from_doc({"tenant_id": "h1", "property_id": "p1", "provider": "exely", "status": "inactive"})
    assert connector.status == ConnectorStatus.DISABLED
