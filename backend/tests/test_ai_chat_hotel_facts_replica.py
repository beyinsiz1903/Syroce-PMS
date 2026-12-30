"""The assistant states only what the hotel itself recorded."""

from types import SimpleNamespace

import pytest

from domains.ai.hotel_facts import hotel_facts_prompt
from domains.ai.router import core_chat
from domains.guest.room_qr_guide import SETTINGS, settings_key
from tests.test_pos_final_consistency_replica import db as db

INVENTED = ("500 TL", "10kg", "07:00-10:00", "48 saat", "08:00-20:00", "14:00", "12:00")


async def _guide(db, tenant_id, property_id, **values):
    await db[SETTINGS].insert_one({**settings_key(tenant_id, property_id), **values})


@pytest.mark.asyncio
async def test_unrecorded_rules_are_not_invented(db):
    text = await hotel_facts_prompt(db, "new-hotel")
    assert "asla tahmin etme" in text and "Kayıtlı kahvaltı veya çıkış saati yok" in text
    assert not [value for value in INVENTED if value in text]


@pytest.mark.asyncio
async def test_each_hotel_gets_only_its_own_recorded_details(db):
    await _guide(db, "a", "a", breakfast={"tr": "07:30-10:30 Teras"}, checkout_time="11:00", wifi={"tr": "Sifre: gizli123"})
    await _guide(db, "b", "b", breakfast={"en": "Served 08:00-11:00"})
    first, second = await hotel_facts_prompt(db, "a"), await hotel_facts_prompt(db, "b")
    assert "07:30-10:30 Teras" in first and "Çıkış saati: 11:00" in first
    assert "gizli123" not in first and "Served" not in first
    assert "Served 08:00-11:00" in second and "Teras" not in second and "Çıkış saati" not in second


@pytest.mark.asyncio
async def test_properties_of_one_hotel_are_named_apart(db):
    await db.properties.insert_many([
        {"id": "p1", "tenant_id": "t", "name": "Sahil", "checkout_time": "10:00"},
        {"id": "p2", "tenant_id": "t", "name": "Şehir"},
    ])
    await _guide(db, "t", "p2", checkout_time="12:30")
    text = await hotel_facts_prompt(db, "t")
    assert "### Sahil\n- Çıkış saati: 10:00" in text and "### Şehir\n- Çıkış saati: 12:30" in text


@pytest.mark.asyncio
async def test_chat_sends_the_recorded_details_to_the_assistant(db, monkeypatch):
    sent = {}

    class Chat:
        async def send_message(self, message, history=None):
            return "tamam"

    def create_chat(system_message):
        sent["system"] = system_message
        return Chat()

    async def no_knowledge_base():
        return SimpleNamespace(enabled=False)

    monkeypatch.setattr(core_chat, "db", db)
    monkeypatch.setattr("domains.ai.service.get_ai_service", lambda: SimpleNamespace(llm_enabled=True, _create_chat=create_chat))
    monkeypatch.setattr("domains.ai.knowledge_base.load_knowledge_base", no_knowledge_base)
    await _guide(db, "t", "t", breakfast={"tr": "06:45-09:15"})
    result = await core_chat.ai_chat({"message": "Kahvaltı kaçta?"}, SimpleNamespace(tenant_id="t"), None)
    assert result == {"response": "tamam"}
    assert "06:45-09:15" in sent["system"] and "500 TL" not in sent["system"] and "havuz 08:00" not in sent["system"]
