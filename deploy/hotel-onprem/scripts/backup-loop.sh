#!/usr/bin/env bash
# Her gün BACKUP_TIME saatinde yerel MongoDB yedeği alır (/backups).
# BACKUP_KEEP_DAYS günden eski yedekleri siler. Hiçbir yere yükleme yapmaz.
set -euo pipefail

: "${MONGO_URL:?MONGO_URL gerekli}"
BACKUP_TIME="${BACKUP_TIME:-03:30}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"

log() { echo "[$(date +%Y-%m-%dT%H:%M:%S%z)] yedek: $*"; }

do_backup() {
  local ts tmp out
  ts="$(date +%Y%m%d-%H%M%S)"
  out="/backups/syroce-${ts}.archive.gz"
  tmp="${out}.partial"
  mongodump --uri="${MONGO_URL}" --archive="${tmp}" --gzip --quiet
  mv "${tmp}" "${out}"
  log "tamam: $(basename "${out}") ($(du -h "${out}" | cut -f1))"
  find /backups -maxdepth 1 -name 'syroce-*.archive.gz' -mtime "+${KEEP_DAYS}" -print -delete | sed 's/^/silindi: /'
  find /backups -maxdepth 1 -name '*.partial' -mmin +240 -delete
}

if [ "${1:-}" = "--now" ]; then
  do_backup
  exit 0
fi

while true; do
  now="$(date +%s)"
  target="$(date -d "today ${BACKUP_TIME}" +%s)"
  [ "${target}" -le "${now}" ] && target="$(date -d "tomorrow ${BACKUP_TIME}" +%s)"
  log "sonraki yedek ${BACKUP_TIME} (${target})"
  sleep "$(( target - now ))"
  do_backup || log "BAŞARISIZ, yarın tekrar denenecek"
done
