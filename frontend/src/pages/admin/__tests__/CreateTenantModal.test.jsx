import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import CreateTenantModal from '@/pages/admin/CreateTenantModal';
import { setPlanCatalogForTests } from '@/lib/planCatalog';
import axios from 'axios';

vi.mock('axios', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
  },
}));

// What the server's /subscription/plan-modules returns (excerpt): the only
// source of plan scope; paid add-ons (AI, Quick-ID) are never included.
const PLAN_CATALOG = {
  mini: { pms: true, reservation_calendar: true, dashboard: true, guests: true, housekeeping: true, channel_manager: false, agency_extranet: false, invoices: false, quick_id: false },
  basic: { pms: true, reservation_calendar: true, dashboard: true, guests: true, housekeeping: true, reports: true, ai: false, ai_chatbot: false, quick_id: false, channel_manager: true, agency_extranet: true, invoices: false },
  professional: { pms: true, reservation_calendar: true, dashboard: true, guests: true, housekeeping: true, reports: true, channel_manager: true, agency_extranet: true, invoices: true, quick_id: false, pos_basic: true },
  enterprise: { pms: true, channel_manager: true, agency_extranet: true, invoices: true, quick_id: false },
};

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key) => key }),
}));

const CAMPING_PROFILE = {
  key: 'camping',
  name_tr: 'Kamp Alanı / Glamping',
  description_tr: 'Kamp, glamping ve doğa konaklama tesisi.',
  icon: 'Tent',
  room_range: { min: 5, max: 100 },
  typical_staff: 3,
  recommended_tier: 'basic',
  dashboard_layout: 'standard',
  modules: {
    pms: true,
    reservation_calendar: true,
    dashboard: true,
    guests: true,
    housekeeping: true,
    basic_reporting: true,
    settings: true,
  },
};

const reachInstallationSummary = async () => {
  render(
    <CreateTenantModal
      open
      onOpenChange={vi.fn()}
      onSuccess={vi.fn()}
    />,
  );

  await waitFor(() => expect(screen.getByText('Kamp Alanı / Glamping')).toBeInTheDocument());
  fireEvent.click(screen.getByText('Kamp Alanı / Glamping'));
  fireEvent.click(screen.getByRole('button', { name: /Devam/ }));

  fireEvent.change(screen.getByTestId('create-tenant-property-name'), { target: { value: 'Doğa Otel' } });
  fireEvent.change(screen.getByTestId('create-tenant-admin-name'), { target: { value: 'Otel Müdürü' } });
  fireEvent.change(screen.getByTestId('create-tenant-email'), { target: { value: 'mudur@example.com' } });
  fireEvent.change(screen.getByTestId('create-tenant-password'), { target: { value: 'guvenli123' } });
  fireEvent.change(screen.getByTestId('create-tenant-phone'), { target: { value: '+90 555 111 2233' } });
  fireEvent.change(screen.getByTestId('create-tenant-address'), { target: { value: 'Kartepe, Kocaeli' } });
  fireEvent.click(screen.getByTestId('create-tenant-next-modules'));
};

describe('CreateTenantModal professional module wizard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setPlanCatalogForTests(null);
    axios.get.mockImplementation((url) => {
      if (url === '/admin/property-types') {
        return Promise.resolve({ data: { property_types: [CAMPING_PROFILE] } });
      }
      if (url === '/admin/chains') {
        return Promise.resolve({ data: { chains: [] } });
      }
      if (url === '/subscription/plan-modules') {
        return Promise.resolve({ data: { defaults_by_tier: PLAN_CATALOG } });
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
  });

  it('shows a concise plan summary instead of the full feature-flag catalogue', async () => {
    await reachInstallationSummary();

    expect(screen.getByTestId('tenant-module-summary')).toBeInTheDocument();
    expect(screen.getByText('Önerilen kurulum hazır')).toBeInTheDocument();
    expect(screen.getByText('Ön Büro & Rezervasyon')).toBeInTheDocument();
    expect(screen.getByText('Misafir & Operasyon')).toBeInTheDocument();
    expect(screen.queryByTestId('tenant-module-customization')).not.toBeInTheDocument();

    expect(screen.queryByText('PMS Çekirdek')).not.toBeInTheDocument();
    expect(screen.queryByText('PMS Alt Sekmeleri')).not.toBeInTheDocument();
    expect(screen.queryByText('System Health')).not.toBeInTheDocument();
  });

  it('exposes optional products and selectable hub sub-modules behind customization', async () => {
    await reachInstallationSummary();

    fireEvent.click(screen.getByTestId('tenant-module-customize-toggle'));

    expect(screen.getByTestId('tenant-module-customization')).toBeInTheDocument();
    expect(screen.getByText('Enterprise Modüller')).toBeInTheDocument();
    expect(screen.getByText('İK & Ek Operasyon Modülleri')).toBeInTheDocument();
    expect(screen.getByText('AI Modülleri')).toBeInTheDocument();
    expect(screen.getByText('Ek Ücretli Modüller')).toBeInTheDocument();

    expect(screen.getByText('PMS Alt Sekmeleri')).toBeInTheDocument();
    expect(screen.getByText('Rapor Listesi (Excel Raporları)')).toBeInTheDocument();
    expect(screen.queryByText('System Health')).not.toBeInTheDocument();
  });

  it('prices paid add-ons live and automatically enables the AI parent module', async () => {
    await reachInstallationSummary();
    expect(screen.getByTestId('commercial-quote-summary')).toHaveTextContent('€79/ay');

    fireEvent.click(screen.getByTestId('tenant-module-customize-toggle'));
    fireEvent.click(screen.getByRole('button', { name: /AI Modülleri/ }));
    fireEvent.click(screen.getByLabelText(/Yapay Zekâ Misafir Asistanı/));

    expect(screen.getByTestId('commercial-quote-summary')).toHaveTextContent('€128/ay');
    axios.post.mockResolvedValue({ data: { success: true } });
    fireEvent.click(screen.getByTestId('create-tenant-submit'));
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    const payload = axios.post.mock.calls[0][1];
    expect(payload.modules.ai).toBe(true);
    expect(payload.commercial_quote.list_monthly_total).toBe(128);
    expect(payload.commercial_quote.line_items).toEqual(expect.arrayContaining([expect.objectContaining({ module_key: 'ai_chatbot', monthly: 49 })]));
  });

  it('requires a reason when the final price is overridden', async () => {
    await reachInstallationSummary();
    fireEvent.change(screen.getByTestId('final-monthly-total'), { target: { value: '70' } });
    fireEvent.click(screen.getByTestId('create-tenant-submit'));
    expect(await screen.findByText('Liste fiyatı değiştirildiğinde fiyat değişikliği nedeni zorunludur')).toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('does not compute module defaults before the server plan catalogue has loaded', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/admin/property-types') return Promise.resolve({ data: { property_types: [CAMPING_PROFILE] } });
      if (url === '/admin/chains') return Promise.resolve({ data: { chains: [] } });
      if (url === '/subscription/plan-modules') return Promise.reject(new Error('offline'));
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    render(<CreateTenantModal open onOpenChange={() => {}} onSuccess={() => {}} />);
    await waitFor(() => expect(screen.getByText('Kamp Alanı / Glamping')).toBeInTheDocument());
    fireEvent.click(screen.getByText('Kamp Alanı / Glamping'));
    expect(await screen.findByTestId('plan-catalog-error')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Devam/ })).toBeDisabled();
  });

  it('recommends the lowest plan that covers the needs and switches their modules on', async () => {
    render(<CreateTenantModal open onOpenChange={() => {}} onSuccess={() => {}} />);
    await waitFor(() => expect(screen.getByText('Kamp Alanı / Glamping')).toBeInTheDocument());
    fireEvent.click(screen.getByText('Kamp Alanı / Glamping'));
    await waitFor(() => expect(screen.getByRole('button', { name: /Devam/ })).not.toBeDisabled());
    fireEvent.click(screen.getByRole('button', { name: /Devam/ }));
    const tier = await screen.findByTestId('create-tenant-tier');
    expect(tier).toHaveValue('basic');                                 // property type's recommendation
    fireEvent.click(screen.getByTestId('need-einvoice'));
    await waitFor(() => expect(tier).toHaveValue('professional'));
    expect(screen.getByTestId('create-tenant-recommendation')).toHaveTextContent('E-fatura → Professional');
    fireEvent.click(screen.getByTestId('need-spa'));                   // paid add-on: plan stays
    expect(tier).toHaveValue('professional');
    fireEvent.change(tier, { target: { value: 'basic' } });            // operator overrides
    expect(screen.getByTestId('create-tenant-tier-below-needs')).toBeInTheDocument();
  });

  it('applies a newly selected need after unrelated module customization', async () => {
    await reachInstallationSummary();
    fireEvent.click(screen.getByTestId('tenant-module-customize-toggle'));
    fireEvent.click(screen.getByRole('button', { name: /Operasyon & Entegrasyon Modülleri/ }));
    fireEvent.click(screen.getByLabelText(/Kimlik Tarama \(Quick-ID\)/));
    fireEvent.click(screen.getByRole('button', { name: /Geri/ }));
    fireEvent.click(screen.getByTestId('need-spa'));
    fireEvent.click(screen.getByTestId('create-tenant-next-modules'));
    axios.post.mockResolvedValue({ data: { success: true } });
    fireEvent.click(screen.getByTestId('create-tenant-submit'));
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    const payload = axios.post.mock.calls[0][1];
    expect(payload.modules.quick_id).toBe(true);
    expect(payload.modules.spa).toBe(true);
    expect(payload.commercial_quote.list_monthly_total).toBe(137);
    expect(payload.commercial_quote.list_setup_total).toBe(99);
  });

  it('restaurant need grants the actual Basic POS SKU without granting Pro', async () => {
    await reachInstallationSummary();
    fireEvent.click(screen.getByRole('button', { name: /Geri/ }));
    fireEvent.click(screen.getByTestId('need-restaurant'));
    await waitFor(() => expect(screen.getByTestId('create-tenant-tier')).toHaveValue('professional'));
    fireEvent.click(screen.getByTestId('create-tenant-next-modules'));
    axios.post.mockResolvedValue({ data: { success: true } });
    fireEvent.click(screen.getByTestId('create-tenant-submit'));
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    const payload = axios.post.mock.calls[0][1];
    expect(payload.modules.pos_basic).toBe(true);
    expect(payload.modules.pos_fnb_basic).toBe(true);
    expect(payload.modules.pos_fnb).toBe(false);
    expect(payload.commercial_quote.list_monthly_total).toBe(149);
  });

  it('covers one chosen module on Professional and still prices a second one', async () => {
    await reachInstallationSummary();
    expect(screen.queryByTestId('included-addon')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Geri/ }));
    fireEvent.click(screen.getByTestId('need-restaurant'));
    fireEvent.click(screen.getByTestId('need-events'));
    await waitFor(() => expect(screen.getByTestId('create-tenant-tier')).toHaveValue('professional'));
    fireEvent.click(screen.getByTestId('create-tenant-next-modules'));
    fireEvent.change(screen.getByTestId('included-addon'), { target: { value: 'hr' } });
    expect(screen.queryByTestId('quote-pricing-incomplete')).not.toBeInTheDocument();
    axios.post.mockResolvedValue({ data: { success: true } });
    fireEvent.click(screen.getByTestId('create-tenant-submit'));
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    const payload = axios.post.mock.calls[0][1];
    expect(payload.modules.hr).toBe(true);
    expect(payload.commercial_quote).toMatchObject({ included_addon: 'hr', list_monthly_total: 208, list_setup_total: 149 });
  });

  it('requires explicit EUR pricing and reasons for unpriced paid extras', async () => {
    await reachInstallationSummary();
    fireEvent.click(screen.getByRole('button', { name: /Geri/ }));
    fireEvent.click(screen.getByTestId('need-staff'));
    fireEvent.click(screen.getByTestId('need-parking'));
    fireEvent.click(screen.getByTestId('create-tenant-next-modules'));
    expect(screen.getByTestId('quote-pricing-incomplete')).toBeInTheDocument();
    expect(screen.getByTestId('create-tenant-submit')).toBeDisabled();
    fireEvent.click(screen.getByTestId('create-tenant-submit'));
    expect(axios.post).not.toHaveBeenCalled();
    for (const [key, monthly, setup] of [['hr', '12,34', '0'], ['parking', '23.45', '30,10']]) {
      fireEvent.change(screen.getByTestId(`negotiated-${key}-monthly`), { target: { value: monthly } });
      fireEvent.change(screen.getByTestId(`negotiated-${key}-setup`), { target: { value: setup } });
      expect(screen.getByTestId('create-tenant-submit')).toBeDisabled();
      fireEvent.change(screen.getByTestId(`negotiated-${key}-reason`), { target: { value: 'Tesis ile onaylanan EUR teklifi' } });
    }
    expect(screen.queryByTestId('quote-pricing-incomplete')).not.toBeInTheDocument();
    expect(screen.getByTestId('create-tenant-submit')).toBeEnabled();
    axios.post.mockResolvedValue({ data: { success: true } });
    fireEvent.click(screen.getByTestId('create-tenant-submit'));
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    const payload = axios.post.mock.calls[0][1];
    expect(payload.modules.hr).toBe(true);
    expect(payload.modules.parking).toBe(true);
    expect(payload.commercial_quote.line_items).toEqual(expect.arrayContaining([
      expect.objectContaining({ module_key: 'hr', monthly: 12.34, setup: 0 }),
      expect.objectContaining({ module_key: 'parking', monthly: 23.45, setup: 30.1 }),
    ]));
    expect(payload.commercial_quote.list_monthly_total).toBe(114.79);
    expect(payload.commercial_quote.list_setup_total).toBe(30.1);
    expect(payload.commercial_quote.negotiated_addon_prices).toEqual({
      hr: { monthly: 12.34, setup: 0, reason: 'Tesis ile onaylanan EUR teklifi' },
      parking: { monthly: 23.45, setup: 30.1, reason: 'Tesis ile onaylanan EUR teklifi' },
    });
  });

  it('removes a deselected need without losing unrelated explicit module choices', async () => {
    await reachInstallationSummary();
    fireEvent.click(screen.getByRole('button', { name: /Geri/ }));
    fireEvent.click(screen.getByTestId('need-spa'));
    fireEvent.click(screen.getByTestId('create-tenant-next-modules'));
    fireEvent.click(screen.getByTestId('tenant-module-customize-toggle'));
    fireEvent.click(screen.getByRole('button', { name: /Operasyon & Entegrasyon Modülleri/ }));
    fireEvent.click(screen.getByLabelText(/Kimlik Tarama \(Quick-ID\)/));
    fireEvent.click(screen.getByRole('button', { name: /Geri/ }));
    fireEvent.click(screen.getByTestId('need-spa'));
    fireEvent.click(screen.getByTestId('create-tenant-next-modules'));
    axios.post.mockResolvedValue({ data: { success: true } });
    fireEvent.click(screen.getByTestId('create-tenant-submit'));
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    const payload = axios.post.mock.calls[0][1];
    expect(payload.modules.spa).toBe(false);
    expect(payload.modules.quick_id).toBe(true);
    expect(payload.commercial_quote.list_monthly_total).toBe(98);
  });

  it('drops pricing requirements when an unpriced extra is deselected', async () => {
    await reachInstallationSummary();
    fireEvent.click(screen.getByRole('button', { name: /Geri/ }));
    fireEvent.click(screen.getByTestId('need-staff'));
    fireEvent.click(screen.getByTestId('create-tenant-next-modules'));
    expect(screen.getByTestId('create-tenant-submit')).toBeDisabled();
    fireEvent.change(screen.getByTestId('negotiated-hr-monthly'), { target: { value: '100' } });
    fireEvent.click(screen.getByRole('button', { name: /Geri/ }));
    fireEvent.click(screen.getByTestId('need-staff'));
    fireEvent.click(screen.getByTestId('create-tenant-next-modules'));
    axios.post.mockResolvedValue({ data: { success: true } });
    fireEvent.click(screen.getByTestId('create-tenant-submit'));
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    expect(axios.post.mock.calls[0][1].modules.hr).toBe(false);
    expect(axios.post.mock.calls[0][1].commercial_quote.negotiated_addon_prices).toEqual({});
  });

  it('accepts an intentional free extra only with a reason, and rejects negative pricing', async () => {
    await reachInstallationSummary();
    fireEvent.click(screen.getByRole('button', { name: /Geri/ }));
    fireEvent.click(screen.getByTestId('need-staff'));
    fireEvent.click(screen.getByTestId('create-tenant-next-modules'));
    fireEvent.change(screen.getByTestId('negotiated-hr-monthly'), { target: { value: '0' } });
    fireEvent.change(screen.getByTestId('negotiated-hr-setup'), { target: { value: '0' } });
    fireEvent.change(screen.getByTestId('negotiated-hr-reason'), { target: { value: '   ' } });
    expect(screen.getByTestId('create-tenant-submit')).toBeDisabled();
    fireEvent.change(screen.getByTestId('negotiated-hr-reason'), { target: { value: 'Pilot dönemi ücretsiz kullanım onayı' } });
    expect(screen.getByTestId('create-tenant-submit')).toBeEnabled();
    fireEvent.change(screen.getByTestId('negotiated-hr-monthly'), { target: { value: '-1' } });
    expect(screen.getByTestId('create-tenant-submit')).toBeDisabled();
    fireEvent.change(screen.getByTestId('negotiated-hr-monthly'), { target: { value: '1.001' } });
    expect(screen.getByTestId('create-tenant-submit')).toBeDisabled();
    fireEvent.change(screen.getByTestId('negotiated-hr-monthly'), { target: { value: '0' } });
    axios.post.mockResolvedValue({ data: { success: true } });
    fireEvent.click(screen.getByTestId('create-tenant-submit'));
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    expect(axios.post.mock.calls[0][1].commercial_quote.line_items).toEqual(expect.arrayContaining([
      expect.objectContaining({ module_key: 'hr', monthly: 0, setup: 0, included: false }),
    ]));
  });
});
