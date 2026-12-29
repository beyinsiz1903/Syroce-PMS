import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const publicSiteOrigin = process.env.VITE_PUBLIC_SITE_ORIGIN;
const output = new URL(publicSiteOrigin ? '../build-site/' : '../build/', import.meta.url);
const host = publicSiteOrigin || 'https://pms.syroce.com';
const sitemap = await readFile(new URL('sitemap.xml', output), 'utf8');
const paths = [...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map(match => match[1]);
assert(paths.length > 0 && new Set(paths).size === paths.length, 'Sitemap must list distinct public URLs');

const documents = new Map();
for (const url of paths) {
  const location = new URL(url);
  assert(location.origin === host && !location.search && !location.hash, `Invalid sitemap URL: ${url}`);
  const file = location.pathname === '/' ? 'home.html'
    : location.pathname.endsWith('/') ? location.pathname.slice(1) + 'index.html'
      : location.pathname.slice(1) + '.html';
  const html = await readFile(new URL(file, output), 'utf8');
  assert.deepEqual([...html.matchAll(/<link rel="canonical" href="([^"]+)"/g)].map(match => match[1]), [url]);
  assert.equal([...html.matchAll(/<h1(?:\s|>)/gi)].length, 1, `Expected one visible H1 for ${url}`);
  assert.match(html, /<meta name="description" content="[^"]+"/i, `Missing summary for ${url}`);
  assert.doesNotMatch(html, /<meta name="(?:robots|googlebot)" content="[^"]*\bnoindex\b/i, `Sitemap page is noindex: ${url}`);
  for (const [, block] of html.matchAll(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/g)) JSON.parse(block);
  const alternates = [...html.matchAll(/<link rel="alternate" hreflang="([^"]+)" href="([^"]+)"/g)];
  documents.set(url, alternates.map(match => match[2]));
}
for (const [url, alternates] of documents) {
  for (const alternate of alternates) {
    assert(documents.get(alternate)?.includes(url), `Nonreciprocal hreflang: ${url} → ${alternate}`);
  }
}

const guide = await readFile(new URL('llms.txt', output), 'utf8');
for (const [, url] of guide.matchAll(/\]\((https:\/\/(?:pms\.)?syroce\.com\/[^)]*)\)/g)) {
  assert(documents.has(url), `Crawler guide points outside the verified sitemap: ${url}`);
}
console.log(`Checked server-rendered SEO metadata and discovery links for ${paths.length} public URLs.`);
