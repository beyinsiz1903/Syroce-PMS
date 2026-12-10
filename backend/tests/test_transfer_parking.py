"""Targeted tests for the Transfer & Parking resource → folio flow.

Pinned contract (Kademe 1, Modül 2):
  * Slot-lock: a resource cannot be double-booked for an overlapping slot. The
    second overlapping booking is rejected (409) and claims nothing.
  * Folio: booking a resource on an OPEN guest folio posts one idempotent
    charge (dedup source_transport_booking_id, line_no); balance via ledger
    recalc (never $inc).
  * Server computes totals (price * days / per-trip); client total never trusted.
  * Fail-closed: no active booking / no open guest folio -> charge NOT posted,
    routed to a visible transport_late_charges record; resource still reserved.
  * Idempotency-key replay returns the prior booking, no re-charge.
  * Cancellation releases slot locks so the slot can be re-booked.
  * RBAC: bookings restricted to staff roles; catalog to admin tier.

Mirrors tests/test_minibar_consume.py's in-memory fake-DB approach.
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from domains.pms import transfer_parking_router as tr


def _match(doc: dict, flt: dict) -> bool:
    for k, v in flt.items():
        if isinstance(v, dict) and "$in" in v:
            if doc.get(k) not in v["$in"]:
                return False
        elif isinstance(v, dict) and "$ne" in v:
            if doc.get(k) == v["$ne"]:
                return False
        elif doc.get(k) != v:
            return False
    return True


class _Cursor:
    def __init__(self, docs):
        self._docs = docs

    def sort(self, *a, **k):
        return self

    async def to_list(self, n=None):
        out = [{kk: vv for kk, vv in d.items() if kk != "_id"} for d in self._docs]
        return out[:n] if n else out


class _Coll:
    def __init__(self, unique_keys=None):
        self.docs: list[dict] = []
        self.insert_calls = 0
        self.unique_keys = unique_keys

    def find(self, flt=None, proj=None, **kwargs):
        flt = flt or {}
        return _Cursor([d for d in self.docs if _match(d, flt)])

    async def find_one(self, flt, proj=None, sort=None, **kwargs):
        matches = [d for d in self.docs if _match(d, flt)]
        if not matches:
            return None
        return {kk: vv for kk, vv in matches[0].items() if kk != "_id"}

    async def insert_one(self, doc, **kwargs):
        if self.unique_keys:
            for d in self.docs:
                if all(d.get(k) == doc.get(k) for k in self.unique_keys):
                    raise DuplicateKeyError("duplicate compound key")
        self.insert_calls += 1
        self.docs.append(dict(doc))
        return SimpleNamespace(inserted_id=doc.get("id", "x"))

    async def update_one(self, flt, update, upsert=False, **kwargs):
        for d in self.docs:
            if _match(d, flt):
                if "$set" in update:
                    d.update(update["$set"])
                return SimpleNamespace(matched_count=1, modified_count=1)
        if upsert:
            newdoc = {k: v for k, v in flt.items() if not isinstance(v, dict)}
            newdoc.update(update.get("$set", {}))
            newdoc.update(update.get("$setOnInsert", {}))
            self.docs.append(newdoc)
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id="x")
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def delete_one(self, flt):
        for i, d in enumerate(self.docs):
            if _match(d, flt):
                self.docs.pop(i)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)


class _FakeDB:
    def __init__(self):
        self.client = object()
        self.tenant_settings = _Coll()
        self.night_audit_runs = _Coll()
        self.tenant_settings.docs.append({"tenant_id": TENANT, "business_date": "2026-07-01"})
        self.transport_resources = _Coll()
        self.transport_bookings = _Coll()
        self.transport_payments = _Coll()
        self.transport_slot_locks = _Coll(
            unique_keys=("tenant_id", "resource_id", "slot_key")
        )
        self.transport_late_charges = _Coll()
        self.folio_routing = _Coll()
        self.folios = _Coll()
        self.folio_charges = _Coll(
            unique_keys=("tenant_id", "source_transport_booking_id", "line_no")
        )
        self.bookings = _Coll()
        self.rooms = _Coll()
        self.parking_valet_tickets = _Coll()
        self.parking_lpr_events = _Coll()

    def __getitem__(self, name):
        return getattr(self, name)


TENANT = "tenant-A"


def _user(role="front_desk", *, super_admin=False, tenant=TENANT):
    return SimpleNamespace(
        id="u1", user_id="u1", tenant_id=tenant, role=role,
        is_super_admin=super_admin, name="Staff", email="s@example.com",
    )


@pytest.fixture(autouse=True)
def _patch(monkeypatch):
    fake = _FakeDB()
    monkeypatch.setattr(tr, "db", fake)

    async def _noop_index():
        return None

    monkeypatch.setattr(tr, "_ensure_slot_lock_index", _noop_index)
    monkeypatch.setattr(tr, "_ensure_charge_index", _noop_index)

    async def _balance(db, tenant_id, folio_id):
        return 0.0

    monkeypatch.setattr(tr, "_recalc_folio_balance", _balance)

    async def _mock_get_limit(*args, **kwargs):
        return 100
    monkeypatch.setattr(tr, "get_tenant_limit", _mock_get_limit)

    async def _mock_reserve_quota(*args, **kwargs):
        pass
    monkeypatch.setattr(tr, "reserve_quota", _mock_reserve_quota)
    monkeypatch.setattr(tr, "release_quota", _mock_reserve_quota)

    # These are orchestration unit tests. The actual transaction rollback,
    # source deduplication and sealed audit are exercised without doubles in
    # test_department_live_folio_acceptance.py's explicit LOCAL replica set.
    from core import department_folio
    async def no_transaction(*, callback, **kwargs):
        return await callback(None)
    async def snapshots(db, tenant_id, folios, **kwargs):
        return {f["id"]: {"balance_by_currency": {"TRY": sum(
            c["total"] for c in fake.folio_charges.docs if c["folio_id"] == f["id"] and not c.get("voided"))}}
            for f in folios}
    monkeypatch.setattr(department_folio, "with_resource_locks", no_transaction)
    monkeypatch.setattr(department_folio, "folio_snapshots", snapshots)
    monkeypatch.setattr(department_folio, "refresh_booking_payment_state", AsyncMock())
    monkeypatch.setattr(department_folio, "append_audit_log", AsyncMock())

    return fake


def _seed_room(fake, room_id="R1", number="101"):
    fake.rooms.docs.append({"id": room_id, "tenant_id": TENANT, "room_number": number})


def _seed_booking(fake, room_id="R1", booking_id="B1", status="checked_in"):
    fake.bookings.docs.append({
        "id": booking_id, "tenant_id": TENANT, "room_id": room_id,
        "status": status, "guest_id": "G1",
        "currency": "TRY",
    })


def _seed_open_folio(fake, booking_id="B1", folio_id="F1"):
    fake.folios.docs.append({
        "id": folio_id, "tenant_id": TENANT, "booking_id": booking_id,
        "folio_type": "guest", "status": "open", "guest_id": "G1",
        "currency": "TRY",
    })


def _seed_resource(fake, rid, name, kind, price):
    fake.transport_resources.docs.append({
        "id": rid, "tenant_id": TENANT, "name": name, "kind": kind,
        "price": price, "capacity": 1, "active": True,
    })


async def _create_booking(payload, user):
    return await tr.create_booking(payload=payload, current_user=user)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
async def test_parking_booking_charges_open_folio_server_total(_patch):
    _seed_room(_patch)
    _seed_booking(_patch)
    _seed_open_folio(_patch)
    _seed_resource(_patch, "P1", "Otopark A", "parking_spot", 50.0)

    res = await _create_booking(
        tr.BookingIn(resource_id="P1", room_number="101", start_date="2026-07-01", num_days=3, vat_rate=20),
        _user("front_desk"),
    )
    # 50 * 3 days = 150
    assert res["booking"]["total"] == 150.0
    assert res["folio_charge"]["charged"] is True
    assert _patch.folio_charges.insert_calls == 1
    c = _patch.folio_charges.docs[0]
    assert c["charge_category"] == "parking"
    assert c["total"] == 150 and c["amount"] == 125 and c["vat_amount"] == 25 and c["tax_amount"] == 0
    assert c["total"] == 150.0
    assert c["line_no"] == 0
    # 3 day slots locked.
    assert len(_patch.transport_slot_locks.docs) == 3


async def test_transfer_booking_single_slot_charge(_patch):
    _seed_room(_patch)
    _seed_booking(_patch)
    _seed_open_folio(_patch)
    _seed_resource(_patch, "V1", "VIP Araç", "transfer_vehicle", 200.0)

    res = await _create_booking(
        tr.BookingIn(vat_rate=20, resource_id="V1", room_number="101",
                     pickup_at=datetime(2026, 7, 1, 14, 30)),
        _user("concierge"),
    )
    assert res["booking"]["total"] == 200.0
    assert res["folio_charge"]["charged"] is True
    assert _patch.folio_charges.docs[0]["charge_category"] == "transfer"
    assert len(_patch.transport_slot_locks.docs) == 1


async def test_double_booking_overlap_rejected(_patch):
    _seed_room(_patch)
    _seed_booking(_patch)
    _seed_open_folio(_patch)
    _seed_resource(_patch, "P1", "Otopark A", "parking_spot", 50.0)

    await _create_booking(
        tr.BookingIn(vat_rate=20, resource_id="P1", room_number="101", start_date="2026-07-01", num_days=2),
        _user("front_desk"),
    )
    # Overlapping second booking (2026-07-02 collides) -> 409, nothing claimed.
    with pytest.raises(HTTPException) as exc:
        await _create_booking(
            tr.BookingIn(vat_rate=20, resource_id="P1", room_number="101", start_date="2026-07-02", num_days=2),
            _user("front_desk"),
        )
    assert exc.value.status_code == 409
    # Only the first booking's 2 locks remain (no orphan from rolled-back claim).
    assert len(_patch.transport_slot_locks.docs) == 2


async def test_non_overlapping_same_resource_ok(_patch):
    _seed_room(_patch)
    _seed_booking(_patch)
    _seed_open_folio(_patch)
    _seed_resource(_patch, "P1", "Otopark A", "parking_spot", 50.0)

    await _create_booking(
        tr.BookingIn(vat_rate=20, resource_id="P1", room_number="101", start_date="2026-07-01", num_days=1),
        _user("front_desk"),
    )
    res2 = await _create_booking(
        tr.BookingIn(vat_rate=20, resource_id="P1", room_number="101", start_date="2026-07-02", num_days=1),
        _user("front_desk"),
    )
    assert res2["folio_charge"]["charged"] is True
    assert len(_patch.transport_slot_locks.docs) == 2


async def test_no_open_folio_routes_to_late_charge(_patch):
    _seed_room(_patch)
    _seed_booking(_patch)
    _patch.folios.docs.append({
        "id": "F1", "tenant_id": TENANT, "booking_id": "B1",
        "folio_type": "guest", "status": "closed", "guest_id": "G1",
    })
    _seed_resource(_patch, "P1", "Otopark A", "parking_spot", 50.0)

    res = await _create_booking(
        tr.BookingIn(vat_rate=20, resource_id="P1", room_number="101", start_date="2026-07-01", num_days=2),
        _user("front_desk"),
    )
    assert res["folio_charge"]["charged"] is False
    assert res["folio_charge"]["reason"] == "no_active_booking_or_folio"
    assert _patch.folio_charges.insert_calls == 0
    lc = _patch.transport_late_charges.docs
    assert len(lc) == 1
    assert lc[0]["status"] == "pending_review"
    assert lc[0]["total"] == 100.0
    # Resource still reserved.
    assert len(_patch.transport_slot_locks.docs) == 2


async def test_no_active_booking_fails_closed(_patch):
    _seed_room(_patch)
    # No PMS booking -> no active guest.
    _seed_resource(_patch, "P1", "Otopark A", "parking_spot", 50.0)
    res = await _create_booking(
        tr.BookingIn(vat_rate=20, resource_id="P1", room_number="101", start_date="2026-07-01", num_days=1),
        _user("front_desk"),
    )
    assert res["folio_charge"]["charged"] is False
    assert res["folio_charge"]["reason"] == "no_active_booking_or_folio"
    assert _patch.folio_charges.insert_calls == 0
    assert len(_patch.transport_late_charges.docs) == 1
    late_charge = _patch.transport_late_charges.docs[0]
    assert late_charge["status"] == "pending_review"
    assert late_charge["booking_id"] is None
    assert late_charge["room_number"] == "101"
    assert late_charge["total"] == 50.0


async def test_idempotency_key_returns_prior_no_recharge(_patch):
    _seed_room(_patch)
    _seed_booking(_patch)
    _seed_open_folio(_patch)
    _seed_resource(_patch, "V1", "VIP Araç", "transfer_vehicle", 200.0)

    payload = tr.BookingIn(vat_rate=20,
        resource_id="V1", room_number="101",
        pickup_at=datetime(2026, 7, 1, 9, 0), idempotency_key="K1",
    )
    r1 = await _create_booking(payload, _user("front_desk"))
    r2 = await _create_booking(payload, _user("front_desk"))

    assert r2.get("idempotent") is True
    assert r1["booking"]["id"] == r2["booking"]["id"]
    # No second charge / no second lock.
    assert _patch.folio_charges.insert_calls == 1
    assert len(_patch.transport_slot_locks.docs) == 1


async def test_cancel_releases_slot_locks(_patch):
    _seed_room(_patch)
    _seed_booking(_patch)
    _seed_open_folio(_patch)
    _seed_resource(_patch, "P1", "Otopark A", "parking_spot", 50.0)

    res = await _create_booking(
        tr.BookingIn(vat_rate=20, resource_id="P1", room_number="101", start_date="2026-07-01", num_days=2),
        _user("front_desk"),
    )
    assert len(_patch.transport_slot_locks.docs) == 2

    out = await tr.cancel_booking(
        transport_booking_id=res["booking"]["id"], current_user=_user("front_desk")
    )
    assert out["status"] == "cancelled"
    assert out["folio_charge_voided"] is True
    assert len(_patch.transport_slot_locks.docs) == 0
    assert _patch.folio_charges.docs[0]["voided"] is True

    # Slot now re-bookable.
    res2 = await _create_booking(
        tr.BookingIn(vat_rate=20, resource_id="P1", room_number="101", start_date="2026-07-01", num_days=1),
        _user("front_desk"),
    )
    assert res2["folio_charge"]["charged"] is True


async def test_booking_rbac_denies_guest(_patch):
    _seed_resource(_patch, "P1", "Otopark A", "parking_spot", 50.0)
    with pytest.raises(HTTPException) as exc:
        await _create_booking(
            tr.BookingIn(vat_rate=20, resource_id="P1", room_number="101", start_date="2026-07-01", num_days=1),
            _user("guest"),
        )
    assert exc.value.status_code == 403


async def test_missing_schedule_rejected(_patch):
    _seed_resource(_patch, "P1", "Otopark A", "parking_spot", 50.0)
    # parking without start_date/num_days -> 400
    with pytest.raises(HTTPException) as exc:
        await _create_booking(
            tr.BookingIn(vat_rate=20, resource_id="P1", room_number="101"), _user("front_desk")
        )
    assert exc.value.status_code == 400


# ── Catalog RBAC ──
async def test_catalog_create_denies_front_desk(_patch):
    dummy_req = SimpleNamespace(headers={})
    with pytest.raises(HTTPException) as exc:
        await tr.create_resource(
            request=dummy_req,
            payload=tr.ResourceIn(name="Otopark A", kind="parking_spot", price=50.0),
            current_user=_user("front_desk"),
        )
    assert exc.value.status_code == 403


async def test_catalog_create_allows_admin(_patch):
    dummy_req = SimpleNamespace(headers={})
    out = await tr.create_resource(
        request=dummy_req,
        payload=tr.ResourceIn(name="Otopark A", kind="parking_spot", price=50.0),
        current_user=_user("admin"),
    )
    assert out["resource"]["kind"] == "parking_spot"
    assert out["resource"]["tenant_id"] == TENANT


async def test_catalog_invalid_kind_rejected(_patch):
    dummy_req = SimpleNamespace(headers={})
    with pytest.raises(HTTPException) as exc:
        await tr.create_resource(
            request=dummy_req,
            payload=tr.ResourceIn(name="X", kind="spaceship", price=10.0),
            current_user=_user("admin"),
        )
    assert exc.value.status_code == 422


async def test_valet_lifecycle_and_duplicate_plate_guard(_patch):
    first = await tr.create_valet_ticket(
        tr.ValetTicketIn(plate="34 abc 123", guest_name="Test", room_number="101"),
        current_user=_user("concierge"),
    )
    assert first["ticket"]["plate"] == "34ABC123"
    assert first["ticket"]["status"] == "waiting"

    with pytest.raises(HTTPException) as exc:
        await tr.create_valet_ticket(
            tr.ValetTicketIn(plate="34ABC123"), current_user=_user("front_desk")
        )
    assert exc.value.status_code == 409

    with pytest.raises(HTTPException) as invalid_transition:
        await tr.update_valet_ticket(
            first["ticket"]["id"], tr.ValetStatusIn(status="delivered"), current_user=_user("concierge")
        )
    assert invalid_transition.value.status_code == 409

    updated = await tr.update_valet_ticket(
        first["ticket"]["id"], tr.ValetStatusIn(status="parked", parking_spot="A-1"),
        current_user=_user("concierge"),
    )
    assert updated["ticket"]["status"] == "parked"
    assert updated["ticket"]["parking_spot"] == "A-1"
    for status in ("requested", "delivered"):
        updated = await tr.update_valet_ticket(
            first["ticket"]["id"], tr.ValetStatusIn(status=status), current_user=_user("concierge"),
        )
        assert updated["ticket"]["status"] == status
    delivered_at = updated["ticket"]["delivered_at"]
    replay = await tr.update_valet_ticket(
        first["ticket"]["id"], tr.ValetStatusIn(status="delivered"), current_user=_user("concierge"),
    )
    assert replay["ticket"]["delivered_at"] == delivered_at



async def test_lpr_event_normalises_plate(_patch):
    result = await tr.create_lpr_event(
        tr.LPREventIn(plate="34 xyz 99", direction="in", confidence=0.97, camera="Kapı 1"),
        current_user=_user("front_desk"),
    )
    assert result["event"]["plate"] == "34XYZ99"
    assert result["event"]["direction"] == "in"


async def test_parking_analytics_summarises_operations(_patch):
    _seed_resource(_patch, "P1", "A1", "parking_spot", 50)
    _patch.transport_bookings.docs.extend([
        {"tenant_id": TENANT, "status": "reserved", "total": 150, "folio_charged": True},
        {"tenant_id": TENANT, "status": "cancelled", "total": 50, "folio_charged": False},
    ])
    _patch.parking_valet_tickets.docs.append({"tenant_id": TENANT, "status": "parked"})
    _patch.parking_lpr_events.docs.extend([
        {"tenant_id": TENANT, "direction": "in"}, {"tenant_id": TENANT, "direction": "out"},
    ])

    result = await tr.parking_analytics(current_user=_user("admin"))
    assert result["resources"]["parking_spots"] == 1
    assert result["bookings"] == {
        "total": 2, "active": 1, "cancelled": 1, "folio_charged": 1, "revenue": 150.0,
        "revenue_by_currency": {"TRY": 150.0}, "currency": "TRY",
    }
    assert result["valet"]["active"] == 1
    assert result["lpr"] == {"events": 2, "entries": 1, "exits": 1}


async def test_missing_service_vat_rejects_guest_booking_before_sources_or_locks(_patch):
    _seed_room(_patch)
    _seed_booking(_patch)
    _seed_open_folio(_patch)
    _seed_resource(_patch, "P1", "Otopark A", "parking_spot", 50.0)
    before = len(_patch.transport_bookings.docs)
    with pytest.raises(HTTPException) as error:
        await _create_booking(tr.BookingIn(resource_id="P1", room_number="101", start_date="2026-07-01", num_days=1), _user("front_desk"))
    assert error.value.status_code == 422 and "KDV" in error.value.detail
    assert len(_patch.transport_bookings.docs) == before
    assert not _patch.transport_slot_locks.docs


async def test_existing_legacy_booking_replay_does_not_infer_or_rewrite_tax(_patch):
    prior = {"id": tr._stable_booking_id(TENANT, "legacy-no-tax"), "tenant_id": TENANT, "total": 50}
    _patch.transport_bookings.docs.append(dict(prior))
    response = await _create_booking(tr.BookingIn(resource_id="P1", room_number="101", start_date="2026-07-01", idempotency_key="legacy-no-tax"), _user("front_desk"))
    assert response["idempotent"] is True
    assert response["booking"] == prior
    assert "vat_rate" not in _patch.transport_bookings.docs[0]
    assert not _patch.transport_slot_locks.docs
