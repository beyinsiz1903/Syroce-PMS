// Builds the marketing pages for syroce.com into build-site/. Publishes nothing.
import { spawnSync } from 'node:child_process';
import { cp, readFile, readdir, rename, rm, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

const frontend = new URL('../', import.meta.url);
const output = new URL('build-site/', frontend);
const appOrigin = 'https://pms.syroce.com';
const origin = 'https://syroce.com';

function run(...args) {
  const { status } = spawnSync(process.execPath, args, {
    cwd: fileURLToPath(frontend),
    stdio: 'inherit',
    env: { ...process.env, NODE_ENV: 'production', VITE_PUBLIC_SITE_ORIGIN: origin },
  });
  if (status !== 0) throw new Error(`${args[0]} failed.`);
}

run('node_modules/vite/bin/vite.js', 'build', '--config', 'vite.site.config.js');

// An explicit list: test pages, the service worker and the app manifest stay out.
for (const name of ['landing', 'js/syroce-demo-attribution.js', 'favicon.ico', 'syroce-icon.svg',
  'syroce-circle.png', 'syroce-circle-64.webp', 'syroce-circle-256.webp', 'syroce-circle-512.webp']) {
  await cp(new URL(`public/${name}`, frontend), new URL(name, output), { recursive: true });
}
for (const name of ['robots.txt', 'sitemap.xml', 'llms.txt']) {
  const text = await readFile(new URL(`public/${name}`, frontend), 'utf8');
  await writeFile(new URL(name, output), text.replaceAll(appOrigin, origin));
}
for (const name of ['_headers', '_redirects', '404.html']) {
  await cp(new URL(`public-site/${name}`, frontend), new URL(name, output));
}

run('scripts/prerender-product.mjs');
run('scripts/check-public-seo.mjs');
await rm(new URL('index.html', output));
await rename(new URL('home.html', output), new URL('index.html', output));

// Only the redirects may name the application host, and every file or page that
// the output mentions must be part of it.
const files = new Set((await readdir(output, { recursive: true })).map(name => `/${name}`));
const redirects = (await readFile(new URL('_redirects', output), 'utf8')).split('\n').map(line => line.split(' ')[0]);
const problems = [];
for (const file of files) {
  if (!/\.(html|js|css|xml|txt)$/.test(file)) continue;
  const text = await readFile(new URL(`.${file}`, output), 'utf8');
  if (text.includes(appOrigin)) problems.push(`${file} still points at ${appOrigin}`);
  for (const [, path] of text.matchAll(/["'(, ](\/[\w./-]+\.(?:webp|png|svg|ico|js|css))(?=["'), ?#])/g)) {
    if (!files.has(path)) problems.push(`${file} needs the missing file ${path}`);
  }
  if (!file.endsWith('.html')) continue;
  for (const [, path] of text.matchAll(/<a [^>]*href="(\/[^"?#]*)/g)) {
    const page = path.replace(/\/$/, '');
    if (![path, `${page}/index.html`, `${page}.html`].some(name => files.has(name)) && !redirects.includes(path)) {
      problems.push(`${file} links to the missing page ${path}`);
    }
  }
}
if (problems.length) throw new Error(`Public site is incomplete:\n${problems.join('\n')}`);
console.log(`Public site for ${origin} is ready in frontend/build-site.`);
