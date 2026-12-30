#!/usr/bin/env python3
"""Recover or create the Syroce super-admin account on any MongoDB.

Break-glass tool for an operator who can no longer sign in as super-admin,
for example after the database moved to a new server, or for the first
super-admin on a fresh hotel installation.

It NEVER contains, generates, prints or stores a password. The password is
typed at an interactive prompt (asked twice), or read once from the
SYROCE_ADMIN_PASSWORD environment variable for unattended installs. Only a
bcrypt hash reaches the database.

Run it with the SAME environment as the running API (MONGO_URL, DB_NAME,
CM_MASTER_KEY_CURRENT, FIELD_ENCRYPTION_PEPPER ...). Otherwise the encrypted
e-mail index is written with the wrong key and the login still fails.

    # Docker install (hotel bundle):
    docker compose exec backend python scripts/bootstrap_superadmin.py check --email info@syroce.com

    # Bare-metal / Mac install, from the backend folder:
    set -a; . /path/to/runtime.env; set +a
    python scripts/bootstrap_superadmin.py check --email info@syroce.com

Commands
--------
  check            Read-only diagnosis: does the account exist, can it be
                   found with the current keys, is it active, is 2FA on.
  create           Create the super-admin (fails if it already exists).
  reset-password   Set a new password on an existing account and sign out
                   its old sessions. Repairs the e-mail search index if the
                   account was only found by decrypting. --clear-2fa also
                   turns off two-factor sign-in.
  development-hotel  Mark an artificial hotel as the platform's development
                   hotel: every module and add-on is always open there,
                   whatever its plan. --off removes the marker. NEVER use it
                   for a real hotel.

Exit codes: 0 ok, 2 usage/env error, 3 database unreachable, 4 not found,
5 already exists, 6 key mismatch that this tool cannot repair.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
import uuid
from datetime import UTC, datetime
from urllib.parse import urlsplit

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.dirname(_HERE)
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

MIN_PASSWORD_LEN = 12
# Passwords that are published in this public repository or its assets.
# Never accept them for a real account.
_PUBLIC_PASSWORDS = {"demo123", "staff123", "syroce2026", "syroce2025"}

_TENANT_MODULES = [
    "pms",
    "reports",
    "invoices",
    "ai",
    "channel_manager",
    "rms",
    "housekeeping",
    "reservation_calendar",
    "loyalty",
    "marketplace",
    "maintenance",
    "night_audit",
    "folio_management",
    "cost_management",
    "sales_crm",
    "group_sales",
    "gm_dashboards",
    "mobile_housekeeping",
    "rate_management",
    "basic_reporting",
    "revenue_management",
    "advanced_analytics",
]

# Paid add-ons. A new hotel gets each one explicitly: closed unless it is
# listed in --addon-modules (or SYROCE_ADDON_MODULES in .env), so nothing
# that needs a licence opens by itself and every add-on follows one rule.
ADDON_MODULES = ("spa", "pos_fnb", "golf", "hr")


def parse_addon_modules(value: str | None) -> dict[str, bool]:
    wanted = {part.strip().lower() for part in (value or "").split(",") if part.strip()}
    unknown = sorted(wanted - set(ADDON_MODULES))
    if unknown:
        raise SystemExit(f"HATA: bilinmeyen ek modül: {', '.join(unknown)}. Geçerli olanlar: {', '.join(ADDON_MODULES)}")
    return {key: key in wanted for key in ADDON_MODULES}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _mask_email(value: object) -> str:
    if not isinstance(value, str) or "@" not in value:
        return "(okunamadı)"
    local, _, domain = value.partition("@")
    return f"{local[:1]}***@{domain}"


def _is_ciphertext(value: object) -> bool:
    return isinstance(value, str) and (value.startswith("SYR1:") or value.startswith("aes256gcm:"))


def _pepper_source() -> str:
    if os.environ.get("FIELD_ENCRYPTION_PEPPER"):
        return "FIELD_ENCRYPTION_PEPPER"
    if os.environ.get("CM_MASTER_KEY_CURRENT"):
        return "CM_MASTER_KEY_CURRENT"
    return "GELİŞTİRME VARSAYILANI (üretimde kullanılmamalı)"


def _read_password() -> str:
    pw = os.environ.pop("SYROCE_ADMIN_PASSWORD", None)
    if pw is None:
        if not sys.stdin.isatty():
            raise SystemExit("HATA: Şifre için etkileşimli terminal gerekli (ya da SYROCE_ADMIN_PASSWORD verin).")
        pw = getpass.getpass("Yeni şifre: ")
        again = getpass.getpass("Yeni şifre (tekrar): ")
        if pw != again:
            raise SystemExit("HATA: Şifreler aynı değil.")
    if len(pw) < MIN_PASSWORD_LEN:
        raise SystemExit(f"HATA: Şifre en az {MIN_PASSWORD_LEN} karakter olmalı.")
    if pw.strip().lower() in _PUBLIC_PASSWORDS:
        raise SystemExit("HATA: Bu şifre herkese açık depoda geçiyor, başka bir şifre seçin.")
    return pw


async def _connect():
    from motor.motor_asyncio import AsyncIOMotorClient

    url = os.environ.get("MONGO_URL")
    if not url:
        print("HATA: MONGO_URL ortam değişkeni yok. API'nin ortam dosyasını yükleyip tekrar çalıştırın.", file=sys.stderr)
        raise SystemExit(2)
    db_name = os.environ.get("DB_NAME") or (urlsplit(url).path.lstrip("/") or "hotel_pms")
    client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=15_000)
    try:
        await client.admin.command("ping")
    except Exception as exc:  # noqa: BLE001
        print(f"HATA: MongoDB'ye bağlanılamadı ({type(exc).__name__}).", file=sys.stderr)
        raise SystemExit(3) from exc
    host = urlsplit(url).hostname or "?"
    print(f"Veritabanı: {host} / {db_name}")
    return client, client[db_name]


def hash_password(password: str) -> str:
    # Same bcrypt context the API uses (core.security.hash_password), without
    # importing core.security, which also needs JWT_SECRET.
    from core._pwd import BcryptContext

    return BcryptContext().hash(password)


def _crypto():
    from security.field_encryption import get_field_encryption_service

    return get_field_encryption_service()


async def _find_user(db, email: str):
    """Return (user_doc, how) where how is 'index', 'plaintext', 'decrypt' or None."""
    svc = _crypto()
    target = email.strip().lower()
    doc = await db.users.find_one({"_hash_email": svc.compute_search_hash(target)})
    if doc:
        return doc, "index"
    doc = await db.users.find_one({"email": target})
    if doc:
        return doc, "plaintext"
    # Slow path: the index may have been written with another pepper.
    async for cand in db.users.find({"email": {"$type": "string"}}):
        value = cand.get("email")
        if _is_ciphertext(value):
            plain = svc.decrypt_value(value)
            if isinstance(plain, str) and plain.strip().lower() == target:
                return cand, "decrypt"
    return None, None


async def _key_health(db) -> tuple[int, int]:
    """Count encrypted user e-mails, and how many the current key can decrypt."""
    svc = _crypto()
    total = readable = 0
    async for cand in db.users.find({"email": {"$type": "string"}}, {"email": 1}):
        if _is_ciphertext(cand.get("email")):
            total += 1
            if not _is_ciphertext(svc.decrypt_value(cand["email"])):
                readable += 1
    return total, readable


async def cmd_check(args) -> int:
    client, db = await _connect()
    try:
        print(f"Arama anahtarı kaynağı: {_pepper_source()}")
        tenants = await db.tenants.count_documents({})
        users = await db.users.count_documents({})
        supers = await db.users.count_documents({"role": "super_admin"})
        print(f"Oteller (tenant): {tenants}   Kullanıcılar: {users}   Süperadmin: {supers}")
        total, readable = await _key_health(db)
        if total:
            print(f"Şifreli e-posta: {total}, şu anki anahtarla okunabilen: {readable}")
            if readable == 0:
                print("UYARI: Hiçbir e-posta çözülemiyor. Sunucudaki CM_MASTER_KEY_CURRENT, verinin")
                print("       yazıldığı anahtarla aynı değil. Eski anahtarı bulup geri koymak gerekir;")
                print("       aksi halde misafir/rezervasyon kişisel verileri de okunamaz.")

        user, how = await _find_user(db, args.email)
        if not user:
            print(f"SONUÇ: {_mask_email(args.email)} bu veritabanında YOK.")
            if users == 0:
                print("       Veritabanı boş. 'create --create-tenant \"Otel Adı\"' ile ilk hesabı açın.")
            else:
                print("       'create' ile oluşturabilirsiniz.")
            return 4

        tenant = await db.tenants.find_one({"id": user.get("tenant_id")}, {"hotel_id": 1, "name": 1})
        print(f"SONUÇ: hesap bulundu (yol: {how}).")
        print(f"  rol={user.get('role')}  aktif={user.get('is_active', True)}  2FA={bool(user.get('two_factor_enabled'))}")
        print(f"  otel={(tenant or {}).get('name', '?')} hotel_id={(tenant or {}).get('hotel_id', '?')}  kullanıcı_adı={'var' if user.get('username') else 'yok'}")
        if how == "decrypt":
            print("  NEDEN: e-posta arama dizini başka bir anahtarla yazılmış; giriş bu yüzden bulamıyor.")
            print("         'reset-password' dizini şu anki anahtarla yeniden yazar.")
        if user.get("role") != "super_admin":
            print("  UYARI: rol super_admin değil.")
        if user.get("is_active") is False:
            print("  UYARI: hesap pasif.")
        return 0
    finally:
        client.close()


async def _resolve_tenant(db, args):
    if args.tenant_id:
        t = await db.tenants.find_one({"id": args.tenant_id})
        if not t:
            raise SystemExit(f"HATA: tenant {args.tenant_id} bulunamadı.")
        return t
    if args.hotel_id:
        t = await db.tenants.find_one({"hotel_id": str(args.hotel_id)})
        if not t:
            raise SystemExit(f"HATA: hotel_id {args.hotel_id} bulunamadı.")
        return t
    if args.create_tenant:
        from core.hotel_ids import generate_unique_hotel_id

        addons = parse_addon_modules(getattr(args, "addon_modules", None))

        hotel_id = await generate_unique_hotel_id(db)
        while hotel_id == "100001":  # reserved for the public demo hotel
            hotel_id = await generate_unique_hotel_id(db)
        tenant = {
            "id": str(uuid.uuid4()),
            "hotel_id": hotel_id,
            "name": args.create_tenant,
            "property_name": args.create_tenant,
            "property_type": "hotel",
            "contact_email": args.email.strip().lower(),
            "subscription_status": "active",
            "subscription_tier": "enterprise",
            "plan": "enterprise",
            "modules": {**dict.fromkeys(_TENANT_MODULES, True), **addons},
            "features": {},
            **({"is_development": True} if getattr(args, "development", False) else {}),
            "created_at": _now(),
            "created_by": "bootstrap_superadmin",
        }
        await db.tenants.insert_one(tenant)
        print(f"Yeni otel oluşturuldu: {args.create_tenant} (hotel_id={hotel_id})")
        return tenant
    count = await db.tenants.count_documents({})
    if count == 1:
        return await db.tenants.find_one({})
    print("HATA: Hangi otele bağlanacağı belli değil. --hotel-id, --tenant-id ya da --create-tenant verin.", file=sys.stderr)
    async for t in db.tenants.find({}, {"id": 1, "hotel_id": 1, "name": 1}).limit(20):
        print(f"  hotel_id={t.get('hotel_id')}  tenant_id={t.get('id')}  ad={t.get('name')}", file=sys.stderr)
    raise SystemExit(2)


async def cmd_create(args) -> int:
    client, db = await _connect()
    try:
        email = args.email.strip().lower()
        existing, how = await _find_user(db, email)
        if existing:
            print(f"HATA: {_mask_email(email)} zaten var (yol: {how}). Şifre için 'reset-password' kullanın.", file=sys.stderr)
            return 5
        # Şifre otel kaydından önce alınır: reddedilen ya da eşleşmeyen bir
        # şifre --create-tenant ile yarım kalmış, yöneticisiz bir otel bırakmasın.
        password = _read_password()
        tenant = await _resolve_tenant(db, args)
        tenant_created_here = tenant.get("created_by") == "bootstrap_superadmin" and bool(args.create_tenant)
        tenant_id = tenant.get("id") or tenant.get("tenant_id") or str(tenant.get("_id"))
        username = (args.username or "").strip().lower() or None
        if username and await db.users.find_one({"tenant_id": tenant_id, "username": username}):
            print(f"HATA: bu otelde '{username}' kullanıcı adı dolu.", file=sys.stderr)
            return 5

        from security.encrypted_lookup import encrypt_user_doc

        now = _now()
        doc = {
            "id": str(uuid.uuid4()),
            "tenant_id": tenant_id,
            "agency_id": None,
            "email": email,
            "name": args.name or "Sistem Yöneticisi",
            "role": "super_admin",
            "phone": "",
            "is_active": True,
            "email_verified": True,
            "email_verified_at": now,
            "hashed_password": hash_password(password),
            "created_at": now,
            "created_by": "bootstrap_superadmin",
        }
        if username:
            doc["username"] = username
        del password
        try:
            await db.users.insert_one(encrypt_user_doc(doc))
        except Exception:
            if tenant_created_here:
                await db.tenants.delete_one({"id": tenant_id})
                print("Süperadmin yazılamadı; az önce açılan otel kaydı geri alındı.", file=sys.stderr)
            raise
        if tenant_created_here and tenant.get("is_development"):
            await _prepare_accounting(db, tenant_id)
            print("       Geliştirme oteli: bütün modüller her zaman açık.")
        print(f"TAMAM: süperadmin oluşturuldu: {_mask_email(email)}, otel hotel_id={tenant.get('hotel_id')}")
        if username:
            print(f"       Otel ID {tenant.get('hotel_id')} + kullanıcı adı '{username}' ile de giriş yapılabilir.")
        return 0
    finally:
        client.close()


async def cmd_development_hotel(args) -> int:
    client, db = await _connect()
    try:
        tenant = await db.tenants.find_one({"hotel_id": str(args.hotel_id)}, {"id": 1, "name": 1, "property_name": 1})
        if not tenant:
            print(f"HATA: hotel_id {args.hotel_id} bulunamadı.", file=sys.stderr)
            return 4
        name = tenant.get("property_name") or tenant.get("name") or "?"
        if args.off:
            await db.tenants.update_one({"_id": tenant["_id"]}, {"$set": {"is_development": False}})
            print(f"TAMAM: {name} artık geliştirme oteli değil; modülleri yeniden paketine ve ek modüllerine göre açılır.")
            return 0
        await db.tenants.update_one({"_id": tenant["_id"]}, {"$set": {"is_development": True}})
        await _prepare_accounting(db, tenant["id"])
        print(f"TAMAM: {name} geliştirme oteli oldu; bütün modüller her zaman açık.")
        return 0
    finally:
        client.close()


async def _prepare_accounting(db, tenant_id: str) -> None:
    from core.development_tenant import prepare_development_accounting

    await prepare_development_accounting(db, tenant_id, actor="bootstrap_superadmin")


async def cmd_reset(args) -> int:
    client, db = await _connect()
    try:
        user, how = await _find_user(db, args.email)
        if not user:
            print(f"HATA: {_mask_email(args.email)} bulunamadı. 'create' kullanın.", file=sys.stderr)
            return 4
        password = _read_password()

        svc = _crypto()
        update: dict = {
            "$set": {
                "hashed_password": hash_password(password),
                "is_active": True,
                "password_changed_at": _now(),
                "requires_password_change": False,
            },
            "$max": {"tokens_invalid_before": datetime.now(UTC).timestamp()},
        }
        del password
        if how in ("decrypt", "plaintext"):
            update["$set"]["_hash_email"] = svc.compute_search_hash(args.email.strip().lower())
        if args.make_super_admin and user.get("role") != "super_admin":
            update["$set"]["role"] = "super_admin"
        if args.clear_2fa:
            update["$set"]["two_factor_enabled"] = False
            update["$unset"] = {
                "two_factor_secret_enc": "",
                "two_factor_secret": "",
                "two_factor_backup_codes": "",
            }
        res = await db.users.update_one({"_id": user["_id"]}, update)
        if res.matched_count != 1:
            print("HATA: güncelleme yapılamadı.", file=sys.stderr)
            return 6
        print(f"TAMAM: {_mask_email(args.email)} için şifre yenilendi, eski oturumlar kapatıldı.")
        if how in ("decrypt", "plaintext"):
            print("       E-posta arama dizini şu anki anahtarla yeniden yazıldı.")
        if args.clear_2fa:
            print("       İki adımlı doğrulama kapatıldı; girişten sonra yeniden açın.")
        return 0
    finally:
        client.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Syroce süperadmin kurtarma / ilk kurulum aracı")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="Salt okunur teşhis")
    p_check.add_argument("--email", required=True)

    p_create = sub.add_parser("create", help="Süperadmin oluştur")
    p_create.add_argument("--email", required=True)
    p_create.add_argument("--name", default=None)
    p_create.add_argument("--username", default=None, help="Otel ID + kullanıcı adı ile giriş için")
    group = p_create.add_mutually_exclusive_group()
    group.add_argument("--tenant-id")
    group.add_argument("--hotel-id")
    group.add_argument("--create-tenant", metavar="OTEL_ADI")
    p_create.add_argument(
        "--addon-modules",
        default=os.environ.get("SYROCE_ADDON_MODULES", ""),
        help="Yeni otelde açılacak ek modüller, virgülle: " + ",".join(ADDON_MODULES) + " (boşsa hepsi kapalı)",
    )

    p_create.add_argument(
        "--development",
        action="store_true",
        help="Yeni otel yapay geliştirme oteli olsun: bütün modüller her zaman açık. Gerçek otelde KULLANMAYIN",
    )

    p_dev = sub.add_parser("development-hotel", help="Yapay oteli geliştirme oteli olarak işaretle (gerçek otelde KULLANMAYIN)")
    p_dev.add_argument("--hotel-id", required=True)
    p_dev.add_argument("--off", action="store_true", help="İşareti kaldır")

    p_reset = sub.add_parser("reset-password", help="Var olan hesabın şifresini yenile")
    p_reset.add_argument("--email", required=True)
    p_reset.add_argument("--clear-2fa", action="store_true")
    p_reset.add_argument("--make-super-admin", action="store_true")

    args = parser.parse_args(argv)
    if getattr(args, "development", False) and not args.create_tenant:
        parser.error("--development yalnız --create-tenant ile kullanılır")
    handler = {"check": cmd_check, "create": cmd_create, "reset-password": cmd_reset, "development-hotel": cmd_development_hotel}[args.cmd]
    return asyncio.run(handler(args))


if __name__ == "__main__":
    sys.exit(main())
