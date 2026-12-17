# Mac üzerindeki PMS yayını

Bu komutlar Cloudflare Tunnel arkasında Caddy ve launchd ile çalışan merkezi Mac kurulumu için kullanılır. Mevcut otel kurulumundaki MongoDB, Redis, oturum anahtarları ve yükleme dizinleri iki uygulama süreci tarafından paylaşılır.

## Yayın

Kontrolleri geçmiş tam Git SHA, bu SHA'dan derlenmiş web çıktısı ve ayrı çalışma kopyasıyla yayınlayın. Bağımlılıklar değiştiğinde yeni sürümün Python ortamını `--python` ile verin. Çalışan sürümün koduna veya bağımlılıklarına yerinde güncelleme uygulamayın.

```sh
python3 release.py --settings /path/to/settings.json publish \
  --checkout /path/to/checked-out-release \
  --build /path/to/checked-out-release/frontend/build \
  --commit FULL_GIT_SHA
```

İlk kurulumda araç çalışan Caddy işlemini doğrular ve var olan site kurallarını koruyarak dosyayı `SIGUSR1` ile yeniden yükler. Cloudflare Tunnel ve mevcut API açık kalır. İlk Caddy yapılandırma geçişinde mevcut WebSocket istemcileri yeniden bağlanabilir. Sonraki sürümlerde seçim atomik bir dosya değişimiyle yapılır. Bu geçişte Caddy yeniden yüklenmez.

Aday süreç başlamadan önce trafiğin mevcut sürüme ulaştığı doğrulanır. Aday, ayrı portta açılır ve hazır olduğunu kendi Git SHA'sıyla bildirir. Yeni HTTP istekleri ve yeni bağlantılar bu kontrolden sonra aday sürüme geçer. Açık HTTP işlemleri önceki süreçte tamamlanır. WebSocket bağlantıları geçiş boyunca açık kalır; önceki süreç emekliye ayrıldığında açık kalan anlık bildirim bağlantıları yeni sürece yeniden bağlanır. Eski sürecin bağlantıları kapandığında arka plan işleri yeni sürece devredilir. Önceki web derlemesinin karma adlı varlıkları yeni kökte de erişilebilir kalır.

Yayın komutu API dosyalarının hazırlanmasını, web dosyalarının kopyalanmasını ve aday API'nin hazır olma süresini ayrı ayrı gösterir. Web dosyaları aday API açılırken kopyalanır. Mac, önceki web derlemesinden gereken dosyaları yerel klonlama ile taşır. Aday, aynı Python yorumlayıcısı kullanıldığında Git içeriği değişmeyen kaynakların derleme önbelleğini kullanabilir.

`publish` adımları ayrı çalıştırılabilir. `setup` tek seferlik geçişi kurar. `prepare` adayı başlatır, `promote` trafiği geçirir ve `finish` eski süreci kapatır. Önceki sürümde açık HTTP işlemleri süre içinde tamamlanmazsa iki sürüm açık kalır. İlk geçişte eski tek portlu kurulumun bütün bağlantılarının tamamlanması beklenir. Bağlantılar tamamlandığında `finish` yeniden çalıştırılabilir. Arka plan işleri o zamana kadar önceki sürümde devam eder. Caddy geçişinden sonra yapılan doğrulama başarısız olursa trafik hazır olan eski sürüme döner. `rollback`, önceki süreç kapatılmadan aynı geri dönüşü elle yapar.

Bir önceki sürümle birlikte çalışması incelenmiş şema geçişlerinde `--compatible-migrations` kullanılabilir. Birlikte çalışamayan şema değişiklikleri ayrı bir veri geçişi ister. MongoDB, Redis, Mac veya tünelin kendi bakım işlemleri bu yayın aracının kapsamının dışındadır.

## Ayarlar

Ayar dosyası gizli anahtar değerleri içermez. `runtime_env` zaten kullanılan özel ortam dosyasını gösterir. `state` ve `launch_agents` launchd kullanıcısına ait kalıcı yerel dizinlerdir.

| Alan | Değer |
| --- | --- |
| `state` | Yayın durumu ve aday dosyalarının yerel dizini |
| `caddyfile`, `caddy`, `web_label` | Çalışan Caddy yapılandırması, ikili dosyası ve launchd etiketi |
| `legacy_label`, `legacy_revision`, `legacy_web` | Tek portla çalışan mevcut API etiketi, tam Git SHA ve web kökü |
| `gateway_origin`, `host`, `public_origin` | Caddy'nin loopback HTTP adresi, site adı ve isteğe bağlı herkese açık HTTPS adresi |
| `api_a`, `api_b` | Mevcut API portu ve kullanılmayan ikinci loopback portu |
| `runtime_env`, `python` | Mevcut PMS ortam dosyası ve varsayılan Python yorumlayıcısı |
| `uploads`, `secure_uploads` | Mevcut genel ve korumalı yükleme dizinleri |
| `label_prefix`, `launch_agents` | Yönetilen API etiketlerinin ön eki ve kullanıcının LaunchAgents dizini |
| `drain_timeout` | Açık bağlantıları bekleme süresi, varsayılan 120 saniye |
