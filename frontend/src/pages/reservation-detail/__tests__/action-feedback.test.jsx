import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key, fallback) => fallback || key }),
}));

vi.mock('sonner', () => ({
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

vi.mock('@/lib/dialogs', () => ({ confirmDialog: vi.fn() }));

vi.mock('react-router-dom', () => ({
  useNavigate: () => vi.fn(),
}));

const { axiosGet, axiosPost, axiosMock } = vi.hoisted(() => {
  const get = vi.fn();
  const post = vi.fn();
  return {
    axiosGet: get,
    axiosPost: post,
    axiosMock: Object.assign(vi.fn(), {
      get,
      post,
      put: vi.fn(),
      delete: vi.fn(),
      defaults: { headers: { common: {} } },
      interceptors: {
        request: { use: vi.fn() },
        response: { use: vi.fn() },
      },
    }),
  };
});
vi.mock('axios', () => ({ default: axiosMock }));

import { FoliosTab } from '@/pages/reservation-detail/FoliosTab';
import { CancelTab } from '@/pages/reservation-detail/OperationTabs';
import { confirmDialog } from '@/lib/dialogs';
import { OnlinePaymentTab } from '@/pages/reservation-detail/OnlinePaymentTab';
import { DailyRatesTab, ExtraChargesTab, completeDailyRatesForStay, distributeTotalAcrossEditableRates, filterDailyRatesForStay } from '@/pages/reservation-detail/PricingTabs';

beforeEach(() => {
  axiosGet.mockReset();
  axiosPost.mockReset();
  axiosMock.put.mockReset();
  toast.error.mockReset();
  toast.success.mockReset();
});

afterEach(() => cleanup());

describe('reservation detail action feedback', () => {
  it('keeps the selected cari currency and the same request after an uncertain response', async () => {
    sessionStorage.clear();
    axiosGet.mockImplementation(async path => ({ data: path === '/pms/cari-accounts' ? { accounts: [
      { id: 'eur-company', name: 'EUR hesabı', currency: 'EUR', balance: 100, account_source: 'cari_accounts' },
      { id: 'city-company', name: 'Şehir hesabı', currency: 'TRY', balance: 500, account_source: 'city_ledger_accounts' },
    ] } : [] }));
    axiosPost.mockRejectedValueOnce(new Error('Bağlantı kesildi')).mockResolvedValueOnce({ data: { success: true } });
    render(<FoliosTab booking={{ id: 'try-stay', tenant_id: 'hotel', currency: 'TRY' }}
      folios={[]} charges={[]} payments={[]} extra_charges={[]} summary={{ reservation_total_due: 800 }} />);
    fireEvent.click(screen.getByTestId('btn-mahsuplastir'));
    const panel = within(screen.getByTestId('reconcile-form'));
    await panel.findByRole('option', { name: 'EUR hesabı (EUR)' });
    expect(panel.queryByRole('option', { name: /Şehir hesabı/ })).toBeNull();
    expect(panel.getByLabelText('Tutar').value).toBe('');
    fireEvent.change(panel.getByLabelText('Cari hesap'), { target: { value: 'eur-company' } });
    fireEvent.change(panel.getByLabelText('Tutar (EUR)'), { target: { value: '25,10' } });
    const save = panel.getByRole('button', { name: /kaydet/i });
    fireEvent.click(save);
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Cari mahsup kaydedildi'));
    expect(axiosPost).toHaveBeenCalledTimes(2);
    expect(axiosPost.mock.calls[0]).toEqual(axiosPost.mock.calls[1]);
    expect(axiosPost.mock.calls[0]).toEqual(['/pms/cari-accounts/eur-company/reconcile',
      expect.objectContaining({ amount: 25.1, currency: 'EUR', request_id: expect.any(String) })]);
  });

  it('requires a TRY cashier snapshot for a native foreign-currency folio payment', async () => {
    axiosGet.mockResolvedValue({ data: [] });
    axiosPost.mockResolvedValue({ data: { success: true } });
    render(<FoliosTab booking={{ id: 'usd-stay', currency: 'USD' }}
      folios={[{ id: 'usd-folio', status: 'open', folio_number: 'F-1', balance: 100, folio_type: 'guest' }]}
      charges={[]} payments={[]} extra_charges={[]} summary={{ balance: 100, reservation_total_due: 100 }} onRefresh={vi.fn()} />);
    fireEvent.click(screen.getByTestId('btn-odeme-al'));
    const panel = screen.getByTestId('payment-form');
    fireEvent.click(within(panel).getByRole('button', { name: /kaydet/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Alınan dövizin TL kasa kurunu girin; 1:1 kur varsayılmaz.'));
    expect(axiosPost).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('TL kasa kuru (1 USD = kaç TL)'), { target: { value: '50' } });
    fireEvent.click(within(panel).getByRole('button', { name: /kaydet/i }));
    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith('/pms/reservations/usd-stay/record-payment', expect.objectContaining({
      amount: 100, currency: 'USD', received_currency: 'USD', received_amount: 100, exchange_rate: 1, received_to_try_rate: 50,
    })));
  });

  it('reuses a service-split intent on retry and lists only compatible open targets', async () => {
    axiosPost.mockRejectedValueOnce({ response: { data: { detail: 'Bağlantı kesildi' } } })
      .mockResolvedValueOnce({ data: { success: true } });
    render(<ExtraChargesTab
      extra_charges={[{ id: 'meal', description: 'Akşam yemeği', amount: 120, total: 120 }]}
      charges={[]}
      booking={{ id: 'source', currency: 'TRY' }}
      allBookings={[
        { id: 'target', guest_name: 'Ahmet', currency: 'TRY', status: 'checked_in' },
        { id: 'closed', guest_name: 'Kapalı', currency: 'TRY', status: 'checked_out' },
        { id: 'foreign', guest_name: 'Döviz', currency: 'EUR', status: 'checked_in' },
        { id: 'comp', guest_name: 'İkram', currency: 'TRY', status: 'checked_in', is_complimentary: true, complimentary_scope: 'full' },
      ]}
    />);
    fireEvent.click(screen.getByRole('button', { name: 'Akşam yemeği masrafını böl' }));
    const select = screen.getByRole('combobox');
    expect(within(select).getAllByRole('option')).toHaveLength(2);
    fireEvent.change(select, { target: { value: 'target' } });
    fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '48' } });
    fireEvent.change(screen.getByLabelText('Aktarım gerekçesi'), { target: { value: 'Ortak akşam yemeği' } });
    const submit = screen.getByRole('button', { name: 'cm.pages_reservationdetail_PricingTabs.bol' });
    fireEvent.click(submit);
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    const first = axiosPost.mock.calls[0][1];
    expect(first).toMatchObject({ charge_id: 'meal', target_booking_id: 'target', split_amount: 48, reason: 'Ortak akşam yemeği' });
    expect(first.request_id).toMatch(/^[a-f0-9-]{36}$/);
    fireEvent.click(submit);
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Masraf bölündü'));
    expect(axiosPost.mock.calls[1][1].request_id).toBe(first.request_id);
  });

  it('excludes the checkout date from the chargeable nightly-rate plan', () => {
    const rates = filterDailyRatesForStay(
      [
        { date: '2026-09-21', rate: 2500 },
        { date: '2026-09-24', rate: 2500 },
        { date: '2026-09-25', rate: 2500 },
      ],
      { check_in: '2026-09-21', check_out: '2026-09-25' },
    );

    expect(rates.map(rate => rate.date)).toEqual(['2026-09-21', '2026-09-24']);
  });

  it('completes a partially imported daily-rate plan through the night before checkout', () => {
    const rates = completeDailyRatesForStay(
      [
        { date: '2026-09-28', rate: 2500 },
        { date: '2026-09-29', rate: 2500 },
        { date: '2026-09-30', rate: 2500 },
        { date: '2026-10-01', rate: 2500 },
      ],
      { check_in: '2026-09-28', check_out: '2026-10-03', total_amount: 17500 },
    );

    expect(rates.map(rate => rate.date)).toEqual([
      '2026-09-28',
      '2026-09-29',
      '2026-09-30',
      '2026-10-01',
      '2026-10-02',
    ]);
    expect(rates.at(-1)).toMatchObject({ rate: '7500.00', generated_reason: 'missing_daily_rate' });
    expect(rates.reduce((sum, rate) => sum + Number(rate.rate), 0)).toBe(17500);
  });

  it('shows and saves the missing night completed from the reservation total', async () => {
    axiosMock.put.mockResolvedValue({ data: { success: true } });
    render(
      <DailyRatesTab
        dailyRates={[
          { date: '2026-09-28', rate: 2500 },
          { date: '2026-09-29', rate: 2500 },
          { date: '2026-09-30', rate: 2500 },
          { date: '2026-10-01', rate: 2500 },
        ]}
        booking={{ id: 'booking-a', check_in: '2026-09-28', check_out: '2026-10-03', total_amount: 17500 }}
      />,
    );

    expect(screen.getByText('02 Eki 2026 Cum')).toBeInTheDocument();
    expect(screen.getByTestId('completed-daily-rates-notice')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Düzenle' }));
    fireEvent.click(screen.getByRole('button', { name: 'Kaydet' }));

    await waitFor(() => expect(axiosMock.put).toHaveBeenCalledWith(
      '/pms/reservations/booking-a/daily-rates',
      { rates: expect.arrayContaining([expect.objectContaining({ date: '2026-10-02', rate: 7500 })]) },
    ));
  });

  it('excludes the source and foreign currency from agency targets', async () => {
    axiosGet.mockResolvedValue({
      data: { accounts: [{ id: 'agency-a', name: 'Test Acente', account_type: 'agency', currency: 'TRY' },
        { id: 'foreign', name: 'Döviz acentesi', account_type: 'agency', currency: 'USD' }] },
    });
    render(
      <FoliosTab
        folios={[]}
        charges={[]}
        payments={[]}
        extra_charges={[]}
        summary={{}}
        booking={{ id: 'booking-a' }}
        onRefresh={vi.fn()}
        onSwitchTab={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId('btn-acenteye-aktar'));
    const panel = await screen.findByTestId('cari-agency-transfer-form');
    await waitFor(() => expect(within(panel).getAllByRole('combobox')).toHaveLength(2));
    const [source, target] = within(panel).getAllByRole('combobox');
    fireEvent.change(source, { target: { value: 'agency-a' } });
    expect(within(target).queryByRole('option', { name: /Test Acente/ })).not.toBeInTheDocument();
    expect(within(target).queryByRole('option', { name: /Döviz acentesi/ })).not.toBeInTheDocument();
    fireEvent.change(within(panel).getAllByRole('textbox')[0], { target: { value: '10' } });
    fireEvent.click(within(panel).getByRole('button', { name: /kaydet/i }));

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('Kaynak ve hedef cari hesap seçiniz');
    });
    expect(axiosPost).not.toHaveBeenCalled();
  });

  it('sends a durable agency transfer ID and uses the source account currency', async () => {
    axiosGet.mockResolvedValue({ data: { accounts: [
      { id: 'company-usd', name: 'Şirket USD', account_type: 'company', currency: 'USD' },
      { id: 'agency-usd', name: 'Acente USD', account_type: 'agency', currency: 'USD' },
      { id: 'agency-try', name: 'Acente TRY', account_type: 'agency', currency: 'TRY' },
    ] } });
    render(<FoliosTab folios={[]} charges={[]} payments={[]} extra_charges={[]} summary={{}}
      booking={{ id: 'booking-a', tenant_id: 't', currency: 'TRY' }} onRefresh={vi.fn()} onSwitchTab={vi.fn()} />);
    fireEvent.click(screen.getByTestId('btn-acenteye-aktar'));
    const panel = await screen.findByTestId('cari-agency-transfer-form');
    const [source, target] = within(panel).getAllByRole('combobox');
    await waitFor(() => expect(within(source).getByRole('option', { name: /Şirket USD/ })).toBeInTheDocument());
    fireEvent.change(source, { target: { value: 'company-usd' } });
    expect(within(target).queryByRole('option', { name: /Acente TRY/ })).not.toBeInTheDocument();
    fireEvent.change(target, { target: { value: 'agency-usd' } });
    fireEvent.change(within(panel).getByLabelText('Tutar (USD)'), { target: { value: '25' } });
    fireEvent.click(within(panel).getByRole('button', { name: /kaydet/i }));
    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith('/pms/cari-accounts/company-usd/transfer-to-agency', {
      amount: 25, cari_account_id: 'agency-usd', description: 'Acenteye aktarım',
      request_id: expect.stringMatching(/^[0-9a-f-]{36}$/),
    }));
  });

  it('shows an explicitly zeroed split charge and exposes a named split action', () => {
    render(
      <ExtraChargesTab
        extra_charges={[{ id: 'charge-a', description: 'Test Masrafı', total: 0, amount: 25 }]}
        charges={[]}
        booking={{ id: 'booking-a' }}
        allBookings={[]}
      />,
    );

    expect(screen.getByText('0 TL')).toBeInTheDocument();
    expect(screen.queryByText('25 TL')).toBeNull();
    expect(screen.getByRole('button', { name: 'Test Masrafı masrafını böl' })).toBeInTheDocument();
  });

  it('saves a zero-value extra charge as a complimentary item', async () => {
    axiosPost.mockResolvedValue({ data: { success: true } });
    render(
      <ExtraChargesTab
        extra_charges={[]}
        charges={[]}
        booking={{ id: 'booking-a' }}
        allBookings={[]}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: /ekle/i }));
    fireEvent.change(screen.getByPlaceholderText('Örnek: Minibar'), { target: { value: 'Kola' } });
    fireEvent.change(screen.getByLabelText('KDV oranı (%)'), { target: { value: '20' } });
    const inputs = screen.getAllByRole('textbox');
    fireEvent.change(inputs[1], { target: { value: '0' } });
    fireEvent.click(screen.getByRole('button', { name: '0 TL Ekle' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Hizmet tarihini girin');
    expect(axiosPost).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('Hizmet tarihi'), { target: { value: '2026-10-24' } });
    fireEvent.change(screen.getByLabelText('Hizmet saati'), { target: { value: '19:30' } });
    fireEvent.click(screen.getByRole('button', { name: '0 TL Ekle' }));

    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith(
      '/pms/reservations/booking-a/add-extra-charge',
      expect.objectContaining({ description: 'Kola', amount: 0, quantity: 1, service_date: '2026-10-24', service_time: '19:30' }),
    ));
    expect(toast.success).toHaveBeenCalledWith('Komp / ikram kaydı eklendi');
  });

  it.each([
    ['the open hotel day during the stay', '2026-12-28', '2026-12-27', '2026-12-28'],
    ['the arrival day before the stay starts', '2026-12-28', '2027-01-05', '2027-01-05'],
  ])('offers %s as the service date', async (_label, businessDate, checkIn, expected) => {
    axiosPost.mockResolvedValue({ data: { success: true } });
    render(<ExtraChargesTab extra_charges={[]} charges={[]} allBookings={[]} businessDate={businessDate}
      booking={{ id: 'booking-day', currency: 'TRY', check_in: checkIn }} />);
    fireEvent.click(screen.getByRole('button', { name: /ekle/i }));
    expect(screen.getByLabelText('Hizmet tarihi')).toHaveValue(expected);
    fireEvent.change(screen.getByPlaceholderText('Örnek: Minibar'), { target: { value: 'Kola' } });
    fireEvent.change(screen.getByLabelText('KDV oranı (%)'), { target: { value: '20' } });
    fireEvent.change(screen.getAllByRole('textbox')[1], { target: { value: '0' } });
    fireEvent.click(screen.getByRole('button', { name: '0 TL Ekle' }));
    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith(
      '/pms/reservations/booking-day/add-extra-charge',
      expect.objectContaining({ service_date: expected }),
    ));
  });

  it('requires an explicit service time for a new spa charge', async () => {
    axiosPost.mockResolvedValue({ data: { success: true } });
    render(<ExtraChargesTab extra_charges={[]} charges={[]} booking={{ id: 'spa-booking', currency: 'USD' }} allBookings={[]} />);
    fireEvent.click(screen.getByRole('button', { name: /ekle/i }));
    fireEvent.change(screen.getByPlaceholderText('Örnek: Minibar'), { target: { value: 'Masaj' } });
    fireEvent.change(screen.getByLabelText('KDV oranı (%)'), { target: { value: '20' } });
    fireEvent.change(screen.getByLabelText('Kategori'), { target: { value: 'spa' } });
    fireEvent.change(screen.getByLabelText('Birim tutar (USD)'), { target: { value: '30' } });
    fireEvent.change(screen.getByLabelText('Hizmet tarihi'), { target: { value: '2026-10-24' } });
    fireEvent.click(screen.getByRole('button', { name: '30 USD Ekle' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Spa hizmetlerinde saat de gereklidir');
    expect(axiosPost).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('Hizmet saati'), { target: { value: '14:30' } });
    fireEvent.click(screen.getByRole('button', { name: '30 USD Ekle' }));
    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith('/pms/reservations/spa-booking/add-extra-charge', expect.objectContaining({ category: 'spa', service_date: '2026-10-24', service_time: '14:30', amount: 30 })));
  });

  it('shows the quantity-adjusted total before adding an extra charge', async () => {
    axiosPost.mockResolvedValue({ data: { success: true } });
    render(
      <ExtraChargesTab
        extra_charges={[]}
        charges={[]}
        booking={{ id: 'booking-a', currency: 'TRY' }}
        allBookings={[]}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: /ekle/i }));
    fireEvent.change(screen.getByPlaceholderText('Örnek: Minibar'), { target: { value: 'Kahve' } });
    fireEvent.change(screen.getByLabelText('KDV oranı (%)'), { target: { value: '20' } });
    const inputs = screen.getAllByRole('textbox');
    fireEvent.change(inputs[1], { target: { value: '15' } });
    fireEvent.change(inputs[2], { target: { value: '3' } });

    expect(screen.getByTestId('extra-charge-total-preview')).toHaveTextContent('15 TL × 3 = 45 TL');
    fireEvent.change(screen.getByLabelText('Hizmet tarihi'), { target: { value: '2026-10-24' } });
    fireEvent.click(screen.getByRole('button', { name: '45 TL Ekle' }));

    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith(
      '/pms/reservations/booking-a/add-extra-charge',
      expect.objectContaining({ amount: 15, quantity: 3 }),
    ));
  });

  it('shows the reservation currency and can void a mistaken extra charge', async () => {
    axiosPost.mockResolvedValue({ data: { success: true } });
    vi.spyOn(window, 'prompt').mockReturnValue('Yanlış para birimi');
    render(
      <ExtraChargesTab
        extra_charges={[{ id: 'extra-eur', description: 'Türk kahvesi', total: 390, currency: 'EUR' }]}
        charges={[]}
        booking={{ id: 'booking-a', currency: 'EUR' }}
        allBookings={[]}
      />,
    );

    expect(screen.getByText('390 EUR')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Türk kahvesi kaydını iptal et' }));

    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith(
      '/pms/reservations/booking-a/extra-charges/extra-eur/void',
      { reason: 'Yanlış para birimi' },
    ));
    expect(toast.success).toHaveBeenCalledWith('Ek ücret iptal edildi');
  });

  it('lets a EUR reservation receive a TL extra with current-rate conversion', async () => {
    axiosGet.mockResolvedValue({ data: { rates: { TRY: 1, EUR: 50, USD: 40 } } });
    axiosPost.mockResolvedValue({ data: { success: true } });
    render(
      <ExtraChargesTab
        extra_charges={[]}
        charges={[]}
        booking={{ id: 'booking-a', currency: 'EUR' }}
        allBookings={[]}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: /ekle/i }));
    const selects = screen.getAllByRole('combobox');
    fireEvent.change(selects[1], { target: { value: 'TRY' } });
    await waitFor(() => expect(axiosGet).toHaveBeenCalledWith('/exchange-rates', { timeout: 10000 }));
    fireEvent.change(screen.getByPlaceholderText('Örnek: Minibar'), { target: { value: 'Türk kahvesi' } });
    fireEvent.change(screen.getByLabelText('KDV oranı (%)'), { target: { value: '20' } });
    fireEvent.change(screen.getAllByRole('textbox')[1], { target: { value: '390' } });
    expect(await screen.findByText(/7,8 EUR olarak folyoya yansır/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Hizmet tarihi'), { target: { value: '2026-10-24' } });
    fireEvent.click(screen.getByRole('button', { name: '390 TL (7,8 EUR) Ekle' }));

    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith(
      '/pms/reservations/booking-a/add-extra-charge',
      expect.objectContaining({
        amount: 390,
        input_currency: 'TRY',
        exchange_rate: 0.02,
      }),
    ));
  });

  it('shows negative extra-charge validation inside the form', async () => {
    render(
      <ExtraChargesTab
        extra_charges={[]}
        charges={[]}
        booking={{ id: 'booking-a' }}
        allBookings={[]}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: /ekle/i }));
    fireEvent.change(screen.getByPlaceholderText('Örnek: Minibar'), { target: { value: 'Hatalı kalem' } });
    fireEvent.change(screen.getAllByRole('textbox')[1], { target: { value: '-1' } });
    fireEvent.click(screen.getByRole('button', { name: /TL Ekle/ }));

    expect(await screen.findByRole('alert')).toHaveTextContent('sıfır veya üzeri tutar');
    expect(axiosPost).not.toHaveBeenCalled();
  });

  it('blocks a zero daily rate before the API call', async () => {
    render(
      <DailyRatesTab
        dailyRates={[{ id: 'rate-a', date: '2026-08-17', rate: 10 }]}
        booking={{ id: 'booking-a' }}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Düzenle' }));
    fireEvent.change(screen.getByLabelText(/gece fiyatı/), { target: { value: '0' } });
    fireEvent.click(screen.getByRole('button', { name: 'Kaydet' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Günlük fiyat sıfırdan büyük olmalıdır'));
    expect(axiosMock.put).not.toHaveBeenCalled();
  });

  it('requires a reason before marking a reservation complimentary', async () => {
    render(
      <DailyRatesTab
        dailyRates={[{ id: 'rate-a', date: '2026-08-18', rate: 10 }]}
        booking={{ id: 'booking-a' }}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Comp Ver' }));
    fireEvent.click(screen.getByRole('button', { name: 'Comp Olarak Kaydet' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Comp gerekçesi en az 3 karakter olmalı'));
    expect(axiosPost).not.toHaveBeenCalled();
  });

  it('marks the entire stay complimentary with an audit reason', async () => {
    axiosPost.mockResolvedValue({ data: { success: true, adjustment_amount: 0 } });
    const onRefresh = vi.fn();
    render(
      <DailyRatesTab
        dailyRates={[{ id: 'rate-a', date: '2026-08-18', rate: 10 }]}
        booking={{ id: 'booking-a' }}
        onRefresh={onRefresh}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Comp Ver' }));
    fireEvent.change(screen.getByPlaceholderText('Comp gerekçesi (zorunlu)'), { target: { value: 'Misafir memnuniyeti' } });
    fireEvent.click(screen.getByRole('button', { name: 'Comp Olarak Kaydet' }));

    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith(
      '/pms/reservations/booking-a/apply-complimentary-plan',
      { reason: 'Misafir memnuniyeti', mode: 'entire_stay' },
    ));
    expect(onRefresh).toHaveBeenCalled();
  });

  it('can make only open nights complimentary', async () => {
    axiosPost.mockResolvedValue({ data: { success: true, adjustment_amount: 0 } });
    render(
      <DailyRatesTab
        dailyRates={[{ id: 'rate-a', date: '2026-08-18', rate: 10 }]}
        booking={{ id: 'booking-a' }}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Comp Ver' }));
    fireEvent.change(screen.getByLabelText('Comp işlemi'), { target: { value: 'open_nights' } });
    fireEvent.change(screen.getByPlaceholderText('Comp gerekçesi (zorunlu)'), { target: { value: 'VIP ağırlama' } });
    fireEvent.click(screen.getByRole('button', { name: 'Comp Olarak Kaydet' }));

    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith(
      '/pms/reservations/booking-a/apply-complimentary-plan',
      { reason: 'VIP ağırlama', mode: 'open_nights' },
    ));
  });

  it('can create a financial correction for closed nights', async () => {
    axiosPost.mockResolvedValue({ data: { success: true, adjustment_amount: 4800 } });
    render(
      <DailyRatesTab
        dailyRates={[
          { id: 'closed-rate', date: '2026-08-17', rate: 4800 },
          { id: 'open-rate', date: '2026-08-18', rate: 4800 },
        ]}
        booking={{ id: 'booking-a', currency: 'TRY' }}
        businessDate="2026-08-18"
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Comp Ver' }));
    fireEvent.change(screen.getByLabelText('Comp işlemi'), { target: { value: 'closed_nights_adjustment' } });
    fireEvent.change(screen.getByPlaceholderText('Comp gerekçesi (zorunlu)'), { target: { value: 'Hizmet telafisi' } });
    fireEvent.click(screen.getByRole('button', { name: 'Comp Olarak Kaydet' }));

    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith(
      '/pms/reservations/booking-a/apply-complimentary-plan',
      { reason: 'Hizmet telafisi', mode: 'closed_nights_adjustment' },
    ));
    expect(toast.success).toHaveBeenCalledWith('Kapanmış geceler için 4.800 TL finansal düzeltme oluşturuldu');
  });

  it('offers a guarded repair when a comp stay has a positive reservation total', async () => {
    axiosPost.mockResolvedValue({ data: { success: true, repaired: true } });
    const onRefresh = vi.fn();
    render(
      <DailyRatesTab
        dailyRates={[{ date: '2026-08-18', rate: 0 }]}
        booking={{ id: 'booking-a', is_complimentary: true, total_amount: 2000 }}
        onRefresh={onRefresh}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Comp konaklama tutarını düzelt' }));

    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith(
      '/pms/reservations/booking-a/reconcile-complimentary-total',
    ));
    expect(onRefresh).toHaveBeenCalled();
  });

  it('locks daily rates before the current PMS business date', () => {
    render(
      <DailyRatesTab
        dailyRates={[
          { id: 'rate-closed', date: '2026-08-17', rate: 400 },
          { id: 'rate-open', date: '2026-08-18', rate: 500 },
        ]}
        booking={{ id: 'booking-a' }}
        businessDate="2026-08-18"
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Düzenle' }));

    expect(screen.getAllByLabelText(/gece fiyatı/)).toHaveLength(1);
    expect(screen.getByText('Gün sonu kapalı')).toBeInTheDocument();
  });

  it('normalizes a Turkish decimal comma before saving daily rates', async () => {
    render(
      <DailyRatesTab
        dailyRates={[{ id: 'rate-a', date: '2026-08-18', rate: 10 }]}
        booking={{ id: 'booking-a' }}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Düzenle' }));
    fireEvent.change(screen.getByLabelText(/gece fiyatı/), { target: { value: '1250,50' } });
    fireEvent.click(screen.getByRole('button', { name: 'Kaydet' }));

    await waitFor(() => expect(axiosMock.put).toHaveBeenCalledWith(
      '/pms/reservations/booking-a/daily-rates',
      { rates: [{ id: 'rate-a', date: '2026-08-18', rate: 1250.5 }] },
    ));
  });

  it('distributes an edited accommodation total exactly across open nights', async () => {
    axiosMock.put.mockResolvedValue({ data: { success: true } });
    render(
      <DailyRatesTab
        dailyRates={[
          { id: 'rate-a', date: '2026-11-06', rate: 5500 },
          { id: 'rate-b', date: '2026-11-07', rate: 5500 },
        ]}
        booking={{ id: 'booking-a', currency: 'TRY' }}
        summary={{ total_payments: 2000 }}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Düzenle' }));
    fireEvent.change(screen.getByLabelText('Toplam konaklama fiyatı'), { target: { value: '12000' } });

    expect(screen.getAllByLabelText(/gece fiyatı/).map(input => input.value)).toEqual(['6000.00', '6000.00']);
    expect(within(screen.getByTestId('rate-change-summary')).getByText('2.000 TL')).toBeInTheDocument();
    expect(within(screen.getByTestId('rate-change-summary')).getByText('10.000 TL')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Kaydet' }));
    await waitFor(() => expect(axiosMock.put).toHaveBeenCalledWith(
      '/pms/reservations/booking-a/daily-rates',
      { rates: [
        { id: 'rate-a', date: '2026-11-06', rate: 6000 },
        { id: 'rate-b', date: '2026-11-07', rate: 6000 },
      ] },
    ));
  });

  it('keeps closed nights fixed and distributes cents without losing value', () => {
    const distributed = distributeTotalAcrossEditableRates(
      [
        { date: '2026-08-17', rate: 400 },
        { date: '2026-08-18', rate: 500 },
        { date: '2026-08-19', rate: 500 },
        { date: '2026-08-20', rate: 500 },
      ],
      '1400.01',
      rate => rate.date === '2026-08-17',
    );

    expect(distributed[0].rate).toBe(400);
    expect(distributed.slice(1).map(rate => rate.rate)).toEqual(['333.34', '333.34', '333.33']);
    expect(distributed.reduce((sum, rate) => sum + Number(rate.rate), 0)).toBeCloseTo(1400.01, 2);
  });

  it('exposes the virtual-card delete icon as a named action', async () => {
    axiosGet.mockResolvedValue({
      data: {
        has_vcc: true,
        vcc: {
          card_type: 'virtual',
          card_mask: '**** **** **** 0000',
          source: 'Test',
          view_count: 0,
          max_views: 3,
          locked: false,
        },
      },
    });

    render(<OnlinePaymentTab booking={{ id: 'booking-a' }} />);

    expect(await screen.findByRole('button', { name: 'Sanal kartı sil' })).toBeInTheDocument();
  });
});


it('keeps a manually entered VAT-included extra at150 while passing the explicit rate', async () => {
  axiosPost.mockResolvedValue({ data: { success: true } });
  render(<ExtraChargesTab extra_charges={[]} charges={[]} booking={{ id: 'vat-stay', currency: 'TRY' }} allBookings={[]} />);
  fireEvent.click(screen.getByRole('button', { name: /ekle/i }));
  fireEvent.change(screen.getByPlaceholderText('Örnek: Minibar'), { target: { value: 'Minibar' } });
  fireEvent.change(screen.getAllByRole('textbox')[1], { target: { value: '150' } });
  fireEvent.change(screen.getByLabelText('KDV oranı (%)'), { target: { value: '20' } });
  fireEvent.change(screen.getByLabelText('Hizmet tarihi'), { target: { value: '2026-11-12' } });
  expect(screen.getByText(/KDV ayrıca eklenmez/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '150 TL Ekle' }));
  await waitFor(() => expect(axiosPost).toHaveBeenCalledWith('/pms/reservations/vat-stay/add-extra-charge', expect.objectContaining({ amount: 150, quantity: 1, vat_rate: 20 })));
});

it('does not submit an invalid manual VAT percentage', async () => {
  render(<ExtraChargesTab extra_charges={[]} charges={[]} booking={{ id: 'vat-stay', currency: 'TRY' }} allBookings={[]} />);
  fireEvent.click(screen.getByRole('button', { name: /ekle/i }));
  fireEvent.change(screen.getByPlaceholderText('Örnek: Minibar'), { target: { value: 'Minibar' } });
  fireEvent.change(screen.getAllByRole('textbox')[1], { target: { value: '150' } });
  fireEvent.change(screen.getByLabelText('KDV oranı (%)'), { target: { value: '101' } });
  fireEvent.click(screen.getByRole('button', { name: '150 TL Ekle' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('KDV oranını girin (0–100)');
  expect(axiosPost).not.toHaveBeenCalled();
});


it('blocks an amount-only manual extra before posting when VAT evidence is blank', async () => {
  render(<ExtraChargesTab extra_charges={[]} charges={[]} booking={{ id: 'tax', currency: 'TRY' }} allBookings={[]} />);
  fireEvent.click(screen.getByRole('button', { name: /ekle/i }));
  fireEvent.change(screen.getByPlaceholderText('Örnek: Minibar'), { target: { value: 'Ürünsüz hizmet' } });
  fireEvent.change(screen.getByLabelText('Birim tutar (TL)'), { target: { value: '120' } });
  fireEvent.change(screen.getByLabelText('Hizmet tarihi'), { target: { value: '2026-11-12' } });
  fireEvent.click(screen.getByRole('button', { name: '120 TL Ekle' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Boş oranla kayıt oluşturulamaz');
  expect(axiosPost).not.toHaveBeenCalled();
});


it('validates no-show tax before changing reservation status and submits an explicit zero rate', async () => {
  axiosPost.mockResolvedValue({ data: { success: true } });
  confirmDialog.mockResolvedValue(true);
  render(<CancelTab booking={{ id: 'no-show', check_in: '2026-11-12', check_out: '2026-11-13', total_amount: 120, currency: 'TRY' }} bookingId="no-show" onRefresh={vi.fn()} />);
  fireEvent.change(screen.getByTestId('cancel-reason-input'), { target: { value: 'Sentetik no-show kabulü' } });
  fireEvent.click(screen.getByTestId('noshow-checkbox'));
  fireEvent.click(screen.getByTestId('cancel-submit-btn'));
  expect(toast.error).toHaveBeenCalledWith('No-show ücretinin tanımlı KDV oranını girin (0–100).');
  expect(axiosPost).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('No-show hizmet KDV oranı (%)'), { target: { value: '0' } });
  fireEvent.click(screen.getByTestId('cancel-submit-btn'));
  await waitFor(() => expect(axiosPost).toHaveBeenCalledWith('/pms/reservations/no-show/add-extra-charge', expect.objectContaining({ vat_rate: 0, amount: 120 })));
});
