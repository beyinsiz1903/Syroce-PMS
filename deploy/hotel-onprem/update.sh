#!/usr/bin/env bash
# Yeni sürüme geçiş.
#  1) hedef sürümün hazır imajlarını indirir (indirilemezse hiçbir şey değişmez)
#  2) yedek alır
#  3) yeni sürümü açar ve gerçekten çalıştığını kontrol eder
#  4) açılmazsa kendiliğinden önceki sürüme döner
#
# Kullanım: ./update.sh <sürüm>   belirli bir sürüm (commit kimliği ya da etiket)
#           ./update.sh           ana daldaki son sürüm (önce sorar)
set -euo pipefail
cd "$(dirname "$0")"
umask 077
# shellcheck source=scripts/lib.sh
. scripts/lib.sh

[ -f .env ] || { echo ".env yok; önce ./install.sh çalıştırın."; exit 1; }

if ! git -C ../.. diff --quiet || ! git -C ../.. diff --cached --quiet; then
  echo "Depodaki dosyalarda elle yapılmış değişiklik var; güncelleme bunları silebilir."
  git -C ../.. status --short
  echo "Ayarlar yalnız .env içinde tutulmalı. Değişiklikleri geri alıp tekrar deneyin."
  exit 1
fi

say "Sürüm bilgisi alınıyor"
git -C ../.. fetch --tags origin
target="${1:-}"
if [ -z "$target" ]; then
  target="$(git -C ../.. rev-parse origin/main)"
  echo "   Ana daldaki son sürüm: $target ($(git -C ../.. log -1 --format=%cs origin/main))"
  read -r -p "Bu sürüme geçilsin mi? [e/H]: " answer
  case "$answer" in e|E|evet|EVET) ;; *) echo "Vazgeçildi."; exit 1 ;; esac
fi
new="$(git -C ../.. rev-parse --verify "${target}^{commit}")" || { echo "Sürüm bulunamadı: $target"; exit 1; }
cur="$(get_env SYROCE_VERSION)"
cur="${cur:-$(git -C ../.. rev-parse HEAD)}"
if [ "$new" = "$cur" ]; then
  echo "Zaten bu sürümdesiniz: $cur"
  exit 0
fi
echo "   Şimdiki sürüm: $cur"
echo "   Yeni sürüm:    $new"

if build_mode; then
  say "Yeni sürüm derleniyor (makinede derleme modu)"
  git -C ../.. checkout --detach "$new"
  if ! docker compose build; then
    git -C ../.. checkout --detach "$cur"
    echo "Derleme başarısız; hiçbir şey değişmedi."
    exit 1
  fi
else
  say "Yeni sürümün imajları indiriliyor"
  if ! SYROCE_VERSION="$new" docker compose pull backend worker beat frontend monitor; then
    echo "İmajlar indirilemedi; hiçbir şey değişmedi."
    echo "Yeni bir sürümse yayınlanması yarım saat kadar sürebilir."
    exit 1
  fi
fi

say "Güncelleme öncesi yedek"
docker compose run --rm --entrypoint /bin/bash backup /scripts/backup-loop.sh --now
backup_dir="$(get_env BACKUP_DIR)"
last_backup="$(find "${backup_dir:-./backups}" -maxdepth 1 -name 'syroce-2*.archive.gz' -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -1 | cut -d' ' -f2-)"

say "Yeni sürüm açılıyor"
git -C ../.. checkout --detach "$new"
set_env SYROCE_VERSION "$new"
docker compose up -d --remove-orphans
if wait_healthy; then
  say "Güncelleme bitti: $new"
  exit 0
fi

say "Yeni sürüm açılmadı, önceki sürüme dönülüyor"
docker compose logs --tail=60 backend > "update-hata-$(date +%Y%m%d-%H%M%S).log" 2>&1 || true
git -C ../.. checkout --detach "$cur"
set_env SYROCE_VERSION "$cur"
if build_mode; then docker compose build; fi
docker compose up -d --remove-orphans
if wait_healthy; then
  echo "Önceki sürüm ($cur) yeniden çalışıyor."
else
  echo "Önceki sürüm de açılmadı. Destek ekibine haber verin."
fi
echo "Yeni sürüm veritabanında değişiklik yaptıysa, güncelleme öncesi yedeğe dönmek için:"
echo "   ./restore.sh ${last_backup:-backups/<son-yedek>.archive.gz}"
echo "Hata günlüğü bu klasöre update-hata-*.log olarak kaydedildi."
exit 1
