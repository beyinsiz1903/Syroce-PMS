import { publicProductLinks, resourcePages, turkishModulePages } from './pmsResources';

const modules = [
  {
    tr: {
      path: '/otel-programi/on-buro/',
      title: 'Ön büro ve rezervasyon yönetimi',
      image: ['/landing/urun-takvim.webp', 'Syroce PMS rezervasyon takvimi'],
      intro: 'Rezervasyon takviminde müsaitliği görün, beklenen varışları takip edin ve misafir hesabını konaklama boyunca yönetin.',
      sections: [
        ['Rezervasyon ve varış', 'Rezervasyonun tarihini, oda tipini ve ücretini görüntüleyin. Varış kuyruğundan odanın hazırlık durumuna bakıp uygun oda atamasını yapın.'],
        ['Misafir hesabı ve hareketler', 'Konaklama kalemleri, ek harcamalar ve tahsilatlar rezervasyona bağlı folyoda izlenir. Kullanıcı yetkileri, personelin erişebileceği işlemleri belirler.'],
        ['Demoda deneyin', 'Müsait bir oda için rezervasyon açın. Misafirin girişini yapın, oda değişikliğini kaydedin ve kalan bakiyeyi kontrol edin.'],
      ],
    },
    en: {
      path: '/en/hotel-pms/front-desk/',
      title: 'Front desk and reservations',
      image: ['/landing/urun-takvim.webp', 'Syroce PMS reservation calendar'],
      intro: 'See room availability, track expected arrivals and manage the guest folio throughout the stay.',
      sections: [
        ['Reservations and arrivals', 'Review dates, room types and rates on the booking calendar. Check room readiness in the arrivals queue before assigning a room.'],
        ['Guest accounts', 'Track room charges, extras and payments on the reservation folio. User permissions determine which actions each team member can perform.'],
        ['Try it in a demo', 'Create a booking, check in the guest, record a room move and inspect the outstanding balance.'],
      ],
    },
  },
  {
    tr: {
      path: '/otel-programi/kat-hizmetleri/',
      title: 'Kat hizmetleri ve oda hazırlığı',
      image: ['/landing/urun-kat-hizmetleri.webp', 'Syroce PMS kat hizmetleri ekranı'],
      intro: 'Çıkış yapan odaların temizlik ve kontrol durumunu kat hizmetleriyle ön büro aynı sistemden izlesin.',
      sections: [
        ['Oda durumu', 'Odaları temizlik, kontrol ve bakım durumuna göre inceleyin. Ön büro, yeni bir odayı teslim etmeden önce odanın güncel durumunu kontrol edebilir.'],
        ['Ekip çalışması', 'Profesyonel paket mobil kat hizmetleri ve teknik bakım araçlarını içerir. Görev akışını tesisinizdeki ekip yapısına ve vardiyalara göre değerlendirin.'],
        ['Demoda deneyin', 'Aynı gün çıkış ve giriş olan bir odayı temizlikten kontrole ilerletin. Ön büronun oda durumunu nasıl gördüğünü kontrol edin.'],
      ],
    },
    en: {
      path: '/en/hotel-pms/housekeeping/',
      title: 'Housekeeping and room readiness',
      image: ['/landing/urun-kat-hizmetleri.webp', 'Syroce PMS housekeeping view'],
      intro: 'Give the front desk and housekeeping teams a shared view of rooms after checkout, through cleaning and inspection.',
      sections: [
        ['Room status', 'Review cleaning, inspection and maintenance status by room. The front desk can check readiness before handing over a room.'],
        ['Team workflows', 'The Professional plan includes mobile housekeeping and maintenance tools. Evaluate task flows against your team structure and shifts.'],
        ['Try it in a demo', 'Move a same-day turnaround room from cleaning to inspection and check the status the front desk can see.'],
      ],
    },
  },
  {
    tr: {
      path: publicProductLinks.distribution,
      title: 'Kanal yönetimi ve online rezervasyon',
      intro: 'Satış kanallarından gelen rezervasyonları ön büro akışına bağlayın. Oda tipi, tarife ve veri yönünü kurulum testinde doğrulayın.',
      sections: [
        ['Sağlayıcı bağlantısı', 'Exely ve HotelRunner bağlantıları tesis bazında kurulur. Hangi rezervasyon, fiyat ve müsaitlik işlemlerinin kullanılacağı sağlayıcı hesabına ve eşlemeye bağlıdır.'],
        ['Doğrudan satış', 'Profesyonel paket rezervasyon motorunu ve fiyat yönetimini içerir. Mevcut web sitenizin doğrudan rezervasyon akışını kurulum görüşmesinde değerlendirin.'],
        ['Demoda deneyin', 'Kullandığınız sağlayıcıyla bir test rezervasyonu yapın. Oda tipi ve tarifenin PMS’e nasıl yansıdığını, değişiklik ve iptalin hangi yönde aktarıldığını inceleyin.'],
      ],
    },
    en: {
      path: '/en/hotel-pms/distribution/',
      title: 'Channel management and online reservations',
      intro: 'Connect channel reservations to front-desk workflows and verify room mappings, rate plans and data direction during setup.',
      sections: [
        ['Provider connections', 'Exely and HotelRunner connections are set up per property. Booking, rate and availability flows depend on the provider account and mapping.'],
        ['Direct sales', 'The Professional plan includes a booking engine and rate management. Review how direct bookings would work with your existing hotel website.'],
        ['Try it in a demo', 'Run a test booking with your provider. Check the room type and rate in the PMS, then review how a change or cancellation is passed between systems.'],
      ],
    },
  },
  {
    tr: {
      path: '/otel-programi/folyo-gun-sonu/',
      title: 'Misafir folyosu, tahsilat ve gün sonu',
      intro: 'Konaklama ve ek hizmet kalemlerini misafir hesabında izleyin. Gün sonundan önce tahsilatla bakiyenin tutarlılığını kontrol edin.',
      sections: [
        ['Folyo ve ödemeler', 'Konaklama kalemlerini, ek hizmetleri ve tahsilatı misafir hesabı üzerinden değerlendirin. Gelişmiş folyo ve gün sonu işlemleri Profesyonel pakette yer alır.'],
        ['E-belge bağlantısı', 'Nilvera ile e-Fatura ve e-Arşiv akışı için etkin sağlayıcı hesabı, tesisin vergi ve belge ayarları ile entegrasyon yetkisi gerekir.'],
        ['Demoda deneyin', 'Bir ek hizmeti folyoya işleyin, ödemeyi kaydedin ve bakiyeyi kontrol edin. Ardından aynı iş gününün raporunu açın.'],
      ],
    },
    en: {
      path: '/en/hotel-pms/folio-night-audit/',
      title: 'Guest folios, payments and night audit',
      intro: 'Review accommodation charges and extras on the guest account, then reconcile payments and balances before closing the business day.',
      sections: [
        ['Folios and payments', 'Review room charges, extras and collections on the guest account. The Professional plan includes advanced folio and night audit workflows.'],
        ['Electronic invoicing in Türkiye', 'Nilvera e-invoicing requires an active provider account, property tax and document settings, and integration permissions.'],
        ['Try it in a demo', 'Post a service to the folio, record a payment and verify the balance. Open the report for the same business day.'],
      ],
    },
  },
];

export const productPaths = { tr: '/otel-programi', en: '/en/hotel-pms/' };
export const moduleLinks = locale => [
  ...modules.map(module => module[locale]),
  ...(locale === 'tr' ? turkishModulePages : []),
];

export const pmsPublicPages = [
  ...resourcePages,
  ...turkishModulePages.map(page => ({ ...page, locale: 'tr', kind: 'module' })),
  ...modules.flatMap(module => ['tr', 'en'].map(locale => ({
    ...module[locale],
    locale,
    alternate: module[locale === 'tr' ? 'en' : 'tr'].path,
    kind: 'module',
  }))),
  {
    path: productPaths.en,
    locale: 'en',
    alternate: productPaths.tr,
    title: 'Hotel property management system',
    intro: 'Syroce PMS brings reservations, front desk, housekeeping and folios together for boutique properties, independent hotels and larger hotel operations in Türkiye.',
    sections: [
      ['8-room boutique hotel', 'The Mini plan supports up to 15 rooms and two user accounts. It covers the booking calendar, front desk, guest records and basic folios.'],
      ['Small hotel PMS pricing', 'A product demo is available. For ongoing operation, compare the published plan price, room limit and number of staff accounts. Ask which integrations, training and data migration services are included in the offer for your property.'],
      ['80-room independent hotel', 'The Professional plan supports up to 80 rooms and 15 user accounts. It includes advanced folios and night audit, mobile housekeeping, rate management and a booking engine.'],
      ['500-room property or hotel group', 'The Enterprise plan is the relevant option to evaluate. The catalogue does not define fixed room or user limits. Test peak arrivals, group operations and concurrent usage against the property’s setup before rollout.'],
      ['Golf, spa, banqueting, HR and accounting', 'Golf, spa, banqueting and HR are add-on modules on every plan. Golf rounds, spa treatments and restaurant bills can be charged to the room folio. General accounting is part of the Professional and Enterprise plans.'],
      ['Setup and integrations', 'Review migration scope with sample records. Exely, HotelRunner, KBS identity reporting and Nilvera e-invoicing require property-specific setup and verification.'],
    ],
    kind: 'product',
  },
  {
    path: '/otel-programi/karsilastirma/',
    locale: 'tr',
    title: 'Otel PMS karşılaştırması',
    intro: 'Syroce, Elektraweb, HMS Otel Programı, HotelRunner ve Exely için ön büro, satış kanalları ve finans akışlarını ürünlerin yayımladığı belgeler üzerinden inceleyin.',
    sections: [
      ['Ön büro', 'Aynı örnek rezervasyonla oda ataması, misafir girişi, oda değişikliği ve çıkış akışını karşılaştırın. Yoğun varış günleri için toplu işlem sonuçlarını kontrol edin.'],
      ['Satış kanalları', 'Kullandığınız kanalda fiyat ve müsaitliğin nasıl aktarıldığını, rezervasyon değişikliği ve iptalinin PMS’e nasıl geldiğini test edin.'],
      ['Finans ve yerel işlemler', 'Oda hesabı, tahsilat ve gün sonu raporunu aynı iş günüyle karşılaştırın. KBS ve e-belge için tesis hesabınıza, pakete ve sağlayıcıya uygun yöntemi teyit edin.'],
      ['Aylık ve yıllık maliyet, oda ve hesap sınırları', '22 oda için Syroce Basic aylık 79 €, yıllık 790 € ve dört kullanıcı hesabı sunar. HMS’nin 21–30 oda tarifesi aylık 112 €, yıllık 445 € ve kullanıcı başına ek lisans ücreti olmadan yayımlanır. Kurulum, veri geçişi, sağlayıcı ücretleri ve ek hesaplar dahil aynı 12 aylık kapsamı karşılaştırın.'],
      ['Satış kanalı, restoran ve stok', 'Gerekli OTA bağlantısını, restoran hesabının folyoya aktarılmasını ve bir satın alma işleminin stoktaki etkisini aynı demoda kontrol edin. Şube, kasa ve terminal sınırlarını teklif metnine yazdırın.'],
      ['Yerel kurulum, eğitim ve destek', 'Bulut erişimi ve tesis içi sunucu seçeneklerini ayrı tekliflerde inceleyin. Yedekten dönüşü, eski sistemden bir örnek rezervasyon aktarımını ve ekip eğitimini prova edin. Yazılı teklifte destek saatlerini, müdahale süresini ve fiyata dahil veri aktarımını karşılaştırın.'],
      ['Tesis tipi ve ölçeği', '8 odalı bir otelde iki ayrı kullanıcıyla temel operasyonu karşılaştırın. 80 odalı bir otelde departmanların hesap ihtiyacını ve bağlantıları sayın. 500 odalı tesis veya otel grubu için yoğun vardiya, grup işlemleri ve merkezi yetkilendirmeyi yük altında doğrulayın.'],
    ],
    vendors: [
      ['Syroce', 'Rezervasyon, varış kuyruğu, kat hizmetleri ve folyo', 'Paket ve sağlayıcıya göre kanal yönetimi, Exely ve HotelRunner bağlantısı', 'Gün sonu, tesis kurulumu ile KBS ve Nilvera e-belge bağlantısı', productPaths.tr],
      ['Elektraweb', 'Rezervasyon, resepsiyon ve kat hizmetleri', 'Kanal yöneticisi ve rezervasyon motoru', 'Folyo, faturalama ve kimlik bildirimi', 'https://modules.elektraweb.com/en/elektraweb/on-buro/'],
      ['HMS Otel Programı', 'Ön büro, rezervasyon takvimi ve oda durumu', 'Kanal yöneticisi ve online rezervasyon', 'Kasa, ön muhasebe ve KBS', 'https://www.hms.gen.tr/otel-programi'],
      ['HotelRunner', 'PMS rezervasyon ve ön büro işlemleri', 'Kanal yönetimi ve online satış', 'PMS tahsilat ve tedarikçi ödeme akışları', 'https://support.hotelrunner.com/en/property-management-system/'],
      ['Exely', 'Rezervasyon, misafir profili ve kat hizmetleri', 'Kanal yöneticisi ve rezervasyon motoru ürünleri', 'Ödemeler, faturalar ve performans raporları', 'https://exely.com/products/'],
    ],
    comparisonSources: [
      ['Syroce paket kapsamı ve liste fiyatları', '/otel-programi/fiyatlar/'],
      ['HMS oda aralıklarına göre ücretler ve teknik destek', 'https://www.hms.gen.tr/fiyatlar'],
      ['Elektraweb bulut PMS, paket, destek ve eğitim açıklamaları', 'https://elektraweb.com/en/'],
      ['HotelRunner paket ve fiyat kapsamı', 'https://hotelrunner.com/en/pricing/'],
      ['Exely PMS ürün kapsamı', 'https://exely.com/products/pms/'],
    ],
    kind: 'comparison',
  },
];
