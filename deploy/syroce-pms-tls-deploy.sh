#!/usr/bin/env bash
set -euo pipefail

readonly DOMAIN=pms.syroce.com
readonly PROJECT=/opt/syroce-pms
readonly LINEAGE="/etc/letsencrypt/live/$DOMAIN"
readonly SSL_DIR="$PROJECT/infra/nginx/ssl"
[[ "${RENEWED_LINEAGE:-}" == "$LINEAGE" ]] || exit 0

exec 9>/var/lock/syroce-pms-deploy.lock
flock -w 180 9
cd "$PROJECT"
compose=(docker compose -f docker-compose.prod.yml exec -T nginx)

temp="$(mktemp -d "$SSL_DIR/.renewal.XXXXXX")"
trap 'rm -rf -- "$temp"' EXIT
install -m 0644 "$LINEAGE/fullchain.pem" "$temp/cert.pem"
install -m 0600 "$LINEAGE/privkey.pem" "$temp/key.pem"
openssl x509 -in "$temp/cert.pem" -checkend 86400 -noout
openssl x509 -in "$temp/cert.pem" -noout -checkhost "$DOMAIN" | grep -Fq 'does match certificate'
openssl x509 -in "$temp/cert.pem" -noout -pubkey > "$temp/cert-public.pem"
openssl pkey -in "$temp/key.pem" -pubout > "$temp/key-public.pem"
cmp -s "$temp/cert-public.pem" "$temp/key-public.pem"

cp -p "$SSL_DIR/cert.pem" "$temp/cert.before"
cp -p "$SSL_DIR/key.pem" "$temp/key.before"
if mv -f "$temp/cert.pem" "$SSL_DIR/cert.pem" \
    && mv -f "$temp/key.pem" "$SSL_DIR/key.pem" \
    && "${compose[@]}" nginx -t \
    && "${compose[@]}" nginx -s reload; then
    exit 0
fi

mv -f "$temp/cert.before" "$SSL_DIR/cert.pem"
mv -f "$temp/key.before" "$SSL_DIR/key.pem"
echo 'Restored the previous PMS TLS certificate after the Nginx update failed.' >&2
exit 1
