import { publicProductLinks, resourcePages, turkishModulePages } from './pmsResources';

const modules = [
  {
    tr: {
      path: '/otel-programi/on-buro/',
      title: 'Ön büro ve rezervasyon yönetimi',
      screens: ['resortCalendar', 'frontDesk', 'roomPlan'],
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
      screens: ['resortCalendar', 'frontDesk', 'roomPlan'],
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
      screens: ['housekeeping', 'roomStatus', 'roomPlan'],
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
      screens: ['housekeeping', 'roomStatus', 'roomPlan'],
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
        ['Sağlayıcı bağlantısı', 'Exely ve HotelRunner bağlantıları tesis bazında kurulur. Hangi rezervasyon, fiyat ve müsaitlik işlemlerinin kullanılacağı sağlayıcı hesabına ve eşlemeye bağlıdır. Kanal yöneticisi Basic, Profesyonel ve Kurumsal fiyatına dahildir.'],
        ['Doğrudan satış', 'Rezervasyon motoru bütün paketlere dahildir. Fiyat yönetimi Profesyonel paketle başlar. Mevcut web sitenizin doğrudan rezervasyon akışını kurulum görüşmesinde değerlendirin.'],
        ['Demoda deneyin', 'Kullandığınız sağlayıcıyla bir test rezervasyonu yapın. Oda tipi ve tarifenin PMS’e nasıl yansıdığını, değişiklik ve iptalin hangi yönde aktarıldığını inceleyin.'],
      ],
    },
    en: {
      path: '/en/hotel-pms/distribution/',
      title: 'Channel management and online reservations',
      intro: 'Connect channel reservations to front-desk workflows and verify room mappings, rate plans and data direction during setup.',
      sections: [
        ['Provider connections', 'Exely and HotelRunner connections are set up per property. Booking, rate and availability flows depend on the provider account and mapping. The channel manager is included in the Basic, Professional and Enterprise prices.'],
        ['Direct sales', 'The booking engine is included in every plan. Rate management starts with the Professional plan. Review how direct bookings would work with your existing hotel website.'],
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
    screens: ['resortCalendar', 'housekeeping', 'frontDesk', 'spa', 'kitchen'],
    intro: 'Syroce PMS brings reservations, front desk, housekeeping and folios together for boutique properties, independent hotels and larger hotel operations in Türkiye.',
    sections: [
      ['8-room boutique hotel', 'The Mini plan supports up to 15 rooms and three user accounts at €290 per year. It covers the booking calendar, booking engine, front desk, guest records and basic folios.'],
      ['Small hotel PMS pricing', 'A product demo is available. For ongoing operation, compare the published plan price, room limit and number of staff accounts. Ask which integrations, training and data migration services are included in the offer for your property.'],
      ['22-room city hotel', 'The Basic plan supports up to 30 rooms and six user accounts. It costs €324 per year for up to 10 rooms, €384 for 11–20 and €440 for 21–30. The price includes the channel manager and the booking engine.'],
      ['80-room independent hotel', 'The Professional plan supports up to 80 rooms with unlimited user accounts at €1,190 per year. It includes the channel manager, restaurant POS, general accounting, maintenance and rate management, plus one of the spa, banqueting or HR modules.'],
      ['500-room property or hotel group', 'The Enterprise plan is the relevant option to evaluate. The catalogue does not define fixed room or user limits. Test peak arrivals, group operations and concurrent usage against the property’s setup before rollout.'],
      ['Golf, spa, banqueting, HR and accounting', 'Golf, spa, banqueting, HR and advanced restaurant POS are included in Enterprise. Professional includes one of spa, banqueting or HR, and the other modules can be added to a quote. Golf rounds, spa treatments and restaurant bills can be charged to the room folio. General accounting is part of the Professional and Enterprise plans.'],
      ['Setup and integrations', 'Review migration scope with sample records. Exely, HotelRunner, KBS identity reporting and Nilvera e-invoicing require property-specific setup and verification.'],
    ],
    kind: 'product',
  },
  {
    path: '/otel-programi/karsilastirma/',
    locale: 'tr',
    title: 'Otel programı karşılaştırırken nelere bakmalı?',
    intro: 'Otel programı adaylarını aynı ölçütlerle karşılaştırın: toplam maliyet, modül kapsamı, satış kanalları, verinin yeri ve destek. Her başlıkta Syroce’nin durumunu da bulacaksınız.',
    sections: [
      ['Syroce kimler için uygun?', 'Oda, restoran, golf ve spa harcamasını aynı misafir hesabında toplamak isteyen otelleri hedefler. Kurumsal paket golf, spa, ziyafet, İnsan Kaynakları ve gelişmiş POS’u içerir. Genel muhasebe Profesyonel ile başlar. Tesis küçük başlayıp sonradan bölüm ekleyecekse aynı sistemde devam eder.'],
      ['Yıllık toplam maliyet', 'Lisans ücretine kurulum, veri geçişi, eğitim, kanal yöneticisi ve ek kullanıcı ücretlerini ekleyin. Syroce Basic yıllık 1–10 odada 324 €, 11–20 odada 384 €, 21–30 odada 440 €’dur. Kanal yöneticisi, rezervasyon motoru ve KBS modülü bu fiyata dahildir. 15 odaya kadar Syroce Mini yıllık 290 €’dur, kanal yöneticisi ayrıca alınır.'],
      ['Kullanıcı sayısı', 'Aynı anda kaç kişinin ayrı hesapla çalışacağını sayın ve ek hesabın ücretini sorun. Syroce Basic altı kullanıcı hesabına kadar destekler, Profesyonel’de kullanıcı sınırı yoktur.'],
      ['Restoran, spa, golf ve muhasebe', 'Bu bölümler ayrı programlarda kalırsa misafir hesabı elle birleştirilir. Syroce Profesyonel yıllık 1.190 €’dur. Restoran POS, genel muhasebe, teknik servis ve sınırsız kullanıcının yanında spa, ziyafet veya İnsan Kaynakları modüllerinden birini içerir.'],
      ['Satış kanalları', 'Kullandığınız kanalda fiyat ve müsaitliğin nasıl aktarıldığını, değişiklik ve iptalin PMS’e nasıl geldiğini her adayda test edin. Syroce’de kanal yöneticisi Basic ve üzerindeki paketlere dahildir.'],
      ['Verinin yeri', 'Syroce web üzerinden kullanılır. Otelin kendi ana bilgisayarında çalışan kurulum seçeneği pilot aşamasındadır. Yedekten dönüşü ve internet kesildiğinde hangi işlerin sürdüğünü her üründe ayrı sorun.'],
      ['Karar vermeden önce', 'Her adayda aynı örnek günü deneyin: rezervasyon, oda değişikliği, ek harcama, kısmi tahsilat, çıkış ve gün sonu. Kurulum, veri geçişi, eğitim, destek saatleri ve ek hesap ücretini on iki aylık yazılı teklifte karşılaştırın.'],
    ],
    kind: 'comparison',
  },
];
