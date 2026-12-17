const DEFAULT_CONTRACT = {
  dataSource: 'PMS işlem kayıtları',
  dateScope: 'Ekranda seçilen rapor dönemi',
  financialScope: 'Rapor türüne göre tahakkuk, folyo hareketi veya tahsilat',
  currencyRule: 'Farklı para birimleri dönüştürülmeden toplanmaz; ayrı gösterilir.',
};

const FINANCIAL_CONTRACT = {
  ...DEFAULT_CONTRACT,
  dataSource: 'Onaylı folyo hareketleri, rezervasyon gece kayıtları ve ödeme kayıtları',
  financialScope: 'Tahsilat, oda geliri ve fiyat düzeltmesi ayrı kalemlerdir.',
};

const COLLECTION_CURRENCY_RULE = 'TRY raporlama toplamı işlemde saklanan tarihsel kurla hesaplanır; kuru eksik hareketler uyarıyla ayrılır. Fiziken alınan döviz ayrıca gösterilir.';
const GL_CURRENCY_RULE = 'Genel muhasebe TRY baz defteridir. Yabancı para bilgisi ayrı tutulur; tesis döviziyle yeniden etiketlenmez.';

const CONTROL_CONTRACT = {
  ...DEFAULT_CONTRACT,
  dateScope: 'Raporun kendi başlangıç ve bitiş tarihleri dahildir.',
  currencyRule: 'Tesis para birimi ve kayıtlı işlem kuru kullanılır. Eksik kur boş gösterilir.',
};

export const REPORT_CONTRACTS = {
  closing_ledger: { ...CONTROL_CONTRACT, dataSource: 'Mühürlü genel muhasebe fişleri ve tamamlanan gün sonları', financialScope: 'Alacak ve güvence kontrol hesaplarının açılışı, hareketi ve kapanışı', currencyRule: GL_CURRENCY_RULE },
  subledger_history: { ...CONTROL_CONTRACT, dataSource: 'Gün sonu folyo, cari ve fon arşivleri', financialScope: 'Önceki gün kapanışı açılış bakiyesidir. Kaynak bazında değişim hesaplanır.' },
  fund_movements: { ...CONTROL_CONTRACT, dataSource: 'Ödeme defteri ve güvence hareketi kaynakları', financialScope: 'Tahsilat, iade ve mahsup ayrı işlemlerdir.' },
  control_exceptions: { ...CONTROL_CONTRACT, dataSource: 'İşlenmiş ücret, ödeme, fiyat değişikliği ve iptal kayıtları', financialScope: 'İşlenmiş finansal etkiler ve rezervasyon fiyat kayıtları gösterilir.' },
  tax_detail: { ...CONTROL_CONTRACT, dataSource: 'Folyo, ekstra ve POS vergi dayanakları', financialScope: 'Matrah, KDV, konaklama vergisi ve brüt toplam.' },
  booking_pace: { ...CONTROL_CONTRACT, dataSource: 'Gece bazında rezervasyon ve blok arşivleri', dateScope: 'Seçili konaklama geceleri ve arşivin gözlem günü', financialScope: 'Oda sayısı ve iki arşiv arasındaki fark.', currencyRule: 'Finansal tutar içermez.' },
  channel_margin: { ...CONTROL_CONTRACT, dataSource: 'İşlenmiş oda gelirleri ve onaylı acente ekstreleri', financialScope: 'İşlenen gelir, tahmini komisyon ve onaylı ekstre kendi dayanağını korur.' },
  management_results: { ...CONTROL_CONTRACT, dataSource: 'İşlenmiş gelir, mühürlü fiş, bütçe ve oda tahmini kayıtları', financialScope: 'Vergi hariç gerçekleşen gelir ve ileri tarihli tahmin. Bütçe farkı, her ayın kendi bütçe kategorileriyle karşılaştırılır.' },
  group_events: { ...CONTROL_CONTRACT, dataSource: 'Grup blokları, rezervasyonlar ve MICE gerçekleşenleri', financialScope: 'Grup gece geliri ve etkinlik gelir/maliyeti kendi satırlarında gösterilir.' },
  operations_productivity: { ...CONTROL_CONTRACT, dataSource: 'Görev tamamlama kayıtları ve oda envanteri', financialScope: 'İş adedi, ölçülen süre ve oda kapasitesi.', currencyRule: 'Finansal tutar içermez.' },
  closing_packet: { ...CONTROL_CONTRACT, dataSource: 'Tamamlanan gün sonları, muhasebe fişi ve rapor arşivleri', financialScope: 'Kapanış ve kaynak kanıtı.', currencyRule: 'Finansal tutar içermez.' },
  flash_report: { ...FINANCIAL_CONTRACT, dateScope: 'Seçili PMS iş günü; oda durumu güncel operasyon anıdır.' },
  overview: { ...FINANCIAL_CONTRACT, dateScope: 'Seçilen gün veya son 30 gün' },
  revenue: { ...FINANCIAL_CONTRACT, dataSource: 'Ortak işlenmiş folyo, ek harcama ve tamamlanmış POS defteri; odaya aktarımlar tek, iadeler kendi iş gününde.', dateScope: 'Rapor içindeki tek başlangıç/bitiş aralığı; kart, grafik, kategori ve Excel aynı kapsamdır.', financialScope: 'Toplam kayıttaki vergiler dahil, bahşiş hariçtir. Net/vergi kırılımı eksikse doğrulanamadı gösterilir. Kaynak farkları gizlenmez; tahsilat veya rezervasyon bedeli değildir.' },
  adr_revpar: {
    ...FINANCIAL_CONTRACT,
    financialScope: 'ADR = oda geliri / satılan oda-gecesi. RevPAR = oda geliri / satılabilir oda-gecesi.',
  },
  occupancy: { ...DEFAULT_CONTRACT, dataSource: 'Fiziksel oda envanteri, tarihli satış blokları ve rezervasyon geceleri', dateScope: 'Rapordaki başlangıç/bitiş seçimi (dahil); çıkış gecesi hariç. Gerçekleşen iş gününe kadar, beklenen iş gününden itibaren.', financialScope: 'Finansal tutar içermez. Atanmamış kesin rezervasyon beklenen doluluğa dahildir; opsiyon/iptal/no-show hariç. Dönem yüzdesi oda-gecesi ağırlıklıdır.' },
  forecast_reports: { ...FINANCIAL_CONTRACT, dataSource: 'Aktif fiziksel odalar, kapalı oda aralıkları, rezervasyon geceleri, günlük fiyatlar ve kalan kesin grup blokları; istatistiksel tahmin ayrı sekmededir.', dateScope: 'Ön büro forecast başlangıç/bitiş aralığı dahil, çıkış gecesi hariç. İş gününden önce gerçekleşen, iş günü ve sonrası kayıtlı taahhütler. Pace bugün bilinen kayıtlardır, tarihsel iptal snapshot’ı değildir.', financialScope: 'Ön büro doluluğu varsayılan fiziksel kapasiteye göre, alternatif satılabilir kapasiteyle ayrı gösterilir. Rezervasyon bedeli kesinleşmiş gelir/tahsilat değildir; para birimleri toplanmaz. Ücretsiz odalar ve pickup yapılmamış bloklar ADR paydasına girmez.' },
  period: { ...FINANCIAL_CONTRACT, dateScope: 'Seçili dönem, önceki eş uzunluklu dönem ve 365 gün önceki karşılaştırma' },
  room_types: { ...FINANCIAL_CONTRACT, dateScope: 'Doluluk seçili güne, gelir seçili rapor dönemine aittir. Oda başı dönem geliri ADR/RevPAR değildir.', dataSource: 'Aktif oda tipleri, satışa kapalı oda aralıkları ve işlenmiş gelir kayıtları; eski tipler ve eşleşmeyen gelirler dahil' },
  guests: { ...DEFAULT_CONTRACT, dataSource: 'Seçili dönemin rezervasyon ve ek misafir kayıtları', financialScope: 'Konaklama toplamı rezervasyonda bir kez gösterilir; tahsilat değildir.' },
  inhouse: { ...DEFAULT_CONTRACT, dateScope: 'Seçili tarihte fiilen konaklayanlar; çıkış günü dahil değildir.', dataSource: 'Rezervasyon gece aralıkları, birincil ve ek misafirler', financialScope: 'Gece fiyatı konaklamaya aittir; her misafire yeniden yazılmaz.' },
  nationality: { ...DEFAULT_CONTRACT, dataSource: 'Seçili dönem misafir listesi; ek misafirler dahildir.', financialScope: 'Kişi dağılımıdır; rezervasyon veya gelir dağılımı değildir.' },
  front_office: { ...DEFAULT_CONTRACT, dateScope: 'Seçili gündeki beklenen giriş ve çıkışlar', dataSource: 'Rezervasyon ve misafir kayıtları', financialScope: 'Konaklama fiyatı tahsilat anlamına gelmez.' },
  noshow: { ...DEFAULT_CONTRACT, dateScope: 'No-show giriş tarihine; iptal, iptal hareketinin tarihine aittir.', dataSource: 'Seçili dönem no-show ve iptal rezervasyonları', financialScope: 'Rezervasyon bedeli otomatik olarak gerçekleşmiş zarar veya tahsilat sayılmaz.' },
  room_status: { ...DEFAULT_CONTRACT, dataSource: 'Aktif odaların güncel operasyon durumları', dateScope: 'Güncel anlık durum; geçmiş tarihli oda fotoğrafı değildir.', financialScope: 'Finansal tutar içermez.' },
  housekeeping: { ...DEFAULT_CONTRACT, dataSource: 'Kat hizmetleri görevleri ve odaların güncel temizlik durumları', dateScope: 'Görev/hareketler seçili güne; oda durumu güncel ana aittir.', financialScope: 'Finansal tutar içermez.' },
  channels: { ...FINANCIAL_CONTRACT, dataSource: 'Rezervasyon kanalları ve tüm işlenmiş gelirler; eşleşmeyenler ayrı gösterilir', dateScope: 'Seçili gün veya son 30 gün; gelir ve rezervasyon sayısı ayrı ölçülerdir.' },
  sources: { ...FINANCIAL_CONTRACT, dataSource: 'Rezervasyon kaynakları ve tüm işlenmiş gelirler; eşleşmeyenler ayrı gösterilir', dateScope: 'Seçili gün veya son 30 gün; gelir ve rezervasyon sayısı ayrı ölçülerdir.' },
  payments: { ...FINANCIAL_CONTRACT, dateScope: 'Seçili iş günü', financialScope: 'Yalnızca geçerli tahsilat ve iade hareketleri; fiyat düzeltmeleri hariçtir.', currencyRule: COLLECTION_CURRENCY_RULE },
  front_cashier: { ...FINANCIAL_CONTRACT, dateScope: 'Seçili iş günü', financialScope: 'Folyo hareketleri ve geçerli tahsilatlar ayrı hesaplanır.', currencyRule: COLLECTION_CURRENCY_RULE },
  cash_movements: { ...FINANCIAL_CONTRACT, dateScope: 'Hareketin fiilen işlendiği seçili takvim günü; PMS iş gününden farklı olabilir.', financialScope: 'Yalnızca geçerli tahsilat ve iade hareketleri.', currencyRule: COLLECTION_CURRENCY_RULE },
  rate_control: { ...DEFAULT_CONTRACT, dataSource: 'Rezervasyon gece fiyatları ve folyo oda tahakkukları', financialScope: 'Fiyat farkı tahsilat değildir; yalnızca mutabakat farkı olarak gösterilir.' },
  trial_balance: { ...FINANCIAL_CONTRACT, dataSource: 'Ortak gelir, ödeme, konaklama gecesi ve açık folyo defteri', dateScope: 'Gelir ve tahsilat seçili iş gününe aittir. Arşiv bulunan kapalı günler kapanış bakiyelerini gösterir.', financialScope: 'Operasyonel karşılaştırmadır; gelir-tahsilat farkı muhasebe fişi dengesizliği değildir.' },
  daily_analysis: { ...FINANCIAL_CONTRACT, dateScope: 'Seçili PMS iş günü', financialScope: 'İşlenmiş oda geliri esas alınır; yalnız eksik gün/döviz için tahakkuk kullanılır.' },
  expenses: { ...DEFAULT_CONTRACT, dataSource: 'Muhasebe gider kayıtları', dateScope: 'Bu ekranın içindeki başlangıç/bitiş ve para birimi seçimi', financialScope: 'Giderler seçili dövizde gösterilir; ödeme veya GL gideriyle aynı kapsam olduğu varsayılmaz.' },
  departments: { ...DEFAULT_CONTRACT, dataSource: 'Kat hizmetleri, teknik servis ve geçerli fatura durumları', dateScope: 'Açık kayıtlar günceldir. Tamamlanan işler seçili döneme; ödenmiş faturalar düzenlenme tarihine göre döneme aittir.', financialScope: 'Fatura/görev adetleridir; parasal toplam veya dönem tahsilatı değildir.' },
  fnb: { ...FINANCIAL_CONTRACT, dataSource: 'İşlenmiş F&B folyo/ek gelir ve tamamlanmış POS kayıtları', dateScope: 'Seçili gün', financialScope: 'İadeler işaretli, odaya aktarımlar tek kayıt; bahşiş gelirden ayrıdır.' },
  gl_trial_balance: { ...DEFAULT_CONTRACT, dataSource: 'Onaylanmış genel muhasebe fişleri', dateScope: 'Seçili tarihe kadar birikimli', financialScope: 'Muhasebeleşmiş borç ve alacak bakiyeleri.', currencyRule: GL_CURRENCY_RULE },
  income_statement: { ...DEFAULT_CONTRACT, dataSource: 'Onaylanmış genel muhasebe fişleri', financialScope: 'Muhasebeleşmiş gelir, gider ve dönem sonucu.', currencyRule: GL_CURRENCY_RULE },
  balance_sheet: { ...DEFAULT_CONTRACT, dataSource: 'Onaylanmış genel muhasebe fişleri', dateScope: 'Seçili tarih itibarıyla birikimli', financialScope: 'Rapor tarihi itibarıyla varlık, yükümlülük ve özkaynak.', currencyRule: GL_CURRENCY_RULE },
  journal: { ...DEFAULT_CONTRACT, dataSource: 'Onaylanmış genel muhasebe fişleri', financialScope: 'Yevmiye hareketleri; taslak fişler hariçtir.', currencyRule: GL_CURRENCY_RULE },
  official: { ...DEFAULT_CONTRACT, dataSource: 'Seçili tarihteki misafir ve konaklama kayıtları', financialScope: 'Resmî liste; finansal toplamlar yalnızca bilgi amaçlıdır.' },
  police: { ...DEFAULT_CONTRACT, dataSource: 'Seçili tarihte fiilen konaklayan misafir kayıtları', financialScope: 'Finansal tutar içermez.' },
};

export function getReportContract(section) {
  return REPORT_CONTRACTS[section] || DEFAULT_CONTRACT;
}
