import React from 'react';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { runInNewContext } from 'node:vm';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { apiPost, trackLead } = vi.hoisted(() => ({ apiPost: vi.fn(), trackLead: vi.fn() }));
vi.mock('axios', () => ({ default: { post: (...args) => apiPost(...args) } }));
vi.mock('@/lib/marketingAnalytics', async importOriginal => ({
  ...await importOriginal(),
  trackDemoLeadSuccess: () => trackLead(),
}));

import MarketingContactForm from './MarketingContactForm';
import PmsPublicPage from './PmsPublicPage';
import { pmsPublicPages } from './pmsPublicPages';

const publicAttributionScript = readFileSync(resolve('public/js/syroce-demo-attribution.js'), 'utf8');

function submitForm() {
  fireEvent.change(screen.getByRole('textbox', { name: /Ad Soyad/ }), { target: { value: 'Ada Test' } });
  fireEvent.change(screen.getByRole('textbox', { name: /İşletme Adı/ }), { target: { value: 'Örnek Otel' } });
  fireEvent.change(screen.getByRole('textbox', { name: /Telefon/ }), { target: { value: '5551234567' } });
  fireEvent.change(screen.getByRole('textbox', { name: /E-posta/ }), { target: { value: 'ada@example.com' } });
  fireEvent.click(screen.getByRole('button', { name: /Demo Talep Et/ }));
}

describe('MarketingContactForm', () => {
  beforeEach(() => { apiPost.mockReset(); trackLead.mockReset(); });
  afterEach(() => {
    cleanup();
    window.history.replaceState({}, '', '/');
  });

  it('sends the lead with attribution and tracks only a new successful submission', async () => {
    apiPost.mockResolvedValue({ data: { ok: true, deduped: false } });
    window.history.replaceState({}, '', '/otel-programi?utm_source=google#demo');
    render(<MarketingContactForm />);
    submitForm();
    await waitFor(() => expect(trackLead).toHaveBeenCalledTimes(1));
    expect(apiPost).toHaveBeenCalledWith('/leads/contact', expect.objectContaining({
      full_name: 'Ada Test', company: 'Örnek Otel', metadata: { utm_source: 'google', landing_path: '/otel-programi' },
    }), { baseURL: '/api', timeout: 15000 });
    expect(screen.getByRole('status')).toHaveTextContent('Demo talebiniz alındı');
  });

  it.each([
    ['/otel-programi/fiyatlar/', '?utm_source=chatgpt.com&utm_medium=referral&utm_campaign=seo_check&email=private', {
      utm_source: 'chatgpt.com', utm_medium: 'referral', utm_campaign: 'seo_check',
    }],
    ['/otel-programi/yardim/pms-secimi-ve-gecis/', '', {}],
  ])('preserves attribution from %s to the submitted demo request', async (path, search, expectedUtm) => {
    window.history.replaceState({}, '', path + search);
    const page = pmsPublicPages.find(item => item.path === path);
    const source = render(<PmsPublicPage page={page} />);
    const link = screen.getByRole('link', { name: 'Demo talep et' });
    expect(link).toHaveAttribute('href', '/otel-programi#demo');
    runInNewContext(publicAttributionScript, { document, window, URLSearchParams });
    const target = new URL(link.href);
    expect(target.pathname).toBe('/otel-programi');
    expect(target.hash).toBe('#demo');
    expect(target.searchParams.has('email')).toBe(false);
    source.unmount();

    window.history.replaceState({}, '', target.pathname + target.search + target.hash);
    apiPost.mockResolvedValue({ data: { ok: true, deduped: false } });
    render(<MarketingContactForm />);
    submitForm();
    await screen.findByRole('status');
    expect(apiPost).toHaveBeenCalledWith('/leads/contact', expect.objectContaining({
      metadata: { ...expectedUtm, landing_path: path },
    }), { baseURL: '/api', timeout: 15000 });
  });

  it('preserves the first tagged guide through pricing to demo without forwarding unrelated fields', async () => {
    const guidePath = '/otel-programi/yardim/pms-secimi-ve-gecis/';
    const getPage = path => pmsPublicPages.find(item => item.path === path);
    window.history.replaceState({}, '', guidePath + '?utm_source=linkedin&utm_campaign=pilot&email=private');
    const guide = render(<PmsPublicPage page={getPage(guidePath)} />);
    runInNewContext(publicAttributionScript, { document, window, URLSearchParams });
    const pricing = new URL(screen.getByRole('link', { name: 'Fiyatlar' }).href);
    expect(pricing.pathname).toBe('/otel-programi/fiyatlar/');
    expect(pricing.searchParams.has('email')).toBe(false);
    guide.unmount();

    window.history.replaceState({}, '', pricing.pathname + pricing.search);
    const pricingPage = render(<PmsPublicPage page={getPage(pricing.pathname)} />);
    runInNewContext(publicAttributionScript, { document, window, URLSearchParams });
    const demo = new URL(screen.getByRole('link', { name: 'Demo talep et' }).href);
    expect(demo.pathname + demo.hash).toBe('/otel-programi#demo');
    expect(demo.searchParams.has('email')).toBe(false);
    pricingPage.unmount();

    window.history.replaceState({}, '', demo.pathname + demo.search + demo.hash);
    apiPost.mockResolvedValue({ data: { ok: true, deduped: false } });
    render(<MarketingContactForm />);
    submitForm();
    await screen.findByRole('status');
    expect(apiPost).toHaveBeenCalledWith('/leads/contact', expect.objectContaining({
      metadata: { landing_path: guidePath, utm_source: 'linkedin', utm_campaign: 'pilot' },
    }), { baseURL: '/api', timeout: 15000 });
  });

  it('does not count a deduplicated lead as a new conversion', async () => {
    apiPost.mockResolvedValue({ data: { ok: true, deduped: true } });
    render(<MarketingContactForm />);
    submitForm();
    await screen.findByRole('status');
    expect(trackLead).not.toHaveBeenCalled();
  });

  it('does not confirm a request when the route serves an HTML fallback', async () => {
    apiPost.mockResolvedValue({ data: '<html></html>' });
    render(<MarketingContactForm />);
    submitForm();
    expect(await screen.findByRole('status')).toHaveTextContent('Talebiniz gönderilemedi');
    expect(trackLead).not.toHaveBeenCalled();
  });

  it('does not count a failed request as a conversion', async () => {
    apiPost.mockRejectedValue({ response: { status: 422 } });
    render(<MarketingContactForm />);
    submitForm();
    expect(await screen.findByRole('status')).toHaveTextContent('Lütfen ad soyad');
    expect(trackLead).not.toHaveBeenCalled();
  });
});
