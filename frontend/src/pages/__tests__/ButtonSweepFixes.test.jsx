import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('axios', () => ({ default: { get, post } }));
vi.mock('@/api/axios', () => ({ default: { get, post } }));
vi.mock('i18next', () => {
  const t = (key, options) => options?.defaultValue ?? key;
  return { t, default: { t } };
});
vi.mock('react-i18next', () => {
  const value = { t: key => key, i18n: { language: 'tr' } };
  return { useTranslation: () => value };
});
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() } }));

import AIHousekeepingBoard from '@/components/AIHousekeepingBoard';
import AIWhatsAppConcierge from '@/pages/AIWhatsAppConcierge';
import ControlPlane from '@/pages/ControlPlane';
import MarketplaceModule from '@/pages/MarketplaceModule';
import ProductionRolloutPage from '@/pages/ProductionRolloutPage';
import WireFailureDashboard from '@/pages/WireFailureDashboard';

const show = page => render(<MemoryRouter>{page}</MemoryRouter>);

describe('button sweep regressions', () => {
  beforeEach(() => {
    get.mockReset().mockResolvedValue({ data: {} });
    post.mockReset().mockResolvedValue({ data: {} });
  });
  afterEach(cleanup);

  it('never adds sample products to an empty marketplace', async () => {
    get.mockResolvedValue({ data: { products: [], orders: [] } });
    show(<MarketplaceModule />);
    expect(await screen.findByTestId('marketplace-empty')).toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
  });

  it('loads wire failures with the session cookie, not an undefined token', async () => {
    get.mockRejectedValue(new Error('offline'));
    show(<WireFailureDashboard user={{ id: 'u1' }} />);
    await waitFor(() => expect(get.mock.calls.length).toBeGreaterThanOrEqual(4));
    expect(JSON.stringify(get.mock.calls)).not.toContain('Bearer');
  });

  it('calls rollout actions without a doubled /api prefix', async () => {
    get.mockResolvedValue({ data: { data: { categories: {}, tests: [] } } });
    show(<ProductionRolloutPage />);
    fireEvent.click(await screen.findByTestId('tab-monitoring'));
    fireEvent.click(screen.getByRole('button', { name: /report/i }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][0]).toBe('/production/monitoring/daily-report');
  });

  it('previews the housekeeping plan on open and creates tasks only on request', async () => {
    const plan = {
      forecast: {}, staffing: { capacity_utilization: 0 }, ai_schedule: { staff_assignments: [] }, tasks_created: 2,
    };
    post.mockResolvedValue({ data: plan });
    show(<AIHousekeepingBoard />);
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][2].params.create_tasks).toBe(false);
    fireEvent.click(screen.getAllByRole('button')[0]);
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post.mock.calls[1][2].params).toMatchObject({ create_tasks: true, date: expect.any(String) });
  });

  it('saves WhatsApp settings to the encrypted store without losing other fields', async () => {
    get.mockImplementation(url => Promise.resolve({
      data: url === '/messaging-center/settings'
        ? { whatsapp: { enabled: true, is_sandbox: false, credentials: { phone_number_id: '11', business_name: 'Otel', waba_id: 'w1', webhook_verify_token: '********' } } }
        : {},
    }));
    show(<AIWhatsAppConcierge />);
    fireEvent.click(screen.getByRole('button', { name: /integrationSettings|ayar|settings/i }));
    const field = await screen.findByDisplayValue('11');
    fireEvent.change(field, { target: { value: '22' } });
    fireEvent.click(screen.getByRole('button', { name: /save|kaydet/i }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post).toHaveBeenCalledWith('/messaging-center/settings/whatsapp', {
      phone_number_id: '22', access_token: '', webhook_verify_token: '',
      business_name: 'Otel', waba_id: 'w1', is_sandbox: false, enabled: true,
    });
  });

  it('keeps Facebook fast setup off until the server has a Facebook app', async () => {
    show(<AIWhatsAppConcierge />);
    await waitFor(() => expect(get).toHaveBeenCalledWith('/whatsapp/oauth-config'));
    fireEvent.click(screen.getByRole('button', { name: /integrationSettings|ayar|settings/i }));
    expect(await screen.findByTestId('whatsapp-fast-setup-unavailable')).toBeInTheDocument();
    expect(screen.getByTestId('whatsapp-facebook-connect')).toBeDisabled();
    expect(document.getElementById('facebook-jssdk')).toBeNull();
  });

  it('loads the Facebook SDK with the app the server names', async () => {
    get.mockImplementation(url => Promise.resolve({
      data: url === '/whatsapp/oauth-config' ? { available: true, app_id: '987654' } : {},
    }));
    show(<AIWhatsAppConcierge />);
    await waitFor(() => expect(document.getElementById('facebook-jssdk')).not.toBeNull());
    window.FB = { init: vi.fn() };
    window.fbAsyncInit();
    expect(window.FB.init).toHaveBeenCalledWith(expect.objectContaining({ appId: '987654' }));
    document.getElementById('facebook-jssdk').remove();
    delete window.FB;
  });

  it('opens the matching control plane tab from an arrow button', async () => {
    show(<ControlPlane />);
    fireEvent.click(await screen.findByTestId('kpi-drilldown'));
    await waitFor(() => expect(screen.getByTestId('tab-channel-health')).toHaveAttribute('data-state', 'active'));
  });
});
