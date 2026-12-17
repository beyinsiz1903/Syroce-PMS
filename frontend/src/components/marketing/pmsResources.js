import { propertySolutions } from './pmsPropertySolutions.js';

export const pricingPaths = { tr: '/otel-programi/fiyatlar/', en: '/en/hotel-pms/pricing/' };
export const helpPath = '/otel-programi/yardim/';
export const moduleDirectoryPath = '/otel-programi/moduller/';
export const publicProductLinks = {
  modules: moduleDirectoryPath,
  about: '/otel-programi/hakkimizda/',
  distribution: '/otel-programi/kanal-yonetimi/',
  integrations: '/otel-programi/entegrasyonlar/',
  multiProperty: '/otel-programi/coklu-tesis/',
  propertyTypes: '/otel-programi/tesis-turleri/',
  guestExperience: '/otel-programi/misafir-crm/',
  procurement: '/otel-programi/stok-satin-alma/',
};

export const organization = {
  name: 'Syroce',
  founder: 'Murat Sutay',
  logo: '/syroce-circle-256.webp',
  email: 'info@syroce.com',
  linkedin: 'https://www.linkedin.com/company/syroce-pms/',
  industryProfile: 'https://traveltechcompanies.com/company/syroce-pms/',
};

export const propertyPages = propertySolutions.map(({ slug, ...solution }) => ({
  ...solution,
  path: `${publicProductLinks.propertyTypes}${slug}/`,
  parent: publicProductLinks.propertyTypes,
  locale: 'tr',
  kind: 'property',
}));

const guides = [
  {
    path: 'pms-secimi-ve-gecis',
    title: 'Otel PMS seçimi ve veri geçişi',
    intro: 'PMS seçimini oda ve kullanıcı sayısı, iş akışları ve taşınacak kayıtlar üzerinden yapın.',
    sections: [
      ['Tesise göre paket seçimi', 'Önce odayı ve vardiyalarda kullanılacak ayrı hesapları sayın. Örneğin 22 odalı, dört kullanıcılı tesiste Basic değerlendirilebilir. 80 odalı tesiste Profesyonel paketin 15 kullanıcı sınırını da hesaba katın. 500 odalı bir tesis için Kurumsal paketi, beklenen eşzamanlı kullanım ve entegrasyonlarla pilotta ölçün.'],
      ['Toplam lisans maliyetini hesaplayın', 'Aylık bedeli, yıllık ödemeyi, kurulum ve taşımayı, eğitim kapsamını ve sağlayıcı maliyetlerini aynı döneme getirin. Varsayımsal bir örnekte aylık 100 € sabit ücret, %2 komisyonla aylık 5.000 € komisyona tabi rezervasyon tutarında eşitlenir. Sözleşmede komisyon matrahını ve iptallerin etkisini kontrol edin.'],
      ['Taşınacak veriyi sayın', 'Oda tipleri, ileri tarihli rezervasyonlar, mevcut misafirlerin açık hesapları ve depodaki ödeme kayıtları için ayrı dosya ve sahip belirleyin. Eski sistemdeki rezervasyon kimliğini mutabakat tamamlanana kadar saklayın. İlk pilotta örnek kayıtları tarihe, toplam tutara ve odaya göre karşılaştırın.'],
      ['Geçiş gününü prova edin', 'Taşıma kesim saatini belirleyin. Kesimden sonra hangi sistemin yeni rezervasyon alacağını yazılı hale getirin. Varış, iptal, POS aktarımı, KBS ve ilk gün sonunu örnek kayıtlarla tamamlayın. Devreye alma ölçütleri sağlanmazsa verinin hangi sistemden devam edeceğini önceden kararlaştırın.'],
    ],
  },
  {
    path: 'kanal-yonetimi-ve-fazla-rezervasyon',
    title: 'Kanal yöneticisi ve fazla rezervasyon kontrolü',
    intro: 'Booking.com, Expedia, Agoda ve doğrudan satışta oda tipi, envanter, tarife ve iptal akışlarını test edin.',
    sections: [
      ['Oda tipi ve tarifeyi eşleyin', 'PMS’teki oda tipini satış kanalındaki ilanla eşleştirin. İade koşulları, kişi sayısı ve kahvaltı dahil fiyat gibi farkları tarife kodlarıyla kaydedin. Kanala veya sağlayıcıya göre gönderilebilen veriler değişebilir.'],
      ['Son odayla test yapın', 'Düşük riskli bir tarihte bir oda bırakın. Deneme rezervasyonu geldiğinde oda sayısının PMS’te ve diğer bağlı kanallarda nasıl değiştiğini kontrol edin. Aynı testi değişiklik ve iptalle tekrarlayın. Sonuçları rezervasyon kimliği, saat ve kanal bazında kaydedin.'],
      ['Eşitleme gecikirse', 'Kalan oda sayısını kontrol edin ve gerekiyorsa ilgili tarihte satışı durdurun. Bekleyen ve başarısız iletileri inceleyin. Kanaldaki rezervasyonu PMS’e elle eklemeden önce eşlemenin tekrar deneme durumunu kontrol edin, böylece aynı rezervasyon için iki kayıt oluşmaz.'],
      ['İptal sonrası satışa açma', 'İptal onaylandıktan sonra uygunsanız satışa dönen oda sayısını kontrol edin. Bakım blokajı ve grup kontenjanı gibi satışa kapalı odaların durumunu resepsiyonla mutabakata alın.'],
    ],
  },
  {
    path: 'gun-sonu-ve-folyo',
    title: 'Otelde gün sonu, folyo ve tahsilat kontrolü',
    intro: 'Vardiya ekibinin açık oda hesaplarını, farklı ödeme türlerini ve iş günü kapanışını birlikte kontrol etmesi için bir rehber.',
    sections: [
      ['Varış ve çıkış istisnaları', 'Beklenen varışlar ile odada kalan ve çıkışı tamamlanan misafirleri karşılaştırın. Gelmeme, uzatma, oda değişikliği ve bakiye nedeniyle bekleyen çıkışları ilgili sorumluya aktarın.'],
      ['Folyo kalemlerini kontrol edin', 'Konaklama, oda hesabına aktarılan servisler, tahsilatlar, iadeler ve düzeltmeleri kalem kalem inceleyin. Ödeyen farklıysa ilgili folyo ve belge alıcısını doğrulayın.'],
      ['Kasa ve terminali mutabakata alın', 'Nakit sayımı ve terminal raporunu PMS tahsilatlarıyla ödeme türüne göre karşılaştırın. Fark varsa işlemi, tutarı ve nedeni kaydedin. Bir sonraki vardiyaya açık kalan işin sorumlusunu belirtin.'],
      ['Kapanış ve raporlama', 'Yetkili operatör iş günü tarihini ve bekleyen istisnaları son kez doğrular. Kapanış raporundaki oda gelirini ve tahsilatları kontrol edin, denetim kaydı için iş günü ve rapor zamanını birlikte saklayın.'],
    ],
  },
  {
    path: 'doluluk-adr-revpar',
    title: 'Doluluk, ADR ve RevPAR hesaplama',
    intro: 'Oda performansını aynı iş günü, oda kapsamı ve gelir tanımıyla ölçün.',
    sections: [
      ['Doluluk oranı', 'Satılan oda gecesi sayısını satışa açık oda gecesi sayısına bölüp 100 ile çarpın. 100 satışa açık odanın 75’i satıldıysa doluluk %75’tir. Bakım nedeniyle kapatılan odaların raporda nasıl sayıldığını kaydedin.'],
      ['Ortalama günlük oda fiyatı (ADR)', 'Oda gelirini satılan oda gecesi sayısına bölün. Oda geliri 150.000 TL ve 75 oda satılmışsa ADR 2.000 TL’dir. Oda dışı POS satışını ayrı izleyin ve iadeler için aynı rapor kuralını kullanın.'],
      ['Satışa açık oda başına gelir (RevPAR)', 'Oda gelirini satışa açık oda gecesi sayısına bölün. Bu örnekte 150.000 TL / 100 = 1.500 TL. Aynı sonucu ADR’yi doluluk oranıyla çarparak kontrol edebilirsiniz.'],
      ['Dönem karşılaştırması', 'Ayları karşılaştırmadan önce iki dönemin oda kapsamını, para birimini ve vergilerin rapora dahil edilip edilmediğini kontrol edin. Çok günlük dönem için pay ve paydayı ayrı ayrı toplayın.'],
    ],
  },
  {
    path: 'resepsiyon-ve-kat-hizmetleri',
    title: 'Resepsiyon ve kat hizmetleri koordinasyonu',
    intro: 'Aynı gün çıkış ve giriş yapılan odalarda temizlik, kontrol ve misafire oda teslimi için örnek vardiya akışı.',
    sections: [
      ['Vardiya başında listeyi hazırlayın', 'Günün çıkışlarını, erken varışları ve oda değişikliklerini ön bürodan alın. Kat hizmetleri amiri görevleri kat, ekip ve teslim saatine göre planlar.'],
      ['Odanın durumunu adım adım güncelleyin', 'Oda boşaldığında temizlik görevini açın. Görev tamamlanınca kontrolü kaydedin. Arıza varsa teknik servise iş emri açın ve oda tekrar satışa çıkmadan resepsiyonla kontrol edin.'],
      ['Vardiya devrinde kalan işi gösterin', 'Temizliği bekleyen veya kontrol edilemeyen odalar için durum ve sorumlu bilgisi bırakın. Resepsiyon, anahtar tesliminden hemen önce oda durumunu tekrar kontrol eder.'],
      ['Bir iş gününü demoda prova edin', 'Bir rezervasyonu alın, odaya giriş yapın, restoran harcamasını uygun bir folyoya aktarın ve çıkış sonrası temizliği kaydedin. İşlemler tamamlanınca oda durumunu ve ilgili gün sonu raporunu tekrar açın.'],
    ],
  },
  {
    path: 'oda-hesabina-pos-aktarimi',
    title: 'Restoran harcamasını oda hesabına aktarma',
    intro: 'Restoran fişinin doğru konaklamaya ve doğru folyoya işlendiğini POS ile resepsiyon birlikte doğrulasın.',
    sections: [
      ['Odayı ve açık konaklamayı doğrulayın', 'Oda numarasını, misafir adını ve etkin konaklamayı kontrol edin. Bir odada birden çok konaklayan varsa gider için anlaşılmış ödeyeni ve folyoyu teyit edin.'],
      ['Tutarı POS ve folyoda karşılaştırın', 'POS’ta oda hesabına aktarım seçeneğini kullanın. Kaydın sonucu geldiğinde fiş numarası, tutar ve para birimini folyoda kontrol edin. Bağlantı kesilirse yeniden göndermeden önce fişin durumunu kontrol edin.'],
      ['Düzeltme ve gün sonu', 'İade gereken işlemi özgün fiş üzerinden bulun. Yetkili personelin onayını alın ve düzeltmenin POS ile folyoda hangi kalemlere yansıdığını doğrulayın. Oda hesabına aktarılan satışı kart tahsilatından ayrı mutabakata alın.'],
    ],
  },
];

export const turkishModulePages = [
  {
    path: '/otel-programi/restoran-pos/',
    title: 'Otel restoran POS sistemi',
    intro: 'Restoran siparişi, kasa satışı ve uygun konaklama folyolarına aktarımları takip edin.',
    sections: [
      ['Adisyon ve ödeme', 'Siparişi adisyona işleyin, ödeme sırasında ödeme türünü kaydedin. Hangi kullanıcıların iptal, iade veya fiyat düzeltmesi yapabileceğini tesis rollerine göre tanımlayın.'],
      ['Resepsiyon bağlantısı', 'Oda hesabına aktarılan harcama için doğru konaklamayı ve folyoyu seçin. Kapanışta restoran fişini ve PMS kaydını aynı işlem üzerinden karşılaştırın.'],
      ['Demoda deneyin', 'Bir adisyonu oda hesabına aktarın ve resepsiyondan açın. Ardından ayrı bir kart satışı kaydedip kasa kapanışında her iki ödeme türünü bulun. Yazarkasa ve terminal kapsamını kullandığınız sağlayıcıyla teyit edin.'],
    ],
  },
  {
    path: publicProductLinks.guestExperience,
    title: 'Misafir kartları ve CRM',
    intro: 'Misafir bilgilerini, konaklama geçmişini ve talepleri ön büro ile operasyonun iş akışlarına bağlayın.',
    sections: [
      ['Misafir profili', 'Önce var olan profili arayın. Yetkili kullanıcılar benzer kartları inceleyebilir. Birleştirme kararı verilmeden önce farklı iletişim bilgileri ve bağlı konaklamalar karşılaştırılır.'],
      ['Konaklama sırasında iletişim', 'Oda rehberi ve misafir taleplerinin hangi departmana gittiğini örnek bir konaklamayla kontrol edin. Misafirin giriş ve çıkış tarihindeki erişim akışı pilotta doğrulanabilir.'],
      ['Demoda deneyin', 'Bir test misafirinin iki profilini açın, birleştirmeyi ve geri alma kaydını inceleyin. Ardından aynı misafirin eski ve yeni rezervasyonlarına profilden erişimi kontrol edin.'],
    ],
  },
  {
    path: publicProductLinks.procurement,
    title: 'Otel stok ve satın alma yönetimi',
    intro: 'Stok hareketlerini, satın alma taleplerini ve teslim alınan miktarları aynı tedarik sürecinde izleyin.',
    sections: [
      ['Talep ve sipariş', 'Departmanın talep ettiği miktarı, teslim tarihini ve varsa ikame ürünü belirleyin. Onay sorumlularını ve siparişte esas alınan birimi kaydedin.'],
      ['Teslim alma ve sayım', 'Siparişteki miktarı teslim ve fiili sayımla karşılaştırın. Kısmi teslimat veya iade olduğunda ilgili giriş hareketini ve açık miktarı kontrol edin.'],
      ['Demoda deneyin', 'Bir satın alma talebi açın ve bir kısmının teslim edildiğini kaydedin. Siparişin açık miktarını, depo girişini ve sayımda görünen adedi ayrı ayrı kontrol edin.'],
    ],
  },
  {
    path: '/otel-programi/teknik-servis/',
    title: 'Otel teknik servis ve planlı bakım',
    intro: 'Bakım iş emirlerini, ekipman kayıtlarını ve periyodik bakım planlarını takip edin.',
    sections: [
      ['İş emri ve öncelik', 'Oda veya varlık için bildirilen arızayı, kaynağını ve önceliğini kaydedin. Açık, devam eden ve tamamlanan işlerin durumunu vardiya sırasında gözden geçirin.'],
      ['Varlık ve bakım planı', 'Ekipmanın bulunduğu odayı veya konumu kaydedin. Periyodik bakım planında aralığı ve bir sonraki çalışma tarihini kontrol edin.'],
      ['Demoda deneyin', 'Bir ekipman için bakım planı açın ve zamanı gelen işin iş emirlerinde nasıl göründüğünü inceleyin. Odayı satışa açmadan önce son durumunu resepsiyonla doğrulayın.'],
    ],
  },
  {
    path: '/otel-programi/gelir-yonetimi/',
    title: 'Otel gelir yönetimi ve raporlama',
    intro: 'Doluluk ve oda gelirini aynı dönem için inceleyin, fiyat planlarını mevcut satış kanallarınızla değerlendirin.',
    sections: [
      ['Oda gelirini okuyun', 'Doluluk, ADR ve RevPAR için rapor dönemi ve oda kapsamını sabitleyin. Oda gelirini restoran ve diğer servis gelirlerinden ayrı değerlendirin.'],
      ['Fiyat ve tarife', 'Oda tipine göre fiyatı, geçerli tarihleri ve satış koşullarını gözden geçirin. Kanal bağlantısı varsa değişikliğin hangi sağlayıcıda görüldüğünü test edin.'],
      ['Demoda deneyin', 'Bir hafta içi ve hafta sonu tarifesi oluşturun. Test rezervasyonunda gecelik fiyatı kontrol edin, aynı dönem raporunda örnek oda gelirini karşılaştırın.'],
    ],
  },
  {
    path: '/otel-programi/kbs-ve-e-fatura/',
    title: 'KBS ve e-belge entegrasyonları',
    intro: 'Kimlik bildirimi ile e-Fatura ve e-Arşiv için tesis hesabı, sağlayıcı ve kabul kontrollerini planlayın.',
    sections: [
      ['KBS kurulumu', 'Tesisinizin bağlı olduğu birime uygun bildirim yöntemini ve kullanıcılara verilecek yetkileri kurulumda teyit edin. Hazırlanan bildirimlerin kabul ve hata durumlarını takip edin.'],
      ['Nilvera bağlantısı', 'E-Fatura ve e-Arşiv için etkin sağlayıcı hesabı ile tesisin vergi ve belge ayarlarını doğrulayın. Deneme belgesinde alıcı, tutar ve gönderim sonucunu kontrol edin.'],
      ['Devreye alma kontrolü', 'Temsilî kayıtla bağlantı doğrulaması yapın. Bağlantı kesildiğinde bekleyen işlemleri listeleyin. Tekrar göndermeden önce önceki işlemin durumunu kontrol edin.'],
    ],
  },
  {
    path: publicProductLinks.multiProperty,
    title: 'Çoklu tesis ve otel zinciri yönetimi',
    intro: 'Tesis bazlı personel yetkilerini, operasyonları ve merkezi raporları büyük tesisler ve otel grupları için değerlendirin.',
    sections: [
      ['Tesis yetkileri', 'Resepsiyon, finans ve yöneticiler için görevlerine uygun erişim tanımlayın. Merkez kullanıcısının rapor kapsamını ve yerel ekibin tesis erişimini test hesaplarıyla doğrulayın.'],
      ['Rapor ve operasyon kapsamı', 'Her tesiste iş günü, vergi ve para birimi ayarlarını belirleyin. Merkezi raporu incelerken tesis filtresini, kapsamı ve seçilen günü kontrol edin.'],
      ['500 odalı tesis kabulü', 'Kurumsal paketi değerlendirirken yoğun varış, grup çıkışı, POS aktarımı ve raporlama akışlarını tesisin beklediği işlem hacminde çalıştırın. Entegrasyon sağlayıcılarını ve eşzamanlı kullanıcıları pilot ölçüme dahil edin.'],
    ],
  },
];

export const resourcePages = [
  {
    path: publicProductLinks.about,
    locale: 'tr',
    title: 'Syroce PMS hakkında',
    intro: 'Syroce, rezervasyon, ön büro ve otel operasyonlarını bir arada yönetmek için geliştirilen bir otel yönetim sistemidir.',
    kind: 'about',
    organization,
    sections: [
      ['Syroce nasıl doğdu?', 'Syroce, otellerde rezervasyon, resepsiyon ve kat hizmetleri ekiplerinin aynı konaklamaya dair farklı bilgilerle çalışması sorununa odaklanarak geliştirildi. Rezervasyon, oda hazırlığı ve oda hesabı aynı konaklama kaydı üzerinden izlenebildiğinde vardiya devrinde hangi işin kimde olduğu görülebilir.'],
      ['Ön büro ve otel operasyonu', 'Rezervasyonun alınmasından oda atamasına, misafir girişinden folyo kapanışına kadar günlük işlemler PMS üzerinden yürütülür. Kat hizmetleri ekibi hazırlanan odaları işaretler, resepsiyon teslim durumunu takip eder.'],
      ['Farklı tesislerin ihtiyaçları', 'Butik oteller ve apart tesisler, rezervasyon takvimi ve oda durumuna odaklanabilir. Daha büyük oteller ve zincirler için tesis bazlı yetkiler, merkezi raporlama ve departmanların ortak iş akışları tesisin kullanımına göre planlanır.'],
      ['Kurulum, eğitim ve veri geçişi', 'Kurulumda oda tipleri, tarifeler, kullanıcı rolleri ve entegrasyon kapsamı belirlenir. Mevcut sistemden alınan örnek rezervasyonlar ve açık hesaplar, ekip eğitiminden ve canlı geçişten önce kontrol edilir.'],
      ['Exely bağlantısının kapsamı', 'Exely entegrasyonunun sertifikasyon süreci tamamlandı. Bağlantı tesis hesabı, oda tipi ve tarife eşlemeleri üzerinden yapılandırılır. Devreye alma sırasında rezervasyon, değişiklik ve iptal alımı ile fiyat ve müsaitlik iletimi tesisin kullanacağı akışlara göre kontrol edilir.'],
      ['Eğitim ve teknik destek', 'Kurulumda eğitim alacak ekipler ve ilk canlı iş gününün sorumluları belirlenir. Destek kanalı, çalışma saatleri ve müdahale süreleri satış teklifinde ve hizmet sözleşmesinde teyit edilir.'],
      ['Demo ve iletişim', 'Demo görüşmesinde tesisinize benzer bir operasyonu inceleyebilir, kullandığınız entegrasyonları ve paket kapsamını sorabilirsiniz. Syroce ekibine e-posta ve resmî LinkedIn sayfası üzerinden ulaşabilirsiniz.'],
    ],
  },
  {
    path: pricingPaths.tr,
    locale: 'tr',
    alternate: pricingPaths.en,
    title: 'Otel yönetim programı fiyatları',
    intro: 'Syroce PMS paketlerinin aylık ve yıllık liste fiyatlarını, oda ve kullanıcı sınırlarıyla birlikte karşılaştırın.',
    kind: 'pricing',
    sections: [
      ['Paket kapsamı', 'Tesisinize uygun paketi seçerken oda sayısıyla birlikte kullanıcı hesaplarını, rezervasyon motorunu ve kullanacağınız departmanları kontrol edin. Vergiler, kurulum, veri geçişi ve sağlayıcı ücretleri teklif aşamasında netleşir.'],
      ['8, 80 ve 500 oda örneği', '8 odalı ve iki kullanıcılı tesis için Mini, 80 oda ve 15 kullanıcıya kadar Profesyonel incelenebilir. 500 odalı tesis için Kurumsal paketin uygunluğunu gerçek iş yükü ve entegrasyonlarla pilotta değerlendirin.'],
    ],
  },
  {
    path: pricingPaths.en,
    locale: 'en',
    alternate: pricingPaths.tr,
    title: 'Hotel PMS plans and pricing',
    intro: 'Compare Syroce PMS monthly and annual catalogue prices alongside room and user limits.',
    kind: 'pricing',
    sections: [
      ['What affects the total cost?', 'Allow for property setup, migration, taxes and provider charges. Confirm room and user limits, required departments and integrations with the Syroce team.'],
      ['8, 80 and 500-room examples', 'Mini is an option for eight rooms and two users. Professional supports up to 80 rooms and 15 users. For a 500-room property, assess Enterprise in a pilot with your expected usage and integrations.'],
    ],
  },
  {
    path: moduleDirectoryPath,
    locale: 'tr',
    title: 'Otel yönetimi modülleri',
    intro: 'Resepsiyondan mutfak ve teknik servise kadar Syroce PMS modüllerinin kapsadığı iş akışlarını inceleyin.',
    kind: 'directory',
    sections: [
      ['Rezervasyon ve ön büro', 'Rezervasyon takvimi, varış, oda değişikliği, tahsilat ve çıkış işlemleri için ön büro rehberine bakın. Bir satış kanalı bağlıysa eşlemeyi ve iptal akışını ayrı test edin.'],
      ['Operasyon ve finans', 'Kat hizmetleri, teknik servis, restoran, stok ve satın alma için ilgili modülü açın. Oda hesabına işlenen kalemlerin gün sonu raporuna nasıl yansıdığını birlikte kontrol edin.'],
    ],
  },
  {
    path: publicProductLinks.propertyTypes,
    locale: 'tr',
    title: 'Tesis türlerine göre otel PMS çözümleri',
    intro: 'Butik otel, bungalov, apart, şehir oteli, tatil köyü ve zincir için PMS seçiminde farklılaşan iş akışları.',
    kind: 'property-directory',
    sections: [
      ['Butik otel ve bungalov', 'Bağımsız birimlerin müsaitliğini tek takvimde takip edin. Temizlik tamponu, giriş talimatları ve depozito koşullarını örnek bir hafta sonu rezervasyonunda deneyin. Ayrı kuralları olan birimleri doğru satış kanalına eşleyin.'],
      ['Apart ve şehir oteli', 'Uzun konaklama uzatması, ara temizlik ve kat hizmetleri teslim saatini prova edin. Şehir otelinde yoğun varış günü, şirket hesabına ücret ayırma ve grup ödemesi için örnek folyo açın.'],
      ['Tatil köyü ve zincir', 'Aynı gün grup girişini, restoran ve diğer departmanlardan oda hesabı aktarımını, tesis bazlı yetkileri ve merkezde görünen rapor toplamını örnek iş günüyle doğrulayın.'],
    ],
  },
  ...propertyPages,
  {
    path: '/otel-programi/kurulum/',
    locale: 'tr',
    title: 'Syroce PMS kurulumu ve eğitim',
    intro: 'Tesis ayarları, örnek veri geçişi, ekip eğitimi ve açılış öncesi kontroller.',
    sections: [
      ['Kurulum hazırlığı', 'Oda tiplerini, tarifeleri, personel rollerini, para birimlerini ve iş günü ayarlarını belirleyin. Harici sağlayıcı bağlantılarını kullanan tesis hesaplarını listeleyin.'],
      ['Örnek veri geçişi', 'Aktarılacak alanları ve veri biçimini mevcut PMS’ten alınan örnek dosyalarla eşleştirin. İleri tarihli rezervasyonlar, açık folyolar ve konaklayan misafirleri örneklemle kontrol edin.'],
      ['Eğitim ve kabul', 'Her departman kendi kullanıcı rolüyle temel işlemleri tamamlar. Tesisin beklediği canlı iş yükü ile ilk varış, çıkış ve gün sonu prova edilir.'],
    ],
  },
  {
    path: publicProductLinks.integrations,
    locale: 'tr',
    title: 'Syroce PMS entegrasyonları',
    intro: 'Exely, HotelRunner, KBS ve Nilvera bağlantılarında tesis kurulumu ve test kapsamı.',
    integrationStatuses: [
      ['Exely', 'Sertifikasyon tamamlandı', 'Bağlantı tesisin hesabı, oda tipleri ve tarifeleriyle kurulur.'],
      ['HotelRunner', 'Tesis bazında kurulum ve kabul', 'Sağlayıcı hesabının yetkisi ile rezervasyon, değişiklik ve iptal akışları test edilir. Fiyat ve müsaitlik yönü bağlantı kapsamına göre teyit edilir.'],
      ['KBS', 'Tesis bazında yetki ve bildirim testi', 'Tesisin bildirim yöntemi ve yetkileri kurulumda doğrulanır. Canlı geçişten önce bildirimin sonucu ve hata takibi kontrol edilir.'],
      ['Nilvera', 'Sağlayıcı hesabı ve belge kurulumu', 'Etkin sağlayıcı hesabı, belge türü ve fatura ayarları eşleştirilir. Test belgesinin durumu ve hata akışı kontrol edilir.'],
    ],
    sections: [
      ['Exely ve HotelRunner', 'Sağlayıcı hesabının bağlantı yetkisini, oda tipi ve tarife eşlemesini doğrulayın. İlk rezervasyon, değişiklik, iptal, fiyat ve müsaitlik için desteklenen veri yönlerini tek tek test edin.'],
      ['KBS ve Nilvera', 'KBS için tesisin yetki ve bildirim ayarlarını, Nilvera için etkin sağlayıcı hesabı ve belge ayarlarını kontrol edin. Her entegrasyonda bekleyen ve başarısız kayıtların nasıl takip edildiğini deneyin.'],
      ['Canlı geçiş', 'Başlangıç tarihi, kontrollerden sorumlu ekip üyesi ve sağlayıcı kapsamı kurulumda belirlenir. Gerçek akış başlamadan önce test sonucu ve geri dönüş adımı kaydedilir.'],
    ],
  },
  {
    path: helpPath,
    locale: 'tr',
    title: 'Otel PMS yardım merkezi',
    intro: 'Resepsiyon, kat hizmetleri ve finans ekipleri için PMS seçimi, kurulum ve günlük operasyon rehberleri.',
    kind: 'help',
    sections: [
      ['Kurulum ve satın alma', 'Oda ve kullanıcı sayısına uygun paketi belirlemek, yazılım ücretini karşılaştırmak ve açık rezervasyonları taşımak için seçim ve geçiş rehberine bakın.'],
      ['Günlük operasyon', 'Satış kanallarını, oda durumlarını ve oda hesabını aynı iş gününde kontrol edin. Rehberlerde departmanların demoda deneyebileceği örnekler yer alır.'],
    ],
  },
  ...guides.map(guide => ({
    ...guide,
    path: `${helpPath}${guide.path}/`,
    parent: helpPath,
    locale: 'tr',
    kind: 'guide',
  })),
];
