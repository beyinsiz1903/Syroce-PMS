#!/usr/bin/env bash
# Syroce PMS otel içi kurulum.
#  1) makineyi kontrol eder (bellek, disk, port, Windows/WSL ayarları)
#  2) .env yoksa oluşturur, gizli anahtarları bu makinede üretir (ekrana yazmaz)
#  3) bu sürümün hazır imajlarını indirir ve servisleri başlatır
#  4) ilk süperadmin hesabını açar; şifreyi SİZ yazarsınız, hiçbir yerde saklanmaz
#
# Kullanım: ./install.sh            hazır imajlarla (önerilen)
#           ./install.sh --build    imajları bu makinede derleyerek
set -euo pipefail
cd "$(dirname "$0")"
umask 077
# shellcheck source=scripts/lib.sh
. scripts/lib.sh

build=0
[ "${1:-}" = "--build" ] && build=1

command -v docker >/dev/null || { echo "Docker yok. Önce Docker Engine kurun (README: Otelin ihtiyacı)."; exit 1; }
if [ "${PREFLIGHT_IGNORE:-0}" != "1" ]; then
  PREFLIGHT_BUILD="$build" scripts/preflight.sh
fi

if [ ! -f .env ]; then
  say ".env oluşturuluyor"
  cp .env.example .env
  read -r -p "Otel içi adres [pms.otel.local]: " host || true
  host="${host:-pms.otel.local}"
  set_env LAN_HOSTNAME "$host"
  set_env CORS_ORIGINS "https://$host"
fi
chmod 600 .env

for key in JWT_SECRET CM_CREDENTIAL_KEY CM_MASTER_KEY_CURRENT FIELD_ENCRYPTION_PEPPER; do
  if [ -z "$(get_env "$key")" ]; then
    set_env "$key" "$(openssl rand -hex 32)"
    echo "   $key üretildi"
  fi
done
if [ -z "$(get_env VAPID_PRIVATE_KEY)" ]; then
  pem="$(mktemp)"
  openssl ecparam -name prime256v1 -genkey -noout -out "$pem" 2>/dev/null
  set_env VAPID_PUBLIC_KEY "$(openssl ec -in "$pem" -outform DER 2>/dev/null | tail -c 65 | b64url)"
  set_env VAPID_PRIVATE_KEY "$(openssl ec -in "$pem" -outform DER 2>/dev/null | head -c 39 | tail -c 32 | b64url)"
  rm -f "$pem"
  echo "   VAPID anahtarları üretildi"
fi

if [ -z "$(get_env SYROCE_VERSION)" ]; then
  set_env SYROCE_VERSION "$(git -C ../.. rev-parse HEAD)"
fi
echo "   Sürüm: $(get_env SYROCE_VERSION)"

mkdir -p "$(get_env BACKUP_DIR || echo ./backups)"
copy_dir="$(get_env BACKUP_COPY_DIR)"
if [ -n "$copy_dir" ] && ! mkdir -p "$copy_dir" 2>/dev/null; then
  echo "   UYARI: ikinci yedek klasörü açılamadı: $copy_dir (disk takılı mı?)"
fi

if [ "$build" -eq 1 ]; then
  set_env COMPOSE_FILE "docker-compose.yml:docker-compose.build.yml"
fi

if build_mode; then
  say "İmajlar bu makinede derleniyor (10-20 dakika sürebilir)"
  docker compose build
  docker compose pull --ignore-buildable mongo redis caddy backup
else
  say "Hazır imajlar indiriliyor"
  if ! docker compose pull; then
    echo
    echo "İmajlar indirilemedi. Olası nedenler:"
    echo " - internet bağlantısı ya da güvenlik duvarı ghcr.io adresini engelliyor"
    echo " - bu sürümün imajı henüz yayınlanmadı (yeni bir sürümse yarım saat sonra deneyin)"
    echo "Makinede derlemek isterseniz: ./install.sh --build"
    exit 1
  fi
fi

say "Servisler başlatılıyor"
docker compose up -d
echo "   Sistem hazır olana kadar bekleniyor..."
if ! wait_healthy; then
  echo "Sistem açılmadı. Günlük için: docker compose logs --tail=100 backend"
  exit 1
fi

say "İlk süperadmin"
read -r -p "Süperadmin e-postası: " admin_email
read -r -p "Otelin adı: " hotel_name
if docker compose exec -T backend python scripts/bootstrap_superadmin.py check --email "$admin_email" >/dev/null 2>&1; then
  echo "   Bu hesap zaten var, atlanıyor."
else
  docker compose exec backend python scripts/bootstrap_superadmin.py create \
    --email "$admin_email" --create-tenant "$hotel_name" \
    --addon-modules "$(get_env SYROCE_ADDON_MODULES)"
fi

say "Kurulum bitti"
echo "   Adres: https://$(get_env LAN_HOSTNAME)"
[ -n "$(get_env ALERT_WEBHOOK_URL)$(get_env ALERT_EMAIL)" ] || \
  echo "   Uyarılar kapalı: sorun olunca haber almak için README: Uyarılar."
[ -n "$copy_dir" ] || \
  echo "   Yedeğin ikinci kopyası kapalı: .env içinde BACKUP_COPY_DIR (README: Yedek)."
echo "   ÖNEMLİ: .env dosyasının bir kopyasını yedeklerden ayrı, güvenli bir yerde saklayın."
