# Ortak yardımcılar: install.sh, update.sh ve preflight.sh kaynak olarak okur.
# shellcheck shell=bash

say() { printf '\n==> %s\n' "$*"; }

set_env() {  # set_env KEY VALUE  (değeri ekrana yazmadan .env içine koyar)
  local key="$1" value="$2" tmp
  tmp="$(mktemp .env.XXXXXX)"
  awk -v k="$key" -v v="$value" -F= 'BEGIN{done=0} $1==k {print k"="v; done=1; next} {print} END{if(!done) print k"="v}' .env >"$tmp"
  chmod 600 "$tmp"
  mv "$tmp" .env
}

b64url() { base64 | tr -d '=\n' | tr '/+' '_-'; }

get_env() { grep -E "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2- || true; }

# Makinede derleme modu mu? (install.sh --build, .env içinde COMPOSE_FILE)
# En yeni düz sürüm etiketi (vX.Y.Z), sürüm sırasına göre; yoksa boş.
latest_release_tag() {  # latest_release_tag <depo klasörü>
  git -C "$1" tag --list 'v[0-9]*' --sort=-v:refname 2>/dev/null \
    | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | head -n 1 || true
}

build_mode() { case "$(get_env COMPOSE_FILE)" in *docker-compose.build.yml*) return 0 ;; *) return 1 ;; esac; }

# API ve arayüz gerçekten cevap verene kadar bekler (en çok ~10 dakika).
# 0: hazır, 1: zamanında açılmadı.
wait_healthy() {
  local status=""
  for _ in $(seq 1 120); do
    status="$(docker compose exec -T backend curl -fsS http://localhost:8001/health/ready 2>/dev/null || true)"
    case "$status" in
      *'"ready"'*|*'"degraded"'*)
        if docker compose exec -T caddy wget -q -O /dev/null http://localhost:8080/ 2>/dev/null; then
          case "$status" in *'"degraded"'*) echo "   UYARI: bazı modüller yüklenemedi: $status" ;; esac
          return 0
        fi
        ;;
    esac
    sleep 5
  done
  echo "   Son durum: ${status:-cevap yok}"
  return 1
}
