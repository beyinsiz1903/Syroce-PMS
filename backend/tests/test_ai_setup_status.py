"""Setup-pending modules must say what is missing, without leaking secrets."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from domains.ai.router import core_chat


@pytest.mark.parametrize(("enabled", "missing"), [(False, ["OPENAI_API_KEY"]), (True, [])])
def test_ai_setup_status_names_only_the_missing_setting(monkeypatch, enabled, missing):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-server-only-secret")
    monkeypatch.setattr("domains.ai.service.get_ai_service", lambda: SimpleNamespace(llm_enabled=enabled))

    result = asyncio.run(core_chat.ai_setup_status(SimpleNamespace(tenant_id="tenant-1")))

    assert result == {"llm_configured": enabled, "missing": missing}
    assert "sk-server-only-secret" not in str(result)


def test_ai_setup_status_requires_sign_in():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(core_chat.router)

    assert TestClient(app).get("/api/ai/setup-status").status_code in (401, 403)


def test_seed_lessons_carry_no_placeholder_video():
    lessons = Path(__file__).resolve().parents[1] / "academy_content"
    for lesson in lessons.rglob("*.md"):
        assert "dQw4w9WgXcQ" not in lesson.read_text(encoding="utf-8"), lesson.name
