from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from domains.revenue.rms_router import pricing_strategy


class _FailIfReadDB:
    def __getattr__(self, _name):
        raise AssertionError("Açık onay olmadan veritabanına erişilmemeli")


class _Recommendations:
    def __init__(self, recommendation):
        self.recommendation = recommendation
        self.updates = []

    async def find_one(self, _query, _projection):
        return dict(self.recommendation)

    async def update_one(self, query, update):
        self.updates.append((query, update))


class _Collection:
    def __init__(self):
        self.records = []

    async def update_one(self, query, update, upsert=False):
        self.records.append((query, update, upsert))

    async def insert_one(self, document):
        self.records.append(dict(document))


@pytest.mark.asyncio
async def test_single_recommendation_requires_confirmation_before_any_database_access(monkeypatch):
    monkeypatch.setattr(pricing_strategy, "db", _FailIfReadDB())

    with pytest.raises(HTTPException) as exc:
        await pricing_strategy.apply_pricing_recommendation(
            "rec-1",
            request=pricing_strategy.ApplyPricingRecommendationRequest(),
            current_user=SimpleNamespace(tenant_id="tenant-1", id="user-1"),
        )

    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_single_recommendation_writes_tenant_scoped_audit_trace(monkeypatch):
    recommendations = _Recommendations(
        {
            "id": "rec-1",
            "tenant_id": "tenant-1",
            "status": "pending",
            "date": "2099-10-03",
            "room_type": "Deluxe",
            "current_rate": 2000,
            "suggested_rate": 2400,
            "reasoning": "Beklenen talep artışı",
        }
    )
    db = SimpleNamespace(
        rms_pricing_recommendations=recommendations,
        rate_calendar=_Collection(),
        rms_price_adjustments=_Collection(),
    )
    monkeypatch.setattr(pricing_strategy, "db", db)
    pushed = []

    async def _fake_apply(user, room_type, date, rate, channel_codes=None):
        pushed.append((user.tenant_id, room_type, date, rate, channel_codes))
        return {"state": "queued", "message": "Kanal yöneticisine gönderim kuyruğa alındı."}

    monkeypatch.setattr(pricing_strategy.channel_rate_push, "apply_rate_to_channel", _fake_apply)

    result = await pricing_strategy.apply_pricing_recommendation(
        "rec-1",
        request=pricing_strategy.ApplyPricingRecommendationRequest(apply_confirmed=True),
        current_user=SimpleNamespace(tenant_id="tenant-1", id="user-1"),
    )

    assert result["recommendation_id"] == "rec-1"
    assert recommendations.updates[0][0] == {"id": "rec-1", "tenant_id": "tenant-1"}
    # The price goes through the rate manager, not as a stray calendar row.
    assert db.rate_calendar.records == []
    assert pushed == [("tenant-1", "Deluxe", "2099-10-03", 2400, None)]
    assert result["channel"]["state"] == "queued"
    assert db.rms_price_adjustments.records[0]["old_rate"] == 2000
    assert db.rms_price_adjustments.records[0]["new_rate"] == 2400
    assert db.rms_price_adjustments.records[0]["recommendation_id"] == "rec-1"


@pytest.mark.asyncio
async def test_single_recommendation_stays_pending_when_channel_cannot_take_it(monkeypatch):
    recommendations = _Recommendations(
        {"id": "rec-1", "tenant_id": "tenant-1", "status": "pending", "date": "2099-10-03",
         "room_type": "Deluxe", "current_rate": 2000, "suggested_rate": 2400}
    )
    db = SimpleNamespace(rms_pricing_recommendations=recommendations, rms_price_adjustments=_Collection())
    monkeypatch.setattr(pricing_strategy, "db", db)

    async def _not_mapped(*_args, **_kwargs):
        return {"state": "not_mapped", "message": "Deluxe oda tipi kanal yöneticisindeki bir odayla eşleşmemiş."}

    monkeypatch.setattr(pricing_strategy.channel_rate_push, "apply_rate_to_channel", _not_mapped)

    with pytest.raises(HTTPException) as exc:
        await pricing_strategy.apply_pricing_recommendation(
            "rec-1",
            request=pricing_strategy.ApplyPricingRecommendationRequest(apply_confirmed=True),
            current_user=SimpleNamespace(tenant_id="tenant-1", id="user-1"),
        )

    assert exc.value.status_code == 409
    assert exc.value.detail["channel_state"] == "not_mapped"
    assert recommendations.updates == []
    assert db.rms_price_adjustments.records == []
