import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { createElement } from 'react';
import { renderToStaticMarkup, renderToString } from 'react-dom/server';
import { createServer } from 'vite';

const output = new URL('../build/otel-programi.html', import.meta.url);
const marker = '<!-- PRODUCT_MARKUP -->';
const html = await readFile(output, 'utf8');
if (!html.includes(marker)) throw new Error('Product HTML is missing its render marker.');
const styles = html.match(/<link rel="stylesheet"[^>]+>/g);
if (!styles?.length) throw new Error('Product HTML is missing its compiled stylesheet.');
const origin = 'https://pms.syroce.com';

function escapeHtml(value) {
  return value.replace(/[&<>"']/g, character => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
}

function publicDocument(page, markup) {
  const url = origin + page.path;
  const title = escapeHtml(page.title + ' | Syroce PMS');
  const description = escapeHtml(page.intro);
  const alternate = page.alternate && origin + page.alternate;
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
${styles.join('\n')}
</head>
<body>${markup}</body>
</html>
`;
}

const server = await createServer({
  mode: 'production',
  server: { middlewareMode: true, watch: null, ws: false },
});
try {
  const { default: HotelPmsLandingPage } = await server.ssrLoadModule('/src/pages/HotelPmsLandingPage.jsx');
  const markup = renderToString(createElement(HotelPmsLandingPage));
  await writeFile(output, html.replace(marker, () => markup));

  const { default: PmsPublicPage } = await server.ssrLoadModule('/src/components/marketing/PmsPublicPage.jsx');
  const { pmsPublicPages } = await server.ssrLoadModule('/src/components/marketing/pmsPublicPages.js');
  await Promise.all(pmsPublicPages.map(async page => {
    const directory = new URL('.' + page.path, output);
    await mkdir(directory, { recursive: true });
    const pageMarkup = renderToStaticMarkup(createElement(PmsPublicPage, { page }));
    await writeFile(new URL('index.html', directory), publicDocument(page, pageMarkup));
  }));

  const sitemap = new URL('sitemap.xml', output);
  const index = await readFile(sitemap, 'utf8');
  const entries = pmsPublicPages.map(page => `  <url><loc>${origin}${page.path}</loc></url>`).join('\n');
  await writeFile(sitemap, index.replace('</urlset>', `${entries}\n</urlset>`));
} finally {
  await server.close();
}
