"""A router that fails to load is reported, and stops startup when strict."""

import pytest
from fastapi import APIRouter, FastAPI

from bootstrap import router_registry as registry


@pytest.fixture
def fake_routers(monkeypatch):
    good = APIRouter()

    @good.get("/ok")
    def ok():
        return {"ok": True}

    def fake_import(name):
        if name == "fake.good":
            return type("M", (), {"router": good})
        raise ImportError("missing optional library")

    monkeypatch.setattr(registry.importlib, "import_module", fake_import)
    monkeypatch.setattr(registry, "_EXTRACTED_ROUTERS", [("fake.good", "router", ["x"], None, None), ("fake.broken", "router", ["x"], None, None)])
    monkeypatch.setattr(registry, "_OPTIONAL_ROUTERS", [("fake.optional", "router", ["x"], None, None)])
    monkeypatch.setattr(registry, "_router_dependencies", lambda *_args, **_kwargs: [])
    for key in ("ROUTER_LOAD_STRICT", "APP_ENV", "ENVIRONMENT"):
        monkeypatch.delenv(key, raising=False)


def test_non_strict_records_required_and_optional_failures(fake_routers):
    registry.register_routers(FastAPI(), None)
    failures = registry.ROUTER_LOAD_FAILURES
    assert [(item["module"], item["required"]) for item in failures] == [("fake.broken", True), ("fake.optional", False)]
    assert [item["module"] for item in registry.required_router_failures()] == ["fake.broken"]
    assert "missing optional library" in failures[0]["error"]


def test_production_refuses_to_start_half_loaded(fake_routers, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(registry.RouterLoadError, match="fake.broken.router"):
        registry.register_routers(FastAPI(), None)


@pytest.mark.parametrize(("env", "value", "strict"), [
    ("ROUTER_LOAD_STRICT", "1", True), ("ROUTER_LOAD_STRICT", "0", False), ("ENVIRONMENT", "prod", True), ("APP_ENV", "development", False),
])
def test_strict_switch(monkeypatch, env, value, strict):
    for key in ("ROUTER_LOAD_STRICT", "APP_ENV", "ENVIRONMENT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(env, value)
    assert registry.router_load_strict() is strict


def test_production_override_allows_degraded_start(fake_routers, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("ROUTER_LOAD_STRICT", "0")
    registry.register_routers(FastAPI(), None)
    assert len(registry.required_router_failures()) == 1
    registry.ROUTER_LOAD_FAILURES.clear()
