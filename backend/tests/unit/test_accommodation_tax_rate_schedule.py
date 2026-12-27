"""Konaklama vergisi oranı: tarihe göre yasal oran, sabit oran ve otel takvimi."""

from __future__ import annotations

from datetime import date

import pytest

from routers.finance import konaklama_vergisi_core as core


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch):
    monkeypatch.delenv("ACCOMMODATION_TAX_RATE_PERCENT", raising=False)


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        ("2026-04-30", 2.0),  # indirim öncesi: kanuni oran
        ("2026-05-01", 1.0),  # CB Kararı 11263 yürürlüğü
        ("2026-12-31", 1.0),
        ("2027-06-15", 1.0),  # CB Kararı 12059 uzatması
        ("2027-12-31", 1.0),
        ("2028-01-01", 2.0),  # uzatma bitince kanuni orana döner
    ],
)
def test_legal_rate_follows_presidential_decisions(day, expected):
    assert core.legal_rate_percent(day) == expected


def test_env_override_wins_over_legal_schedule(monkeypatch):
    monkeypatch.setenv("ACCOMMODATION_TAX_RATE_PERCENT", "1,5")
    assert core.default_rate_percent("2027-03-01") == 1.5


def test_invalid_env_override_falls_back_to_legal_rate(monkeypatch):
    monkeypatch.setenv("ACCOMMODATION_TAX_RATE_PERCENT", "yuzde-iki")
    assert core.default_rate_percent("2027-03-01") == 1.0


def test_legacy_record_with_old_two_percent_default_moves_to_legal_rate():
    cfg = {"rate_percent": 2.0}
    assert core.rate_mode_of(cfg) == core.RATE_MODE_LEGAL
    assert core.resolve_rate_percent(cfg, "2027-02-01") == 1.0


def test_legacy_record_with_other_rate_stays_fixed():
    cfg = {"tax_percentage": 3}
    assert core.rate_mode_of(cfg) == core.RATE_MODE_FIXED
    assert core.resolve_rate_percent(cfg, "2027-02-01") == 3.0


def test_explicit_fixed_mode_uses_stored_rate_on_every_date():
    cfg = {"rate_mode": "fixed", "rate_percent": 2.0}
    assert core.resolve_rate_percent(cfg, "2027-02-01") == 2.0
    assert core.resolve_rate_percent(cfg, date(2028, 2, 1)) == 2.0


def test_tenant_schedule_overrides_mode_for_covered_dates():
    cfg = {
        "rate_mode": "legal",
        "rate_schedule": [{"effective_from": "2027-07-01", "effective_to": "2027-07-31", "rate_percent": 0}],
    }
    assert core.resolve_rate_percent(cfg, "2027-07-10") == 0.0
    assert core.resolve_rate_percent(cfg, "2027-08-01") == 1.0


class _Rules:
    def __init__(self, doc):
        self.doc = doc

    async def find_one(self, *_args, **_kwargs):
        return dict(self.doc) if self.doc else None


class _Db:
    def __init__(self, doc):
        self.city_tax_rules = _Rules(doc)


@pytest.mark.asyncio
async def test_night_audit_rate_uses_that_nights_rate(monkeypatch):
    monkeypatch.setattr(core, "db", _Db(None))
    assert await core.get_accommodation_tax_rate("t1", "2026-04-15") == 0.02
    assert await core.get_accommodation_tax_rate("t1", "2026-05-15") == 0.01


@pytest.mark.asyncio
async def test_load_tax_config_reports_effective_and_configured_rate(monkeypatch):
    monkeypatch.setattr(core, "db", _Db({"tenant_id": "t1", "active": True, "rate_percent": 2.0}))
    cfg = await core.load_tax_config("t1", "2027-01-10")
    assert cfg["rate_percent"] == 1.0
    assert cfg["configured_rate_percent"] == 2.0
    assert cfg["rate_mode"] == core.RATE_MODE_LEGAL
