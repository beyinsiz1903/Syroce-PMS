#!/usr/bin/env python3
"""Create encrypted hotel backups and recover into a new local installation."""

import argparse
from contextlib import ExitStack
from datetime import date, datetime, timezone
import fcntl
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

from manage import compose, read_settings
from ops_state import write_json


MONGO_ARGS = '--host 127.0.0.1 --username localadmin --authenticationDatabase admin --config /dev/stdin'
MONGO_PASSWORD = 'printf "password: %s\n" "$MONGO_INITDB_ROOT_PASSWORD" | '
CAPTURES = {
    "mongo.archive.gz": ["exec", "-T", "mongo", "sh", "-ec",
                         MONGO_PASSWORD + f"mongodump {MONGO_ARGS} --oplog --archive --gzip --quiet"],
    "uploads.tar.gz": ["exec", "-T", "backend", "tar", "-czf", "-", "-C", "/app/uploads", "."],
    "secure-uploads.tar.gz": ["exec", "-T", "backend", "tar", "-czf", "-", "-C", "/app/secure_storage", "."],
    "gateway.tar.gz": ["exec", "-T", "gateway", "tar", "-czf", "-", "-C", "/data", "."],
}
DESTINATIONS = {"uploads.tar.gz": "/app/uploads", "secure-uploads.tar.gz": "/app/secure_storage",
                "gateway.tar.gz": "/gateway-data"}


def call(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def add_bytes(bundle, filename, data):
    entry = tarfile.TarInfo(filename)
    entry.mode = 0o600
    entry.size = len(data)
    bundle.addfile(entry, io.BytesIO(data))


def encrypted_snapshot(args, command, destination, settings):
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".incomplete-") as encrypted:
        with subprocess.Popen(["age", "-e", "-R", str(args.recipients)],
                              stdin=subprocess.PIPE, stdout=encrypted) as age:
            with tarfile.open(fileobj=age.stdin, mode="w|") as bundle:
                add_bytes(bundle, "manifest.json", json.dumps({
                    "schema": 1, "project": settings["COMPOSE_PROJECT_NAME"],
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }).encode())
                add_bytes(bundle, "hotel.env", args.file.read_bytes())
                for filename, invocation in CAPTURES.items():
                    with tempfile.TemporaryFile() as capture:
                        call(command + invocation, stdout=capture)
                        entry = tarfile.TarInfo(filename)
                        entry.mode = 0o600
                        entry.size = capture.tell()
                        if entry.size == 0:
                            raise ValueError(f"Yedek bileşeni boş: {filename}")
                        capture.seek(0)
                        bundle.addfile(entry, capture)
            age.stdin.close()
            if age.wait():
                raise ValueError("Yedek şifrelenemedi.")
        encrypted.flush()
        os.fsync(encrypted.fileno())
        # Link publishes atomically without replacing a previously completed backup.
        os.link(encrypted.name, destination)


def backup(args):
    settings = read_settings(args.file)
    project = settings["COMPOSE_PROJECT_NAME"]
    if not re.fullmatch(r"syroce-[a-z0-9][a-z0-9-]{1,25}", project):
        raise ValueError("Tesis proje adı geçersiz.")
    if args.keep < 2:
        raise ValueError("En az iki yedek saklanmalıdır.")
    directory = args.directory.resolve() / project
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.stat().st_mode & 0o077:
        raise ValueError("Tesise ait yedek dizininin erişim kipi 700 olmalıdır.")
    with (directory / ".backup.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        today = date.today().isoformat()
        if args.daily and any(directory.glob(f"{today}T*.tar.age")):
            return
        stamp = datetime.now().strftime("%Y-%m-%dT%H%M%S-%f")
        destination = directory / f"{stamp}.tar.age"
        encrypted_snapshot(args, compose(args), destination, settings)
        backups = sorted(directory.glob("????-??-??T??????-??????.tar.age"))
        for old in backups[:-args.keep]:
            old.unlink()
        if args.status_file:
            write_json(args.status_file, {"status": "completed", "at": time.time()})
        print(f"Şifreli yedek tamamlandı {destination}", flush=True)


def recovery_settings(args, bundle):
    expected = {"manifest.json", "hotel.env", *CAPTURES}
    members = bundle.getmembers()
    if len(members) != len(expected) or {item.name for item in members} != expected or not all(
        item.isfile() and item.size > 0 for item in members
    ):
        raise ValueError("Yedek bileşenleri geçersiz.")
    for name in ("manifest.json", "hotel.env"):
        if bundle.getmember(name).size > 16384:
            raise ValueError("Yedek ayarları geçersiz.")
    manifest = json.load(bundle.extractfile("manifest.json"))
    source = dict(line.split("=", 1) for line in bundle.extractfile("hotel.env").read().decode().splitlines())
    if manifest.get("schema") != 1 or manifest.get("project") != args.source or source.get("COMPOSE_PROJECT_NAME") != args.source:
        raise ValueError("Yedek, seçilen tesise ait değil.")
    if not re.fullmatch(r"syroce-[a-z0-9][a-z0-9-]{1,25}", args.project) or args.project == args.source:
        raise ValueError("Geri yükleme için farklı bir tesis proje adı kullanın.")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*\.test", args.host) or not 1024 <= args.port <= 65535:
        raise ValueError("Geri yükleme için .test adresi ve ayrı bir port kullanın.")
    formats = {"APP_REVISION": r"[a-f0-9]{40}", "JWT_SECRET": r"[a-f0-9]{96}",
               "SESSION_SECRET": r"[a-f0-9]{96}", "CM_MASTER_KEY_CURRENT": r"[a-f0-9]{96}",
               "MONGO_ROOT_PASSWORD": r"[a-f0-9]{64}", "MONGO_APP_PASSWORD": r"[a-f0-9]{64}",
               "MONGO_REPLICA_KEY": r"[a-f0-9]{96}", "VAPID_PRIVATE_KEY": r"[A-Za-z0-9_-]{43}",
               "VAPID_PUBLIC_KEY": r"[A-Za-z0-9_-]{87}"}
    settings = {key: source.get(key, "") for key in formats}
    if any(not re.fullmatch(pattern, settings[key]) for key, pattern in formats.items()):
        raise ValueError("Yedek tesis anahtarlarının biçimi geçersiz.")
    return dict(settings, COMPOSE_PROJECT_NAME=args.project, HOTEL_HOST=args.host,
                HOTEL_ORIGIN=f"https://{args.host}:{args.port}", PILOT_PORT=str(args.port), TUNNEL_TOKEN="")


def restore_data(command, bundle):
    # Oplog replay needs elevated privileges. Run it without a network in the new volume,
    # then start that volume with the original authentication settings.
    try:
        call(command + ["up", "-d", "--no-build", "--wait", "--wait-timeout", "180", "recovery-mongo"])
        with tempfile.TemporaryFile() as staged:
            shutil.copyfileobj(bundle.extractfile("mongo.archive.gz"), staged)
            staged.seek(0)
            call(command + ["exec", "-T", "recovery-mongo", "mongorestore", "--host", "127.0.0.1",
                            "--archive", "--gzip", "--oplogReplay", "--stopOnError", "--numParallelCollections=1"],
                 stdin=staged)
    finally:
        call(command + ["stop", "recovery-mongo"])
    call(command + ["up", "-d", "--no-build", "--wait", "--wait-timeout", "180", "mongo", "redis"])
    for filename, directory in DESTINATIONS.items():
        with tempfile.TemporaryFile() as staged:
            shutil.copyfileobj(bundle.extractfile(filename), staged)
            staged.seek(0)
            extract = ('import sys,tarfile; tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz")'
                       '.extractall(sys.argv[1], filter="data")')
            call(command + ["run", "--rm", "--no-deps", "-T", "--entrypoint", "python",
                            "recovery-files", "-c", extract, directory], stdin=staged)
    call(command + ["run", "--rm", "--no-deps", "-T", "--entrypoint", "chown", "recovery-files",
                    "-R", "appuser:appuser", "/app/uploads", "/app/secure_storage"])


def restore(args):
    if args.file.exists() or args.identity.stat().st_mode & 0o077:
        raise ValueError("Yeni tesis ayar dosyası ve erişim kipi 600 olan yedek anahtarı kullanın.")
    with ExitStack() as stack:
        raw = stack.enter_context(tempfile.TemporaryFile())
        call(["age", "-d", "-i", str(args.identity), str(args.archive)], stdout=raw)
        raw.seek(0)
        bundle = stack.enter_context(tarfile.open(fileobj=raw, mode="r:"))
        settings = recovery_settings(args, bundle)
        for resource in (["ps", "-aq"], ["volume", "ls", "-q"], ["network", "ls", "-q"]):
            existing = call(["docker", *resource, "--filter", f"label=com.docker.compose.project={args.project}"],
                            capture_output=True, text=True).stdout.strip()
            if existing:
                raise ValueError("Geri yükleme projesi zaten kullanılıyor.")
        with os.fdopen(os.open(args.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            stream.writelines(f"{key}={value}\n" for key, value in settings.items())
        command = compose(args)
        if args.build:
            call(command + ["build", "mongo", "backend", "frontend", "gateway", "worker"])
        restore_data(command, bundle)
    print(f"Veri geri yüklendi. Kurtarma adresi {settings['HOTEL_ORIGIN']}")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    snapshot = actions.add_parser("backup")
    snapshot.add_argument("--file", type=Path, required=True)
    snapshot.add_argument("--directory", type=Path, required=True)
    snapshot.add_argument("--recipients", type=Path, required=True)
    snapshot.add_argument("--keep", type=int, default=14)
    snapshot.add_argument("--daily", action="store_true")
    snapshot.add_argument("--status-file", type=Path)
    recovery = actions.add_parser("restore")
    recovery.add_argument("--file", type=Path, required=True)
    recovery.add_argument("--archive", type=Path, required=True)
    recovery.add_argument("--identity", type=Path, required=True)
    recovery.add_argument("--source", required=True)
    recovery.add_argument("--project", required=True)
    recovery.add_argument("--host", required=True)
    recovery.add_argument("--port", type=int, required=True)
    recovery.add_argument("--build", action="store_true")
    args = parser.parse_args()
    try:
        {"backup": backup, "restore": restore}[args.action](args)
    except (ValueError, OSError, KeyError, AttributeError, tarfile.TarError, subprocess.CalledProcessError) as error:
        if args.action == "backup" and args.status_file:
            try:
                write_json(args.status_file, {"status": "failed", "at": time.time()})
            except OSError:
                print("Yedekleme durum dosyasına yazılamadı.", file=sys.stderr)
        description = str(error) if isinstance(error, ValueError) else type(error).__name__
        parser.exit(1, f"Yedekleme veya geri yükleme tamamlanamadı. {description}\n")


if __name__ == "__main__":
    main()
