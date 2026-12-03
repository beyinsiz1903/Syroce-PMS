import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axios from 'axios';
import { createInstance } from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import CurrencyContext from '@/context/CurrencyContext';
import { formatCurrency } from '@/lib/currency';
import turkish from '@/locales/tr.json';
import RevenueMobile from '../RevenueMobile';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));

const i18n = createInstance();
const tenant = { id: 'revenue-user', tenant_id: 'revenue-test-hotel' };
const channel = {
  period: { start_date: '2026-11-02', end_date: '2026-12-02' },
  summary: {
    total_gross_revenue: 1285.42,
    total_net_revenue: 1156.88,
    total_commission: 128.54,
    effective_commission_pct: 10,
  },
  channels: [{
    channel: 'booking_com',
    bookings_count: 2,
    room_nights: 3,
    gross_revenue: 1285.42,
    net_revenue: 1156.88,
    commission: 128.54,
    commission_pct: 10,
    percentage: 100,
  }],
};
const responses = {
  '/revenue-mobile/adr': { adr: 570, comparison: { change_pct: 4 } },
  '/revenue-mobile/revpar': { revpar: 270, occupancy_pct: 60, occupied_room_nights: 12, available_room_nights: 20 },
  '/revenue-mobile/total-revenue': { total_revenue: 1285.42, revenue_by_category: { room: 1160, spa: 125.42 } },
  '/revenue-mobile/segment-distribution': {
    total_revenue: 500,
    segments: [{ segment: 'Kurumsal', bookings_count: 1, room_nights: 2, percentage: 100, revenue: 500, avg_booking_value: 500 }],
  },
  '/revenue-mobile/channel-distribution': channel,
  '/revenue-mobile/pickup-graph': {
    target_date: '2027-01-01',
    current_occupancy: 25,
    current_bookings: 5,
    total_rooms: 20,
    pickup_velocity: { last_7_days: 2, daily_average: 0.29 },
    pickup_data: [{ days_out: 14, date: '2026-12-18', occupancy_pct: 25, rooms_booked: 5 }],
    year_over_year: { change_pct: 0 },
  },
  '/revenue-mobile/forecast': {
    forecast_period: { start_date: '2026-12-02', end_date: '2027-01-01', days: 30 },
    summary: { total_forecast_revenue: 500, avg_occupancy_pct: 25, total_room_revenue: 500, total_bookings: 2 },
    daily_forecast: [{ date: '2026-12-03', day_of_week: 'Thursday', occupancy_pct: 25, estimated_total_revenue: 500 }],
  },
  '/revenue-mobile/cancellation-report': {
    summary: { cancellation_rate: 10, no_show_rate: 0, cancellations: 1, no_shows: 0, total_lost_revenue: 100, cancellation_fees_collected: 25, net_lost_revenue: 75 },
    by_channel: [{ channel: 'direct', rate: 10, cancellations: 1, no_shows: 0, lost_revenue: 100 }],
    cancellation_lead_time: { same_day: 1 },
  },
};

const currency = { format: (value, options) => formatCurrency(value, 'EUR', options) };

function openRevenue() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <I18nextProvider i18n={i18n}>
      <CurrencyContext.Provider value={currency}>
        <QueryClientProvider client={queryClient}>
          <MemoryRouter initialEntries={['/mobile', '/mobile/revenue']} initialIndex={1}>
            <Routes>
              <Route path="/mobile" element={<h1>Mobil Yönetim</h1>} />
              <Route path="/mobile/revenue" element={<RevenueMobile user={tenant} />} />
            </Routes>
          </MemoryRouter>
        </QueryClientProvider>
      </CurrencyContext.Provider>
    </I18nextProvider>,
  );
  return userEvent.setup();
}

beforeAll(async () => {
  await i18n.init({ lng: 'tr', resources: { tr: { translation: turkish } } });
});

beforeEach(() => {
  axios.get.mockReset();
  axios.get.mockImplementation((url) => Promise.resolve({ data: responses[url] }));
});

describe('mobile revenue workspace', () => {
  it('keeps all six reports, four ranges, refresh and back available', async () => {
    const user = openRevenue();
    expect(await screen.findByRole('heading', { name: 'Gelir Dağılımı' })).toBeInTheDocument();
    const range = within(screen.getByRole('group', { name: 'Tarih Aralığı' }));
    expect(range.getAllByRole('button')).toHaveLength(4);
    expect(range.getByRole('button', { name: 'Son 30 gün' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getAllByRole('tab')).toHaveLength(6);
    expect(axios.get).toHaveBeenCalledTimes(3);

    for (const [tab, content] of [
      ['Segment', 'Kurumsal'],
      ['Kanal', 'Booking.com'],
      ['Pickup', 'Rezervasyon Hızı'],
      ['Tahmin', 'İlk 14 Günün Tahmini'],
      ['İptal', 'İptal Zamanlaması'],
    ]) {
      await user.click(screen.getByRole('tab', { name: tab }));
      expect(await screen.findByRole('heading', { name: content })).toBeInTheDocument();
    }
    expect(axios.get).toHaveBeenCalledWith('/revenue-mobile/forecast', expect.objectContaining({ params: { days_ahead: 30 } }));
    expect(axios.get).toHaveBeenCalledWith('/revenue-mobile/pickup-graph', expect.objectContaining({ params: undefined }));
    await user.click(screen.getByRole('button', { name: 'Geri' }));
    expect(screen.getByRole('heading', { name: 'Mobil Yönetim' })).toBeInTheDocument();
  });

  it('keeps valid overview figures when ADR fails and retries only the failed report', async () => {
    let adrUnavailable = true;
    axios.get.mockImplementation((url) => url.endsWith('/adr') && adrUnavailable
      ? Promise.reject(new Error('ADR unavailable'))
      : Promise.resolve({ data: responses[url] }));
    const user = openRevenue();

    expect(await screen.findByRole('alert')).toHaveTextContent('ADR yüklenemedi.');
    expect(await screen.findByRole('heading', { name: 'Gelir Dağılımı' })).toBeInTheDocument();
    const panel = screen.getByRole('tabpanel', { name: 'Genel Bakış' });
    expect(within(panel).getByText('270,00 €')).toBeInTheDocument();
    expect(within(panel).getByText('1.285,42 €')).toBeInTheDocument();
    expect(within(panel).getByText('—')).toBeInTheDocument();
    expect(within(panel).queryByText('0,00 €')).not.toBeInTheDocument();

    adrUnavailable = false;
    const requestsBeforeRetry = axios.get.mock.calls.length;
    await user.click(screen.getByRole('button', { name: 'Tekrar dene' }));
    expect(await within(panel).findByText('570,00 €')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(axios.get.mock.calls.slice(requestsBeforeRetry).map(([url]) => url)).toEqual(['/revenue-mobile/adr']);
  });

  it('retries a failed channel report without showing fake zero totals', async () => {
    let fails = true;
    axios.get.mockImplementation((url) => url.endsWith('channel-distribution') && fails
      ? Promise.reject(new Error('report unavailable'))
      : Promise.resolve({ data: responses[url] }));
    const user = openRevenue();
    expect(await screen.findByRole('heading', { name: 'Gelir Dağılımı' })).toBeInTheDocument();

    await user.click(screen.getByRole('tab', { name: 'Kanal' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Kanal yüklenemedi.');
    expect(screen.queryByRole('heading', { name: 'Kanal Özeti' })).not.toBeInTheDocument();
    expect(screen.queryByText('0,00 €')).not.toBeInTheDocument();

    fails = false;
    await user.click(screen.getByRole('button', { name: 'Tekrar dene' }));
    const panel = await screen.findByRole('tabpanel', { name: 'Kanal' });
    expect(await within(panel).findByRole('heading', { name: 'Booking.com' })).toBeInTheDocument();
    expect(within(panel).getAllByText('1.285,42 €')).toHaveLength(2);
    expect(within(panel).getAllByText('10%')).toHaveLength(2);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('keeps gross visible when source rates are missing and labels the dependent values', async () => {
    const incomplete = {
      summary: { total_gross_revenue: 125, total_net_revenue: null, total_commission: null, missing_rate_count: 1 },
      channels: [{ channel: 'exely', gross_revenue: 125, commission: null, net_revenue: null, missing_rate_count: 1 }],
    };
    axios.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith('channel-distribution') ? incomplete : responses[url] }));
    const user = openRevenue();
    await user.click(screen.getByRole('tab', { name: 'Kanal' }));
    const panel = await screen.findByRole('tabpanel', { name: 'Kanal' });
    expect(await within(panel).findByText(/1 rezervasyonda geçerli komisyon oranı eksik/)).toBeInTheDocument();
    expect(within(panel).getAllByText('Doğrulanamadı')).toHaveLength(5);
    expect(within(panel).getAllByText('125,00 €')).toHaveLength(2);
    expect(within(panel).queryByText('0,00 €')).not.toBeInTheDocument();
  });

  it('refreshes the selected period and labels a successful empty result', async () => {
    axios.get.mockImplementation((url, { params } = {}) => {
      if (url.endsWith('channel-distribution')) {
        const dayCount = (new Date(params.end_date) - new Date(params.start_date)) / 86400000;
        if (dayCount === 7) {
          return Promise.resolve({ data: {
            period: params,
            summary: { total_gross_revenue: 0, total_net_revenue: 0, total_commission: 0, effective_commission_pct: 0 },
            channels: [],
          } });
        }
      }
      return Promise.resolve({ data: responses[url] });
    });
    const user = openRevenue();
    await user.click(screen.getByRole('tab', { name: 'Kanal' }));
    expect(await screen.findByRole('heading', { name: 'Booking.com' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Son 7 gün' }));
    expect(await screen.findByText('Seçili dönemde kayıt bulunamadı.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Son 7 gün' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('0%')).toBeInTheDocument();
    expect(screen.queryByText('%', { exact: true })).not.toBeInTheDocument();

    const callsBeforeRefresh = axios.get.mock.calls.length;
    await user.click(screen.getByRole('button', { name: 'Yenile' }));
    expect(axios.get.mock.calls).toHaveLength(callsBeforeRefresh + 1);
    expect(axios.get.mock.lastCall[0]).toBe('/revenue-mobile/channel-distribution');
    expect(axios.get.mock.lastCall[1].params).toEqual(axios.get.mock.calls[callsBeforeRefresh - 1][1].params);
  });
});
