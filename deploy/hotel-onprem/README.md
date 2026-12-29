# Syroce PMS: otel içi kurulum

Bu klasör, bir otelin Syroce PMS'i **kendi bilgisayarında** çalıştırması içindir.
Bütün veriler o makinedeki MongoDB'de durur. Bulut veritabanı, bulut depolama veya
aylık sunucu ücreti yoktur. Otelin zaten sahip olduğu bir Windows bilgisayarı ya da
Linux sunucusu kullanılır.

Uygulama otelde derlenmez. Her sürüm için hazır imajlar GitHub'da (`ghcr.io`)
yayınlanır; kurulum bunları indirir ve `.env` içindeki `SYROCE_VERSION` hangi
sürümün çalıştığını sabitler.

## Otelin ihtiyacı

| Gereken | En az | Önerilen |
| --- | --- | --- |
| İşlemci | 2 çekirdek | 4 çekirdek |
| Bellek (Syroce'ye ayrılan) | 4 GB | 8 GB |
| Boş disk | 10 GB | 30 GB, SSD |
| İşletim sistemi | Windows 10/11 (WSL2 ile) ya da Ubuntu 22.04/24.04 | Windows 11 ya da Ubuntu Server 24.04 |
| Yedek | | Harici USB disk ya da NAS (ikinci kopya için) |
| Elektrik | | Küçük bir UPS (kesintide veritabanı bozulmasın) |
| Ağ | Resepsiyon bilgisayarları aynı yerel ağda | |

Bilgisayar **sürekli açık** kalmalı. Uyku moduna geçmemeli, gece kapatılmamalı.
`install.sh` kurulumdan önce bu makineyi kontrol eder ve eksik varsa söyler.

## Windows hazırlığı (WSL2)

> Bu adımlar henüz gerçek bir otel bilgisayarında denenmedi. İlk kurulumda
> adım adım kontrol edin.

Syroce Windows'ta, Windows'un kendi Linux katmanı WSL2 içinde çalışır. Docker
Desktop gerekmez (büyük işletmelerde ücretlidir); Docker Engine doğrudan WSL içine kurulur.

1. **WSL2 ve Ubuntu.** Yönetici PowerShell'de `wsl --install -d Ubuntu-24.04`, sonra
   bilgisayarı yeniden başlatın ve Ubuntu kullanıcı adını belirleyin.
2. **systemd.** Ubuntu içinde `/etc/wsl.conf` dosyasına şunu yazın, sonra PowerShell'de `wsl --shutdown`:
   ```ini
   [boot]
   systemd=true
   ```
3. **Ağ ve bellek.** Windows'ta `%UserProfile%\.wslconfig` dosyası (Windows 11 22H2 ve sonrası):
   ```ini
   [wsl2]
   memory=8GB
   networkingMode=mirrored
   ```
   `mirrored` olmadan resepsiyon bilgisayarları Syroce'ye ulaşamaz. Yönetici PowerShell'de
   gelen bağlantılara izin verin, sonra `wsl --shutdown`:
   ```powershell
   Set-NetFirewallHyperVVMSetting -Name '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -DefaultInboundAction Allow
   New-NetFirewallRule -DisplayName "Syroce PMS" -Direction Inbound -Protocol TCP -LocalPort 80,443 -Action Allow
   ```
   Windows 10'da `mirrored` yoktur; orada `netsh interface portproxy` ile 80 ve 443
   WSL'ye yönlendirilmelidir. Mümkünse Windows 11 kullanın.
4. **Docker Engine.** Ubuntu içinde Docker'ın resmi Ubuntu kurulum adımları
   (docs.docker.com/engine/install/ubuntu), ardından `sudo usermod -aG docker $USER`
   ve Ubuntu penceresini kapatıp açın. `git` ve `openssl` Ubuntu'da hazır gelir.
5. **Açılışta kendiliğinden başlama.** WSL, kimse oturum açmadan başlamaz. Görev
   Zamanlayıcı'da yeni görev: tetikleyici "Bilgisayar başlatıldığında", "Kullanıcı oturum
   açmış olsa da olmasa da çalıştır", eylem `wsl.exe -d Ubuntu-24.04 --exec sleep infinity`.
   Docker ve Syroce servisleri bununla birlikte kendiliğinden açılır.
6. **Güç ve güncelleme.** Denetim Masası > Güç Seçenekleri: uyku "Hiçbir zaman".
   Windows Update > Etkin saatler: otelin yoğun saatleri; yeniden başlatmalar gece olsun.
7. Kurulum klasörü Linux tarafında olmalı (`~/syroce-pms`), `C:\` altında (`/mnt/c/...`) değil.

## Kurulum

Linux'ta ya da Windows'ta Ubuntu penceresinde:

```sh
git clone https://github.com/beyinsiz1903/Syroce-PMS.git ~/syroce-pms
cd ~/syroce-pms/deploy/hotel-onprem
./install.sh
```

`install.sh` şunları yapar:

1. Makineyi kontrol eder: Docker, bellek, disk, 80/443 portları, Windows'ta WSL ayarları.
2. `.env` dosyasını oluşturur, gizli anahtarları **bu makinede** üretir ve ekrana yazmaz.
3. Bu sürümün hazır imajlarını indirir, servisleri başlatır ve açıldığını kontrol eder.
4. İlk süperadmin hesabını açar. Şifreyi siz yazarsınız; dosyaya, loga ya da koda yazılmaz.

İnternet erişimi `ghcr.io` adresini engelliyorsa `./install.sh --build` imajları makinede
derler (10-20 dakika; Debian, PyPI ve npm'e erişim gerekir).

Kurulumdan sonra resepsiyon bilgisayarları `https://<LAN_HOSTNAME>` adresini açar.
Bu ad, otelin modeminde ya da her bilgisayarın `hosts` dosyasında
(`C:\Windows\System32\drivers\etc\hosts`) sunucunun IP'sine yönlendirilir.

### Yerel sertifika

Uygulama yalnız HTTPS üzerinde oturum açar. Caddy kendi yerel sertifikasını üretir.
Her resepsiyon bilgisayarına bir kez bu kök sertifika yüklenir:

```sh
docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt ./syroce-yerel-kok.crt
```

Bu dosya Windows'ta "Güvenilen Kök Sertifika Yetkilileri"ne, macOS'ta Anahtar Zinciri'ne eklenir.
Cloudflare Tunnel kullanan otelde bu adıma gerek yoktur.

## Dışarıdan erişim (isteğe bağlı, ücretsiz)

OTA kanal yöneticisi (Exely, HotelRunner) rezervasyonları webhook ile gönderir; bunun için
otelin PMS'ine internetten ulaşılabilmesi gerekir. Port açmadan, ücretsiz Cloudflare Tunnel ile:

1. Cloudflare panelinde bir tünel açın, hedefi `http://caddy:8080` yapın, adres verin (ör. `otel-adi.pms.syroce.com`).
2. Tünel jetonunu `.env` içindeki `CLOUDFLARE_TUNNEL_TOKEN` satırına yazın.
3. `CORS_ORIGINS` satırına bu adresi virgülle ekleyin.
4. `docker compose --profile tunnel up -d`

### Kanal yöneticisi ve e-posta

* Tünel adresini `.env` içinde `PUBLIC_APP_URL` satırına da yazın; kanal yöneticisine
  verilecek geri çağrı adresleri ve e-posta bağlantıları bu adresle üretilir.
* `PUBLIC_APP_URL` boşsa misafire giden online check-in ve hoş geldin bağlantıları e-postaya
  hiç konmaz. Kurulum hiçbir durumda misafiri merkezin adresine (`syroce.com`) göndermez.
* Kanal bağlantı bilgileri `.env`'e yazılmaz; PMS içinde Kanal Yöneticisi ekranından girilir.

### Merkezden bağımsızlık

Kurulum `SYROCE_DEPLOYMENT=onprem` ile çalışır. Bu ayarla:

* Tarayıcıdan yalnız otelin kendi adresleri (`CORS_ORIGINS`, `PUBLIC_APP_URL`) kabul edilir;
  merkezin sayfaları (`pms.syroce.com`) otelin PMS'ine yazamaz.
* Kanal yöneticisi olayları merkeze varsayılan olarak gönderilmez (`CM_PARTNER_WEBHOOK_URL` boş).
* KBS eklentisinde **Otel PMS adresi** alanına otelin adresini yazın (ör. `https://pms.otel.local`).
* Mobil uygulamada giriş ekranındaki sunucu adresi alanına otelin adresini yazın.
* E-posta ve SMS kurulumda kapalıdır (`MESSAGING_MODE=sandbox`, e-posta anahtarı boş).
  Açmak için `.env` içindeki e-posta satırlarını doldurup `docker compose up -d` çalıştırın.

## Yedek

* `backup` servisi her gece `BACKUP_TIME` saatinde `BACKUP_DIR` klasörüne tam yedek alır,
  arşivin bozuk olmadığını denetler, `BACKUP_KEEP_DAYS` günden eskileri siler.
* **İkinci kopya:** yedek ile veri aynı diskte durursa disk bozulunca ikisi birden gider.
  `.env` içinde `BACKUP_COPY_DIR` satırına harici USB diskin ya da NAS klasörünün yolunu
  yazın (Windows'ta D: sürücüsü `/mnt/d/SyroceYedek` olur), sonra `docker compose up -d`.
  Her yedek oraya da kopyalanır ve kopyanın aynı olduğu kontrol edilir.
* Hemen yedek: `docker compose run --rm --entrypoint /bin/bash backup /scripts/backup-loop.sh --now`
* Yüklenen dosyalar (kimlik ve iş emri fotoğrafları vb.) aynı anda `syroce-uploads-YYYYMMDD-HHMMSS.tar.gz`
  olarak yedeklenir.
* Geri yükleme: `./restore.sh backups/syroce-YYYYMMDD-HHMMSS.archive.gz` (aynı zaman damgalı
  dosya arşivi varsa o da geri yüklenir)
* **`.env` dosyasını yedeklerden ayrı, güvenli bir yerde saklayın.** İçindeki anahtarlar
  olmadan yedekteki misafir e-posta, telefon ve kimlik bilgileri çözülemez.
* En az ayda bir, yedeğin başka bir makinede açıldığını deneyin.

## Uyarılar

`monitor` servisi beş dakikada bir şunlara bakar: sunucu ve veritabanı cevap veriyor mu,
arayüz açılıyor mu, son 26 saatte başarılı yedek var mı, yedek diskinde yer var mı.
Sorun başlayınca, sürdükçe 12 saatte bir ve düzelince haber verir.

* **Telefona ücretsiz bildirim:** telefona ntfy uygulamasını kurun, tahmin edilmesi zor bir
  konu adı seçin (ör. `syroce-oteladi-k3x9q`) ve abone olun. `.env` içinde
  `ALERT_WEBHOOK_URL=https://ntfy.sh/syroce-oteladi-k3x9q` yazın.
* **E-posta:** `.env` içinde SMTP satırlarını ve `ALERT_EMAIL` satırını doldurun.
* Sonra `docker compose up -d` ve deneme mesajı:
  `docker compose run --rm --entrypoint /bin/bash monitor /scripts/monitor-loop.sh --test`

İkisi de boşsa uyarılar yalnız `docker compose logs monitor` içinde görünür.

## Güncelleme

```sh
./update.sh <sürüm>   # belirli bir sürüm (destek ekibinin verdiği commit kimliği)
./update.sh           # son yayın (vX.Y.Z etiketi); yayın yoksa ana daldaki son sürüm, geçmeden önce sorar
```

Sırası: yeni sürümün imajlarını indirir (indiremezse hiçbir şey değişmez), yedek alır,
yeni sürümü açar ve gerçekten çalıştığını kontrol eder. Açılmazsa kendiliğinden önceki
sürüme döner ve gerekirse hangi yedeğe dönüleceğini yazar.

Çalışan sürüm: `grep SYROCE_VERSION .env`

## Süperadmin şifresini unutunca

```sh
docker compose exec backend python scripts/bootstrap_superadmin.py check --email ornek@otel.com
docker compose exec backend python scripts/bootstrap_superadmin.py reset-password --email ornek@otel.com
```

`check` yalnız okur ve girişin neden olmadığını söyler. `reset-password` yeni şifreyi sorar,
eski oturumları kapatır. İki adımlı doğrulama cihazı kaybolduysa `--clear-2fa` ekleyin.

## Önemli ayarlar

* Ayarlar yalnız `.env` içinde değiştirilir. Depodaki dosyalar elle değiştirilirse
  `update.sh` güncellemeyi durdurur.
* MongoDB tek düğümlü bir replica set (`rs0`) olarak çalışır. Check-in, depozito,
  iade ve gece denetimi Mongo işlemleri (transaction) kullanır ve düz tek düğümde
  reddedilir. Replica set ilk açılışta kendiliğinden kurulur.
* `NILVERA_ENABLED=false`: e-Fatura entegratör anahtarları girilene kadar kapalı.
  Bu satır `.env` içinde yoksa da varsayılan `false` kullanılır.
* `ACCOMMODATION_TAX_RATE_PERCENT` boş bırakılırsa konaklama vergisi her gece kendi
  tarihindeki yasal oranla hesaplanır (kanuni %2; 01.05.2026-31.12.2027 arası %1).

## Güvenlik notları

* MongoDB ve Redis dışarıya port açmaz; yalnız compose ağı içinden erişilir.
* `APP_ENV=production` olduğu için demo verisi yüklenmez.
* Depoda yazılı demo şifreleri herkese açıktır; kurtarma aracı bunları
  kabul etmez. Gerçek bir hesapta kullanmayın.
