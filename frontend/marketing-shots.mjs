// Throwaway: captures real app screens with invented demo data. Not part of the product.
import { chromium } from '@playwright/test';
import fs from 'node:fs';
const BASE = 'http://localhost:3000', variant = process.argv[2], OUT = process.env.OUT;
fs.mkdirSync(OUT, { recursive: true });
const log = [];
const note = (...a) => { console.log(...a); log.push(a.map(x => typeof x === 'string' ? x : JSON.stringify(x)).join(' ')); };
const browser = await chromium.launch({ args: ['--lang=tr-TR'], env: { ...process.env, LANGUAGE: 'tr', LANG: 'tr_TR.UTF-8' } });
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
  for (const width of [1366, 390]) {
    const c = await browser.newContext({ viewport: { width, height: 844 }, locale: 'tr-TR' });
    const p = await c.newPage(); p.on('pageerror', e => note('onizleme hata', e.message));
    await p.goto(`file://${process.cwd()}/onizleme.html`); await p.waitForTimeout(3000);
    await p.screenshot({ path: `${OUT}/oniz-${width}.png` });
    const state = () => p.evaluate(() => ({ kart: [...document.querySelectorAll('article article')].filter(e => e.offsetHeight).length, resim: [...document.images].filter(i => i.dataset.src && !i.naturalWidth).length, hash: location.hash, h1: [...document.querySelectorAll('body>article')].find(a => !a.hidden).querySelector('h1').innerText, y: Math.round(scrollY), tasma: document.documentElement.scrollWidth - innerWidth }));
    note('ilk', width, await state());
    for (const l of ['Fiyatlar', 'Yardım merkezi', 'Demo talep et']) {
      await p.evaluate(() => { location.hash = '#golf'; }); await p.waitForTimeout(400);
      await p.locator('#golf header nav a', { hasText: l }).click(); await p.waitForTimeout(700);
      note('onizleme', width, l, await state(), l === 'Demo talep et' ? await p.locator('#urun--demo').evaluate(e => Math.round(e.getBoundingClientRect().top)) : '');
      if (l === 'Demo talep et') await p.screenshot({ path: `${OUT}/oniz-demo-${width}.png` });
    }
    await p.evaluate(() => { location.hash = '#golf'; }); await p.waitForTimeout(400);
    await p.locator('#golf a[data-zoom]').first().click(); await p.waitForTimeout(500);
    await p.screenshot({ path: `${OUT}/oniz-zoom-${width}.png` });
    await c.close();
  }
  const ctx = await browser.newContext({ viewport: { width: 1366, height: 900 }, locale: 'tr-TR' });
  const m = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: 'tr-TR', deviceScaleFactor: 2 });
  for (const path of ['otel-programi/tesis-turleri/golf-ve-spa-oteli-programi/', 'otel-programi/tesis-turleri/her-sey-dahil-otel-programi/', 'otel-programi/tesis-turleri/butik-otel-programi/', 'otel-programi/tesis-turleri/bungalov-yonetim-programi/', 'otel-programi/moduller/', 'otel-programi/restoran-pos/', 'en/hotel-pms/bungalow-management-software/', 'otel-programi']) {
    for (const [n, c] of [['d', ctx], ['m', m]]) {
      const page = await c.newPage();
      await page.goto(`${BASE}/${path}`, { waitUntil: 'networkidle' }).catch(() => {});
      await page.evaluate(async () => { for (let y = 0; y < document.body.scrollHeight; y += 500) { scrollTo(0, y); await new Promise(r => setTimeout(r, 80)); } scrollTo(0, 0); });
      await page.waitForLoadState('networkidle');
      note(n, path, 'tasma', await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 'kirik resim', await page.evaluate(() => [...document.images].filter(i => !i.naturalWidth).map(i => i.src)));
      await page.screenshot({ path: `${OUT}/site-${n}-${path.replace(/\W+/g, '_')}.jpg`, type: 'jpeg', quality: 70, fullPage: true });
      await page.close();
    }
  }
}

if (variant === 'links') { await links(); fs.writeFileSync(`${OUT}/links-log.txt`, log.join('\n')); await browser.close(); process.exit(0); }


for (const lang of ['tr', 'en']) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1700 }, deviceScaleFactor: 2, locale: lang === 'tr' ? 'tr-TR' : 'en-GB', timezoneId: 'Europe/Istanbul' });
  const page = await ctx.newPage();
  page.on('response', r => { if (r.status() >= 400 && r.url().includes('/api/')) note(r.status(), r.request().method(), r.url().replace(BASE, '').slice(0, 160)); });
  await page.clock.setFixedTime(new Date(`${today}T11:25:00+03:00`)).catch(() => {});
  await page.addInitScript(l => { try { localStorage.setItem('i18nextLng', l); } catch {} }, lang);
  await page.goto(`${BASE}/auth`, { waitUntil: 'domcontentloaded' });
  await page.locator('[data-testid="hotel-login-email"], input[type="email"]').first().fill('demo@syroce.com');
  await page.locator('[data-testid="hotel-login-password"], input[type="password"]').first().fill('demo123');
  await page.locator('[data-testid="hotel-login-password"], input[type="password"]').first().press('Enter');
  await page.waitForURL(u => !/\/(auth|login)/i.test(u.pathname), { timeout: 40000 }).catch(e => note('login', e.message));
  await page.evaluate(l => localStorage.setItem('i18nextLng', l), lang);
  await page.waitForTimeout(3000);
  const shot = async (name, url, act, width = 1440) => {
    try {
      await page.setViewportSize({ width, height: 1700 });
      await page.goto(BASE + url, { waitUntil: 'domcontentloaded' });
      await page.waitForLoadState('networkidle', { timeout: 15000 }).catch(() => {});
      await page.waitForTimeout(2500);
      if (act) await act();
      await page.waitForTimeout(6000);
      // Floating support/add buttons cover the content; hide them for the picture only.
      await page.evaluate(() => { for (const e of document.querySelectorAll('body *')) { const c = getComputedStyle(e), b = e.getBoundingClientRect(); if (c.position === 'fixed' && b.width < 320 && b.height < 140 && b.left > innerWidth / 2 && b.top > innerHeight / 2) e.style.visibility = 'hidden'; } });
      await page.mouse.move(2, 2);
      await page.screenshot({ path: `${OUT}/${variant}-${lang}-${name}.png` });
      fs.writeFileSync(`${OUT}/${variant}-${lang}-${name}.txt`, (await page.locator('body').innerText()).slice(0, 6000));
      note('ok', lang, name);
    } catch (e) { note('FAIL', lang, name, e.message.slice(0, 300)); }
  };
  await shot('takvim', '/app/reservation-calendar');
  await shot('oda-plani', '/room-map', null, 1280);
  await shot('kat-durum', '/housekeeping-status', null, 1280);
  await shot('kat-odalar', '/app/pms#housekeeping', null, 1280);
  await shot('on-buro', '/app/pms#frontdesk', null, 1280);
  if (variant === 'resort') {
    const outlet = async () => { await page.locator('[data-testid^="outlet-"]', { hasText: 'Ana Restoran' }).first().click(); await page.waitForTimeout(2000); };
    await shot('spa', '/spa-wellness', async () => { await page.locator('input[type="date"]').first().fill(today); }, 1280);
    await shot('golf', '/golf', async () => page.evaluate(() => [...document.querySelectorAll('*')].find(e => !e.children.length && /^(Tekil Golf Rezervasyonları|Individual .*)$/.test(e.textContent.trim()))?.scrollIntoView({ block: 'start' })), 1280);
    await shot('pos-masalar', '/pos/terminal', outlet, 1280);
    await shot('pos-siparis', '/pos/terminal', async () => {
      await outlet(); await page.locator('[data-testid="table-1"]').click(); await page.waitForTimeout(1500);
      for (const t of ['Izgara Levrek', 'Mevsim Salata', 'Künefe', 'Limonata', 'Limonata']) await page.locator('[data-testid^="menu-item-"]', { hasText: t }).first().click();
    }, 1280);
    await shot('mutfak', '/kitchen-display');
  }
  await ctx.close();
}
fs.writeFileSync(`${OUT}/${variant}-log.txt`, log.join('\n'));
await browser.close();
