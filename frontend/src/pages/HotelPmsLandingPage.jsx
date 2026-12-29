import React, { useEffect, useRef } from 'react';
import { ArrowRight, ExternalLink } from 'lucide-react';
import MarketingContactForm from '@/components/marketing/MarketingContactForm';
import MarketingConsent from '@/components/marketing/MarketingConsent';
import PmsBuyingGuide from '@/components/marketing/PmsBuyingGuide';
import { moduleLinks, productPaths } from '@/components/marketing/pmsPublicPages';
import { publicProductLinks } from '@/components/marketing/pmsResources';
import { getProductPricingHref } from '@/lib/marketingAnalytics';

const screens = [
  {
    title: 'Rezervasyon takvimi',
    image: '/landing/urun-takvim.webp',
    width: 1440,
    height: 692,
    alt: 'Syroce rezervasyon takviminde oda satırları ve tarih sütunları',
  },
  {
    title: 'Ön büro ve varışlar',
    image: '/landing/urun-on-buro.webp',
    width: 1150,
    height: 442,
    alt: 'Syroce ön büro ekranındaki varış bekleme listesi ve oda hazırlık durumu',
    body: 'Beklenen girişleri ve oda atamalarını takip edin. Rezervasyon detayından misafir hesabına, ödemelere ve kalan bakiyeye ulaşın.',
  },
  {
    title: 'Kat hizmetleri',
    image: '/landing/urun-kat-hizmetleri.webp',
    width: 1170,
    height: 446,
    alt: 'Syroce kat hizmetleri ekranında oda kartları ve temizlik durumları',
    body: 'Temizlik ve kontrol durumunu oda bazında görün. Ön büro, oda tesliminden önce güncel durumu kontrol edebilir.',
  },
];

const questions = [
  {
    title: 'Oteller için PMS nedir?',
    answer: 'PMS, otelin rezervasyon takvimini, oda atamalarını, misafir giriş ve çıkışlarını, oda hesaplarını ve kat hizmetlerini yönetmek için kullandığı yazılımdır.',
  },
  {
    title: 'Syroce hangi tesisler için uygun?',
    answer: 'Rezervasyon, ön büro, misafir hesabı ve oda hazırlığını birlikte yürütmek isteyen butik oteller ve bağımsız konaklama tesisleri için bu akışları demoda değerlendirebilirsiniz.',
  },
  {
    title: 'Canlı demoda neler görebilirim?',
    answer: 'Örnek bir rezervasyonun takvimde oluşturulmasını, misafir girişini, folyo ve tahsilat işlemlerini, ardından odanın kat hizmetleri ekranında takibini gösterebiliriz.',
  },
  {
    title: 'Demo talebinde hangi bilgileri paylaşmalıyım?',
    answer: 'Oda sayınızı, kullandığınız PMS veya kanal yöneticisini ve incelemek istediğiniz işlemleri belirtin. Görüşmeyi tesisinizin senaryosuna göre hazırlayalım.',
  },
];

const primaryLink = 'inline-flex min-h-12 items-center justify-center gap-2 rounded-full bg-cyan-300 px-6 py-3 font-semibold text-[#07111e] hover:bg-cyan-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-cyan-300';

export default function HotelPmsLandingPage() {
  const pricingLink = useRef(null);
  useEffect(() => {
    pricingLink.current?.setAttribute('href', getProductPricingHref());
    const previousTitle = document.title;
    const canonical = document.querySelector('link[rel="canonical"]');
    const previousCanonical = canonical?.href;
    document.title = 'Syroce PMS | Otel Yönetim Programı, Paketler ve Demo';
    if (canonical) canonical.href = `${import.meta.env.VITE_PUBLIC_SITE_ORIGIN || 'https://pms.syroce.com'}/otel-programi`;
    if (window.location.hash === '#demo') {
      requestAnimationFrame(() => document.getElementById('demo')?.scrollIntoView());
    }
    return () => {
      document.title = previousTitle;
      if (canonical) canonical.href = previousCanonical;
    };
  }, []);

  return (
    <div className="min-h-screen bg-[#07111e] text-slate-100">
      <header className="border-b border-white/10">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-3 px-5 py-4 sm:px-8">
          <a href="/" className="flex items-center gap-2.5 text-lg font-bold">
            <img src="/syroce-circle-256.webp" width="36" height="36" alt="" className="rounded-full" />
            Syroce
          </a>
          <nav aria-label="Ürün sayfası" className="flex items-center gap-4 text-sm sm:gap-6">
            <a href="#ekranlar" className="hidden text-slate-300 hover:text-white sm:inline">Ürün ekranları</a>
            <a href="/auth" className="hidden text-slate-300 hover:text-white sm:inline">Otel girişi</a>
            <a href={productPaths.en} hrefLang="en" lang="en" className="text-slate-300 hover:text-white">English</a>
            <a href="#demo" className="rounded-full border border-cyan-400/30 px-4 py-2 font-semibold text-cyan-200 hover:bg-cyan-300/10">Demo talep et</a>
          </nav>
        </div>
      </header>

      <main>
        <section className="border-b border-white/10 bg-[radial-gradient(ellipse_at_top_right,_rgba(34,211,238,0.17),_transparent_62%)]">
          <div className="mx-auto grid max-w-7xl items-center gap-9 px-5 py-12 sm:px-8 sm:py-16 lg:grid-cols-[0.8fr_1.2fr] lg:gap-14 lg:py-24">
            <div>
              <h1 className="max-w-lg text-4xl font-semibold leading-tight tracking-tight text-white sm:text-5xl">
                Otel yönetim programı
              </h1>
              <p className="mt-5 max-w-lg text-base leading-7 text-slate-300 sm:text-lg">
                Syroce PMS, Türkiye’deki butik tesislerden büyük otellere ve zincirlere kadar rezervasyon, ön büro, misafir hesabı ve kat hizmetlerini bir araya getirir.
              </p>
              <div className="mt-7 flex flex-wrap items-center gap-4">
                <a href="#demo" className={primaryLink}>Demo talep et <ArrowRight size={16} aria-hidden /></a>
                <a href="#ekranlar" className="py-2 font-medium text-slate-200 underline decoration-slate-500 underline-offset-4 hover:text-cyan-200">Ekranları incele</a>
              </div>
            </div>
            <figure className="min-w-0">
              <a href={screens[0].image} target="_blank" rel="noopener" aria-label="Rezervasyon takvimi ekranını yeni sekmede büyüt">
                <img
                  src={screens[0].image}
                  alt={screens[0].alt}
                  width={screens[0].width}
                  height={screens[0].height}
                  fetchPriority="high"
                  className="w-full rounded-2xl border border-white/15 bg-[#13273b] shadow-[0_24px_70px_-25px_rgba(34,211,238,0.3)]"
                />
              </a>
              <figcaption className="mt-3 text-sm text-slate-300">Rezervasyon takvimi · Örnek tesis verileriyle sistemden alınmıştır.</figcaption>
            </figure>
          </div>
        </section>

        <section id="ekranlar" aria-labelledby="screens-heading" className="mx-auto max-w-7xl scroll-mt-4 px-5 py-14 sm:px-8 sm:py-20">
          <h2 id="screens-heading" className="text-3xl font-semibold tracking-tight text-white sm:text-4xl">Syroce’yi gerçek ekranlarda inceleyin</h2>
          <nav aria-label="Ürün bilgileri" className="mt-4 flex flex-wrap gap-x-5 gap-y-2 text-sm">
            <a href="#oda-sayisina-gore-pms" className="font-medium text-cyan-200 underline underline-offset-4">Oda sayısına göre seçim</a>
            <a href="#paketler" className="font-medium text-cyan-200 underline underline-offset-4">Paketler</a>
            <a href="#kurulum" className="font-medium text-cyan-200 underline underline-offset-4">Kurulum</a>
            <a href="#entegrasyonlar" className="font-medium text-cyan-200 underline underline-offset-4">Entegrasyonlar</a>
          </nav>
          <div className="mt-7 grid gap-5 md:grid-cols-2">
            {screens.slice(1).map(screen => (
              <article key={screen.title} className="min-w-0 overflow-hidden rounded-2xl border border-white/10 bg-[#0d1a2a]">
                <a
                  href={screen.image}
                  target="_blank"
                  rel="noopener"
                  aria-label={screen.title + ' ekranını yeni sekmede büyüt'}
                  className="group relative block overflow-hidden bg-[#13273b]"
                >
                  <img src={screen.image} alt={screen.alt} width={screen.width} height={screen.height} loading="lazy" decoding="async" className="w-full" />
                  <span className="absolute bottom-3 right-3 inline-flex items-center gap-2 rounded-full bg-[#07111e] px-3 py-1.5 text-xs font-semibold text-white group-hover:text-cyan-200">
                    Ekranı büyüt <ExternalLink size={13} aria-hidden />
                  </span>
                </a>
                <div className="p-5 sm:p-6">
                  <h3 className="text-xl font-semibold text-white">{screen.title}</h3>
                  <p className="mt-2 leading-7 text-slate-300">{screen.body}</p>
                </div>
              </article>
            ))}
          </div>
        </section>

        <section className="mx-auto max-w-7xl px-5 pb-12 sm:px-8" aria-labelledby="module-guides-heading">
          <h2 id="module-guides-heading" className="text-xl font-semibold text-white">Modüller ve karşılaştırma</h2>
          <ul className="mt-4 flex flex-wrap gap-x-5 gap-y-3 text-sm">
            {moduleLinks('tr').map(module => (
              <li key={module.path}><a href={module.path} className="font-medium text-cyan-200 underline underline-offset-4">{module.title}</a></li>
            ))}
            <li><a ref={pricingLink} href="/otel-programi/fiyatlar/" className="font-medium text-cyan-200 underline underline-offset-4">Paket fiyatları</a></li>
            <li><a href="/otel-programi/yardim/" className="font-medium text-cyan-200 underline underline-offset-4">Yardım merkezi</a></li>
            <li><a href={publicProductLinks.about} className="font-medium text-cyan-200 underline underline-offset-4">Hakkımızda</a></li>
            <li><a href="/otel-programi/karsilastirma/" className="font-medium text-cyan-200 underline underline-offset-4">Otel PMS karşılaştırması</a></li>
          </ul>
        </section>

        <PmsBuyingGuide />

        <section id="demo" aria-labelledby="demo-heading" className="scroll-mt-4 border-y border-white/10 bg-[#0b1828]">
          <div className="mx-auto grid max-w-7xl gap-7 px-5 py-14 sm:px-8 sm:py-20 lg:grid-cols-[0.8fr_1.2fr] lg:gap-16">
            <div>
              <h2 id="demo-heading" className="text-3xl font-semibold tracking-tight text-white sm:text-4xl">Otelinize özel canlı demo</h2>
              <p className="mt-4 max-w-md leading-7 text-slate-300">
                Talebinizi gönderin, görüşme zamanını birlikte belirleyelim. Görüşmede tesisinizin iş akışına, kurulum seçeneklerine ve kullanmak istediğiniz bağlantılara bakalım.
              </p>
              <a href="mailto:info@syroce.com" className="mt-5 inline-block font-semibold text-cyan-200 underline underline-offset-4">info@syroce.com</a>
            </div>
            <div className="min-w-0 rounded-2xl border border-white/10 bg-[#102137] p-5 sm:p-8">
              <MarketingContactForm />
              <noscript><p className="mt-4 text-sm text-slate-300">Formu göndermek için JavaScript’i etkinleştirin veya info@syroce.com adresine yazın.</p></noscript>
            </div>
          </div>
        </section>

        <section aria-labelledby="questions-heading" className="mx-auto max-w-7xl px-5 py-14 sm:px-8 sm:py-20">
          <h2 id="questions-heading" className="text-3xl font-semibold tracking-tight text-white">Sık sorulan sorular</h2>
          <dl className="mt-6 grid gap-6 md:grid-cols-3">
            {questions.map(({ title, answer }) => (
              <div key={title} className="border-t border-white/15 pt-5">
                <dt className="font-semibold text-white">{title}</dt>
                <dd className="mt-2 leading-7 text-slate-300">{answer}</dd>
              </div>
            ))}
          </dl>
        </section>
      </main>

      <footer className="border-t border-white/10">
        <div className="mx-auto flex max-w-7xl flex-col gap-4 px-5 py-7 text-sm text-slate-400 sm:flex-row sm:items-center sm:justify-between sm:px-8">
          <a href="/" className="font-semibold text-white">Syroce</a>
          <div className="flex flex-wrap gap-5">
            <a href="/privacy-policy" className="hover:text-white">Gizlilik politikası</a>
            <button type="button" onClick={() => window.dispatchEvent(new Event('syroce:marketing-preferences'))} className="text-left hover:text-white">Analitik tercihi</button>
            <a href="/auth" className="hover:text-white">Otel girişi</a>
            <a href="/acente-girisi" className="hover:text-white">Acente girişi</a>
          </div>
        </div>
      </footer>
      <MarketingConsent />
    </div>
  );
}
