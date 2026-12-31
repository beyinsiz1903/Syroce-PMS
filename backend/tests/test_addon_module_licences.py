"""Add-on licences: golf and HR are gated like spa and POS, the ledger follows
the plan's invoices module, new hotels get add-ons explicitly from the
installer, and hotels already using golf or HR keep them."""

from types import SimpleNamespace

import pytest

from bootstrap.migrations.registry import discover_migrations
from bootstrap.migrations.versions.v014_addon_module_grandfather import (
    MARK,
    AddonModuleGrandfatherMigration,
)
from core import entitlement
from core.helpers import get_tenant_modules
from domains.admin import subscription_models
from domains.admin.subscription_models import get_plan_default_modules
from scripts.bootstrap_superadmin import ADDON_MODULES, parse_addon_modules


@pytest.mark.parametrize(
    ("path", "module"),
    [
        ("/api/golf/courses", "golf"),
        ("/api/golf/tee-bookings", "golf"),
        ("/api/spa/appointments", "spa"),
        ("/api/pos/orders", "pos_fnb"),
        ("/api/hr/staff", "hr"),
        ("/api/hr/payroll/runs", "hr"),
        ("/api/gl/vouchers", "invoices"),
        ("/api/ap/bills", "invoices"),
        ("/api/budget", "invoices"),
        ("/api/fixed-assets", "invoices"),
        ("/api/payroll-gl/mapping", "invoices"),
    ],
)
def test_add_on_routes_are_licence_gated(path, module):
    assert entitlement._match_route_module(path) == module


def test_hr_gate_does_not_catch_other_routes():
    assert entitlement._match_route_module("/api/hrv2-ops/x") is None
    assert entitlement._match_route_module("/api/glossary") is None


@pytest.mark.parametrize("tier", ["mini", "basic", "professional", "pms_lite"])
def test_add_ons_are_closed_by_default_below_enterprise(tier):
    modules = get_plan_default_modules(tier)
    for key in ("spa", "golf", "hr", "pos_fnb"):
        assert modules.get(key, False) is False, (tier, key)


@pytest.mark.parametrize(("rooms", "price"), [(0, 440), (1, 324), (10, 324), (11, 384), (20, 384), (21, 440), (30, 440)])
def test_basic_yearly_price_follows_the_room_count(rooms, price):
    plans = subscription_models
    assert plans.SUBSCRIPTION_PLANS[plans.SubscriptionTier.BASIC].yearly_price_for(rooms) == price
    assert plans.SUBSCRIPTION_PLANS[plans.SubscriptionTier.PROFESSIONAL].yearly_price_for(rooms) == 1190


def test_enterprise_includes_every_hotel_module():
    modules = get_plan_default_modules("enterprise")
    assert all(modules[key] for key in ("spa", "mice", "golf", "hr", "pos_fnb"))
    assert not any(modules[key] for key in ("academy", "contact_center", "quick_id"))


def test_ledger_follows_the_invoices_module_of_the_plan():
    assert get_plan_default_modules("mini").get("invoices") is False
    assert get_plan_default_modules("pms_lite").get("invoices") is False
    assert get_plan_default_modules("enterprise").get("invoices") is True


def test_explicit_flag_opens_an_add_on():
    tenant = {"subscription_tier": "enterprise", "modules": {"golf": True, "hr": False}}
    modules = get_tenant_modules(tenant)
    assert modules["golf"] is True
    assert modules["hr"] is False
    assert modules["spa"] is True


def _central_check(monkeypatch, doc):
    import core.subscriptions as subs

    class Tenants:
        async def find_one(self, query, projection=None, *_a, **_k):
            return {**doc, "id": query["id"]}

    async def no(*_a, **_k):
        return False

    monkeypatch.setattr(entitlement, "db", SimpleNamespace(tenants=Tenants()))
    monkeypatch.setattr(subs, "tenant_has_module", no)


@pytest.mark.asyncio
async def test_central_check_closes_golf_and_hr_without_licence(monkeypatch):
    _central_check(monkeypatch, {"subscription_tier": "professional", "modules": {"pms": True}})
    assert await entitlement._check_module_access("t1", "golf") is False
    assert await entitlement._check_module_access("t1", "hr") is False
    assert await entitlement._check_module_access("t1", "invoices") is True

    _central_check(monkeypatch, {"subscription_tier": "professional", "modules": {"golf": True, "hr": True}})
    assert await entitlement._check_module_access("t1", "golf") is True
    assert await entitlement._check_module_access("t1", "hr") is True


@pytest.mark.asyncio
async def test_mini_plan_does_not_reach_the_ledger(monkeypatch):
    _central_check(monkeypatch, {"subscription_tier": "mini"})
    assert await entitlement._check_module_access("t1", "invoices") is False


def test_installer_closes_every_add_on_unless_listed():
    assert parse_addon_modules("") == dict.fromkeys(ADDON_MODULES, False)
    assert parse_addon_modules(None) == dict.fromkeys(ADDON_MODULES, False)
    chosen = parse_addon_modules(" spa, GOLF ")
    assert chosen == {"spa": True, "pos_fnb": False, "golf": True, "hr": False}
    assert set(ADDON_MODULES) == {"spa", "pos_fnb", "golf", "hr"}


def test_installer_rejects_unknown_add_on():
    with pytest.raises(SystemExit, match="bilinmeyen ek modül: casino"):
        parse_addon_modules("spa,casino")


# ── V014: hotels already using golf or HR keep them ──


class _Collection:
    def __init__(self, rows=()):
        self.rows = [dict(r) for r in rows]

    async def find_one(self, query, projection=None):
        return next((r for r in self.rows if all(r.get(k) == v for k, v in query.items())), None)


class _Tenants(_Collection):
    def find(self, query, projection=None):
        rows = [r for r in self.rows if self._match(r, query)]

        async def gen():
            for r in rows:
                yield dict(r)

        return gen()

    @staticmethod
    def _match(row, query):
        for key, value in query.items():
            if key == "module_grants_by_migration":
                if value not in row.get(key, []):
                    return False
            elif row.get(key) != value:
                return False
        return True

    def _apply(self, row, update):
        for key, value in update.get("$set", {}).items():
            _, module = key.split(".")
            row.setdefault("modules", {})[module] = value
        for key in update.get("$unset", {}):
            _, module = key.split(".")
            row.get("modules", {}).pop(module, None)
        for key, value in update.get("$addToSet", {}).items():
            row.setdefault(key, []).extend(v for v in value["$each"] if v not in row.get(key, []))
        for key, value in update.get("$pull", {}).items():
            row[key] = [v for v in row.get(key, []) if v != value]

    async def update_one(self, query, update):
        for row in self.rows:
            if self._match(row, query):
                self._apply(row, update)
                return

    async def update_many(self, query, update):
        for row in self.rows:
            if self._match(row, query):
                self._apply(row, update)


class _Db(dict):
    def __getattr__(self, name):
        return self[name]

    def __getitem__(self, name):
        if name not in self:
            self[name] = _Collection()
        return dict.__getitem__(self, name)


def _db():
    db = _Db()
    db["tenants"] = _Tenants(
        [
            {"id": "uses-both", "modules": {"pms": True}},
            {"id": "uses-golf-hr-off", "modules": {"hr": False}},
            {"id": "unused"},
        ]
    )
    db["golf_courses"] = _Collection([{"tenant_id": "uses-both"}, {"tenant_id": "uses-golf-hr-off"}])
    db["staff"] = _Collection([{"tenant_id": "uses-both"}, {"tenant_id": "uses-golf-hr-off"}])
    return db


def _tenant(db, tenant_id):
    return next(r for r in db["tenants"].rows if r["id"] == tenant_id)


def test_v014_is_discovered_after_v013():
    versions = [m.version for m in discover_migrations()]
    assert versions.index("V014") > versions.index("V013")


@pytest.mark.asyncio
async def test_v014_keeps_used_modules_and_respects_explicit_flags():
    db = _db()
    await AddonModuleGrandfatherMigration().up(db)

    assert _tenant(db, "uses-both")["modules"] == {"pms": True, "golf": True, "hr": True}
    # An admin's explicit "off" is kept; only golf is granted.
    assert _tenant(db, "uses-golf-hr-off")["modules"] == {"hr": False, "golf": True}
    assert "modules" not in _tenant(db, "unused")

    await AddonModuleGrandfatherMigration().down(db)
    assert _tenant(db, "uses-both")["modules"] == {"pms": True}
    assert _tenant(db, "uses-golf-hr-off")["modules"] == {"hr": False}
    assert not _tenant(db, "uses-both").get("module_grants_by_migration")
    assert MARK.startswith("v014")
