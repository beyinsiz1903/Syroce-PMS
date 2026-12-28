#!/usr/bin/env python3
"""Enable the independent status panel and supervised recovery on this pilot Mac."""

import hashlib
import os
from pathlib import Path
import plistlib
import secrets
import subprocess
import sys

from manage import read_settings
from ops_state import write_json


HERE = Path(__file__).resolve().parent
SUPPORT = Path.home() / "Library/Application Support"
ROOT = SUPPORT / "Syroce Operations"
PILOTS = SUPPORT / "Syroce On-prem Pilot"
BACKUPS = SUPPORT / "Syroce Encrypted Backups"
AGENTS = Path.home() / "Library/LaunchAgents"
DOMAIN = f"gui/{os.getuid()}"
PORT = 18490
LOCAL_PATH = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def private_write(path, value):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as stream:
        stream.write(value)


def agent(label, data):
    path = AGENTS / f"{label}.plist"
    current = subprocess.run(["launchctl", "print", f"{DOMAIN}/{label}"], capture_output=True, text=True)
    if current.returncode == 0:
        subprocess.run(["launchctl", "bootout", f"{DOMAIN}/{label}"], check=True)
    private_write(path, plistlib.dumps(data))
    subprocess.run(["launchctl", "bootstrap", DOMAIN, str(path)], check=True)


def account(name, site):
    path = ROOT / f"{name}-giris.txt"
    if path.exists():
        if path.stat().st_mode & 0o077:
            raise ValueError("Giriş bilgisi yalnız dosya sahibine açık olmalı.")
        password = path.read_text().splitlines()[-1]
    else:
        password = secrets.token_urlsafe(24)
        private_write(path, f"http://localhost:{PORT}\n{name}\n{password}\n".encode())
    return {"site": site, "digest": hashlib.sha256(password.encode()).hexdigest()}


def site_and_backup(variant, port):
    slug = f"pilot-{variant}"
    project = f"syroce-hotel-{variant}"
    file = PILOTS / f"hotel-{variant}.env"
    ca = PILOTS / f"hotel-{variant}.crt"
    status = ROOT / f"{slug}-backup.json"
    settings = read_settings(file)
    if settings["COMPOSE_PROJECT_NAME"] != project or settings["PILOT_PORT"] != str(port) or not ca.is_file():
        raise ValueError("Pilot kapsamı veya sertifika doğrulanamadı.")
    label = f"com.syroce.onprem.backup-{variant}"
    path = AGENTS / f"{label}.plist"
    backup = plistlib.loads(path.read_bytes())
    args = backup["ProgramArguments"]
    if args[1:5] != [str(HERE / "continuity.py"), "backup", "--file", str(file)]:
        raise ValueError("Mevcut yedekleme işi doğrulanamadı.")
    if "--status-file" not in args:
        original = ROOT / f"{label}.initial.plist"
        if not original.exists():
            private_write(original, path.read_bytes())
        args.extend(("--status-file", str(status)))
        agent(label, backup)
    elif args[args.index("--status-file") + 1] != str(status):
        raise ValueError("Yedekleme durum yolu eşleşmedi.")
    return {"name": f"Pilot Otel {variant.upper()}",
            "local": {"url": f"https://otel-{variant}.test:{port}/health/ready", "ca": str(ca), "loopback": True},
            "jobs": {"context": f"colima-{project}", "project": project},
            "backup": {"directory": str(BACKUPS / project), "status_file": str(status)},
            "repair": {"file": str(file), "project": project, "profile": project, "context": f"colima-{project}"}}


def main():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    if ROOT.stat().st_mode & 0o077:
        raise ValueError("Operasyon dizini yalnız dosya sahibine açık olmalı.")
    sites = {f"pilot-{variant}": site_and_backup(variant, port)
             for variant, port in (("a", 18443), ("b", 18444))}
    sites["central-demo"] = {"name": "Canlı PMS demosu",
                             "local": {"url": "http://127.0.0.1:8312/health/ready", "host_header": "pms.syroce.com"},
                             "public": {"url": "https://pms.syroce.com/health/ready"},
                             "repair": {"launch_agent": "com.syroce.central-pilot.tunnel"}}
    settings = {"port": PORT, "state": str(ROOT / "state.json"), "interval": 15,
                "mac_notifications": True, "sites": sites,
                "accounts": {name: account(name, scope)
                             for name, scope in (("kurucu", "*"), ("pilot-a", "pilot-a"), ("pilot-b", "pilot-b"))}}
    path = ROOT / "operations.json"
    write_json(path, settings)
    for action, script in (("panel", "ops_panel.py"), ("watch", "ops_watch.py")):
        label = f"com.syroce.operations.{action}"
        log = ROOT / f"{action}.log"
        agent(label, {"Label": label, "ProgramArguments": [sys.executable, str(HERE / script), "--config", str(path)],
                      "EnvironmentVariables": {"PATH": LOCAL_PATH}, "RunAtLoad": True, "KeepAlive": True,
                      "ThrottleInterval": 10, "StandardOutPath": str(log), "StandardErrorPath": str(log)})
    print(f"Operasyon paneli http://localhost:{PORT}")


if __name__ == "__main__":
    main()
