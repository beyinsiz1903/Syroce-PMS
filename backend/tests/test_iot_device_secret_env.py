"""IoT door access: the device secret comes from the environment, not the code.

The repository is public, so a secret written in ``access_control_router.py``
would let anyone call the door-unlock endpoint. These tests lock in that:

  1. With ``IOT_DEVICE_SECRET`` unset the endpoint accepts no device (503).
  2. A wrong or missing ``x-device-token`` is rejected (401).
  3. The right token passes the device check (the request then fails on the
     missing QR payload with 400, which proves the device check let it in).
  4. No literal secret is assigned in the module source.
"""

from __future__ import annotations

import inspect

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from domains.iot import access_control_router

URL = "/api/v1/access-control/verify"


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(access_control_router.router)
    return TestClient(app)


def test_unconfigured_secret_rejects_every_device(client, monkeypatch):
    monkeypatch.delenv("IOT_DEVICE_SECRET", raising=False)
    r = client.post(URL, json={}, headers={"x-device-token": "anything"})
    assert r.status_code == 503


def test_wrong_or_missing_token_is_rejected(client, monkeypatch):
    monkeypatch.setenv("IOT_DEVICE_SECRET", "device-secret-for-tests")
    assert client.post(URL, json={}, headers={"x-device-token": "wrong"}).status_code == 401
    assert client.post(URL, json={}).status_code == 401


def test_correct_token_passes_device_check(client, monkeypatch):
    monkeypatch.setenv("IOT_DEVICE_SECRET", "device-secret-for-tests")
    r = client.post(URL, json={}, headers={"x-device-token": "device-secret-for-tests"})
    assert r.status_code == 400
    assert r.json()["detail"] == "Missing qr_data"


def test_no_hardcoded_device_secret_in_source():
    src = inspect.getsource(access_control_router)
    assert 'IOT_DEVICE_SECRET = "' not in src
