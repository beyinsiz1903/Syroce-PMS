#!/usr/bin/env bash
# Kurulumdan önce makineyi kontrol eder. Hiçbir şeyi değiştirmez.
# Engel varsa 1 ile çıkar. Uyarılar kurulumu durdurmaz.
# Bilerek atlamak için: PREFLIGHT_IGNORE=1 ./install.sh
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

fail=0
ok()   { printf '   [tamam] %s\n' "$*"; }
warn() { printf '   [uyarı] %s\n' "$*"; }
bad()  { printf '   [ENGEL] %s\n' "$*"; fail=1; }

echo "==> Makine kontrolü"

if docker info >/dev/null 2>&1; then ok "Docker çalışıyor"; else bad "Docker çalışmıyor ya da bu kullanıcının yetkisi yok (sudo usermod -aG docker \$USER, sonra oturumu kapatıp açın)"; fi
if docker compose version >/dev/null 2>&1; then ok "docker compose var"; else bad "docker compose eklentisi yok"; fi
for tool in git openssl; do
  if command -v "$tool" >/dev/null 2>&1; then ok "$tool var"; else bad "$tool kurulu değil"; fi
done

# İşlemci mimarisi ve AVX. Hazır imajlar yalnız x86_64 (amd64) için yayınlanır;
# ARM makinede imajlar ./install.sh --build ile makinede derlenmelidir.
# Veritabanı (MongoDB 7) x86_64 işlemcide AVX ister; AVX'siz eski işlemcide
# veritabanı hiç açılmaz.
build_requested="${PREFLIGHT_BUILD:-0}"
case "$(grep -E '^COMPOSE_FILE=' .env 2>/dev/null | cut -d= -f2-)" in
  *docker-compose.build.yml*) build_requested=1 ;;
esac
arch="${PREFLIGHT_ARCH:-$(uname -m 2>/dev/null || echo unknown)}"
cpuinfo="${PREFLIGHT_CPUINFO:-/proc/cpuinfo}"
case "$arch" in
  x86_64|amd64)
    ok "İşlemci mimarisi: $arch"
    if [ -r "$cpuinfo" ]; then
      if grep -qiw avx "$cpuinfo"; then ok "İşlemci AVX destekliyor (veritabanı için gerekli)"
      else bad "İşlemci AVX desteklemiyor; veritabanı (MongoDB 7) bu makinede açılmaz. Daha yeni bir bilgisayar gerekir (yaklaşık 2011 sonrası Intel/AMD)"; fi
    else
      warn "İşlemci özellikleri okunamadı; AVX desteği doğrulanamadı"
    fi
    ;;
  aarch64|arm64)
    if [ "$build_requested" = "1" ]; then ok "İşlemci mimarisi: $arch (imajlar makinede derlenecek)"
    else bad "İşlemci mimarisi: $arch. Hazır imajlar yalnız x86_64 için var; './install.sh --build' ile makinede derleyin"; fi
    ;;
  *)
    bad "İşlemci mimarisi desteklenmiyor: $arch (x86_64 ya da arm64 gerekir)"
    ;;
esac

cpus="$(nproc 2>/dev/null || echo 0)"
if [ "$cpus" -lt 2 ]; then bad "İşlemci çekirdeği: $cpus (en az 2, önerilen 4)"
elif [ "$cpus" -lt 4 ]; then warn "İşlemci çekirdeği: $cpus (önerilen 4)"
else ok "İşlemci çekirdeği: $cpus"; fi

mem_gb="$(awk '/^MemTotal:/ {printf "%d", $2/1024/1024 + 0.5}' /proc/meminfo 2>/dev/null || echo 0)"
if [ "$mem_gb" -lt 4 ]; then bad "Bellek: ${mem_gb} GB (en az 4, önerilen 8)"
elif [ "$mem_gb" -lt 8 ]; then warn "Bellek: ${mem_gb} GB (önerilen 8; yoğun saatlerde yavaşlayabilir)"
else ok "Bellek: ${mem_gb} GB"; fi

check_disk() {  # check_disk <klasör> <ad>
  local dir="$1" name="$2" free_gb
  mkdir -p "$dir" 2>/dev/null || true
  free_gb="$(df -Pk "$dir" 2>/dev/null | awk 'NR==2 {printf "%d", $4/1024/1024}')"
  free_gb="${free_gb:-0}"
  if [ "$free_gb" -lt 10 ]; then bad "$name boş alan: ${free_gb} GB (en az 10, önerilen 30)"
  elif [ "$free_gb" -lt 30 ]; then warn "$name boş alan: ${free_gb} GB (önerilen 30)"
  else ok "$name boş alan: ${free_gb} GB"; fi
}
check_disk "$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)" "Docker diski"
backup_dir="$(grep -E '^BACKUP_DIR=' .env 2>/dev/null | cut -d= -f2-)"
check_disk "${backup_dir:-./backups}" "Yedek klasörü"

# 80/443 başka bir programda mı? (Syroce'nin kendi caddy'si çalışıyorsa sorun değil)
if [ -z "$(docker compose ps -q caddy 2>/dev/null)" ] && command -v ss >/dev/null 2>&1; then
  for port in 80 443; do
    if [ -n "$(ss -ltnH "sport = :$port" 2>/dev/null)" ]; then bad "Port $port başka bir program tarafından kullanılıyor"; else ok "Port $port boş"; fi
  done
fi

# Windows (WSL2) özel kontrolleri
if grep -qi microsoft /proc/sys/kernel/osrelease 2>/dev/null; then
  ok "Windows üzerinde WSL2 algılandı"
  case "$(pwd)" in
    /mnt/[a-z]/*) bad "Kurulum Windows diskinde ($(pwd)). Linux tarafına taşıyın, ör. ~/syroce-pms (yavaşlık ve dosya izni sorunları)" ;;
    *) ok "Kurulum klasörü Linux tarafında" ;;
  esac
  if [ "$(ps -p 1 -o comm= 2>/dev/null)" = "systemd" ]; then ok "systemd açık (Docker kendiliğinden başlar)"
  else bad "WSL'de systemd kapalı: /etc/wsl.conf içine [boot] systemd=true yazın, Windows'ta 'wsl --shutdown' çalıştırın"; fi
  mode="$(wslinfo --networking-mode 2>/dev/null || true)"
  if [ "$mode" = "mirrored" ]; then ok "WSL ağı 'mirrored' (resepsiyon bilgisayarları erişebilir)"
  elif [ -n "$mode" ]; then warn "WSL ağı '$mode': resepsiyon bilgisayarları erişemez. README: Windows hazırlığı, adım 3"
  else warn "WSL ağ modu okunamadı; README: Windows hazırlığı, adım 3'ü kontrol edin"; fi
fi

if [ "$fail" -ne 0 ]; then
  echo
  echo "Kurulum için yukarıdaki ENGEL satırlarının giderilmesi gerekiyor."
  exit 1
fi
echo "   Makine uygun."
