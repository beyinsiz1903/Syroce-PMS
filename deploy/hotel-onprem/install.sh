#!/usr/bin/env bash
# Syroce PMS otel içi kurulum.
#  1) .env yoksa oluşturur, gizli anahtarları bu makinede üretir (ekrana yazmaz)
#  2) imajları bu makinede derler ve servisleri başlatır
#  3) ilk süperadmin hesabını açar; şifreyi SİZ yazarsınız, hiçbir yerde saklanmaz
set -euo pipefail
cd "$(dirname "$0")"
umask 077

say() { printf '\n==> %s\n' "$*"; }

command -v docker >/dev/null || { echo "Docker yok. Önce Docker Engine (Linux) ya da Docker Desktop kurun."; exit 1; }
docker compose version >/dev/null || { echo "docker compose eklentisi yok."; exit 1; }
command -v openssl >/dev/null || { echo "openssl gerekli."; exit 1; }

set_env() {  # set_env KEY VALUE  (değeri ekrana yazmadan .env içine koyar)
  local key="$1" value="$2" tmp
  tmp="$(mktemp .env.XXXXXX)"
  awk -v k="$key" -v v="$value" -F= 'BEGIN{done=0} $1==k {print k"="v; done=1; next} {print} END{if(!done) print k"="v}' .env >"$tmp"
  mv "$tmp" .env
}
get_env() { grep -E "^$1=" .env | head -1 | cut -d= -f2- || true; }
b64url() { base64 | tr -d '=\n' | tr '/+' '_-'; }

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

mkdir -p "$(get_env BACKUP_DIR || echo ./backups)"

say "İmajlar derleniyor (ilk seferde 10-20 dakika sürebilir)"
docker compose build

say "Servisler başlatılıyor"
docker compose up -d
echo "   API hazır olana kadar bekleniyor..."
for _ in $(seq 1 60); do
  if docker compose exec -T backend curl -fsS http://localhost:8001/api/health/liveness >/dev/null 2>&1; then
    break
  fi
  sleep 5
done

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
echo "   ÖNEMLİ: .env dosyasının bir kopyasını yedeklerden ayrı, güvenli bir yerde saklayın."
