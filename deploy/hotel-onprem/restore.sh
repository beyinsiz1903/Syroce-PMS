#!/usr/bin/env bash
# Bir yedeği geri yükler. Mevcut veritabanının ÜZERİNE yazar (--drop).
# Kullanım: ./restore.sh backups/syroce-20270101-033000.archive.gz
set -euo pipefail
cd "$(dirname "$0")"

archive="${1:?Yedek dosyası verin}"
[ -f "$archive" ] || { echo "Dosya yok: $archive"; exit 1; }
db_name="$(grep -E '^DB_NAME=' .env | cut -d= -f2-)"
db_name="${db_name:-syroce_hotel}"

echo "UYARI: '$db_name' veritabanı '$archive' içeriğiyle DEĞİŞTİRİLECEK."
echo "Yedek, bu kurulumun .env anahtarlarıyla alınmış olmalı; yoksa kişisel veriler okunamaz."
read -r -p "Devam etmek için EVET yazın: " ok
[ "$ok" = "EVET" ] || { echo "Vazgeçildi."; exit 1; }

docker compose stop backend worker beat
docker compose run --rm -T --entrypoint mongorestore \
  -v "$(cd "$(dirname "$archive")" && pwd)/$(basename "$archive"):/restore.archive.gz:ro" \
  backup --uri="mongodb://mongo:27017" --archive=/restore.archive.gz --gzip --drop \
  --nsInclude="${db_name}.*"
docker compose start backend worker beat
echo "Geri yükleme bitti."
