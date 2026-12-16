"""Hold scheduled work in a warm local release until its predecessor exits."""

import asyncio
import fcntl
import logging
import os
from contextlib import suppress
from pathlib import Path

logger = logging.getLogger(__name__)


async def start_when_active(app, start):
    if not os.environ.get("SYROCE_RELEASE_ID"):
        await start(app)
        return
    callbacks = getattr(app.state, "release_worker_callbacks", [])
    callbacks.append(start)
    app.state.release_worker_callbacks = callbacks


def start_release_handoff(app):
    if not os.environ.get("SYROCE_RELEASE_ID"):
        return
    permission = Path(os.environ["SYROCE_RELEASE_WORKERS_SIGNAL"])
    lock_path = Path(os.environ["SYROCE_RELEASE_WORKERS_LOCK"])
    if not permission.is_absolute() or not lock_path.is_absolute():
        raise ValueError("Release worker paths must be absolute")
    app.state.release_worker_status = "standby"
    app.state.release_worker_task = asyncio.create_task(
        _await_handoff(app, permission, lock_path), name="local-release-workers",
    )


async def _await_handoff(app, permission, lock_path):
    try:
        while True:
            if permission.is_file():
                handle = lock_path.open("a")
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    handle.close()
                else:
                    # Hold until the process exits, including while its worker
                    # shutdown callbacks run, so two releases cannot consume jobs.
                    app.state.release_worker_lock = handle
                    break
            await asyncio.sleep(0.25)

        app.state.release_worker_status = "starting"
        for callback in getattr(app.state, "release_worker_callbacks", []):
            await callback(app)
        app.state.release_worker_status = "active"
        logger.info("Local release now owns scheduled work")
    except Exception:
        app.state.release_worker_status = "failed"
        logger.exception("Local release worker handoff failed")


async def cancel_pending_handoff(app):
    task = getattr(app.state, "release_worker_task", None)
    if task and not task.done():
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class ReleaseDrainMiddleware:
    """Count complete HTTP exchanges separately from realtime connections."""

    def __init__(self, app, *, state):
        self.app = app
        self.state = state
        self.state.release_http_requests = 0

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or path == "/health/ready" or path == "/ws" or path.startswith("/ws/"):
            await self.app(scope, receive, send)
            return
        self.state.release_http_requests += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.state.release_http_requests -= 1
