export const plans = [
  {
    id: 'mini',
    name: 'Mini',
    maxRooms: 15,
    maxUsers: 2,
    fit: '15 odaya ve 2 kullanıcıya kadar',
    monthlyPrice: 35,
    yearlyPrice: 350,
    description: 'Küçük oteller, pansiyonlar ve butik tesisler için temel operasyon.',
    features: ['Rezervasyon takvimi ve ön büro', 'Misafir kayıtları ve temel folyo', 'Oda ve temizlik durumu'],
  },
  {
    id: 'basic',
    name: 'Basic',
    maxRooms: 30,
    maxUsers: 4,
    fit: '30 odaya ve 4 kullanıcıya kadar',
    monthlyPrice: 79,
    yearlyPrice: 790,
    description: 'Ön büro, kat hizmetleri ve satış kanallarını birlikte yöneten oteller için.',
    features: ['Kanal yönetimi modülü', 'Gelişmiş kat hizmetleri', 'Misafir yönetimi ve raporlar'],
  },
  {
    id: 'profesyonel',
    name: 'Profesyonel',
    maxRooms: 80,
    maxUsers: 15,
    fit: '80 odaya ve 15 kullanıcıya kadar',
    monthlyPrice: 299,
    yearlyPrice: 2990,
    description: 'Daha ayrıntılı fiyat, satış ve operasyon araçlarına ihtiyaç duyan tesisler için.',
    features: ['Fiyat yönetimi ve rezervasyon motoru', 'Gelişmiş folyo ve gün sonu', 'Mobil kat hizmetleri ve teknik bakım'],
  },
  {
    id: 'kurumsal',
    name: 'Kurumsal',
    maxRooms: Infinity,
    maxUsers: Infinity,
    fit: 'Büyük oteller ve zincirler',
    monthlyPrice: 799,
    yearlyPrice: 7990,
    description: 'Birden fazla tesisi veya departmanı ortak bir operasyon yapısında yönetmek için.',
    features: ['Çoklu tesis ve merkezi raporlama', 'Tesis bazlı kullanıcı yetkileri', 'Operasyon ve finans modülleri'],
  },
];

// Rows describe the public catalogue defaults. Provider activation and offers are property-specific.
export const planScopeRows = [
  ['Ön büro ve rezervasyon', 'Front desk and reservations', ['included', 'included', 'included', 'included']],
  ['Restoran POS', 'Restaurant POS', ['excluded', 'excluded', 'basic', 'basic']],
  ['Kanal yönetimi', 'Channel management', ['limitedConnection', 'connection', 'connection', 'connection']],
  ['KBS bildirimi', 'KBS identity reporting', ['connection', 'connection', 'connection', 'connection']],
  ['E-fatura ve Nilvera', 'E-invoicing and Nilvera', ['quote', 'quote', 'quote', 'quote']],
  ['Rezervasyon motoru', 'Booking engine', ['excluded', 'excluded', 'included', 'included']],
  ['Misafir yönetimi ve CRM', 'Guest management and CRM', ['basic', 'advanced', 'advanced', 'salesCrm']],
  ['Stok ve satın alma', 'Inventory and purchasing', ['quote', 'quote', 'quote', 'quote']],
  ['Teknik servis', 'Maintenance', ['excluded', 'excluded', 'included', 'included']],
  ['API erişimi', 'API access', ['excluded', 'excluded', 'excluded', 'included']],
  ['Ekip eğitimi', 'Staff training', ['quote', 'quote', 'quote', 'quote']],
  ['Teknik destek koşulları', 'Technical support terms', ['quote', 'quote', 'quote', 'quote']],
  ['Ek kullanıcı maliyeti', 'Additional user fees', ['quote', 'quote', 'quote', 'quote']],
  ['Kurulum maliyeti', 'Setup fees', ['quote', 'quote', 'quote', 'quote']],
];

export const planScopeLabels = {
  tr: { included: 'Dahil', excluded: 'Paket dışında', basic: 'Temel', advanced: 'Gelişmiş misafir yönetimi', salesCrm: 'Satış CRM de dahil', limitedConnection: 'Lite · tesis bağlantısı', connection: 'Dahil · tesis bağlantısı', quote: 'Tesis teklifinde' },
  en: { included: 'Included', excluded: 'Outside plan scope', basic: 'Basic', advanced: 'Advanced guest management', salesCrm: 'Includes sales CRM', limitedConnection: 'Lite · property setup', connection: 'Included · property setup', quote: 'Property quote' },
};
