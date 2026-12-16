"""Regression tests for the local release's background-work handoff."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

from bootstrap.release_workers import cancel_pending_handoff, start_release_handoff, start_when_active


async def test_normal_app_starts_workers_during_boot(monkeypatch):
    monkeypatch.delenv("SYROCE_RELEASE_ID", raising=False)
    app = SimpleNamespace(state=SimpleNamespace())
    called = []

    async def start(application):
        called.append(application)

    await start_when_active(app, start)
    assert called == [app]


async def test_standby_and_single_background_owner(tmp_path, monkeypatch):
    lock = tmp_path / "jobs.lock"
    first, second = (SimpleNamespace(state=SimpleNamespace()) for _ in range(2))
    called = []

    async def start(application):
        called.append(application)

    monkeypatch.setenv("SYROCE_RELEASE_ID", "tested-revision")
    monkeypatch.setenv("SYROCE_RELEASE_WORKERS_LOCK", str(lock))
    for app, flag in ((first, tmp_path / "a"), (second, tmp_path / "b")):
        monkeypatch.setenv("SYROCE_RELEASE_WORKERS_SIGNAL", str(flag))
        await start_when_active(app, start)
        start_release_handoff(app)
    try:
        await asyncio.sleep(0)
        assert called == []
        assert first.state.release_worker_status == second.state.release_worker_status == "standby"
        Path(tmp_path / "a").touch()
        await asyncio.wait_for(asyncio.shield(first.state.release_worker_task), 2)
        Path(tmp_path / "b").touch()
        await asyncio.sleep(0.35)
        assert called == [first]
        first.state.release_worker_lock.close()
        await asyncio.wait_for(asyncio.shield(second.state.release_worker_task), 2)
        assert called == [first, second]
        assert second.state.release_worker_status == "active"
    finally:
        for app in (first, second):
            await cancel_pending_handoff(app)
            lock_handle = getattr(app.state, "release_worker_lock", None)
            if lock_handle is not None:
                lock_handle.close()


async def test_drain_counts_http_until_response_finishes():
    from bootstrap.release_workers import ReleaseDrainMiddleware

    state = SimpleNamespace()
    entered, finish = asyncio.Event(), asyncio.Event()

    async def response(scope, receive, send):
        if scope["path"] == "/api/report":
            entered.set()
            await finish.wait()

    app = ReleaseDrainMiddleware(response, state=state)
    task = asyncio.create_task(app({"type": "http", "path": "/api/report"}, None, None))
    await entered.wait()
    await app({"type": "http", "path": "/health/ready"}, None, None)
    await app({"type": "http", "path": "/ws/socket.io"}, None, None)
    await app({"type": "websocket", "path": "/ws/live"}, None, None)
    assert state.release_http_requests == 1
    finish.set()
    await task
    assert state.release_http_requests == 0
