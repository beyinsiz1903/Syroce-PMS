import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import ReportsTab from '../ReportsTab';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));
vi.mock('@/hooks/useBusinessDate', () => ({ useBusinessDate: () => '2026-09-15' }));
vi.mock('@/components/pms/ReservationReportsTab', () => ({ default: () => null }));

function mockApi({ failRevenue = false } = {}) {
  axios.get.mockImplementation((url) => {
    if (url.startsWith('/reports/occupancy?')) return Promise.resolve({ data: { occupancy_rate: 50, occupied_room_nights: 15, total_room_nights: 30, total_rooms: 2 } });
    if (url.startsWith('/reports/revenue?')) return failRevenue ? Promise.reject(new Error('unavailable')) : Promise.resolve({ data: { total_revenue_by_currency: { TRY: 1000.49, EUR: 25.75 }, revenue_by_type_currency: {} } });
    if (url.startsWith('/reports/market-segment?')) return Promise.resolve({ data: { total_bookings: 2, market_segments: {
      direct: { bookings: 1, nights: 1, revenue: 1000.49, adr: 1000.49, revenue_by_currency: { TRY: 1000.49 }, adr_by_currency: { TRY: 1000.49 } },
      ota: { bookings: 1, nights: 1, revenue: 25.75, adr: 25.75, revenue_by_currency: { EUR: 25.75 }, adr_by_currency: { EUR: 25.75 } },
    }, rate_types: {} } });
    if (url.startsWith('/reports/forecast?')) return Promise.resolve({ data: [] });
    return Promise.resolve({ data: null });
  });
}

describe('ReportsTab reporting contracts', () => {
  beforeEach(() => vi.clearAllMocks());

  it('uses the PMS business month to date, not the browser month or future capacity', async () => {
    mockApi();
    render(<ReportsTab />);
    await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/reports/occupancy?start_date=2026-09-01&end_date=2026-09-15'));
    expect(axios.get).toHaveBeenCalledWith('/reports/revenue?start_date=2026-09-01&end_date=2026-09-15');
    expect(await screen.findByText(/Gerçekleşen dönem: 2026-09-01 – 2026-09-15/)).toBeInTheDocument();
    expect(screen.getByTestId('reports-revenue')).toHaveClass('text-sm');
    expect(screen.getByTestId('reports-revenue')).toHaveTextContent(/EUR.*25,75.*TRY.*1.000,49/);
    expect(screen.getByTestId('reports-revenue')).not.toHaveClass('text-2xl');
  });

  it('does not claim the daily summary failed while it is still loading', async () => {
    mockApi();
    const get = axios.get.getMockImplementation();
    let release;
    const flash = new Promise(resolve => { release = resolve; });
    axios.get.mockImplementation(url => url.startsWith('/reports/daily-flash') ? flash : get(url));
    render(<ReportsTab />);
    // Every report section is mounted in this test, so each one says it is loading.
    expect(screen.getAllByText('Yükleniyor…').length).toBeGreaterThan(0);
    expect(screen.queryByText(/gunluk_ozet_yuklenemedi|Günlük özet yüklenemedi/i)).not.toBeInTheDocument();
    release({ data: { movements: { arrivals: 1, departures: 0, stayovers: 0 }, occupancy: {}, revenue: null } });
    expect(await screen.findByText('Dünden devam eden')).toBeInTheDocument();
    expect(screen.queryAllByText('Yükleniyor…')).toHaveLength(0);
  });

  it('explains the property currency and incomplete posted-room KPIs', async () => {
    mockApi();
    const get = axios.get.getMockImplementation();
    axios.get.mockImplementation(url => url.startsWith('/reports/revenue?') ? Promise.resolve({ data: {
      reporting_currency: 'TRY', posting_pending: true, total_revenue_by_currency: { TRY: 1250 },
      adr_by_currency: { TRY: null }, rev_par_by_currency: { TRY: null }, currency_policy: { missing_rate_count: 1 },
    } }) : get(url));
    render(<ReportsTab />);
    expect(await screen.findByText(/Rapor para birimi: TRY/)).toHaveTextContent('vergi hariç');
    expect(screen.getByText(/oda ücretleri henüz tam işlenmedi/)).toBeInTheDocument();
    expect(screen.getByText(/Tarihî kur kanıtı eksik/)).toBeInTheDocument();
    expect(screen.getByTestId('reports-adr')).toHaveTextContent('Doğrulanamadı');
  });

  it('renders each market currency and does not compare them in one pie', async () => {
    mockApi();
    render(<ReportsTab />);
    await screen.findByText(/Gerçekleşen dönem:/);
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Pazar Segmenti' }), { button: 0, ctrlKey: false });
    expect(await screen.findByText(/Farklı para birimlerinin gelir payları karşılaştırılamaz/)).toBeInTheDocument();
    expect(screen.getAllByText(/1\.000,49/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/25,75/).length).toBeGreaterThan(0);
    expect(screen.queryByText('Segment Gelir Grafigi')).not.toBeInTheDocument();
  });

  it('shows endpoint failures rather than a fake zero or permanent loading result', async () => {
    mockApi({ failRevenue: true });
    render(<ReportsTab />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Gelir');
    expect(screen.getAllByText('Alınamadı')).toHaveLength(3);
    expect(screen.getByRole('alert')).toHaveTextContent('Boş veya sıfır sonuç olarak değerlendirmeyin');
  });

  it('warns about omitted market values and never turns unknown EUR money into TRY zero', async () => {
    mockApi();
    const get = axios.get.getMockImplementation();
    axios.get.mockImplementation(url => url.startsWith('/reports/market-segment?') ? Promise.resolve({ data: {
      total_bookings: 1, currency: 'EUR', invalid_amounts: 1, excluded_invalid_stays: 0,
      market_segments: { corporate: { bookings: 1, nights: 2, revenue_by_currency: {}, adr_by_currency: {}, invalid_amounts: 1 } }, rate_types: {},
    } }) : get(url));
    render(<ReportsTab />);
    await screen.findByText(/Gerçekleşen dönem:/);
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Pazar Segmenti' }), { button: 0, ctrlKey: false });
    expect(screen.getByRole('alert')).toHaveTextContent('1 tutar hesaplanamadı');
    expect(screen.getByText(/her dövizin bedelinin aynı dövizdeki ücretli gecelere/)).toBeInTheDocument();
    const row = screen.getByText('Kurumsal').closest('tr');
    expect(within(row).getAllByText('—')).toHaveLength(2);
    expect(row).not.toHaveTextContent('₺');
  });
});
