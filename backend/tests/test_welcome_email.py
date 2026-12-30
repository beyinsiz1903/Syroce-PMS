"""The welcome e-mail may only claim "sent" after a real send."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from modules.messaging import welcome_email as module


class Collection:
    def __init__(self, doc=None):
        self.doc, self.inserted, self.queries = doc, [], []

    async def find_one(self, query, *_):
        self.queries.append(query)
        return dict(self.doc) if self.doc else None

    async def insert_one(self, doc):
        self.inserted.append(doc)


def make_db(**overrides):
    docs = {
        "bookings": {"id": "abcdef1234", "guest_id": "g1", "status": "confirmed", "check_in": "2027-01-05", "check_out": "2027-01-07"},
        "guests": {"id": "g1", "name": "Ada <b>L</b>", "email": "ada@example.com"},
        "tenants": {"property_name": "Deniz Otel", "phone": "0242 000 00 00"},
        "messaging_provider_configs": {"provider_type": "smtp_email", "enabled": True},
        "pre_arrival_communications": None,
        **overrides,
    }
    return SimpleNamespace(**{name: Collection(doc) for name, doc in docs.items()})


def send(db):
    return asyncio.run(module.send_welcome_email(db, "t1", "abcdef1234", "u1"))


@pytest.fixture
def outbox(monkeypatch):
    calls, result = [], {"success": True, "delivery_id": "d1"}

    async def fake(self, tenant_id, channel, recipient, **kwargs):
        calls.append({"tenant_id": tenant_id, "channel": channel, "recipient": recipient, **kwargs})
        return result

    monkeypatch.setattr(module.MessagingService, "send_message", fake)
    return SimpleNamespace(calls=calls, result=result)


def test_sends_with_the_hotels_own_details_and_records_it(outbox):
    db = make_db()
    assert send(db)["success"] is True
    (call,) = outbox.calls
    assert (call["tenant_id"], call["channel"], call["recipient"]) == ("t1", "email", "ada@example.com")
    assert "Deniz Otel" in call["subject"]
    assert "05.01.2027" in call["body"] and "ABCDEF12" in call["body"]
    assert "<b>L</b>" not in call["body"]
    assert "Syroce" not in call["body"] and "€" not in call["body"]
    assert db.pre_arrival_communications.inserted[0]["delivery_id"] == "d1"
    assert all(q["tenant_id"] == "t1" for q in db.guests.queries + db.bookings.queries)


@pytest.mark.parametrize(("overrides", "status"), [
    ({"messaging_provider_configs": None}, 409),
    ({"messaging_provider_configs": {"is_sandbox": True}}, 409),
    ({"messaging_provider_configs": {"mode": "test"}}, 409),
    ({"guests": {"id": "g1", "name": "Ada", "email": ""}}, 400),
    ({"guests": None}, 404),
    ({"bookings": None}, 404),
    ({"bookings": {"id": "abcdef1234", "guest_id": "g1", "status": "cancelled"}}, 409),
])
def test_never_sends_or_records_when_it_cannot(outbox, overrides, status):
    db = make_db(**overrides)
    with pytest.raises(HTTPException) as error:
        send(db)
    assert error.value.status_code == status
    assert not outbox.calls and not db.pre_arrival_communications.inserted


@pytest.mark.parametrize(("result", "status"), [
    ({"success": False, "error": "auth"}, 502),
    ({"success": False, "outcome_unknown": True}, 502),
    ({"success": False, "error": "Recipient opted out"}, 409),
])
def test_a_failed_send_is_reported_and_not_recorded(outbox, result, status):
    outbox.result.clear()
    outbox.result.update(result)
    db = make_db()
    with pytest.raises(HTTPException) as error:
        send(db)
    assert error.value.status_code == status
    assert not db.pre_arrival_communications.inserted
