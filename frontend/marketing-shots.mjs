// Throwaway: captures real app screens with invented demo data. Not part of the product.
import { chromium } from '@playwright/test';
import fs from 'node:fs';
const BASE = 'http://localhost:3000', variant = process.argv[2], OUT = process.env.OUT;
fs.mkdirSync(OUT, { recursive: true });
const log = [];
const note = (...a) => { console.log(...a); log.push(a.map(x => typeof x === 'string' ? x : JSON.stringify(x)).join(' ')); };
const browser = await chromium.launch();
const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Istanbul' }).format(new Date());

async function links() {
  const res = [];
  for (const width of [1366, 390]) {
    const ctx = await browser.newContext({ viewport: { width, height: 844 }, locale: 'tr-TR' });
    for (const path of ['tesis-turleri/golf-ve-spa-oteli-programi', 'tesis-turleri/her-sey-dahil-otel-programi', 'tesis-turleri/butik-otel-programi', 'tesis-turleri/bungalov-yonetim-programi', 'moduller', 'fiyatlar', 'yardim', 'yardim/otel-programi-nasil-secilir']) {
      for (const label of ['Fiyatlar', 'Yardım merkezi', 'Demo talep et']) {
        const page = await ctx.newPage();
        try {
          const r0 = await page.goto(`${BASE}/otel-programi/${path}/`, { waitUntil: 'networkidle' });
          const a = page.locator('header nav a', { hasText: label });
          if (!await a.count()) { res.push([width, path, label, 'yok', r0.status()]); continue; }
          await a.first().click();
          await page.waitForLoadState('networkidle'); await page.waitForTimeout(1500);
          const info = await page.evaluate(() => { const d = document.querySelector('#demo'); const b = d?.getBoundingClientRect(); return { url: location.pathname + location.hash, h1: document.querySelector('h1')?.innerText, demoTop: b && Math.round(b.top), form: !!d?.querySelector('form,input'), overflow: document.documentElement.scrollWidth - innerWidth }; });
          res.push([width, path, label, info]);
        } catch (e) { res.push([width, path, label, 'HATA ' + e.message.slice(0, 200)]); }
        await page.close();
      }
    }
    await ctx.close();
  }
  fs.writeFileSync(`${OUT}/links.json`, JSON.stringify(res, null, 1));
  const ctx = await browser.newContext({ viewport: { width: 1366, height: 900 }, locale: 'tr-TR' });
  const m = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: 'tr-TR', deviceScaleFactor: 2 });
  for (const path of ['otel-programi/tesis-turleri/golf-ve-spa-oteli-programi/', 'otel-programi/tesis-turleri/her-sey-dahil-otel-programi/', 'otel-programi/tesis-turleri/butik-otel-programi/', 'otel-programi/tesis-turleri/bungalov-yonetim-programi/', 'otel-programi/moduller/', 'otel-programi']) {
    for (const [n, c] of [['d', ctx], ['m', m]]) {
      const page = await c.newPage();
      await page.goto(`${BASE}/${path}`, { waitUntil: 'networkidle' }).catch(() => {});
      await page.screenshot({ path: `${OUT}/site-${n}-${path.replace(/\W+/g, '_')}.jpg`, type: 'jpeg', quality: 70, fullPage: true });
      await page.close();
    }
  }
}

if (variant === 'links') { await links(); await browser.close(); process.exit(0); }

const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, locale: 'tr-TR', timezoneId: 'Europe/Istanbul' });
const page = await ctx.newPage();
page.on('pageerror', e => note('pageerror', page.url(), e.message.slice(0, 200)));
page.on('response', r => { if (r.status() >= 400 && r.url().includes('/api/')) note(r.status(), r.request().method(), r.url().replace(BASE, '').slice(0, 160)); });
await page.clock.setFixedTime(new Date(`${today}T11:25:00+03:00`)).catch(() => {});
await page.addInitScript(() => { try { localStorage.setItem('i18nextLng', 'tr'); } catch {} });
await page.goto(`${BASE}/auth`, { waitUntil: 'domcontentloaded' });
await page.locator('[data-testid="hotel-login-email"], input[type="email"]').first().fill('demo@syroce.com');
await page.locator('[data-testid="hotel-login-password"], input[type="password"]').first().fill('demo123');
await page.getByRole('button', { name: /giriş yap/i }).first().click();
await page.waitForURL(u => !/\/(auth|login)/i.test(u.pathname), { timeout: 40000 }).catch(e => note('login', e.message));
await page.waitForTimeout(4000);

const snap = async name => { await page.screenshot({ path: `${OUT}/${variant}-${name}.png` }); fs.writeFileSync(`${OUT}/${variant}-${name}.txt`, (await page.locator('body').innerText()).slice(0, 6000)); };
async function shot(name, url, act, size) {
  try {
    if (size) await page.setViewportSize(size); else await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(BASE + url, { waitUntil: 'domcontentloaded' });
    await page.waitForLoadState('networkidle', { timeout: 15000 }).catch(() => {});
    await page.waitForTimeout(2500);
    if (act) await act();
    await page.waitForTimeout(800);
    await snap(name); note('ok', name);
  } catch (e) { note('FAIL', name, e.message.slice(0, 300)); await snap(name + '-fail').catch(() => {}); }
}
const text = (t, n = 0) => page.getByText(t, { exact: false }).nth(n);

await shot('takvim', '/app/reservation-calendar');
await shot('takvim-genis', '/app/reservation-calendar', null, { width: 1680, height: 1050 });
await shot('oda-plani', '/room-map');
await shot('kat', '/housekeeping');
await shot('kat-durum', '/housekeeping-status');
await shot('kat-odalar', '/app/pms#housekeeping');
await shot('on-buro', '/app/pms#frontdesk');
await shot('panel', '/app/dashboard');
await shot('gelisler', '/arrival-list');
if (variant === 'resort') {
  await shot('spa', '/spa-wellness');
  await shot('golf', '/golf');
  await shot('golf-liste', '/golf', async () => { await page.getByText('Tekil Golf Rezervasyonları').scrollIntoViewIfNeeded(); await page.evaluate(() => [...document.querySelectorAll('*')].filter(e => e.children.length === 0 && e.textContent.trim() === 'Tekil Golf Rezervasyonları')[0]?.scrollIntoView({ block: 'start' })); });
  await shot('golf-tam', '/golf', null, { width: 1440, height: 2600 });
  await shot('pos', '/pos');
  await shot('pos-masalar', '/pos/terminal', async () => { await page.locator('[data-testid^="outlet-"]', { hasText: 'Ana Restoran' }).first().click(); await page.waitForTimeout(2000); });
  await shot('pos-siparis', '/pos/terminal', async () => {
    await page.locator('[data-testid^="outlet-"]', { hasText: 'Ana Restoran' }).first().click(); await page.waitForTimeout(2000);
    await page.locator('[data-testid="table-1"]').click(); await page.waitForTimeout(1500);
    for (const t of ['Izgara Levrek', 'Mevsim Salata', 'Künefe', 'Limonata']) await page.locator('[data-testid^="menu-item-"]', { hasText: t }).first().click();
    await page.locator('[data-testid^="menu-item-"]', { hasText: 'Limonata' }).first().click();
  });
  await shot('mutfak', '/kitchen-display');
  await shot('ik', '/hr');
  await shot('vardiya', '/hr/shifts');
  await shot('gelir', '/app/revenue-hub');
  await shot('kanallar', '/channels');
  await shot('mice', '/app/mice');
  await shot('misafirler', '/app/pms#guests');
}
fs.writeFileSync(`${OUT}/${variant}-log.txt`, log.join('\n'));
await browser.close();
