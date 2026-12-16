import React from 'react';
import { moduleLinks, productPaths } from './pmsPublicPages';
import { plans } from './pmsCatalogue';
import { helpPath, moduleDirectoryPath, pricingPaths, publicProductLinks, resourcePages } from './pmsResources';

const link = 'font-medium text-cyan-200 underline underline-offset-4';

function Pricing({ english }) {
  const money = new Intl.NumberFormat(english ? 'en-IE' : 'tr-TR', {
    style: 'currency', currency: 'EUR', maximumFractionDigits: 0,
  });
  const basic = plans.find(plan => plan.id === 'basic');
  const hms = { monthlyPrice: 112, yearlyPrice: 445 };
  return (
    <section className="mt-10" aria-labelledby="catalogue-prices">
      <h2 id="catalogue-prices" className="text-2xl font-semibold text-white">
        {english ? 'Syroce PMS catalogue prices' : 'Syroce PMS liste fiyatları'}
      </h2>
      <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {plans.map(plan => (
          <article key={plan.id} className="rounded-2xl border border-white/10 bg-[#0d1a2a] p-5">
            <h3 className="text-lg font-semibold text-white">
              {english ? ({ profesyonel: 'Professional', kurumsal: 'Enterprise' }[plan.id] || plan.name) : plan.name}
            </h3>
            <p className="mt-3 text-sm leading-6 text-slate-300">
              {english
                ? (Number.isFinite(plan.maxRooms) ? `Up to ${plan.maxRooms} rooms and ${plan.maxUsers} user accounts` : 'Large hotels and hotel groups')
                : plan.fit}
            </p>
            <dl className="mt-4 grid gap-2">
              <div><dt className="text-slate-300">{english ? 'Monthly' : 'Aylık'}</dt><dd className="text-2xl font-semibold">{money.format(plan.monthlyPrice)}</dd></div>
              <div><dt className="text-slate-300">{english ? 'Annually' : 'Yıllık'}</dt><dd className="text-lg">{money.format(plan.yearlyPrice)}</dd></div>
            </dl>
          </article>
        ))}
      </div>
      {!english && (
        <section aria-labelledby="pricing-example" className="mt-8 max-w-3xl">
          <h3 id="pricing-example" className="text-xl font-semibold text-white">22 odalı otel için lisans örneği</h3>
          <table className="mt-4 w-full text-left text-sm sm:text-base">
            <thead className="border-b border-white/10"><tr>
              <th scope="col" className="p-2">Paket</th><th scope="col" className="p-2">Aylık</th><th scope="col" className="p-2">Yıllık</th>
            </tr></thead>
            <tbody>
              <tr><th scope="row" className="p-2 font-medium">Syroce Basic</th><td className="p-2">{money.format(basic.monthlyPrice)}</td><td className="p-2">{money.format(basic.yearlyPrice)}</td></tr>
              <tr><th scope="row" className="p-2 font-medium">HMS 21–30 oda</th><td className="p-2">{money.format(hms.monthlyPrice)}</td><td className="p-2">{money.format(hms.yearlyPrice)}</td></tr>
            </tbody>
          </table>
          <p className="mt-4 leading-7 text-slate-300">
            16 Aralık 2026’da erişilen fiyat listelerine göre aylık ödemede Syroce Basic, yıllık ödemede HMS 21–30 oda daha düşük fiyatlıdır.
            Syroce Basic dört kullanıcı hesabına kadar destekler. HMS, kendi fiyat listesinde kullanıcı başına ek ücret alınmadığını ve rezervasyon motoru ile KBS’nin pakete dahil olduğunu açıklar.
            {' '}<a href="https://www.hms.gen.tr/fiyatlar" className={link}>HMS’nin yayımladığı fiyatlar</a>
          </p>
        </section>
      )}
    </section>
  );
}

export default function PmsPublicPage({ page }) {
  const { locale, title, intro, sections, alternate, vendors, kind, image, organization } = page;
  const english = locale === 'en';
  const modules = moduleLinks(locale).filter(module => module.path !== page.path);
  return (
    <div className="min-h-screen bg-[#07111e] text-slate-100">
      <header className="border-b border-white/10">
        <nav aria-label={english ? 'Product navigation' : 'Ürün menüsü'} className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-6 gap-y-3 px-5 py-5 sm:px-8">
          <a href={productPaths[locale]} className="font-semibold text-white">Syroce PMS</a>
          {kind !== 'pricing' && <a href={pricingPaths[locale]} className={link}>{english ? 'Pricing' : 'Fiyatlar'}</a>}
          {!english && kind !== 'help' && <a href={helpPath} className={link}>Yardım merkezi</a>}
          {alternate && <a href={alternate} hrefLang={english ? 'tr' : 'en'} className={link}>{english ? 'Türkçe' : 'English'}</a>}
          <a href={english ? 'mailto:info@syroce.com' : '/otel-programi#demo'} className={link}>{english ? 'Request a demo by email' : 'Demo talep et'}</a>
        </nav>
      </header>
      <main className="mx-auto max-w-7xl px-5 py-12 sm:px-8 sm:py-16">
        <div className="max-w-4xl">
          <h1 className="text-4xl font-semibold tracking-tight text-white sm:text-5xl">{title}</h1>
          <p className="mt-5 max-w-3xl text-lg leading-7 text-slate-300">{intro}</p>
          {organization?.founder && <p className="mt-4 text-slate-300">Syroce’nin kurucusu <strong className="font-semibold text-white">{organization.founder}</strong>.</p>}
        </div>
        {image && (
          <figure className="mt-8 max-w-4xl">
            <img src={image[0]} alt={image[1]} className="w-full rounded-2xl border border-white/10" loading="lazy" />
            <figcaption className="mt-2 text-sm text-slate-400">{english ? 'Syroce PMS demo screen' : 'Syroce PMS demo ekranı'}</figcaption>
          </figure>
        )}
        <div className="mt-8 grid gap-4 md:grid-cols-2">
          {sections.map(([heading, description]) => (
            <section key={heading} className="min-w-0 rounded-2xl border border-white/10 bg-[#0d1a2a] p-5 sm:p-6">
              <h2 className="text-xl font-semibold text-white">{heading}</h2>
              <p className="mt-3 leading-7 text-slate-300">{description}</p>
            </section>
          ))}
        </div>
        {organization && (
          <section aria-labelledby="company-contact" className="mt-10 flex flex-wrap items-center gap-4 border-t border-white/10 pt-6">
            <img src={organization.logo} alt={organization.name} width="56" height="56" className="rounded-full" />
            <div>
              <h2 id="company-contact" className="text-xl font-semibold text-white">Syroce ile iletişim</h2>
              <ul className="mt-2 flex flex-wrap gap-x-5 gap-y-2">
                <li><a href={`mailto:${organization.email}`} className={link}>{organization.email}</a></li>
                <li><a href={organization.linkedin} className={link}>Syroce PMS LinkedIn</a></li>
              </ul>
            </div>
          </section>
        )}
        {kind === 'pricing' && <Pricing english={english} />}
        {(kind === 'help' || kind === 'guide') && (
          <section className="mt-10 border-t border-white/10 pt-6">
            <h2 className="text-xl font-semibold text-white">Otel operasyonu rehberleri</h2>
            <ul className="mt-4 space-y-3">
              {resourcePages.filter(item => item.kind === 'guide' && item.path !== page.path).map(item => (
                <li key={item.path}><a href={item.path} className={link}>{item.title}</a></li>
              ))}
            </ul>
          </section>
        )}
        {kind === 'directory' && (
          <section className="mt-10 border-t border-white/10 pt-6">
            <h2 className="text-xl font-semibold text-white">Kurulum ve tesis ihtiyaçları</h2>
            <ul className="mt-4 flex flex-wrap gap-x-5 gap-y-3">
              {resourcePages.filter(item => [publicProductLinks.propertyTypes, '/otel-programi/kurulum/', publicProductLinks.integrations].includes(item.path)).map(item => (
                <li key={item.path}><a href={item.path} className={link}>{item.title}</a></li>
              ))}
            </ul>
          </section>
        )}
        {vendors && (
          <section className="mt-10" aria-labelledby="vendor-comparison">
            <h2 id="vendor-comparison" className="text-2xl font-semibold text-white">Ürün belgelerinde yer alan özellikler</h2>
            <p className="mt-3 max-w-3xl leading-7 text-slate-300">Tablo yayımlanan kapsamı özetler. Paket, tesis, ülke ve sağlayıcı hesabı bazında kullanılabilirliği demo sırasında kontrol edin.</p>
            <div className="mt-5 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
              {vendors.map(([vendor, desk, channels, finance, source]) => (
                <article key={vendor} className="min-w-0 rounded-2xl border border-white/10 bg-[#0d1a2a] p-5">
                  <h3 className="text-lg font-semibold text-white">{vendor}</h3>
                  <dl className="mt-3 space-y-3 text-sm leading-6 text-slate-300">
                    <div><dt className="font-semibold text-slate-100">Ön büro</dt><dd>{desk}</dd></div>
                    <div><dt className="font-semibold text-slate-100">Satış kanalları</dt><dd>{channels}</dd></div>
                    <div><dt className="font-semibold text-slate-100">Finans ve yerel işlemler</dt><dd>{finance}</dd></div>
                  </dl>
                  <a href={source} className={`${link} mt-4 inline-block text-sm`}>{vendor} ürün belgesi</a>
                </article>
              ))}
            </div>
          </section>
        )}
        <section className="mt-10 border-t border-white/10 pt-6" aria-labelledby="pms-modules">
          <h2 id="pms-modules" className="text-xl font-semibold text-white">{english ? 'Explore Syroce modules' : 'Syroce modüllerini inceleyin'}</h2>
          <ul className="mt-4 flex flex-wrap gap-x-5 gap-y-3">
            {modules.map(module => <li key={module.path}><a href={module.path} className={link}>{module.title}</a></li>)}
            {!english && kind !== 'directory' && <li><a href={moduleDirectoryPath} className={link}>Modül rehberi</a></li>}
          </ul>
        </section>
      </main>
    </div>
  );
}
