import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { URL } from 'node:url';
import { createElement } from 'react';
import { renderToStaticMarkup, renderToString } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { createServer } from 'vite';

// Set only by build-public-site.mjs; the application build keeps its defaults.
const publicSiteOrigin = process.env.VITE_PUBLIC_SITE_ORIGIN;
const output = new URL(`../${publicSiteOrigin ? 'build-site' : 'build'}/otel-programi.html`, import.meta.url);
const marker = '<!-- PRODUCT_MARKUP -->';
const html = await readFile(output, 'utf8');
if (!html.includes(marker)) throw new Error('Product HTML is missing its render marker.');
const styles = html.match(/<link rel="stylesheet"[^>]+>/g);
if (!styles?.length) throw new Error('Product HTML is missing its compiled stylesheet.');
const origin = publicSiteOrigin || 'https://pms.syroce.com';
const applicationSchema = /<script type="application\/ld\+json">\s*([\s\S]*?)\s*<\/script>/;
const organizationId = `${origin}/#organization`;
const productImage = `${origin}/landing/ekran-takvim-resort.webp`;

function escapeHtml(value) {
  return value.replace(/[&<>"']/g, character => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
}

function jsonLd(value) {
  const json = JSON.stringify(value, null, 2).replaceAll('<', '\\u003c');
  return `<script type="application/ld+json">\n${json}\n</script>`;
}

function organizationNode(company) {
  return {
    '@type': 'Organization',
    '@id': organizationId,
    name: company.name,
    founder: { '@type': 'Person', name: company.founder },
    url: origin + '/',
    logo: origin + company.logo,
    email: company.email,
    sameAs: [company.linkedin, company.industryProfile],
  };
}

function productSchema(json, plans, company) {
  const schema = JSON.parse(json);
  schema.publisher = {
    ...schema.publisher,
    '@id': organizationId,
    logo: origin + company.logo,
    email: company.email,
    sameAs: [company.linkedin, company.industryProfile],
  };
  schema.offers = plans.flatMap(plan => [
    ['aylık', plan.monthlyPrice, 'P1M'],
    ...(plan.yearlyBands
      ? plan.yearlyBands.map(band => [`yıllık, ${band.from}–${band.to} oda`, band.price, 'P1Y'])
      : [['yıllık', plan.yearlyPrice, 'P1Y']]),
  ].map(([period, price, billingDuration]) => ({
    '@type': 'Offer',
    name: `${plan.name} (${period})`,
    url: `${origin}/otel-programi#paket-${plan.id}`,
    price,
    priceCurrency: 'EUR',
    priceSpecification: {
      '@type': 'UnitPriceSpecification',
      price,
      priceCurrency: 'EUR',
      billingDuration,
    },
  })));
  return jsonLd(schema);
}

function breadcrumbs(page) {
  const english = page.locale === 'en';
  const product = english ? '/en/hotel-pms/' : '/otel-programi';
  const trail = [
    [english ? 'Home' : 'Ana sayfa', '/'],
  ];
  if (page.kind !== 'privacy') trail.push([english ? 'Hotel PMS' : 'Otel yönetim programı', product]);
  if (page.kind === 'guide' && page.parent) trail.push(['Yardım merkezi', page.parent]);
  if (page.kind === 'property' && page.parent) trail.push(['Tesis türleri', page.parent]);
  if (page.path !== product) trail.push([page.title, page.path]);
  return jsonLd({
    '@context': 'https://schema.org',
    '@type': 'BreadcrumbList',
    itemListElement: trail.map(([name, path], index) => ({
      '@type': 'ListItem',
      position: index + 1,
      name,
      item: origin + path,
    })),
  });
}

function publicDocument(page, markup) {
  const url = origin + page.path;
  const title = escapeHtml(page.title + ' | Syroce PMS');
  const description = escapeHtml(page.intro);
  const alternate = page.alternate && origin + page.alternate;
  const companySchema = page.organization && jsonLd({
    '@context': 'https://schema.org',
    ...organizationNode(page.organization),
  });
  const pageSchema = jsonLd({
    '@context': 'https://schema.org',
    '@type': 'WebPage',
    '@id': `${url}#webpage`,
    url,
    name: page.title,
    description: page.intro,
    inLanguage: page.locale,
    isPartOf: { '@id': `${origin}/#website` },
    publisher: { '@id': organizationId },
  });
  return `<!doctype html>
<html lang="${page.locale}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${title}</title>
<meta name="description" content="${description}">
<meta name="robots" content="index, follow">
<link rel="canonical" href="${url}">
${alternate ? `<link rel="alternate" hreflang="${page.locale}" href="${url}">
<link rel="alternate" hreflang="${page.locale === 'tr' ? 'en' : 'tr'}" href="${alternate}">` : ''}
<link rel="icon" href="/syroce-circle-256.webp" type="image/webp">
<meta property="og:type" content="website">
<meta property="og:title" content="${title}">
<meta property="og:description" content="${description}">
<meta property="og:url" content="${url}">
<meta property="og:image" content="${productImage}">
${breadcrumbs(page)}
${pageSchema}
${companySchema || ''}
${styles.join('\n')}
</head>
<body>${markup}${page.locale === 'tr' ? '<script src="/js/syroce-demo-attribution.js" defer></script>' : ''}</body>
</html>
`;
}

async function renderHome(server, company) {
  const input = new URL('index.html', output);
  const [template, { default: LandingPage }] = await Promise.all([
    readFile(input, 'utf8'),
    server.ssrLoadModule('/src/pages/LandingPage.jsx'),
  ]);
  const root = '<div id="root"></div>';
  // The public site loads the page eagerly, so its template already links the styles.
  const styles = publicSiteOrigin ? [] : JSON.parse(await readFile(new URL('offline-assets.json', output), 'utf8'))
    .assets.filter(asset => /^\/assets\/LandingPage-[\w-]+\.css$/.test(asset));
  if (!template.includes(root) || (!publicSiteOrigin && styles.length !== 1)) {
    throw new Error('Public homepage is missing its application root or compiled landing stylesheet.');
  }

  const markup = renderToStaticMarkup(createElement(MemoryRouter, { initialEntries: ['/'] },
    createElement(LandingPage, { staticPreview: true })));
  const style = `${styles.map(href => `<link rel="stylesheet" crossorigin href="${href}">`).join('')}
<style>#public-home-preview + #root { display: none; }</style>`;
  const siteSchema = jsonLd({
    '@context': 'https://schema.org',
    '@graph': [organizationNode(company), {
      '@type': 'WebSite',
      '@id': `${origin}/#website`,
      url: `${origin}/`,
      name: 'Syroce PMS',
      inLanguage: 'tr',
      publisher: { '@id': organizationId },
    }],
  });
  await writeFile(new URL('home.html', output), template
    .replace('</head>', () => `${style}\n${siteSchema}\n</head>`)
    .replace(root, () => `<div id="public-home-preview">${markup}</div>\n${root}`));
}

const server = await createServer({
  mode: 'production',
  server: { middlewareMode: true, watch: null, ws: false },
});
try {
  const [{ default: HotelPmsLandingPage }, { plans }, { organization }] = await Promise.all([
    server.ssrLoadModule('/src/pages/HotelPmsLandingPage.jsx'),
    server.ssrLoadModule('/src/components/marketing/pmsCatalogue.js'),
    server.ssrLoadModule('/src/components/marketing/pmsResources.js'),
  ]);
  const markup = renderToString(createElement(HotelPmsLandingPage));
  if (!applicationSchema.test(html)) throw new Error('Product HTML is missing the application schema.');
  await writeFile(output, html
    .replace(applicationSchema, (_, json) => productSchema(json, plans, organization) + '\n' + breadcrumbs({ path: '/otel-programi', locale: 'tr' }))
    .replace(marker, () => markup));

  const [{ default: PmsPublicPage }, { default: PrivacyPolicy }] = await Promise.all([
    server.ssrLoadModule('/src/components/marketing/PmsPublicPage.jsx'),
    server.ssrLoadModule('/src/pages/PrivacyPolicy.jsx'),
  ]);
  const { pmsPublicPages } = await server.ssrLoadModule('/src/components/marketing/pmsPublicPages.js');
  await Promise.all(pmsPublicPages.map(async page => {
    const directory = new URL('.' + page.path, output);
    await mkdir(directory, { recursive: true });
    const pageMarkup = renderToStaticMarkup(createElement(PmsPublicPage, { page }));
    await writeFile(new URL('index.html', directory), publicDocument(page, pageMarkup));
  }));
  await writeFile(new URL('privacy-policy.html', output), publicDocument({
    path: '/privacy-policy',
    title: 'Gizlilik Politikası ve KVKK',
    intro: 'Syroce PMS gizlilik politikası, kişisel verilerin kullanımını, çerez tercihlerini ve kullanıcı haklarını açıklar.',
    locale: 'tr',
    kind: 'privacy',
  }, renderToStaticMarkup(createElement('main', null, createElement(PrivacyPolicy)))));

  const sitemap = new URL('sitemap.xml', output);
  const index = await readFile(sitemap, 'utf8');
  const entries = pmsPublicPages.map(page => `  <url><loc>${origin}${page.path}</loc></url>`).join('\n');
  await writeFile(sitemap, index.replace('</urlset>', `${entries}\n</urlset>`));
  await renderHome(server, organization);
} finally {
  await server.close();
}
