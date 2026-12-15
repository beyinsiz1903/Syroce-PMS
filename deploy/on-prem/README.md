# Syroce PMS otel sunucusu

Her tesise bir Linux sunucusu ve bir Cloudflare tüneli kurulur. Personel kendi hesabıyla otelin adresine tarayıcıdan girer. MongoDB, Redis, yüklenen dosyalar ve oturum anahtarları otelin bilgisayarında kalır. Kurulum, var olan merkezi PMS'den veri çekmez.

## İlk kurulum

1. Otelin sürekli açık kalacak Linux bilgisayarına Docker Engine, Compose, Python 3 ve OpenSSL kurun. Docker servisi açılışta çalışmalıdır. Kurulum paketinin SHA-256 özetini kontrol edip bir otel dizinine açın.
2. Otel için ayrı Cloudflare tüneli ve birinci düzey alan adı oluşturun. Örnek adres `otel-a.syroce.com`. Tünel rotasında servis adresi `http://gateway:8080` olmalıdır. Bu ad Docker ağında otelin PMS ağ geçidini çözer.
3. Paket kökünde aşağıdaki komutları sırayla çalıştırın. `configure` tünel belirtecini ekranda göstermeden alır ve tesisin anahtarlarını üretir.

   ```bash
   cd deploy/on-prem
   python3 manage.py configure --slug otel-a --host otel-a.syroce.com --tunnel
   python3 manage.py build
   python3 manage.py start
   python3 manage.py bootstrap --hotel 'Otel A' --name 'Otel Yöneticisi' --email yonetici@otel.example --tier professional
   python3 manage.py status
   ```

4. Tesisin HTTPS adresini açın. `bootstrap` çıktısındaki tesis koduyla `yonetici` hesabına giriş yapın. Tesisin lisansına uygun `--tier` değeri kullanılır. `professional` ve `enterprise` paketleri departman rollerini açar. Yönetici, Kullanıcılar ekranından resepsiyon, kat hizmetleri ve teknik ekip için ayrı hesaplar oluşturur. Kurulum bir kez ilk yönetici oluşturur ve mevcut hesabı korur. Dış servis sağlayıcıları otel kendi hesabıyla yapılandırana kadar mesajlaşma pilot modunda, e-belge kapalı çalışır.

MongoDB ve Redis yalnızca kurulumun özel ağında bulunur. Web bağlantısı tünelden gelir. `hotel.env` dosyasında otelin servis anahtarları bulunur. Bu dosyanın erişim kipi `600` olmalıdır. PMS ve tünel Docker çalışır durumda olduğu sürece hizmet verir. Kurulum ana dizini ve Docker birimleri, güncelleme ve bakım işlemlerinde tesisin verisini taşır.

## İşletim ve yükseltme

- Kurulum dizinini ve Docker birimlerini koruyun. `stop` servisleri durdurur. `start` aynı birimlerle yeniden başlatır.
- Yeni paket sürümüne geçerken mevcut `hotel.env` dosyasını ve aynı Compose proje adını kullanın. Önceki anahtarları ve tüneli koruyun. `APP_REVISION` değerini yeni paketin `REVISION` dosyasına göre değiştirip `build` ve `start` çalıştırın.
- Üretim kabulünde tesis, MongoDB'nin uygulamayla tutarlı yedeğini, yüklenen dosyaları ve anahtar dosyasını şifreli olarak başka bir diske veya kendi yedek alanına almalı. Bu pakette otomatik uzak yedek hedefi yapılandırılmaz. Üretim verisi girmeden önce geçici bir kurulumda geri yüklemeyi sınayın.
- Canlı giriş kabulünde dış bir ağdan otel adresini açın, bir çalışan kendi hesabıyla misafir kaydı oluştursun ve yönetici denetim kaydında o çalışanın adını görsün. İkinci tesisin aynı listesinde bu kayıt görünmemelidir.

## Kapalı pilot

İkinci test sunucusu için farklı tesis adı ve port kullanın. `--pilot-port` yalnızca `.test` adreslerine izin verir ve ağ geçidini loopback adresine açar.

```bash
python3 manage.py configure --slug pilot-a --host otel-a.test --pilot-port 18443
python3 manage.py build
python3 manage.py start
python3 manage.py pilot-ca > pilot-a.crt
```

Yerel pilotun CA sertifikasını yalnızca test istemcisine verin. İki hazır pilotu `verify_pilot.py` ile sınamak için `httpx` kurun ve erişim kipi `600` olan geçici JSON dosyasına her pilot için `url`, `ca`, `hotel_id` ve pilot yönetici `password` alanlarını yazın. Betik yalnızca iki ayrı `.test` adresini kabul eder. Personel hesabını yönetici arayüzünün kullandığı API ile açar. Geçici parolayı değiştirir, ayrı bir oturumdan misafir kartı oluşturur ve otel kapsamını, işlemi yapan kullanıcıyı ve diğer otelin listelerini kontrol eder.

Kaynaklar · [Docker Engine](https://docs.docker.com/engine/install/ubuntu/) · [Cloudflare Tunnel](https://developers.cloudflare.com/tunnel/get-started/)
