#!/usr/bin/env python3
"""Exercise staff provisioning and tenant audit using two synthetic hotel servers."""

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import secrets
import socket
import ssl
from urllib.parse import urlsplit

import httpx


def body(response):
    response.raise_for_status()
    return response.json()


def account(session, *, hotel_id, username, password):
    response = session.post("/api/auth/login", json={
        "hotel_id": hotel_id, "username": username, "password": password,
    })
    data = body(response)
    assert any("secure" in cookie.lower() and "httponly" in cookie.lower()
               for cookie in response.headers.get_list("set-cookie"))
    return data["user"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path, help="600-permission JSON with exactly two disposable .test hotel endpoints")
    args = parser.parse_args()
    if args.fixtures.stat().st_mode & 0o077:
        raise ValueError("Pilot kimlik dosyası erişim kipi 600 olmalıdır.")
    configs = json.loads(args.fixtures.read_text())
    assert len(configs) == 2
    hosts = {urlsplit(config["url"]).hostname for config in configs}
    assert len(hosts) == 2 and all(host and host.endswith(".test") for host in hosts)
    assert all(urlsplit(config["url"]).scheme == "https" for config in configs)
    resolve = socket.getaddrinfo

    def pilot_resolve(host, *args, **kwargs):
        if host in hosts or (isinstance(host, bytes) and host.decode() in hosts):
            host = "127.0.0.1"
        return resolve(host, *args, **kwargs)

    socket.getaddrinfo = pilot_resolve
    batch = secrets.token_hex(5)
    observed = []
    with ExitStack() as stack:
        for index, config in enumerate(configs, 1):
            def browser_session():
                return stack.enter_context(httpx.Client(
                    base_url=config["url"],
                    headers={"Origin": config["url"]},
                    verify=ssl.create_default_context(cafile=config["ca"]),
                    timeout=25, trust_env=False,
                ))

            initial_admin = browser_session()
            assert body(initial_admin.get("/health/ready"))["status"] == "ready"
            page = initial_admin.get("/auth")
            assert page.status_code == 200 and 'id="root"' in page.text
            administrator = account(
                initial_admin, hotel_id=config["hotel_id"], username="yonetici",
                password=config["password"],
            )
            staff_name = f"Pilot Resepsiyon {index}"
            username = f"pilot-frontdesk-{batch}"
            created_staff = body(initial_admin.post("/api/admin/users", json={
                "name": staff_name, "email": f"{username}@example.com",
                "role": "front_desk", "mode": "temp",
            }))
            body(initial_admin.post("/api/auth/logout"))
            assert initial_admin.get("/api/auth/me").status_code == 401
            staff_session = browser_session()
            person = account(
                staff_session, hotel_id=config["hotel_id"], username=username,
                password=created_staff["temp_password"],
            )
            assert person["id"] == created_staff["user_id"] and person["role"] == "front_desk"
            assert person["tenant_id"] == administrator["tenant_id"]
            new_password = secrets.token_urlsafe(24)
            body(staff_session.post("/api/auth/change-password", json={
                "current_password": created_staff["temp_password"], "new_password": new_password,
            }))
            staff_session = browser_session()
            person = account(staff_session, hotel_id=config["hotel_id"],
                             username=username, password=new_password)
            identity = body(staff_session.get("/api/auth/me"))
            assert identity["id"] == created_staff["user_id"]
            guest = body(staff_session.post("/api/pms/guests", json={
                "name": f"Pilot Misafir {index} {batch}", "kvkk_consent": True,
            }, headers={"Idempotency-Key": f"{batch}-{index}"}))
            assert guest["tenant_id"] == person["tenant_id"]

            audit_admin = browser_session()
            account(audit_admin, hotel_id=config["hotel_id"], username="yonetici", password=config["password"])
            audit = body(audit_admin.get("/api/audit-logs", params={
                "entity_type": "guest", "entity_id": guest["id"], "action": "guest_created",
            }))["logs"]
            assert len(audit) == 1
            assert audit[0]["user_id"] == person["id"] and audit[0]["user_name"] == staff_name
            assert audit[0]["tenant_id"] == guest["tenant_id"]
            observed.append((audit_admin, staff_session, guest, audit[0]))

        assert observed[0][2]["tenant_id"] != observed[1][2]["tenant_id"]
        for index, (admin, staff, own_guest, audit) in enumerate(observed):
            other_guest = observed[1 - index][2]
            rows = body(staff.get("/api/pms/guests"))
            assert own_guest["id"] in {row["id"] for row in rows}
            assert other_guest["id"] not in {row["id"] for row in rows}
            foreign_audit = body(admin.get("/api/audit-logs", params={
                "entity_type": "guest", "entity_id": other_guest["id"], "action": "guest_created",
            }))["logs"]
            assert not foreign_audit
            print(f"Pilot {index + 1}: kayıt ve denetim izi kendi tesisinde; işlemi yapan {audit['user_name']}.")
    print("İki otelde ayrı oturum, rol, misafir kaydı ve işlem sahibi doğrulandı.")


if __name__ == "__main__":
    main()
