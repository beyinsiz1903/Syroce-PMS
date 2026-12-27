#!/usr/bin/env bash
# Yeni sürüme geçiş: önce yedek, sonra kodu çek, derle, yeniden başlat.
# Kullanım: ./update.sh            (main dalının son hali)
#           ./update.sh <git-etiketi-veya-sha>
set -euo pipefail
cd "$(dirname "$0")"

echo "==> Güncelleme öncesi yedek"
docker compose run --rm --entrypoint /bin/bash backup /scripts/backup-loop.sh --now

echo "==> Kod güncelleniyor"
git -C ../.. fetch --tags origin
if [ -n "${1:-}" ]; then
  git -C ../.. checkout --detach "$1"
else
  git -C ../.. checkout main && git -C ../.. pull --ff-only origin main
fi

echo "==> Derleniyor ve yeniden başlatılıyor"
docker compose build
docker compose up -d
docker compose ps
echo "Sorun olursa: önceki sürüme 'git checkout <eski-sha>' ile dönüp ./update.sh <eski-sha>,"
echo "veri gerekiyorsa ./restore.sh backups/<son-yedek>.archive.gz"
