#!/usr/bin/env bash
# Syroce sağlık gözcüsü. Beş dakikada bir bakar:
#   - API veritabanıyla birlikte cevap veriyor mu
#   - arayüz açılıyor mu
#   - son 26 saatte başarılı yedek var mı, son yedek hata verdi mi
#   - yedek diskinde yer kaldı mı
# Bir sorun başlayınca, sürdükçe ALERT_REPEAT_HOURS saatte bir ve düzelince
# haber verir: ALERT_WEBHOOK_URL (ör. ücretsiz ntfy.sh konusu) ve/veya
# ALERT_EMAIL (otelin SMTP ayarlarıyla). İkisi de boşsa yalnız günlüğe yazar.
set -uo pipefail

INTERVAL="${MONITOR_INTERVAL_SECONDS:-300}"
REPEAT="$(( ${ALERT_REPEAT_HOURS:-12} * 3600 ))"
LABEL="${ALERT_LABEL:-${LAN_HOSTNAME:-Syroce}}"
API_URL="${MONITOR_API_URL:-http://backend:8001/health/ready}"
WEB_URL="${MONITOR_WEB_URL:-http://caddy:8080/}"
BK="${MONITOR_BACKUP_DIR:-/backups}"
STATE="${MONITOR_STATE_DIR:-/tmp/syroce-monitor}"
mkdir -p "$STATE"
started="$(date +%s)"

log() { echo "[$(date +%Y-%m-%dT%H:%M:%S%z)] gözcü: $*"; }

notify() {  # notify <başlık> <mesaj>
  local title="$1" body="$2" sent=0
  log "$title: $body"
  if [ -n "${ALERT_WEBHOOK_URL:-}" ]; then
    # Başlık Türkçe karakter içerdiği için RFC 2047 ile kodlanır (ntfy bunu çözer).
    if curl -fsS -m 20 -H "Title: =?UTF-8?B?$(printf '%s' "$title" | base64 -w0)?=" --data-binary "$body" "$ALERT_WEBHOOK_URL" >/dev/null; then sent=1
    else log "webhook gönderilemedi"; fi
  fi
  if [ -n "${ALERT_EMAIL:-}" ] && [ -n "${SMTP_HOST:-}" ]; then
    if ALERT_TITLE="$title" ALERT_BODY="$body" python - <<'PY'
import os, smtplib, ssl
from email.message import EmailMessage
m = EmailMessage()
m["Subject"] = os.environ["ALERT_TITLE"]
m["From"] = os.environ.get("SENDER_EMAIL") or os.environ.get("SMTP_USERNAME") or "syroce@localhost"
m["To"] = os.environ["ALERT_EMAIL"]
m.set_content(os.environ["ALERT_BODY"])
host, port = os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT") or 587)
ctx = ssl.create_default_context()
s = smtplib.SMTP_SSL(host, port, context=ctx, timeout=20) if port == 465 else smtplib.SMTP(host, port, timeout=20)
if port != 465:
    s.starttls(context=ctx)
if os.environ.get("SMTP_USERNAME"):
    s.login(os.environ["SMTP_USERNAME"], os.environ.get("SMTP_PASSWORD", ""))
s.send_message(m)
s.quit()
PY
    then sent=1; else log "e-posta gönderilemedi"; fi
  fi
  [ "$sent" -eq 1 ] || [ -z "${ALERT_WEBHOOK_URL:-}${ALERT_EMAIL:-}" ] || log "uyarı hiçbir kanaldan gitmedi"
}

# report <anahtar> <ok|fail> <açıklama>
report() {
  local result="$2" text="$3" file="$STATE/$1" now last
  now="$(date +%s)"
  if [ "$result" = ok ]; then
    if [ -f "$file" ]; then
      rm -f "$file"
      notify "Syroce düzeldi ($LABEL)" "$text"
    fi
    return
  fi
  last="$(cat "$file" 2>/dev/null || echo 0)"
  if [ $(( now - last )) -ge "$REPEAT" ]; then
    echo "$now" > "$file"
    notify "Syroce uyarı ($LABEL)" "$text"
  fi
}

check_once() {
  local body now ok_at err_at free_pct
  now="$(date +%s)"

  body="$(curl -fsS -m 10 "$API_URL" 2>/dev/null || true)"
  case "$body" in
    *'"ready"'*) report api ok "Sunucu tekrar cevap veriyor." ;;
    *'"degraded"'*) report api fail "Sunucu açık ama bazı modüller yüklenemedi: $body" ;;
    *) report api fail "Sunucu (API) cevap vermiyor ya da veritabanına ulaşamıyor. ${body:0:200}" ;;
  esac

  if curl -fsS -m 10 -o /dev/null "$WEB_URL"; then report web ok "Arayüz tekrar açılıyor."
  else report web fail "Arayüz açılmıyor (caddy veya frontend kapalı)."; fi

  ok_at="$(cat "$BK/.last-ok" 2>/dev/null || echo 0)"
  err_at="$(head -1 "$BK/.last-error" 2>/dev/null || echo 0)"
  if [ "$err_at" -gt "$ok_at" ]; then
    report backup fail "Son yedek başarısız: $(tail -n +2 "$BK/.last-error" 2>/dev/null | tr '\n' ' ' | cut -c1-300)"
  elif [ "$ok_at" -eq 0 ] && [ $(( now - started )) -lt 93600 ]; then
    :  # yeni kurulum: ilk gece yedeği henüz alınmadı
  elif [ $(( now - ok_at )) -gt 93600 ]; then
    report backup fail "Son 26 saatte başarılı yedek yok."
  else
    report backup ok "Yedek tekrar düzenli alınıyor."
  fi

  free_pct="$(df -P "$BK" | awk 'NR==2 {gsub("%","",$5); print 100-$5}')"
  if [ "${free_pct:-100}" -lt 10 ]; then report disk fail "Yedek diskinde yer azaldı: %${free_pct} boş."
  else report disk ok "Yedek diskinde yeniden yer var."; fi
}

if [ "${1:-}" = "--once" ]; then
  check_once
  exit 0
fi

if [ "${1:-}" = "--test" ]; then
  notify "Syroce deneme uyarısı ($LABEL)" "Bu bir deneme mesajıdır. Uyarılar size ulaşıyor."
  exit 0
fi

log "başladı (her ${INTERVAL} saniyede bir)"
sleep 120  # açılışta servislere zaman tanı
while true; do
  check_once
  sleep "$INTERVAL"
done
