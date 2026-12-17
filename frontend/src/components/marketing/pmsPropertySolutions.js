const calendar = ['/landing/urun-takvim.webp', 'Syroce PMS rezervasyon ve müsaitlik takvimi', 1440, 692];
const frontDesk = ['/landing/urun-on-buro.webp', 'Syroce PMS ön büro demo ekranı', 1150, 442];
const housekeeping = ['/landing/urun-kat-hizmetleri.webp', 'Syroce PMS oda hazırlığı ekranı', 1170, 446];

export const propertySolutions = [
  {
    slug: 'butik-otel-programi',
    title: 'Butik otel yönetim programı',
    intro: 'Butik otellerde rezervasyon takvimini, misafir tercihlerini ve oda teslimini aynı konaklama üzerinden yönetin. Paketinizi oda ve personel hesabı sayısına göre inceleyin.',
    image: frontDesk,
    planIds: ['mini', 'basic'],
    sections: [
      ['Oda özelindeki tercihleri kaydedin', 'Bir konaklamada oda tipi, erken giriş talebi ve misafir tercihini kaydedin. Sonraki vardiyada rezervasyon, hazır oda ve varsa ek harcamanın aynı misafir kaydıyla eşleştiğini kontrol edin.'],
      ['Doluluk arttığında son odayı kontrol edin', 'Bir hafta sonu için iki farklı oda tipini eşleyin. Kanal bağlantısı kullanıyorsanız son odanın satışı, iptalin geri gelişi ve tekrar açılan müsaitliği aynı testte izleyin.'],
      ['22 odalı bir otelin vardiyasını planlayın', 'Basic, en fazla 30 oda ve dört kullanıcı hesabı olan tesisler için değerlendirilebilir. İşletme yöneticisi, gündüz ve gece resepsiyonistleri ile kat hizmetleri sorumlusu ayrı hesap kullanıyorsa dört hesap gerekir. Ek personel hesabı veya restoran POS ihtiyacı varsa üst paketin kapsamını karşılaştırın.'],
    ],
    questions: [['Oda sayısı tek başına paket seçmeye yeter mi?', '14 oda ve iki kullanıcı hesabında Mini değerlendirilebilir. 22 oda ve dört kullanıcı hesabında Basic incelenebilir. Gündüz ve gece vardiyalarındaki ayrı hesapları da sayın.']],
  },
  {
    slug: 'bungalov-yonetim-programi',
    title: 'Bungalov rezervasyon ve yönetim programı',
    intro: 'Sapanca ve Kartepe’deki bungalovlar dahil, ayrı konaklama birimlerinde hafta sonu müsaitliğini, ödemeleri ve çıkış sonrası temizlik sürecini planlayın.',
    image: calendar,
    planIds: ['mini', 'basic', 'profesyonel'],
    sections: [
      ['Her bungalovu ayrı birim olarak takip edin', 'Farklı kapasiteleri ve isimleri olan evleri takvimde ayrı birimlere bağlayın. Bakım veya temizlik süresi için satışı kapatın. Cumartesi çıkışı ile aynı günün girişinde hazır durumu kontrol edin.'],
      ['Doğrudan ve kanaldan gelen rezervasyonları eşleyin', 'Bir doğrudan rezervasyonda ön ödeme ve kalan tutarı kontrol edin. Aynı birim bir satış kanalına bağlıysa oda tipi eşlemesini, değişikliği ve iptali kurulumda örnek rezervasyonla deneyin.'],
      ['Aynı gün çıkış ve giriş olduğunda ekibi bilgilendirin', 'Bir bungalovun çıkışını kaydedin ve temizliği ilgili birime atayın. Misafire yeni giriş saati vermeden önce hazır durumunu kontrol edin. Bakım süresi uzarsa satışa açmadan önce bağlı takvimlerdeki müsaitliği teyit edin.'],
    ],
    questions: [['Kendi sitemden rezervasyon almak için hangi paketi incelemeliyim?', 'Rezervasyon motoru Profesyonel ve Kurumsal paketlerde yer alır. Mevcut sitenize bağlantıyı ve birimlerin fiyat ile müsaitlik kurallarını demoda inceleyin.']],
  },
  {
    slug: 'sehir-oteli-pms',
    title: 'Şehir oteli için PMS ve ön büro',
    intro: 'Yoğun varış saatlerinde oda atamasını, vardiya devirlerini ve şirket ile misafir hesaplarını kontrol edin.',
    image: frontDesk,
    planIds: ['basic', 'profesyonel', 'kurumsal'],
    sections: [
      ['Yoğun varışa hazırlanın', 'Varış kuyruğundaki rezervasyonları oda hazırlık durumuyla karşılaştırın. Oda değişikliği, şirket misafiri ve erken giriş içeren bir vardiyayı resepsiyon hesaplarıyla prova edin.'],
      ['Şirket konaklamasında hesapları ayırın', 'Konaklama ve kişisel ekstraların farklı ödeyenlere gittiği bir örnek hesap açın. Tahsilat, çıkış ve gün sonu raporundaki toplamları kontrol edin.'],
    ],
    questions: [['Restoran harcamasını odaya aktarmayı nasıl değerlendirebilirim?', 'Profesyonel ve Kurumsal paketlerdeki temel restoran POS kapsamını inceleyin. Örnek bir hesabı misafir odasına işleyip folyoda ve gün sonu raporunda doğrulayın.']],
  },
  {
    slug: 'apart-otel-programi',
    title: 'Apart otel ve residence yönetim programı',
    intro: 'Daire müsaitliğini, konaklama uzatmalarını, ara temizliği ve açık hesapları birim bazında izleyin.',
    image: calendar,
    planIds: ['mini', 'basic', 'profesyonel'],
    sections: [
      ['Uzatma yapmadan önce sonraki girişe bakın', 'Geç çıkış veya uzatma talebinde dairenin bir sonraki rezervasyonunu kontrol edin. Yeni konaklama tarihlerini ve bakiye değişikliğini birlikte gözden geçirin.'],
      ['Uzun konaklamada temizlik ve borcu birlikte izleyin', 'Ara temizlik talebini ilgili odaya bağlayın. Örnek bir haftalık konaklamada kısmi tahsilat, kalan borç ve son çıkış temizliğini ekiplerin kullandığı ekranlarda takip edin.'],
    ],
    questions: [['Farklı binaları tek hesapta takip edebilir miyim?', 'Binaların oda ve yetki düzenini kurulumda belirleyin. Bağımsız tesisler ve merkezi raporlama için Kurumsal paketin çoklu tesis kapsamını inceleyin.']],
  },
  {
    slug: 'zincir-otel-yonetim-sistemi',
    title: 'Zincir ve çok tesisli otel yönetim sistemi',
    intro: 'Yerel ekiplerin kendi tesisindeki işlerini, merkez yöneticilerinin ise yetkili oldukları tesis raporlarını aynı sistemde planlayın.',
    image: housekeeping,
    planIds: ['kurumsal'],
    sections: [
      ['Tesis yetkilerini kullanıcının işiyle eşleyin', 'İki tesis ve ayrı resepsiyon hesaplarıyla pilot kurun. Yerel kullanıcıların rezervasyon, folyo ve oda durumunu kendi tesislerinde gördüğünü kontrol edin. Merkez raporunu tesis filtresiyle karşılaştırın.'],
      ['Yüksek hacimli geçişi sahadaki iş yüküyle ölçün', 'Bir resort veya 500 odalı otel için yoğun varış, toplu çıkış, POS aktarımı ve gün sonunu beklenen eşzamanlı kullanımda deneyin. Kurulum ve kapasiteyi bu pilot üzerinden belirleyin.'],
    ],
    questions: [['Teklifte hangi bilgiler olmalı?', 'Tesis ve oda sayıları, kullanıcı rolleri, veri aktarımının kapsamı ve her mülkün sağlayıcı hesaplarını belirtin. Kurumsal kapsamı ve teknik destek koşullarını yazılı teklifte netleştirin.']],
  },
  {
    slug: 'kucuk-otel-programi',
    title: 'Küçük otel ve pansiyon yönetim programı',
    intro: 'Küçük konaklama tesislerinde Excel ve mesajlardan gelen rezervasyonları düzenlemek için takvimi, oda durumunu ve misafir hesabını kullanın.',
    image: housekeeping,
    planIds: ['mini', 'basic'],
    sections: [
      ['İlk gün için açık kayıtları hazırlayın', 'Rezervasyon defterindeki ileri konaklamaları, tahsil edilen ön ödemeleri ve kalan borçları listeleyin. Başlangıçta bir günlük varışı, değişikliği ve çıkışı örnekleyin.'],
      ['Vardiya ve çalışma biçimine göre hesap açın', 'Rezervasyon ve temizlik işini yapan kişilerin ayrı hesap gereksinimini sayın. Kanal bağlantısı kullanacaksanız test rezervasyonuyla doğrudan kaydın birbiriyle çakışmadığını kontrol edin.'],
    ],
    questions: [['8 odalı bir tesiste hangi paket başlangıç noktası?', 'İki kullanıcı hesabı yeterliyse 15 odaya kadar sunulan Mini paketi inceleyin. Daha fazla hesap veya kanal yöneticisinin geniş kapsamı gerekiyorsa Basic ile karşılaştırın.']],
  },
];
