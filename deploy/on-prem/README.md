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
- Canlı giriş kabulünde dış bir ağdan otel adresini açın, bir çalışan kendi hesabıyla misafir kaydı oluştursun ve yönetici denetim kaydında o çalışanın adını görsün. İkinci tesisin aynı listesinde bu kayıt görünmemelidir.

## İnternet kesintisinde yerel erişim

Tesis sunucusuna personel ağında sabit bir özel IPv4 adresi ayırın. Örnekteki adresi tesisin kendi adresiyle değiştirin.

```bash
python3 manage.py enable-lan --host 192.168.20.10 --bind 192.168.20.10
python3 manage.py start
python3 manage.py pilot-ca > otel-yerel-ca.crt
```

Yerel HTTPS adresini ve tesisin CA sertifikasını yetkili personele önceden dağıtın. Sertifikayı yönetilen istemcilerin güven deposuna ekleyin. `.local` adı seçerseniz tesisin mDNS çözümlemesinde o adı ayrıca yayımlayın. Yerel porta yalnızca personel ağından erişim verin. İnternet kesildiğinde personel aynı hesabıyla yerel adresten tekrar giriş yapabilir. Otelin sunucusu ve yerel ağı çalışır durumda olmalıdır. Çevrim içi satış kanalları ve diğer dış sağlayıcılar kendi internet bağlantılarına ihtiyaç duyar.

Mac'teki kapalı Colima pilotlarında `enable-lan --host otel-a-pilot.local --port 19443` gibi bir adres kullanılır. `mac_lan.py --file hotel-a.env --interface en0` pilotun HTTPS portunu Mac'in seçilen ağ arabiriminde ve bağlı alt ağda yayımlar. Bu yardımcı betik için `socat` gerekir. Pilotun kendi CA sertifikası mevcut HTTPS bağlantısını doğrular.

## Şifreli yedek ve geri yükleme

Yedekleme için `age` 1.3 veya üstünü kurun. Her otel için ayrı anahtar çifti üretin. Yedekleme servisine açık alıcı anahtarını verin. Kurtarma anahtarını farklı bir güvenli konumda saklayın.

```bash
umask 077
age-keygen -pq -o otel.agekey
age-keygen -y otel.agekey > otel.recipients
python3 continuity.py backup --file hotel.env --directory /srv/syroce-backups --recipients otel.recipients --daily
```

Son komutu tesis sunucusunun cron veya systemd zamanlayıcısıyla her gün çalıştırın. Önceki çalışma tamamlanmışsa `--daily` aynı gün yeni bir yedek üretmez. `--keep` varsayılan olarak son 14 başarılı arşivi saklar. `--directory` için ayrı bir disk ya da tesisin yetkilendirdiği yedek alanı kullanın. Aynı diskteki arşivler disk kaybında arızalanan sunucuyla birlikte kaybolabilir.

Arşiv MongoDB'nin işlem günlüğüyle tutarlı anlık kopyasını, normal ve özel dosya alanlarını, yerel HTTPS sertifika verisini ve tesis ayarlarını içerir. Dosya alanları veritabanı kopyasına yakın zamanda ayrı ayrı alınır. Toplu veri aktarımı veya yoğun dosya yüklemelerinden sonra yeni bir yedek alın. Geri yükleme sırasında Redis önbelleği ve bekleyen iş kuyruğu boş başlar. Personel yeniden oturum açar.

Kurtarma için yedeğin alındığı paket sürümünü kullanın. Yedek başka bir sunucuda açılıyorsa ve gerekli Docker imajları hazır değilse `--build` ekleyin. Yeni proje yalnızca döngü adresine bağlanır ve Cloudflare belirtecini devreye sokmaz.

```bash
python3 continuity.py restore --file recovery.env --archive /srv/syroce-backups/syroce-otel-a/YEDEK.tar.age \
  --identity otel.agekey --source syroce-otel-a --project syroce-kurtarma-a --host kurtarma-a.test --port 28443
```

Geri yükleme MongoDB ve Redis'i başlatır. Dış ağ erişimini izole edin, `manage.py --file recovery.env start-web` ile kurtarma arayüzünü açın ve veriyi doğrulayın. Bu komut arka plan işleri ve zamanlayıcı olmadan web arayüzünü başlatır. Asıl tesisin adresini veya tünelini devralmadan önce eski sunucunun kapalı olduğundan emin olun. Kurtarılan kurulumu devreye alırken tüm servisleri `manage.py --file recovery.env start` ile başlatın.

## Otomatik toparlanma ve uyarılar

Mevcut Mac pilotlarında `python3 install_mac_operations.py` ile operasyon panosu ve izleyici, kullanıcı oturumu açıldığında otomatik çalışır. FileVault kilidi açıldıktan sonra izleyici, durmuş pilot sanal makinelerini başlatabilir. Yerel PMS hazır olduğu sırada Cloudflare dış adresi art arda `1033` verirse izleyici yalnız ilgili tünel işlemini yeniden başlatır. Bir kurtarma denemesinden sonra aynı olaya yeniden müdahale etmeden önce beş dakika bekler.

İzleyici zamanlanmış işleri de denetler: `beat` ve `worker` kapları çalışmalı ve işçi son 15 dakikada en az bir iş tamamlamış olmalıdır. Bu denetim yalnız uyarır, hizmetleri yeniden başlatmaz. Yerel PMS kapalıyken ayrıca uyarı vermez.

Pano `http://localhost:18490` adresinde PMS'ten ayrı çalışır. Kurucu ve iki pilotun ayrı parolaları `~/Library/Application Support/Syroce Operations` dizinindeki giriş dosyalarında bulunur. Otel hesabı kendi tesisinin durumunu ve uyarılarını görür. Uyarılar ve önceki olaylar 30 gün tutulur. Yedekleme hatası otel uyarısını hemen açar. Erişim uyarısı 90 saniye sonra açılır. Beş dakika süren, tekrarlayan veya aynı anda birkaç tesisi etkileyen sorunlar kurucuya yükseltilir. Kurucuya yükseltilen olaylar Mac Bildirim Merkezi'ne de iletilir. Otel kullanıcısı panodaki **Bildirimleri aç** düğmesiyle açık tarayıcıdan uyarı alabilir.

Planlı bakımda otomatik yeniden başlatmayı durdurmak için izleyicide bir süre tanımlayın. `0` izlemeyi yeniden açar.

```bash
python3 ops_watch.py --config "$HOME/Library/Application Support/Syroce Operations/operations.json" --maintenance pilot-a 30
```

Gerçek otelde Docker ve tünel, otel sunucusuyla birlikte açılmalıdır. Kurucu panosundaki dış erişim kontrolü için izleyiciye tesisin HTTPS sağlık adresini verin ve izleyiciyi tesis bilgisayarından ayrı bir cihazda çalıştırın. Bu kurulumda izleyici, iki Colima sanal makinesinin dışında Mac üzerinde çalışır. Mac tamamen kapandığında kontrolün sürmesi için bağımsız bir cihazda izleyici çalıştırmak gerekir. Pano başka cihazlara açılacaksa önüne HTTPS ağ geçidi ekleyin. E-posta ve SMS teslimatı ayrı yapılandırma gerektirir.

## Kapalı pilot

İkinci test sunucusu için farklı tesis adı ve port kullanın. `--pilot-port` yalnızca `.test` adreslerine izin verir ve ağ geçidini loopback adresine açar.

```bash
python3 manage.py configure --slug pilot-a --host otel-a.test --pilot-port 18443
python3 manage.py build
python3 manage.py start
python3 manage.py pilot-ca > pilot-a.crt
```

Yerel pilotun CA sertifikasını yalnızca test istemcisine verin. İki hazır pilotu `verify_pilot.py` ile sınamak için `httpx` kurun ve erişim kipi `600` olan geçici JSON dosyasına her pilot için `url`, `ca`, `hotel_id` ve pilot yönetici `password` alanlarını yazın. Betik yalnızca iki ayrı `.test` adresini kabul eder. Personel hesabını yönetici arayüzünün kullandığı API ile açar. Geçici parolayı değiştirir, ayrı bir oturumdan misafir kartı oluşturur ve otel kapsamını, işlemi yapan kullanıcıyı ve diğer otelin listelerini kontrol eder.

Kaynaklar · [Docker Engine](https://docs.docker.com/engine/install/ubuntu/) · [Cloudflare Tunnel](https://developers.cloudflare.com/tunnel/get-started/) · [Caddy HTTPS](https://caddyserver.com/docs/automatic-https) · [MongoDB yedekleme](https://www.mongodb.com/docs/manual/tutorial/backup-and-restore-tools/) · [age](https://github.com/FiloSottile/age)
