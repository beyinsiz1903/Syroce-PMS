import { existsSync } from 'node:fs';
import { join } from 'node:path';
import React from 'react';
import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import PmsPublicPage from './PmsPublicPage';
import { pmsPublicPages } from './pmsPublicPages';
import { pmsScreens } from './pmsScreens';

const page = path => pmsPublicPages.find(item => item.path === path);
const pairs = [
  ['/otel-programi/tesis-turleri/golf-ve-spa-oteli-programi/', '/en/hotel-pms/golf-spa-hotel-software/'],
  ['/otel-programi/tesis-turleri/her-sey-dahil-otel-programi/', '/en/hotel-pms/all-inclusive-hotel-software/'],
  ['/otel-programi/tesis-turleri/butik-otel-programi/', '/en/hotel-pms/boutique-hotel-software/'],
  ['/otel-programi/tesis-turleri/bungalov-yonetim-programi/', '/en/hotel-pms/bungalow-management-software/'],
  ['/otel-programi/yardim/otel-programi-nasil-secilir/', '/en/hotel-pms/how-to-choose-hotel-software/'],
];

describe('PmsPublicPage hotel type pages', () => {
  afterEach(cleanup);

  it('gives every public page its own path, title and summary', () => {
    for (const locale of ['tr', 'en']) {
      const pages = pmsPublicPages.filter(item => item.locale === locale);
      for (const field of ['title', 'intro']) {
        expect(new Set(pages.map(item => item[field])).size).toBe(pages.length);
      }
    }
    expect(new Set(pmsPublicPages.map(item => item.path)).size).toBe(pmsPublicPages.length);
  });

  it.each(pairs)('links %s and %s to each other with matching content', (turkishPath, englishPath) => {
    const turkish = page(turkishPath);
    const english = page(englishPath);
    expect(turkish).toMatchObject({ locale: 'tr', alternate: englishPath });
    expect(english).toMatchObject({ locale: 'en', alternate: turkishPath });
    for (const field of ['sections', 'questions', 'day', 'limits', 'planIds']) {
      expect(english[field]?.length).toBe(turkish[field]?.length);
    }
  });

  it('shows the sample day, plan prices and current limits in both languages', () => {
    const [[turkishPath, englishPath]] = pairs;
    render(<PmsPublicPage page={page(turkishPath)} />);
    expect(screen.getByRole('heading', { name: 'Örnek bir gün' })).toBeVisible();
    const limits = screen.getByRole('region', { name: 'Bugün olmayanlar' });
    expect(within(limits).getAllByRole('listitem')).toHaveLength(page(turkishPath).limits.length);
    expect(screen.getByRole('region', { name: 'İncelenebilecek paketler' })).toHaveTextContent(/80 odaya kadar, sınırsız kullanıcı.*149/);
    cleanup();

    render(<PmsPublicPage page={page(englishPath)} />);
    expect(screen.getByRole('region', { name: 'Plans to consider' })).toHaveTextContent(/Professional.*Up to 80 rooms.*€149 per month/);
    expect(screen.getByRole('link', { name: 'Plan prices and features' })).toHaveAttribute('href', '/en/hotel-pms/pricing/');
    expect(screen.queryByRole('heading', { name: 'Sık sorulan sorular' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'All-inclusive hotel software' })).toHaveAttribute('href', '/en/hotel-pms/all-inclusive-hotel-software/');
  });

  it('uses screens that exist in the catalogue and on disk', () => {
    for (const { path, screens = [] } of pmsPublicPages) {
      for (const name of screens) expect(pmsScreens[name], `${path} ${name}`).toBeDefined();
    }
    for (const entry of Object.values(pmsScreens)) {
      for (const file of [entry, entry.english].filter(Boolean)) {
        expect(existsSync(join(process.cwd(), 'public', file.src)), file.src).toBe(true);
      }
      expect(entry.tr).toHaveLength(2);
      expect(entry.en).toHaveLength(2);
    }
  });

  it('marks every screen as a demo and opens it full size', () => {
    const [[turkishPath, englishPath]] = pairs;
    render(<PmsPublicPage page={page(turkishPath)} />);
    expect(screen.getAllByText('Demo ekranı')).toHaveLength(page(turkishPath).screens.length);
    expect(screen.getByRole('link', { name: 'Golf başlangıç saatleri ekranını yeni sekmede büyüt' })).toHaveAttribute('href', pmsScreens.golf.src);
    cleanup();

    render(<PmsPublicPage page={page(englishPath)} />);
    expect(screen.getAllByText('Demo screen')).toHaveLength(page(englishPath).screens.length);
    cleanup();

    render(<PmsPublicPage page={page('/en/hotel-pms/housekeeping/')} />);
    expect(screen.getByRole('img', { name: pmsScreens.housekeeping.en[1] })).toHaveAttribute('src', pmsScreens.housekeeping.english.src);
  });

  it('links pricing, the help center and the demo form from the top menu', () => {
    render(<PmsPublicPage page={page(pairs[0][0])} />);
    const menu = within(screen.getByRole('navigation', { name: 'Ürün menüsü' }));
    expect(menu.getByRole('link', { name: 'Fiyatlar' })).toHaveAttribute('href', '/otel-programi/fiyatlar/');
    expect(menu.getByRole('link', { name: 'Yardım merkezi' })).toHaveAttribute('href', '/otel-programi/yardim/');
    expect(menu.getByRole('link', { name: 'Demo talep et' })).toHaveAttribute('href', '/otel-programi#demo');
  });

  it('shows the Basic plan price with its channel manager and booking engine', () => {
    render(<PmsPublicPage page={page('/otel-programi/fiyatlar/')} />);
    const card = screen.getByRole('heading', { name: 'Basic' }).closest('article');
    expect(card).toHaveTextContent(/€79.*1–10 oda: €324.*11–20 oda: €384.*21–30 oda: €440.*Kanal yöneticisi fiyata dahildir/);
    expect(screen.getByRole('row', { name: /^Golf/ })).toHaveTextContent(/Tesis teklifindeTesis teklifindeTesis teklifindeDahil/);
    expect(screen.getByRole('row', { name: /^Rezervasyon motoru/ })).toHaveTextContent(/DahilDahilDahilDahil/);
  });

  it('lists only Turkish pages in the Turkish property directory', () => {
    render(<PmsPublicPage page={page('/otel-programi/tesis-turleri/')} />);
    expect(screen.getByRole('link', { name: 'Golf ve spa oteli yönetim programı' })).toBeVisible();
    expect(screen.queryByRole('link', { name: 'Golf and spa hotel management software' })).not.toBeInTheDocument();
  });
});
