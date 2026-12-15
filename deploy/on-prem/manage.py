#!/usr/bin/env python3
"""Install and operate an independent hotel instance. Run on the hotel server."""

import argparse
import base64
import getpass
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent


def encode(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def vapid_keys():
    pem = subprocess.check_output(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout"])
    private = subprocess.check_output(
        ["openssl", "ec", "-outform", "DER"], input=pem, stderr=subprocess.DEVNULL
    )
    public = subprocess.check_output(
        ["openssl", "ec", "-pubout", "-outform", "DER"], input=pem, stderr=subprocess.DEVNULL
    )
    if private[2:7] != b"\x02\x01\x01\x04\x20" or public[-65] != 4:
        raise ValueError("OpenSSL, P-256 VAPID anahtarını beklenen biçimde üretmedi.")
    return encode(private[7:39]), encode(public[-65:])


def revision():
    packed = HERE / "REVISION"
    if packed.exists():
        return packed.read_text().strip()
    return subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip()


def configure(args):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,25}", args.slug):
        raise ValueError("Tesis kısa adı 2–26 karakter ve yalnızca küçük harf, rakam veya tire olmalı.")
    if len(args.host) > 253 or not re.fullmatch(
        r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}", args.host
    ):
        raise ValueError("Tesis için geçerli, küçük harfli bir alan adı girin.")
    if args.pilot_port and (not 1024 <= args.pilot_port <= 65535 or not args.host.endswith(".test")):
        raise ValueError("Yerel pilot için .test adresi ve 1024–65535 arası boş port kullanın.")
    if args.pilot_port and args.tunnel:
        raise ValueError("Yerel pilot ayarı Cloudflare üzerinden yayımlanamaz.")
    token = getpass.getpass("Bu tesise ait Cloudflare tünel belirteci: ").strip() if args.tunnel else ""
    if args.tunnel and not re.fullmatch(r"[A-Za-z0-9+/=_-]+", token):
        raise ValueError("Cloudflare tünel belirteci eksik veya beklenen biçimde değil.")
    private, public = vapid_keys()
    values = {
        "COMPOSE_PROJECT_NAME": f"syroce-{args.slug}",
        "APP_REVISION": revision(),
        "HOTEL_HOST": args.host,
        "HOTEL_ORIGIN": f"https://{args.host}" + (f":{args.pilot_port}" if args.pilot_port else ""),
        "PILOT_PORT": str(args.pilot_port or ""),
        "TUNNEL_TOKEN": token,
        "JWT_SECRET": secrets.token_hex(48),
        "SESSION_SECRET": secrets.token_hex(48),
        "CM_MASTER_KEY_CURRENT": secrets.token_hex(48),
        "MONGO_ROOT_PASSWORD": secrets.token_hex(32),
        "MONGO_APP_PASSWORD": secrets.token_hex(32),
        "MONGO_REPLICA_KEY": secrets.token_hex(48),
        "VAPID_PRIVATE_KEY": private,
        "VAPID_PUBLIC_KEY": public,
    }
    if not re.fullmatch(r"[0-9a-f]{40}", values["APP_REVISION"]):
        raise ValueError("Geçerli bir uygulama sürümü bulunamadı.")
    with os.fdopen(os.open(args.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        stream.writelines(f"{key}={value}\n" for key, value in values.items())
    print(f"Tesis yapılandırıldı. Giriş adresi {values['HOTEL_ORIGIN']}")


def compose(args):
    if not args.file.is_file():
        raise ValueError("Önce configure ile tesis ayarlarını oluşturun.")
    if args.file.stat().st_mode & 0o077:
        raise ValueError("Tesis ayar dosyası için çalışma izni 600 olmalı.")
    values = dict(line.split("=", 1) for line in args.file.read_text().splitlines() if line)
    result = subprocess.run(["docker", "compose", "version"], capture_output=True, check=False)
    if result.returncode == 0:
        command = ["docker", "compose"]
    elif shutil.which("docker-compose"):
        command = ["docker-compose"]
    else:
        raise ValueError("Docker Compose kurulumu bulunamadı.")
    command += ["--env-file", str(args.file.resolve()), "-f", str(HERE / "compose.yaml")]
    if values["PILOT_PORT"]:
        command += ["-f", str(HERE / "compose.pilot.yaml")]
    if values["TUNNEL_TOKEN"]:
        command += ["--profile", "tunnel"]
    return command


def bootstrap(args, command):
    import json

    password = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else getpass.getpass("İlk yönetici parolası: ")
    if not args.password_stdin and password != getpass.getpass("İlk yönetici parolası tekrar: "):
        raise ValueError("Girilen parolalar eşleşmiyor.")
    if len(password) < 12 or len(password.encode()) > 72:
        raise ValueError("İlk yönetici parolası en az 12 karakter ve en çok 72 bayt olmalı.")
    source = (HERE / "bootstrap_hotel.py").read_text()
    inputs = json.dumps({"hotel": args.hotel, "name": args.name, "email": args.email, "password": password, "tier": args.tier})
    subprocess.run(command + ["exec", "-T", "backend", "python", "-c", source],
                   input=inputs, text=True, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, default=HERE / "hotel.env")
    actions = parser.add_subparsers(dest="action", required=True)
    first = actions.add_parser("configure")
    first.add_argument("--slug", required=True)
    first.add_argument("--host", required=True)
    first.add_argument("--tunnel", action="store_true")
    first.add_argument("--pilot-port", type=int)
    for action in ("build", "start", "status", "stop", "pilot-ca"):
        actions.add_parser(action)
    admin = actions.add_parser("bootstrap")
    admin.add_argument("--hotel", required=True)
    admin.add_argument("--name", required=True)
    admin.add_argument("--email", required=True)
    admin.add_argument("--tier", choices=("basic", "professional", "enterprise"), required=True)
    admin.add_argument("--password-stdin", action="store_true")
    args = parser.parse_args()
    if args.action == "configure":
        configure(args)
        return
    command = compose(args)
    if args.action == "bootstrap":
        bootstrap(args, command)
        return
    invocation = {
        "build": ["build", "mongo", "backend", "frontend", "gateway", "worker"],
        "start": ["up", "-d", "--no-build", "--wait", "--wait-timeout", "300"],
        "status": ["ps"],
        "stop": ["stop"],
        "pilot-ca": ["exec", "-T", "gateway", "cat", "/data/caddy/pki/authorities/local/root.crt"],
    }[args.action]
    subprocess.run(command + invocation, check=True)


if __name__ == "__main__":
    try:
        main()
    except (FileExistsError, FileNotFoundError, ValueError, subprocess.CalledProcessError) as err:
        # Do not render subprocess arguments, which may contain installation details.
        print("Kurulum işlemi tamamlanamadı. " + (str(err) if isinstance(err, ValueError) else
              "Önceki araç çıktısını ve tesis dosyasını kontrol edin."), file=sys.stderr)
        sys.exit(1)
