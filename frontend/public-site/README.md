# syroce.com tanıtım sitesi

Tanıtım sayfaları ve demo formu, otel uygulamasından (`pms.syroce.com`) bağımsız olarak
Cloudflare'de çalışır. Uygulama sunucusu kapalıyken de açılır. Sayfaların kaynağı uygulamayla
ortaktır; burada yalnızca yayın düzeni bulunur.

| Dosya | Görevi |
| --- | --- |
| `worker.mjs` | Demo formunu denetler ve e-posta olarak iletir. Kayıt tutmaz. |
| `_redirects` | Giriş adreslerini `pms.syroce.com` adresine yönlendirir. |
| `_headers`, `404.html` | Güvenlik başlıkları ve "bulunamadı" sayfası. |
| `wrangler.jsonc` | Cloudflare ayarı. Bilerek alan adı içermez. |

## Derleme ve yerel deneme

`frontend/` içinde `yarn build:site` çıktıyı `build-site/` klasörüne yazar, hiçbir şey yayınlamaz.
Eksik dosya, kırık iç bağlantı veya eski adres kalırsa derleme durur. Yerelde denemek için
`public-site/` içinde `npx wrangler dev --local`: e-posta gönderilmez, dosyaya yazılır.

## İlk yayından önce

1. E-posta yolu seçilir.
   - **Cloudflare Email Service:** `syroce.com` *Email Sending* bölümüne eklenir ve
     `LEAD_TO` adresi *Destination Addresses* altında doğrulanır. Kayıtlar `cf-bounce` alt
     adına yazılır. *Email Routing* açılmaz: o, gelen e-postayı (Zoho) etkiler.
   - **Resend:** `wrangler.jsonc` içindeki `send_email` bölümü silinir, anahtar
     `npx wrangler secret put RESEND_API_KEY` ile girilir. Anahtar depoya yazılmaz.
2. `LEAD_TO` ve `destination_address` aynı adres olmalıdır.
3. Gizlilik metninin 4. bölümündeki yurt dışı aktarım paragrafı onaylanır.
4. `npx wrangler deploy` ile yüklenir, ardından `syroce.com` *Custom Domain* olarak bağlanır.
   `www.syroce.com` için ana adrese yönlendirme kuralı eklenir.
5. Gerçek bir deneme talebi gönderilip e-postanın geldiği görülür.
6. En son, `pms.syroce.com` üzerindeki eski tanıtım adresleri (`/otel-programi*`,
   `/en/hotel-pms*`, `/privacy-policy`) Cloudflare'de 301 ile `syroce.com` adresine
   yönlendirilir. Uygulamanın kendi adreslerine dokunulmaz.

## Bilinen sınırlar

- Talepler uygulamadaki talep listesine düşmez, yalnızca e-posta gider. Gönderim başarısızsa
  ziyaretçiye hata ve iletişim adresi gösterilir.
- Yönetim panelinden değiştirilen ana sayfa metinleri bu siteye yansımaz.
- Sayfa değişiklikleri yeniden derleyip yükleyince görünür.
