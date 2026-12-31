import React from 'react';
import ProductScreen from './ProductScreen';
import { moduleLinks, productPaths } from './pmsPublicPages';
import { plans, planScopeLabels, planScopeRows } from './pmsCatalogue';
import { helpPath, moduleDirectoryPath, pricingPaths, propertyPages, publicProductLinks, resourcePages } from './pmsResources';

const link = 'font-medium text-cyan-200 underline underline-offset-4';

const demoButton = 'inline-flex min-h-11 items-center rounded-full bg-cyan-300 px-5 py-2 font-semibold text-[#07111e] hover:bg-cyan-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-cyan-300';

const money = (value, english) => new Intl.NumberFormat(english ? 'en-IE' : 'tr-TR', {
  style: 'currency', currency: 'EUR', maximumFractionDigits: 0,
}).format(value);

const planFit = (plan, english) => {
  if (!english) return plan.fit;
  if (!Number.isFinite(plan.maxRooms)) return 'Large hotels and hotel groups';
  return `Up to ${plan.maxRooms} rooms and ${Number.isFinite(plan.maxUsers) ? plan.maxUsers : 'unlimited'} user accounts`;
};

const planName = (plan, english) => english ? ({ profesyonel: 'Professional', kurumsal: 'Enterprise' }[plan.id] || plan.name) : plan.name;

function PlanScope({ english }) {
  const labels = planScopeLabels[english ? 'en' : 'tr'];
  return (
    <section className="mt-8" aria-labelledby="plan-scope">
      <h3 id="plan-scope" className="text-xl font-semibold text-white">{english ? 'Compare plan features' : 'Paket özelliklerini karşılaştırın'}</h3>
      <div className="mt-4 overflow-x-auto rounded-lg border border-white/10" role="region" tabIndex={0} aria-labelledby="plan-scope">
        <table className="w-full min-w-[38rem] text-left text-sm">
          <thead className="bg-[#0d1a2a]"><tr>
            <th scope="col" className="p-3">{english ? 'Feature' : 'Özellik'}</th>
            {plans.map(plan => <th key={plan.id} scope="col" className="p-3">{planName(plan, english)}</th>)}
          </tr></thead>
          <tbody>
            {planScopeRows.map(([turkish, label, values]) => (
              <tr key={label} className="border-t border-white/10">
                <th scope="row" className="p-3 font-medium">{english ? label : turkish}</th>
                {plans.map((plan, position) => <td key={plan.id} className="p-3 text-slate-300">{labels[values[position]]}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-3 max-w-3xl text-sm leading-6 text-slate-300">{english
        ? 'Provider accounts and activation vary by property. The written quote specifies provider fees outside the plan, setup, additional accounts, training and support terms.'
        : 'Sağlayıcı hesapları ve devreye alma işlemleri tesise göre değişir. Pakete dahil olmayan sağlayıcı ücretlerini, kurulumu, ek hesapları, eğitimi ve destek koşullarını yazılı teklifte kontrol edin.'}</p>
    </section>
  );
}

function Pricing({ english }) {
  const basic = plans.find(plan => plan.id === 'basic');
  // HMS list prices, checked 31 December 2026.
  const hms = [[88, 325], [100, 385], [112, 445]];
  return (
    <section className="mt-10" aria-labelledby="catalogue-prices">
      <h2 id="catalogue-prices" className="text-2xl font-semibold text-white">
        {english ? 'Syroce PMS catalogue prices' : 'Syroce PMS liste fiyatları'}
      </h2>
      <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {plans.map(plan => (
          <article key={plan.id} className="rounded-2xl border border-white/10 bg-[#0d1a2a] p-5">
            <h3 className="text-lg font-semibold text-white">
              {planName(plan, english)}
            </h3>
            <p className="mt-3 text-sm leading-6 text-slate-300">
              {planFit(plan, english)}
            </p>
            <dl className="mt-4 grid gap-2">
              <div><dt className="text-slate-300">{english ? 'Monthly' : 'Aylık'}</dt><dd className="text-2xl font-semibold">{money(plan.monthlyPrice, english)}</dd></div>
              <div><dt className="text-slate-300">{english ? 'Annually' : 'Yıllık'}</dt>{plan.yearlyBands
                ? plan.yearlyBands.map(band => <dd key={band.to}>{band.from}–{band.to} {english ? 'rooms' : 'oda'}: <span className="text-lg">{money(band.price, english)}</span></dd>)
                : <dd className="text-lg">{money(plan.yearlyPrice, english)}</dd>}</div>
            </dl>
            {plan.note && <p className="mt-3 text-sm leading-6 text-cyan-200">{english ? plan.noteEn : plan.note}</p>}
          </article>
        ))}
      </div>
      <PlanScope english={english} />
      {!english && (
        <section aria-labelledby="pricing-example" className="mt-8 max-w-3xl">
          <h3 id="pricing-example" className="text-xl font-semibold text-white">30 odaya kadar lisans karşılaştırması</h3>
          <table className="mt-4 w-full text-left text-sm sm:text-base">
            <thead className="border-b border-white/10"><tr>
              <th scope="col" className="p-2">Oda</th><th scope="col" className="p-2">Syroce Basic</th><th scope="col" className="p-2">HMS</th>
            </tr></thead>
            <tbody>
              {basic.yearlyBands.map((band, position) => (
                <tr key={band.to}><th scope="row" className="p-2 font-medium">{band.from}–{band.to}</th>
                  <td className="p-2">{money(band.price)} yıllık, {money(basic.monthlyPrice)} aylık</td>
                  <td className="p-2">{money(hms[position][1])} yıllık, {money(hms[position][0])} aylık</td></tr>
              ))}
            </tbody>
          </table>
          <p className="mt-4 leading-7 text-slate-300">
            31 Aralık 2026’da erişilen fiyat listelerine göre 30 odaya kadar Syroce Basic hem aylık hem yıllık ödemede HMS’den daha düşük fiyatlıdır. Kanal yöneticisi, rezervasyon motoru ve KBS modülü Basic fiyatına dahildir.
            Syroce Basic altı kullanıcı hesabına kadar destekler. HMS, kullanıcı başına ek ücret alınmadığını, kanal yöneticisi, online rezervasyon ve KBS’nin pakete dahil olduğunu açıklar. 15 odaya kadar Syroce Mini yıllık 290 €’dur, kanal yöneticisi bu fiyata dahil değildir.
            {' '}<a href="https://www.hms.gen.tr/fiyatlar" className={link}>HMS’nin yayımladığı fiyatlar</a>
          </p>
        </section>
      )}
    </section>
  );
}

export default function PmsPublicPage({ page }) {
  const { locale, title, intro, sections, alternate, vendors, kind, screens = [], organization, planIds, day, limits, questions, integrationStatuses, comparisonSources } = page;
  const english = locale === 'en';
  const modules = moduleLinks(locale).filter(module => module.path !== page.path);
  const solutions = propertyPages.filter(solution => solution.locale === locale && solution.path !== page.path);
  const guides = resourcePages.filter(item => item.kind === 'guide' && item.locale === locale && item.path !== page.path);
  return (
    <div className="min-h-screen overflow-x-clip bg-[#07111e] bg-[radial-gradient(ellipse_at_top_right,_rgba(34,211,238,0.17),_transparent_62%)] bg-[length:100%_60rem] bg-no-repeat text-slate-100">
      <header className="border-b border-white/10">
        <nav aria-label={english ? 'Product navigation' : 'Ürün menüsü'} className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-6 gap-y-3 px-5 py-5 sm:px-8">
          <a href={productPaths[locale]} className="font-semibold text-white">Syroce PMS</a>
          {kind !== 'pricing' && <a href={pricingPaths[locale]} className={link}>{english ? 'Pricing' : 'Fiyatlar'}</a>}
          {!english && kind !== 'help' && <a href={helpPath} className={link}>Yardım merkezi</a>}
          {alternate && <a href={alternate} hrefLang={english ? 'tr' : 'en'} className={link}>{english ? 'Türkçe' : 'English'}</a>}
          <a href={english ? 'mailto:info@syroce.com' : '/otel-programi#demo'} data-demo-attribution={english ? undefined : ''} className={demoButton}>{english ? 'Request a demo by email' : 'Demo talep et'}</a>
        </nav>
      </header>
      <main className="mx-auto max-w-7xl px-5 py-12 sm:px-8 sm:py-16">
        <div className="max-w-4xl">
          <h1 className="text-4xl font-semibold tracking-tight text-white sm:text-5xl">{title}</h1>
          <p className="mt-5 max-w-3xl text-lg leading-7 text-slate-300">{intro}</p>
          {organization?.founder && <p className="mt-4 text-slate-300">Syroce’nin kurucusu <strong className="font-semibold text-white">{organization.founder}</strong>.</p>}
        </div>
        {kind === 'property-directory' && (
          <ul className="mt-8 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {solutions.map(solution => <li key={solution.path} className="rounded-2xl border border-white/10 bg-[#0d1a2a] p-5"><a href={solution.path} className={link}>{solution.title}</a></li>)}
          </ul>
        )}
        {screens.length > 0 && (
          <section className="mt-10 grid gap-8 md:grid-cols-2 lg:gap-10" aria-label={english ? 'Syroce screens with demo data' : 'Demo verileriyle Syroce ekranları'}>
            {screens.map((name, position) => (
              <ProductScreen key={name} name={name} english={english} priority={position === 0} className={position === 0 ? 'md:col-span-2' : ''} />
            ))}
          </section>
        )}
        <div className="mt-10 grid gap-4 md:grid-cols-2">
          {sections.map(([heading, description]) => (
            <section key={heading} className="min-w-0 rounded-2xl border border-white/10 bg-[#0d1a2a] p-5 sm:p-6">
              <h2 className="text-xl font-semibold text-white">{heading}</h2>
              <p className="mt-3 leading-7 text-slate-300">{description}</p>
            </section>
          ))}
        </div>
        {day && (
          <section className="mt-8 max-w-3xl" aria-labelledby="property-day">
            <h2 id="property-day" className="text-xl font-semibold text-white">{english ? 'A sample day' : 'Örnek bir gün'}</h2>
            <ol className="mt-4 grid gap-3">
              {day.map(([time, event]) => (
                <li key={time} className="flex gap-4 leading-7 text-slate-300"><strong className="w-14 shrink-0 font-semibold text-cyan-200">{time}</strong><span className="min-w-0">{event}</span></li>
              ))}
            </ol>
          </section>
        )}
        {planIds && (
          <section className="mt-8" aria-labelledby="property-plans">
            <h2 id="property-plans" className="text-xl font-semibold text-white">{english ? 'Plans to consider' : 'İncelenebilecek paketler'}</h2>
            <ul className="mt-3 grid gap-2 text-slate-300">
              {plans.filter(plan => planIds.includes(plan.id)).map(plan => <li key={plan.id}><strong className="text-white">{planName(plan, english)}</strong> · {planFit(plan, english)} · {english ? `${money(plan.monthlyPrice, english)} per month` : `aylık ${money(plan.monthlyPrice)}`}</li>)}
            </ul>
            <a className={`${link} mt-3 inline-block`} href={pricingPaths[locale]}>{english ? 'Plan prices and features' : 'Paket fiyatları ve özellikleri'}</a>
          </section>
        )}
        {limits && (
          <section className="mt-8 max-w-3xl" aria-labelledby="property-limits">
            <h2 id="property-limits" className="text-xl font-semibold text-white">{english ? 'What Syroce does not do today' : 'Bugün olmayanlar'}</h2>
            <ul className="mt-3 list-disc space-y-2 pl-5 leading-7 text-slate-300">
              {limits.map(limit => <li key={limit}>{limit}</li>)}
            </ul>
          </section>
        )}
        {questions && (
          <section className="mt-8" aria-labelledby="property-questions">
            <h2 id="property-questions" className="text-xl font-semibold text-white">{english ? 'Frequently asked questions' : 'Sık sorulan sorular'}</h2>
            <dl className="mt-4 grid gap-4">
              {questions.map(([question, answer]) => <div key={question}><dt className="font-medium text-white">{question}</dt><dd className="mt-2 max-w-3xl leading-7 text-slate-300">{answer}</dd></div>)}
            </dl>
            {!english && <a className={`${link} mt-4 inline-block`} href={publicProductLinks.propertyTypes}>Diğer tesis türlerinin çözümleri</a>}
          </section>
        )}
        {english && ['product', 'property', 'guide'].includes(kind) && (
          <section className="mt-10 border-t border-white/10 pt-6" aria-labelledby="hotel-types">
            <h2 id="hotel-types" className="text-xl font-semibold text-white">Hotel types and buying guide</h2>
            <ul className="mt-4 flex flex-wrap gap-x-5 gap-y-3">
              {[...solutions, ...guides].map(item => <li key={item.path}><a href={item.path} className={link}>{item.title}</a></li>)}
            </ul>
          </section>
        )}
        {integrationStatuses && (
          <section className="mt-8" aria-labelledby="connections-status">
            <h2 id="connections-status" className="text-xl font-semibold text-white">Entegrasyonların durumu</h2>
            <dl className="mt-4 grid gap-4 md:grid-cols-2">
              {integrationStatuses.map(([provider, status, details]) => <div key={provider} className="rounded-2xl border border-white/10 bg-[#0d1a2a] p-5"><dt className="font-semibold text-white">{provider}</dt><dd><p className="mt-1 font-medium text-cyan-200">{status}</p><p className="mt-2 leading-7 text-slate-300">{details}</p></dd></div>)}
            </dl>
          </section>
        )}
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
        {!english && (kind === 'help' || kind === 'guide') && (
          <section className="mt-10 border-t border-white/10 pt-6">
            <h2 className="text-xl font-semibold text-white">Otel operasyonu rehberleri</h2>
            <ul className="mt-4 space-y-3">
              {guides.map(item => (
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
        {comparisonSources && (
          <ul aria-label="Karşılaştırma kaynakları" className="mt-5 flex flex-wrap gap-x-5 gap-y-3">
            {comparisonSources.map(([label, href]) => <li key={href}><a className={link} href={href}>{label}</a></li>)}
          </ul>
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
