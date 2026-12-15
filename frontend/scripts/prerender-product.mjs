import { readFile, writeFile } from 'node:fs/promises';
import { createElement } from 'react';
import { renderToString } from 'react-dom/server';
import { createServer } from 'vite';

const output = new URL('../build/otel-programi.html', import.meta.url);
const marker = '<!-- PRODUCT_MARKUP -->';
const html = await readFile(output, 'utf8');
if (!html.includes(marker)) throw new Error('Product HTML is missing its render marker.');

const server = await createServer({
  mode: 'production',
  server: { middlewareMode: true, watch: null, ws: false },
});
try {
  const { default: HotelPmsLandingPage } = await server.ssrLoadModule('/src/pages/HotelPmsLandingPage.jsx');
  const markup = renderToString(createElement(HotelPmsLandingPage));
  await writeFile(output, html.replace(marker, () => markup));
} finally {
  await server.close();
}
