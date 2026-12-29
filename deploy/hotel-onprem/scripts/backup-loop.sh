#!/usr/bin/env bash
# Her gün BACKUP_TIME saatinde yerel MongoDB yedeği alır (/backups).
# Yüklenen dosyaları (uploads) da arşivler. Arşivin bozuk olmadığını denetler.
# BACKUP_COPY_DIR verildiyse (USB disk, ağ klasörü) her yedeğin ikinci bir
# kopyasını oraya da koyar. BACKUP_KEEP_DAYS günden eski yedekleri siler.
# Sonucu /backups/.last-ok ve /backups/.last-error dosyalarına yazar; monitor
# servisi bunlara bakıp uyarı gönderir. Hiçbir bulut hizmetine yükleme yapmaz.
set -euo pipefail

: "${MONGO_URL:?MONGO_URL gerekli}"
BACKUP_TIME="${BACKUP_TIME:-03:30}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
COPY=/backups-copy

log() { echo "[$(date +%Y-%m-%dT%H:%M:%S%z)] yedek: $*"; }

copy_enabled() {
  # BACKUP_COPY_DIR boşsa compose aynı klasörü bağlar; o zaman kopya yoktur.
  [ -d "$COPY" ] && [ "$(stat -c %d:%i "$COPY")" != "$(stat -c %d:%i /backups)" ]
}

prune() {  # prune <klasör>
  find "$1" -maxdepth 1 -name 'syroce-*.archive.gz' -mtime "+${KEEP_DAYS}" -print -delete | sed 's/^/silindi: /'
  find "$1" -maxdepth 1 -name 'syroce-uploads-*.tar.gz' -mtime "+${KEEP_DAYS}" -print -delete | sed 's/^/silindi: /'
  find "$1" -maxdepth 1 -name '*.partial' -mmin +240 -delete
}

copy_out() {  # copy_out <dosya>
  local name; name="$(basename "$1")"
  cp "$1" "$COPY/$name.partial" || { echo "ikinci kopya yazılamadı: $COPY"; return 1; }
  cmp -s "$1" "$COPY/$name.partial" || { rm -f "$COPY/$name.partial"; echo "ikinci kopya bozuk yazıldı: $name"; return 1; }
  mv "$COPY/$name.partial" "$COPY/$name" || return 1
  log "ikinci kopya: $name"
}

# Her adım ayrıca denetlenir: bu fonksiyon "if" içinde çağrıldığı için
# bash'in set -e'si burada çalışmaz.
do_backup() {
  local ts tmp out up=""
  ts="$(date +%Y%m%d-%H%M%S)"
  out="/backups/syroce-${ts}.archive.gz"
  tmp="${out}.partial"
  mongodump --uri="${MONGO_URL}" --archive="${tmp}" --gzip --quiet || { echo "mongodump başarısız"; return 1; }
  gzip -t "${tmp}" || { echo "yedek arşivi bozuk"; return 1; }
  mv "${tmp}" "${out}" || return 1
  log "tamam: $(basename "${out}") ($(du -h "${out}" | cut -f1))"
  # Yüklenen dosyalar veritabanında değil, uploads biriminde durur; aynı
  # zaman damgasıyla ayrı bir arşive alınır (restore.sh ikisini birlikte açar).
  if [ -d /uploads ]; then
    up="/backups/syroce-uploads-${ts}.tar.gz"
    tar -czf "${up}.partial" -C /uploads . || { echo "dosya arşivi alınamadı"; return 1; }
    gzip -t "${up}.partial" || { echo "dosya arşivi bozuk"; return 1; }
    mv "${up}.partial" "${up}" || return 1
    log "tamam: $(basename "${up}") ($(du -h "${up}" | cut -f1))"
  fi
  prune /backups
  if copy_enabled; then
    copy_out "${out}" || return 1
    if [ -n "${up}" ]; then copy_out "${up}" || return 1; fi
    prune "$COPY"
  fi
}

run_backup() {
  local err
  if err="$(do_backup 2>&1)"; then
    printf '%s\n' "$err"
    date +%s > /backups/.last-ok
    rm -f /backups/.last-error
    return 0
  fi
  printf '%s\n' "$err"
  { date +%s; printf '%s\n' "$err" | tail -3; } > /backups/.last-error
  log "BAŞARISIZ"
  return 1
}

if [ "${1:-}" = "--now" ]; then
  run_backup
  exit $?
fi

while true; do
  now="$(date +%s)"
  target="$(date -d "today ${BACKUP_TIME}" +%s)"
  [ "${target}" -le "${now}" ] && target="$(date -d "tomorrow ${BACKUP_TIME}" +%s)"
  log "sonraki yedek ${BACKUP_TIME} (${target})"
  sleep "$(( target - now ))"
  run_backup || log "yarın tekrar denenecek"
done
