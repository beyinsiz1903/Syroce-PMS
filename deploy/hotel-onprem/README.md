# Syroce PMS: otel içi kurulum

Bu klasör, bir otelin Syroce PMS'i **kendi bilgisayarında** çalıştırması içindir.
Bütün veriler o makinedeki MongoDB'de durur. Bulut veritabanı, bulut depolama
veya aylık sunucu ücreti yoktur.

## Otelin ihtiyacı

| Gereken | Öneri |
| --- | --- |
| Bilgisayar | Sürekli açık bir mini PC ya da sunucu: 4 çekirdek, **8 GB RAM** (16 GB rahat), 256 GB SSD |
| İşletim sistemi | Ubuntu Server 24.04 LTS (önerilen) ya da Docker Desktop kurulu macOS/Windows |
| Yazılım | Docker Engine + compose eklentisi, git, openssl |
| Elektrik | Küçük bir UPS (kesintide veritabanı bozulmasın) |
| Yedek diski | Harici USB disk ya da NAS; `BACKUP_DIR` oraya yönlendirilir |
| Ağ | Resepsiyon bilgisayarlarının aynı yerel ağda olması |

## Kurulum

```sh
git clone https://github.com/beyinsiz1903/Syroce-PMS.git syroce-pms
cd syroce-pms/deploy/hotel-onprem
./install.sh
```

`install.sh` şunları yapar:

1. `.env` dosyasını oluşturur, gizli anahtarları **bu makinede** üretir ve ekrana yazmaz.
2. İmajları derler, servisleri başlatır.
3. İlk süperadmin hesabını açar. Şifreyi siz yazarsınız; dosyaya, loga ya da koda yazılmaz.

Kurulumdan sonra resepsiyon bilgisayarları `https://<LAN_HOSTNAME>` adresini açar.
Bu ad, otelin modeminde ya da her bilgisayarın `hosts` dosyasında sunucunun IP'sine yönlendirilir.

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
* Kanal bağlantı bilgileri `.env`'e yazılmaz; PMS içinde Kanal Yöneticisi ekranından girilir.
* E-posta ve SMS kurulumda kapalıdır (`MESSAGING_MODE=sandbox`, e-posta anahtarı boş).
  Açmak için `.env` içindeki e-posta satırlarını doldurup `docker compose up -d` çalıştırın.

## Yedek

* `backup` servisi her gece `BACKUP_TIME` saatinde `BACKUP_DIR` klasörüne tam yedek alır,
  `BACKUP_KEEP_DAYS` günden eskileri siler.
* Hemen yedek: `docker compose run --rm --entrypoint /bin/bash backup /scripts/backup-loop.sh --now`
* Yüklenen dosyalar (kimlik ve iş emri fotoğrafları vb.) aynı anda `syroce-uploads-YYYYMMDD-HHMMSS.tar.gz`
  olarak yedeklenir.
* Geri yükleme: `./restore.sh backups/syroce-YYYYMMDD-HHMMSS.archive.gz` (aynı zaman damgalı
  dosya arşivi varsa o da geri yüklenir)
* **`.env` dosyasını yedeklerden ayrı, güvenli bir yerde saklayın.** İçindeki anahtarlar
  olmadan yedekteki misafir e-posta, telefon ve kimlik bilgileri çözülemez.
* En az ayda bir, yedeğin başka bir makinede açıldığını deneyin.

## Güncelleme

```sh
./update.sh            # main dalının son hali
./update.sh v2027.01   # belirli bir sürüm
```

Önce yedek alır, sonra kodu çeker, derler ve yeniden başlatır.

## Süperadmin şifresini unutunca

```sh
docker compose exec backend python scripts/bootstrap_superadmin.py check --email ornek@otel.com
docker compose exec backend python scripts/bootstrap_superadmin.py reset-password --email ornek@otel.com
```

`check` yalnız okur ve girişin neden olmadığını söyler. `reset-password` yeni şifreyi sorar,
eski oturumları kapatır. İki adımlı doğrulama cihazı kaybolduysa `--clear-2fa` ekleyin.

## Önemli ayarlar

* MongoDB tek düğümlü bir replica set (`rs0`) olarak çalışır. Check-in, depozito,
  iade ve gece denetimi Mongo işlemleri (transaction) kullanır ve düz tek düğümde
  reddedilir. Replica set ilk açılışta kendiliğinden kurulur; eski kurulumlarda
  `./update.sh` sonrası veri yerinde kalır.
* `NILVERA_ENABLED=false`: e-Fatura entegratör anahtarları girilene kadar kapalı.
  Bu satır `.env` içinde yoksa da varsayılan `false` kullanılır.
* `ACCOMMODATION_TAX_RATE_PERCENT` boş bırakılırsa konaklama vergisi her gece kendi
  tarihindeki yasal oranla hesaplanır (kanuni %2; 01.05.2026-31.12.2027 arası %1).

## Güvenlik notları

* MongoDB ve Redis dışarıya port açmaz; yalnız compose ağı içinden erişilir.
* `APP_ENV=production` olduğu için demo verisi yüklenmez.
* Depodaki demo şifreleri (`demo123`, `Syroce2026`, `staff123`) herkese açıktır;
  kurtarma aracı bunları kabul etmez. Gerçek bir hesapta kullanmayın.
