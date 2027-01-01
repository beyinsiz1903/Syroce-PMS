"""The platform's development hotel: every module is open there, always, and
no other hotel changes.

Database tests run on mongomock when it is installed and otherwise on the real
MongoDB at MONGO_URL (CI), in a throwaway database.
"""

import asyncio
import os
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

try:
    import mongomock_motor
except ImportError:
    mongomock_motor = None

from bootstrap.migrations.registry import discover_migrations
from bootstrap.migrations.versions.v015_development_hotel import MARK, PLATFORM_HOTEL_NAME, DevelopmentHotelMigration
from core import entitlement, subscriptions
from core.development_tenant import all_module_keys, is_development_tenant, prepare_development_accounting
from core.entitlements import enforcement
from core.entitlements.registry import ENTITLEMENT_REGISTRY
from core.helpers import get_tenant_modules, resolve_tenant_features
from domains.admin.property_profiles import resolve_tenant_nav
from models.schemas import Tenant
from scripts import bootstrap_superadmin as bs

DEV = {"id": "dev", "property_name": PLATFORM_HOTEL_NAME, "subscription_tier": "mini", "is_development": True,
       "modules": {"pms": True, "spa": False, "hr": False}}
# What an installation in a real hotel looks like: its own super-admin lives in it.
REAL = {"id": "real", "property_name": "Gerçek Otel", "subscription_tier": "enterprise", "created_by": "bootstrap_superadmin",
        "modules": {"pms": True, "spa": False, "hr": False}}
FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"


class _Coll:
    def __init__(self, rows=()):
        self.rows = {row["id"]: row for row in rows}

    async def find_one(self, query, projection=None, **_k):
        row = self.rows.get(query.get("id"))
        if row and projection:
            wanted = {key for key, on in projection.items() if on}
            row = {key: value for key, value in row.items() if key in wanted}
        return dict(row) if row else None

    def find(self, *_a, **_k):
        class Cursor:
            async def to_list(self, _n):
                return []

            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

        return Cursor()


@pytest.fixture
def gates(monkeypatch):
    """Real gate functions on hotels in memory, nobody has a subscription."""
    fake = SimpleNamespace(tenants=_Coll([DEV, REAL]), tenant_subscriptions=_Coll())
    monkeypatch.setattr(entitlement, "db", fake)
    monkeypatch.setattr(enforcement, "db", fake)
    monkeypatch.setattr(subscriptions, "_db", lambda: fake)


def test_only_the_explicit_marker_counts():
    assert is_development_tenant(DEV)
    for doc in (None, {}, REAL, {"is_development": "true"}, {"is_development": 1}, {"is_development": False}):
        assert not is_development_tenant(doc)


def test_every_known_module_is_open_whatever_the_plan_or_switches():
    modules = get_tenant_modules(DEV)
    assert set(modules) >= all_module_keys()
    assert all(value is True for value in modules.values())
    assert {"spa", "hr", "golf", "mice", "parking", "pos_fnb", "ai_pricing", "agency_extranet"} <= set(modules)
    assert all(resolve_tenant_features(DEV).values())


def test_real_hotels_keep_their_plan_and_add_ons():
    stored = get_tenant_modules(REAL)
    assert stored["spa"] is False and stored["hr"] is False
    professional = get_tenant_modules({**REAL, "subscription_tier": "professional"})
    assert not any(professional.get(key) for key in ("spa", "hr", "golf", "mice", "pos_fnb"))
    # Enterprise covers the hotel modules, never the usage-priced products.
    enterprise = get_tenant_modules({**REAL, "subscription_tier": "enterprise", "modules": {}})
    assert enterprise["golf"] is True
    assert not any(enterprise[key] for key in ("ai_pricing", "quick_id", "contact_center"))
    assert not all(resolve_tenant_features({"subscription_tier": "mini"}).values())


def test_server_knows_every_module_key_the_admin_screen_and_menus_use():
    """A module added to the screens must also reach the development hotel's map."""
    tenant_constants = (FRONTEND / "pages/admin/tenantConstants.jsx").read_text(encoding="utf-8")
    groups = tenant_constants[tenant_constants.index("MODULE_GROUPS"):]
    screen = set(re.findall(r"\bkey: ['\"]([^'\"]+)['\"]", groups))
    menu = set(re.findall(r"moduleKey: ?['\"]([^'\"]+)['\"]", (FRONTEND / "config/navItems.jsx").read_text(encoding="utf-8")))
    assert len(screen) > 30 and len(menu) > 10
    # admin_panel is the super-admin's own area, not a hotel module.
    assert (screen | menu) - {"admin_panel"} <= all_module_keys()


@pytest.mark.asyncio
async def test_server_gates_open_every_module_even_one_added_later(gates):
    for key in ("spa", "hr", "parking", "a_module_added_next_year"):
        assert await entitlement._check_module_access("dev", key) is True
        assert await subscriptions.tenant_has_module("dev", key) is True
        assert await entitlement._check_module_access("real", key) is False
        assert await subscriptions.tenant_has_module("real", key) is False


@pytest.mark.asyncio
async def test_development_hotel_gets_the_full_edition(gates):
    for key in ENTITLEMENT_REGISTRY:
        assert "pro" in await enforcement.get_tenant_active_editions("dev", key)
    # A real Kurumsal hotel: full HR, POS, spa and MICE only while switched on.
    for key, editions in {"pos_fnb": ["pro"], "mice": ["pro"], "spa": [], "hr": [], "housekeeping": ["basic"]}.items():
        assert await enforcement.get_tenant_active_editions("real", key) == editions, key


@pytest.mark.asyncio
async def test_session_carries_the_open_modules(gates):
    from routers.auth import _with_effective_agency_extranet

    session = await _with_effective_agency_extranet(dict(DEV))
    assert session["modules"]["spa"] is True and session["modules"]["hr"] is True
    assert Tenant(**session).is_development is True
    real = await _with_effective_agency_extranet(dict(REAL))
    assert real["modules"]["spa"] is False
    assert Tenant(**real).is_development is False


def test_no_menu_entry_is_hidden_in_the_development_hotel():
    stored = {"hidden_nav_groups": ["spa"], "hidden_nav_items": ["hr"], "visible_nav_items": ["pms"]}
    assert not any(resolve_tenant_nav({**DEV, **stored}).values())
    assert resolve_tenant_nav({**REAL, **stored})["hidden_nav_items"] == ["hr"]


@pytest.mark.asyncio
async def test_room_quota_of_the_development_hotel_ignores_its_plan(monkeypatch):
    import core.database as database

    class Rooms:
        async def count_documents(self, _query):
            return 500

    monkeypatch.setattr(database, "_raw_db", SimpleNamespace(tenants=_Coll([DEV, {**REAL, "subscription_tier": "mini"}]), rooms=Rooms()))
    assert (await entitlement.check_quota("dev", "rooms"))["allowed"] is True
    assert (await entitlement.check_quota("real", "rooms"))["allowed"] is False


@pytest.mark.asyncio
async def test_switches_change_nothing_in_the_development_hotel(monkeypatch, gates):
    from domains.admin.router import tenants as router
    from domains.admin.schemas import TenantModulesUpdate

    state = {**DEV, "modules": dict(DEV["modules"]), "module_choice_keys": ["pms"]}
    audit = []

    class Tenants:
        async def find_one(self, *_a, **_k):
            return {**state, "modules": dict(state["modules"])}

        async def update_one(self, _query, update):
            state.update(update["$set"])
            return SimpleNamespace(matched_count=1)

    async def log(**kwargs):
        audit.append(kwargs)

    monkeypatch.setattr(router, "get_system_db", lambda: SimpleNamespace(tenants=Tenants()))
    monkeypatch.setattr(router, "_invalidate_admin_tenants_cache", lambda *_a: None)
    monkeypatch.setattr("core.helpers.invalidate_tenant_doc_cache", lambda *_a: None)
    monkeypatch.setattr("core.audit.log_audit_event", log)
    admin = SimpleNamespace(id="sa", name="SA", email="sa@x", tenant_id="dev")
    body = await router.update_tenant_modules(
        "dev", TenantModulesUpdate(modules={"spa": False, "golf": True, "invoices": False}, channel_manager_provider="exely"), admin)

    assert all(body["modules"].values()) and body["modules"]["spa"] is True
    assert state["modules"] == DEV["modules"] and state["module_choice_keys"] == ["pms"]
    assert state["channel_manager_provider"] == "exely"
    assert audit[0]["before_value"] == audit[0]["after_value"] == {}


def test_update_apis_cannot_set_the_marker():
    from domains.admin import schemas
    from models.schemas import TenantRegister

    models = [getattr(schemas, name) for name in dir(schemas) if hasattr(getattr(schemas, name), "model_fields")]
    assert len(models) > 3
    assert not any("is_development" in model.model_fields for model in [*models, TenantRegister])


# ── database: accounting set-up, migration, command line ──


@pytest.fixture
def run(monkeypatch):
    """run(fn): runs the coroutine fn(db); the script's connection uses the same database."""
    if mongomock_motor is not None:
        shared = mongomock_motor.AsyncMongoMockClient()
        monkeypatch.setattr(shared, "close", lambda: None, raising=False)

        def make():
            return shared, shared["development_test"]
    else:
        from motor.motor_asyncio import AsyncIOMotorClient

        name = f"development_test_{uuid.uuid4().hex[:10]}"

        def make():
            client = AsyncIOMotorClient(os.environ.get("MONGO_URL", "mongodb://localhost:27017"), serverSelectionTimeoutMS=5000)
            return client, client[name]

    async def connect():
        return make()

    monkeypatch.setattr(bs, "_connect", connect)

    def run_(fn):
        async def go():
            client, db = make()
            try:
                return await fn(db)
            finally:
                if mongomock_motor is None:
                    client.close()

        return asyncio.run(go())

    yield run_
    if mongomock_motor is None:
        run_(lambda db: db.client.drop_database(db.name))


async def _link(db, tenant_id="dev"):
    return await db.gl_operational_mappings.find_one({"tenant_id": tenant_id})


def test_spa_collections_have_their_accounting_link(run):
    from core.integrations.operational_gl_bridge import get_operational_mapping
    from domains.accounting.default_chart import DEFAULT_CHART_OF_ACCOUNTS

    async def go(db):
        assert await prepare_development_accounting(db, "dev", actor="t") is True
        assert await prepare_development_accounting(db, "dev", actor="t") is False
        mapping = await get_operational_mapping(db, "dev")
        codes = {row["code"] async for row in db.gl_accounts.find({"tenant_id": "dev", "active": True})}
        assert mapping["enabled"] is True
        assert {value for key, value in mapping.items() if key.endswith("_account_code") and value} <= codes
        assert await db.gl_accounts.count_documents({}) == len(DEFAULT_CHART_OF_ACCOUNTS)
        assert (await get_operational_mapping(db, "real"))["enabled"] is False

    run(go)


def test_saved_accounting_choices_are_kept(run):
    async def go(db):
        await db.gl_operational_mappings.insert_one({"tenant_id": "dev", "enabled": False})
        await db.gl_accounts.insert_one({"tenant_id": "dev", "code": "600", "name": "Benim hesabım"})
        assert await prepare_development_accounting(db, "dev", actor="t") is False
        assert (await _link(db))["enabled"] is False
        assert (await db.gl_accounts.find_one({"tenant_id": "dev", "code": "600"}))["name"] == "Benim hesabım"

    run(go)


def test_v015_follows_v014():
    versions = [m.version for m in discover_migrations()]
    assert versions.index("V015") == versions.index("V014") + 1


def test_v015_marks_only_the_platform_hotel_and_can_be_undone(run):
    async def go(db):
        await db.tenants.insert_many([
            {"id": "dev", "property_name": PLATFORM_HOTEL_NAME, "modules": {"spa": False}},
            {"id": "real", "property_name": "Gerçek Otel"},
        ])
        await db.users.insert_many([{"tenant_id": "dev", "role": "super_admin"}, {"tenant_id": "real", "role": "super_admin"}])
        await DevelopmentHotelMigration().up(db)
        await DevelopmentHotelMigration().up(db)
        dev, real = [await db.tenants.find_one({"id": i}) for i in ("dev", "real")]
        assert dev["is_development"] is True and dev["development_marked_by"] == MARK
        assert dev["modules"] == {"spa": False}
        assert "is_development" not in real
        assert (await _link(db))["enabled"] is True and await _link(db, "real") is None

        await DevelopmentHotelMigration().down(db)
        assert "is_development" not in await db.tenants.find_one({"id": "dev"})

    run(go)


@pytest.mark.parametrize("tenants,users", [
    ([], []),
    ([("a", "Gerçek Otel")], ["a"]),                                             # a real hotel's own installation
    ([("a", PLATFORM_HOTEL_NAME)], []),                                          # the name alone is not enough
    ([("a", PLATFORM_HOTEL_NAME), ("b", PLATFORM_HOTEL_NAME)], ["a", "b"]),      # ambiguous
])
def test_v015_leaves_everything_else_alone(run, tenants, users):
    async def go(db):
        for tenant_id, name in tenants:
            await db.tenants.insert_one({"id": tenant_id, "property_name": name})
        for tenant_id in users:
            await db.users.insert_one({"tenant_id": tenant_id, "role": "super_admin"})
        await DevelopmentHotelMigration().up(db)
        assert await db.tenants.count_documents({"is_development": {"$exists": True}}) == 0
        assert await db.gl_operational_mappings.count_documents({}) == 0

    run(go)


def test_v015_marks_the_hotel_even_if_accounting_fails(run, monkeypatch):
    async def boom(*_a, **_k):
        raise RuntimeError("no")

    monkeypatch.setattr("core.development_tenant.prepare_development_accounting", boom)

    async def go(db):
        await db.tenants.insert_one({"id": "dev", "name": PLATFORM_HOTEL_NAME})
        await db.users.insert_one({"tenant_id": "dev", "role": "super_admin"})
        await DevelopmentHotelMigration().up(db)
        assert (await db.tenants.find_one({"id": "dev"}))["is_development"] is True

    run(go)


def test_script_marks_and_unmarks_a_hotel(run):
    run(lambda db: db.tenants.insert_one({"id": "x", "hotel_id": "123456", "property_name": "Yapay Otel"}))
    assert bs.main(["development-hotel", "--hotel-id", "999999"]) == 4
    assert bs.main(["development-hotel", "--hotel-id", "123456"]) == 0

    async def state(db):
        return (await db.tenants.find_one({"id": "x"}))["is_development"], (await _link(db, "x"))["enabled"]

    assert run(state) == (True, True)
    assert bs.main(["development-hotel", "--hotel-id", "123456", "--off"]) == 0
    assert run(state)[0] is False


def test_script_creates_a_development_hotel_only_when_asked(run, monkeypatch):
    for flag, name in (([], "Gerçek"), (["--development"], "Yapay")):
        monkeypatch.setenv("SYROCE_ADMIN_PASSWORD", "correct horse battery staple")
        assert bs.main(["create", "--email", f"{name.encode().hex()}@x.test", "--create-tenant", name, *flag]) == 0

    async def go(db):
        real, dev = [await db.tenants.find_one({"name": n}) for n in ("Gerçek", "Yapay")]
        assert "is_development" not in real and await _link(db, real["id"]) is None
        assert dev["is_development"] is True and (await _link(db, dev["id"]))["enabled"] is True

    run(go)
    with pytest.raises(SystemExit):
        bs.main(["create", "--email", "a@x.test", "--hotel-id", "123456", "--development"])


def test_hotel_installer_never_uses_the_development_marker():
    installer = Path(__file__).resolve().parents[2] / "deploy" / "hotel-onprem" / "install.sh"
    assert "development" not in installer.read_text(encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("plan,editions", [
    ({"subscription_tier": "enterprise"}, ["pro"]),
    ({"subscription_tier": "ultra"}, ["pro"]),
    ({"subscription_tier": "professional", "modules": {"spa": False}}, []),
])
async def test_only_the_enterprise_plan_brings_the_full_spa(monkeypatch, plan, editions):
    fake = SimpleNamespace(tenants=_Coll([{"id": "h", **plan}]), tenant_subscriptions=_Coll())
    monkeypatch.setattr(entitlement, "db", fake)
    monkeypatch.setattr(enforcement, "db", fake)
    monkeypatch.setattr(subscriptions, "_db", lambda: fake)
    assert await enforcement.get_tenant_active_editions("h", "spa") == editions
