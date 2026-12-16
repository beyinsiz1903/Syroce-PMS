import React from 'react';
import { moduleLinks, productPaths } from './pmsPublicPages';

const link = 'font-medium text-cyan-200 underline underline-offset-4';

export default function PmsPublicPage({ page }) {
  const { locale, title, intro, sections, alternate, vendors, kind } = page;
  const english = locale === 'en';
  const modules = moduleLinks(locale).filter(module => module.path !== page.path);
  return (
    <div className="min-h-screen bg-[#07111e] text-slate-100">
      <header className="border-b border-white/10">
        <nav aria-label={english ? 'Product navigation' : 'Ürün menüsü'} className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-6 gap-y-3 px-5 py-5 sm:px-8">
          <a href={productPaths[locale]} className="font-semibold text-white">Syroce PMS</a>
          {alternate && <a href={alternate} hrefLang={english ? 'tr' : 'en'} className={link}>{english ? 'Türkçe' : 'English'}</a>}
          <a href={english ? 'mailto:info@syroce.com' : '/otel-programi#demo'} className={link}>{english ? 'Request a demo by email' : 'Demo talep et'}</a>
        </nav>
      </header>
      <main className="mx-auto max-w-7xl px-5 py-12 sm:px-8 sm:py-16">
        <div className="max-w-4xl">
          <h1 className="text-4xl font-semibold tracking-tight text-white sm:text-5xl">{title}</h1>
          <p className="mt-5 max-w-3xl text-lg leading-7 text-slate-300">{intro}</p>
        </div>
        <div className="mt-8 grid gap-4 md:grid-cols-2">
          {sections.map(([heading, description]) => (
            <section key={heading} className="min-w-0 rounded-2xl border border-white/10 bg-[#0d1a2a] p-5 sm:p-6">
              <h2 className="text-xl font-semibold text-white">{heading}</h2>
              <p className="mt-3 leading-7 text-slate-300">{description}</p>
            </section>
          ))}
        </div>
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
            {kind === 'product' && <li><a href="/otel-programi#paketler" className={link}>See published prices</a></li>}
          </ul>
        </section>
      </main>
    </div>
  );
}
