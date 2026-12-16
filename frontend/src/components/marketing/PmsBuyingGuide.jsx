import React from 'react';

const plans = [
  {
    name: 'Mini',
    fit: '15 odaya ve 2 kullanıcıya kadar',
    monthlyPrice: 35,
    yearlyPrice: 350,
    description: 'Küçük oteller, pansiyonlar ve butik tesisler için temel operasyon.',
    features: ['Rezervasyon takvimi ve ön büro', 'Misafir kayıtları ve temel folyo', 'Oda ve temizlik durumu'],
  },
  {
    name: 'Basic',
    fit: '30 odaya ve 4 kullanıcıya kadar',
    monthlyPrice: 79,
    yearlyPrice: 790,
    description: 'Ön büro, kat hizmetleri ve satış kanallarını birlikte yöneten oteller için.',
    features: ['Kanal yönetimi modülü', 'Gelişmiş kat hizmetleri', 'Misafir yönetimi ve raporlar'],
  },
  {
    name: 'Profesyonel',
    fit: '80 odaya ve 15 kullanıcıya kadar',
    monthlyPrice: 299,
    yearlyPrice: 2990,
    description: 'Daha ayrıntılı fiyat, satış ve operasyon araçlarına ihtiyaç duyan tesisler için.',
    features: ['Fiyat yönetimi ve rezervasyon motoru', 'Gelişmiş folyo ve gün sonu', 'Mobil kat hizmetleri ve teknik bakım'],
  },
  {
    name: 'Kurumsal',
    fit: 'Büyük oteller ve zincirler',
    monthlyPrice: 799,
    yearlyPrice: 7990,
    description: 'Birden fazla tesisi veya departmanı ortak bir operasyon yapısında yönetmek için.',
    features: ['Çoklu tesis ve merkezi raporlama', 'Tesis bazlı kullanıcı yetkileri', 'Operasyon ve finans modülleri'],
  },
];

const onboarding = [
  {
    title: 'Tesis yapılandırması',
    description: 'Oda tipleri, kullanıcı rolleri, vardiyalar ve günlük iş akışları tesisinize göre tanımlanır.',
  },
  {
    title: 'Veri geçişi ve kabul',
    description: 'Mevcut sisteminizden alınabilen dışa aktarımlar incelenir. Aktarılacak oda, rezervasyon ve misafir kayıtlarının kapsamı belirlenir, örnek kayıtlarla kontrol edilir.',
  },
  {
    title: 'Eğitim ve canlı başlangıç',
    description: 'Ekibinizle rezervasyon, giriş, tahsilat ve gün sonu senaryoları denenir. Başlangıç tarihi ve sağlayıcı bağlantıları bu kontrollerle netleştirilir.',
  },
];

const integrations = [
  {
    name: 'Exely',
    purpose: 'Rezervasyonları PMS’e alma ve tesis kapsamına göre fiyat ile müsaitlik akışı.',
    requirement: 'Tesisin Exely hesabında bağlantı yetkisi, oda tipi ve tarife eşlemesi ile test rezervasyonu.',
  },
  {
    name: 'HotelRunner',
    purpose: 'Kanal rezervasyonlarını PMS’te takip etme ve desteklenen envanter akışlarını bağlama.',
    requirement: 'Tesis bağlantı bilgileri ve oda ile tarife eşlemesi. Veri yönleri devreye alma testinde doğrulanır.',
  },
  {
    name: 'Kimlik Bildirim Sistemi (KBS)',
    purpose: 'Konaklayan misafirlerin bildirim listesini hazırlama, gönderim ve sonuç takibi.',
    requirement: 'Tesisin bağlı olduğu birime uygun yöntem, kullanıcı yetkileri ve tesisin bağlantı kurulumu.',
  },
  {
    name: 'Nilvera e-Fatura ve e-Arşiv',
    purpose: 'Fatura akışını e-belge sağlayıcısına iletme ve gönderim durumunu takip etme.',
    requirement: 'Etkin Nilvera hesabı, tesisin vergi ve belge ayarları ile açık entegrasyon yetkisi.',
  },
];

const sectionLayout = 'mx-auto max-w-7xl scroll-mt-4 px-5 py-14 sm:px-8 sm:py-20';
const headingStyle = 'text-3xl font-semibold tracking-tight text-white sm:text-4xl';
const cardStyle = 'min-w-0 rounded-2xl border border-white/10 bg-[#0d1a2a] p-5 sm:p-6';
const euroPrice = new Intl.NumberFormat('tr-TR', { useGrouping: true });

export default function PmsBuyingGuide() {
  return (
    <>
      <section id="paketler" aria-labelledby="plans-heading" className={sectionLayout}>
        <h2 id="plans-heading" className={headingStyle}>Syroce PMS paketleri</h2>
        <p className="mt-4 max-w-3xl leading-7 text-slate-300">
          Paketi oda sayısı ve ekibinizin ihtiyaçları belirler. Aşağıdaki tutarlar lisans kataloğundandır.
          Tesisinize özel teklifte toplam bedel, vergiler, kurulum, veri geçişi, ek modüller ve destek kapsamı belirtilir.
        </p>
        <div className="mt-7 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {plans.map(plan => (
            <article key={plan.name} className={cardStyle}>
              <h3 className="text-xl font-semibold text-white">{plan.name}</h3>
              <p className="mt-1 text-sm font-medium text-cyan-200">{plan.fit}</p>
              <p className="mt-3 text-sm text-slate-200">
                <span className="text-lg font-semibold text-white">{euroPrice.format(plan.monthlyPrice)} €</span> / ay
                <span className="mt-0.5 block">{euroPrice.format(plan.yearlyPrice)} € / yıl</span>
              </p>
              <p className="mt-3 text-sm leading-6 text-slate-300">{plan.description}</p>
              <ul className="mt-4 list-disc space-y-2 pl-5 text-sm text-slate-200">
                {plan.features.map(feature => <li key={feature}>{feature}</li>)}
              </ul>
            </article>
          ))}
        </div>
        <a href="#demo" className="mt-5 inline-block font-semibold text-cyan-200 underline underline-offset-4">Tesisim için paket ve teklif iste</a>
      </section>

      <section id="kurulum" aria-labelledby="onboarding-heading" className="scroll-mt-4 border-y border-white/10 bg-[#0b1828]">
        <div className={sectionLayout}>
          <h2 id="onboarding-heading" className={headingStyle}>Kurulum ve mevcut sistemden geçiş</h2>
          <div className="mt-6 grid gap-6 md:grid-cols-3">
            {onboarding.map(step => (
              <div key={step.title} className="border-t border-white/15 pt-4">
                <h3 className="font-semibold text-white">{step.title}</h3>
                <p className="mt-2 leading-7 text-slate-300">{step.description}</p>
              </div>
            ))}
          </div>
          <div className="mt-7 grid gap-4 md:grid-cols-2">
            <article className={cardStyle}>
              <h3 className="font-semibold text-white">Web üzerinden kullanım</h3>
              <p className="mt-2 leading-7 text-slate-300">Ekip, yetkili kullanıcı hesabıyla tarayıcıdan çalışır. İş istasyonlarına ayrı PMS kurulumu gerekmez.</p>
            </article>
            <article className={cardStyle}>
              <h3 className="font-semibold text-white">Tesis içi kurulum pilotu</h3>
              <p className="mt-2 leading-7 text-slate-300">
                PMS tesisin ana bilgisayarında çalışır, ekip yerel ağdan bağlanır. Yerel ağ erişimi, şifreli yedekleme ve geri yükleme iki ayrı demo tesisinde denendi.
                Donanım ve dış erişim gereksinimleri devreye almadan önce değerlendirilir.
              </p>
            </article>
          </div>
        </div>
      </section>

      <section id="entegrasyonlar" aria-labelledby="integrations-heading" className={sectionLayout}>
        <h2 id="integrations-heading" className={headingStyle}>Entegrasyonlar ve kurulum koşulları</h2>
        <p className="mt-4 max-w-3xl leading-7 text-slate-300">
          Sağlayıcı bağlantıları tesis bazında açılır. Çalışacak işlem ve veri akışları, tesis hesabı ve kurulum testiyle doğrulanır.
        </p>
        <div className="mt-7 grid gap-4 md:grid-cols-2">
          {integrations.map(integration => (
            <article key={integration.name} className={cardStyle}>
              <h3 className="text-lg font-semibold text-white">{integration.name}</h3>
              <p className="mt-2 leading-7 text-slate-300">{integration.purpose}</p>
              <dl className="mt-4 border-t border-white/10 pt-3 text-sm leading-6">
                <dt className="font-semibold text-slate-100">Devreye alma koşulları</dt>
                <dd className="mt-1 text-slate-300">{integration.requirement}</dd>
              </dl>
            </article>
          ))}
        </div>
        <a href="#demo" className="mt-5 inline-block font-semibold text-cyan-200 underline underline-offset-4">Kullandığım sağlayıcılarla uyumu görüş</a>
      </section>
    </>
  );
}
