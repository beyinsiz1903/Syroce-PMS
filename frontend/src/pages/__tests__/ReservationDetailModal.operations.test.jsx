import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import ReservationDetailModal, { isEarlyCheckoutDate } from '@/pages/ReservationDetailModal';
import { reservationEditLockManager, RESERVATION_EDIT_LOCK_CHANGED_EVENT } from '@/lib/reservationEditLockManager';

const { get, post, confirmDialog, axiosMock } = vi.hoisted(() => {
  const get = vi.fn();
  const post = vi.fn();
  return {
    get,
    post,
    confirmDialog: vi.fn(),
    axiosMock: Object.assign(vi.fn(), {
      get,
      post,
      put: vi.fn(),
      defaults: { headers: { common: {} } },
      interceptors: {
        request: { use: vi.fn() },
        response: { use: vi.fn() },
      },
    }),
  };
});
vi.mock('axios', () => ({ default: axiosMock }));
vi.mock('@/lib/dialogs', () => ({ confirmDialog }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() } }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key, options) => typeof options === 'string' ? options : options?.defaultValue || key }),
}));
vi.mock('react-router-dom', () => ({
  useNavigate: () => vi.fn(),
}));
vi.mock('@/components/GuestAlertModal', () => ({
  default: ({ open, onConfirm, onClose, confirmLabel, confirmationNotice }) => (
    open ? (
      <div role="dialog">
        {confirmationNotice && <p>{confirmationNotice}</p>}
        <button type="button" onClick={onClose}>Vazgeç</button>
        <button type="button" onClick={onConfirm}>{confirmationNotice ? confirmLabel : 'Girişi onayla'}</button>
      </div>
    ) : null
  ),
}));

const detail = {
  booking: {
    id: 'booking-test', status: 'confirmed', room_id: 'room-test', room_number: '106',
    guest_name: 'TEST GUEST', check_in: '2026-08-13', check_out: '2026-08-14',
    created_at: '2026-08-13T12:00:00Z', channel: 'direct', adults: 1, children: 0,
  },
  guest: { id: 'guest-test', name: 'TEST GUEST' },
  room: { id: 'room-test', room_number: '106', room_type: 'Standard', status: 'available' },
  folios: [], charges: [], payments: [], extra_charges: [], notes: [], history: [],
  room_moves: [], daily_rates: [], guests: [], communication_logs: [], deposits: [],
  summary: { balance: 0, total_amount: 0, total_payments: 0 },
};

describe('ReservationDetailModal operation URLs', () => {
  it.each(['cancelled', 'canceled'])('does not invite arrival for a %s reservation', async (status) => {
    get.mockResolvedValue({ data: { ...detail, booking: { ...detail.booking, status }, read_only: true } });
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);
    const overview = await screen.findByTestId('reservation-workspace-overview');
    expect(overview).toHaveTextContent('Rezervasyon iptal edildi');
    expect(within(overview).queryByText('Giriş bekleniyor')).not.toBeInTheDocument();
    expect(screen.queryByTestId('btn-checkin')).not.toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
  });

  it('detects a checkout scheduled after the active PMS business date', () => {
    expect(isEarlyCheckoutDate('2026-09-27', '2026-09-26')).toBe(true);
    expect(isEarlyCheckoutDate('2026-09-26', '2026-09-26')).toBe(false);
    expect(isEarlyCheckoutDate('2026-09-25', '2026-09-26')).toBe(false);
  });

  beforeEach(() => {
    get.mockReset();
    get.mockResolvedValue({ data: detail });
    post.mockReset();
    post.mockResolvedValue({ data: { success: true } });
    axiosMock.put.mockReset();
    axiosMock.put.mockResolvedValue({ data: { success: true } });
    confirmDialog.mockReset();
    confirmDialog.mockResolvedValue(true);
  });

  afterEach(() => cleanup());

  it('keeps a competing lease read-only and allows an explicit recheck after release', async () => {
    const lease = vi.spyOn(reservationEditLockManager, 'getCurrent').mockReturnValue({
      bookingId: 'booking-test', status: 'blocked',
    });
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('başka bir pencerede');
    expect(screen.queryByTestId('btn-checkin')).not.toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
    lease.mockReturnValue({ bookingId: 'booking-test', status: 'acquired' });
    fireEvent.click(screen.getByRole('button', { name: 'Kilidi yeniden denetle' }));
    expect(await screen.findByTestId('btn-checkin')).toBeEnabled();
    expect(post).not.toHaveBeenCalled();
    lease.mockRestore();
  });

  it('removes an open check-in confirmation when its lease is lost', async () => {
    render(<ReservationDetailModal bookingId="booking-lost" onClose={() => {}} allBookings={[]} />);
    fireEvent.click(await screen.findByTestId('btn-checkin'));
    expect(await screen.findByRole('button', { name: 'Girişi onayla' })).toBeVisible();
    act(() => window.dispatchEvent(new CustomEvent(RESERVATION_EDIT_LOCK_CHANGED_EVENT, {
      detail: { bookingId: 'booking-lost', status: 'lost' },
    })));
    expect(screen.getByRole('alert')).toHaveTextContent('salt okunur');
    expect(screen.queryByRole('button', { name: 'Girişi onayla' })).not.toBeInTheDocument();
    expect(screen.queryByTestId('btn-checkin')).not.toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
  });

  it('keeps the workspace accessible while the overflow menu switches panels', async () => {
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);
    const more = await screen.findByRole('button', { name: 'Daha Fazla' });
    fireEvent.keyDown(more, { key: 'ArrowDown', code: 'ArrowDown' });
    const item = await screen.findByRole('menuitem', { name: 'Günlük Fiyatlar' });
    const workspace = screen.getByTestId('reservation-detail-modal');
    expect(workspace.closest('[aria-hidden="true"]')).toBeNull();
    fireEvent.click(item);
    await waitFor(() => expect(screen.queryByRole('menu')).not.toBeInTheDocument());
    expect(await screen.findByTestId('daily-rates-tab')).toBeInTheDocument();
    expect(screen.getByTestId('daily-rates-tab').closest('[aria-hidden="true"]')).toBeNull();
  });

  it('opens the real reservation workspace with a structured agency cancellation policy', async () => {
    get.mockResolvedValue({ data: { ...detail, booking: { ...detail.booking, cancellation_policy: {
      free_until_days_before: 7, penalty_pct: 50, no_show_penalty_pct: 100,
    } } } });
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);
    expect(await screen.findByText(/Girişten 7 gün öncesine kadar ücretsiz iptal/)).toHaveTextContent('İptal kesintisi: %50');
    expect(screen.getByTestId('reservation-workspace-overview')).toBeInTheDocument();
  });

  it('sol kartta konaklama, ekstralar, genel toplam ve ön ödemeyi ayrı gösterir', async () => {
    get.mockResolvedValue({
      data: {
        ...detail,
        booking: { ...detail.booking, total_amount: 1000 },
        summary: {
          balance: 950,
          reservation_total_due: 950,
          total_amount: 1000,
          accommodation_total: 1000,
          additional_charge_total: 150,
          gross_total: 1150,
          total_payments: 200,
          prepayment_total: 200,
        },
      },
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByTestId('financial-summary-card')).toBeInTheDocument();
    expect(screen.getByTestId('additional-charge-total')).toHaveTextContent('Ekstralar');
    expect(screen.getByTestId('gross-total')).toHaveTextContent('Genel toplam');
    expect(screen.getByTestId('prepayment-total')).toHaveTextContent('Ön ödeme');
  });

  it('shows one Exely account overview, keeps local balances collapsed and opens the real invoice tab', async () => {
    get.mockResolvedValue({ data: { ...detail,
      booking: { ...detail.booking, channel: 'exely', currency: 'USD', total_amount: 160,
        provider_prepayment: { schema_version: 1, scope: 'reservation', booking_total: 460,
          booking_currency: 'USD', remaining_amount: 300,
          totals: [{ currency: 'USD', received_amount: 160, expected_amount: 0, loyalty_amount: 0 }] } },
      summary: { ...detail.summary, reservation_total_due: 160, balance: 0, folio_balance: 0,
        unposted_room_amount: 160, accommodation_total: 160, gross_total: 160, cash_collection_total: 0 },
    } });
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    const general = await screen.findByTestId('general-info-tab');
    const account = within(general).getByTestId('reservation-account-overview');
    expect(within(account).getByText('Toplam bedel').parentElement).toHaveTextContent('460 USD');
    expect(within(account).getByText('Alınan ön ödeme').parentElement).toHaveTextContent('160 USD');
    expect(within(account).getByText('Kalan tutar').parentElement).toHaveTextContent('300 USD');
    expect(within(general).getAllByTestId('exely-prepayment-summary')).toHaveLength(1);
    expect(screen.queryByTestId('financial-summary-card')).not.toBeInTheDocument();
    expect(screen.queryByTestId('workspace-payment-overview')).not.toBeInTheDocument();
    expect(screen.queryByTestId('ops-payment-alert')).not.toBeInTheDocument();
    expect(within(account).getByTestId('account-ledger-details')).not.toHaveAttribute('open');
    expect(within(account).getByTestId('local-payment-scope')).toHaveTextContent('PMS kayıt bakiyesi160 USD');
    expect(within(account).getByTestId('local-payment-scope')).toHaveTextContent('PMS tahsilatı0 USD');
    expect(within(account).getByTestId('account-invoice-info')).toHaveTextContent('Fatura ekranında belirlenir');
    fireEvent.click(within(account).getByRole('button', { name: 'Fatura bilgilerini aç' }));
    expect(await screen.findByTestId('invoice-tab')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Fatura' })).toHaveAttribute('aria-selected', 'true');
    expect(post).not.toHaveBeenCalled();
  });

  it.each([[3500, '3.500 TL'], [0, '0 TL']])('separates receipts (%s) from a city ledger transfer in both summaries', async (receipts, displayedReceipts) => {
    get.mockResolvedValue({ data: { ...detail, summary: {
      ...detail.summary, total_payments: receipts + 13508,
      cash_collection_total: receipts, city_ledger_transfer_total: 13508,
    } } });
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    await screen.findByTestId('financial-summary-card');
    const receiptRows = screen.getAllByText('Toplam tahsilat');
    expect(receiptRows).toHaveLength(2);
    for (const label of receiptRows) expect(label.parentElement).toHaveTextContent(displayedReceipts);
    const transferRows = screen.getAllByText('Cariye aktarılan (tahsilat değil)');
    expect(transferRows).toHaveLength(2);
    for (const label of transferRows) expect(label.parentElement).toHaveTextContent('13.508 TL');
  });

  it('keeps the redesigned workspace shortcuts connected to the existing operation tabs', async () => {
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByTestId('reservation-workspace-overview')).toBeInTheDocument();
    expect(screen.getByTestId('workspace-stay-edit')).toBeInTheDocument();
    expect(screen.getByTestId('workspace-extras')).toBeInTheDocument();
    expect(screen.getByTestId('workspace-room-change')).toBeInTheDocument();
    expect(screen.getByTestId('workspace-notes')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('workspace-folios'));
    expect(await screen.findByTestId('folios-tab')).toBeInTheDocument();
  });

  it('transfers an eligible reservation directly to an available sibling property', async () => {
    post.mockImplementation((url) => {
      if (url === '/platform/multi-property/search-availability') {
        return Promise.resolve({ data: { properties: [{
          property_id: 'hotel-fethiye',
          property_name: 'Fethiye Oteli',
          available_rooms: 4,
          room_types: ['Standard', 'Deluxe'],
        }] } });
      }
      if (url === '/platform/multi-property/transfer-reservation') {
        return Promise.resolve({ data: {
          success: true,
          target_property_name: 'Fethiye Oteli',
          target_room_number: '204',
        } });
      }
      return Promise.resolve({ data: { success: true } });
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    fireEvent.click(await screen.findByTestId('workspace-property-transfer'));
    expect(await screen.findByTestId('property-transfer-dialog')).toBeInTheDocument();
    expect(await screen.findByRole('option', { name: /Fethiye Oteli/ })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Değişiklik nedeni'), { target: { value: 'Misafir talebi' } });
    fireEvent.change(screen.getByLabelText('Kaynak tesiste tahsilat varsa'), { target: { value: 'retain_and_settle' } });
    fireEvent.click(screen.getByTestId('confirm-property-transfer'));

    await waitFor(() => expect(post).toHaveBeenCalledWith(
      '/platform/multi-property/transfer-reservation',
      {
        booking_id: 'booking-test',
        target_property_id: 'hotel-fethiye',
        target_room_type: 'Standard',
        reason: 'Misafir talebi',
        financial_handling: 'retain_and_settle',
      },
    ));
  });

  it('sends no-show to the single /api-prefixed axios base path', async () => {
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    fireEvent.click(await screen.findByRole('button', { name: 'No-Show' }));
    await waitFor(() => expect(confirmDialog).toHaveBeenCalledOnce());
    await waitFor(() => expect(post).toHaveBeenCalledWith(
      '/pms/reservations/booking-test/mark-noshow',
      {},
    ));
    expect(post).not.toHaveBeenCalledWith(expect.stringContaining('/api/api/'), expect.anything());
  });

  it('notifies an inline parent after completing a no-show operation', async () => {
    const onOperationComplete = vi.fn();
    render(
      <ReservationDetailModal
        bookingId="booking-test"
        onClose={() => {}}
        onOperationComplete={onOperationComplete}
        allBookings={[]}
      />,
    );

    fireEvent.click(await screen.findByRole('button', { name: 'No-Show' }));

    await waitFor(() => expect(onOperationComplete).toHaveBeenCalledWith({
      bookingId: 'booking-test',
      operation: 'no_show',
    }));
  });

  it('notifies an inline parent after a successful check-in', async () => {
    const onOperationComplete = vi.fn();
    render(
      <ReservationDetailModal
        bookingId="booking-test"
        onClose={() => {}}
        onOperationComplete={onOperationComplete}
        allBookings={[]}
      />,
    );

    fireEvent.click(await screen.findByTestId('btn-checkin'));
    fireEvent.click(await screen.findByRole('button', { name: 'Girişi onayla' }));

    await waitFor(() => expect(post).toHaveBeenCalledWith(
      '/frontdesk/checkin/booking-test?create_folio=true', null, { timeout: 15000 },
    ));
    await waitFor(() => expect(onOperationComplete).toHaveBeenCalledWith({
      bookingId: 'booking-test',
      operation: 'checked_in',
    }));
  });

  it('names missing KBS identity before the check-in and still lets reception continue', async () => {
    get.mockImplementation((url) => Promise.resolve({ data: url.startsWith('/kbs/booking/')
      ? { ready: false, unregistered_occupants: 0, guests: [{ guest_id: 'guest-test', missing_fields: ['id_number'] }] }
      : detail }));
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);
    fireEvent.click(await screen.findByTestId('btn-checkin'));
    const confirm = await screen.findByRole('button', { name: 'Eksik bilgiyle girişi yap' });
    expect(screen.getByText(/KBS bilgileri tamam değil. Eksik: Kimlik numarası/)).toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    await waitFor(() => expect(post).toHaveBeenCalledWith(
      '/frontdesk/checkin/booking-test?create_folio=true', null, { timeout: 15000 },
    ));
  });

  it('closes with Escape, but only leaves the field while the operator is typing', async () => {
    const onClose = vi.fn();
    render(<><input aria-label="Taslak" /><ReservationDetailModal bookingId="booking-test" onClose={onClose} allBookings={[]} /></>);
    await screen.findByTestId('btn-checkin');
    const field = screen.getByLabelText('Taslak');
    field.focus();
    fireEvent.keyDown(field, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
    expect(field).not.toHaveFocus();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('offers normal check-in for an assigned pending reservation without using early check-in', async () => {
    get.mockResolvedValue({ data: { ...detail, booking: { ...detail.booking, status: 'pending' } } });
    const onOperationComplete = vi.fn();
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}}
      onOperationComplete={onOperationComplete} allBookings={[]} />);

    fireEvent.click(await screen.findByTestId('btn-checkin'));
    fireEvent.click(await screen.findByRole('button', { name: 'Girişi onayla' }));

    await waitFor(() => expect(post).toHaveBeenCalledWith(
      '/frontdesk/checkin/booking-test?create_folio=true', null, { timeout: 15000 },
    ));
    expect(post.mock.calls.some(([url]) => url.includes('early-checkin'))).toBe(false);
    await waitFor(() => expect(onOperationComplete).toHaveBeenCalledWith({
      bookingId: 'booking-test', operation: 'checked_in',
    }));
  });

  it('confirms a pending web booking through the normal reservation update', async () => {
    get.mockResolvedValue({ data: { ...detail, booking: { ...detail.booking, status: 'pending', source_channel: 'web_booking_engine' } } });
    const onOperationComplete = vi.fn();
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}}
      onOperationComplete={onOperationComplete} allBookings={[]} />);

    const button = await screen.findByTestId('btn-confirm-booking');
    expect(screen.getByTestId('booking-awaiting-confirmation')).toHaveTextContent('onay bekliyor');
    confirmDialog.mockResolvedValueOnce(false);
    fireEvent.click(button);
    await waitFor(() => expect(confirmDialog).toHaveBeenCalledOnce());
    expect(axiosMock.put).not.toHaveBeenCalled();

    get.mockResolvedValue({ data: detail });
    fireEvent.click(button);
    await waitFor(() => expect(axiosMock.put).toHaveBeenCalledExactlyOnceWith('/pms/bookings/booking-test',
      { status: 'confirmed' }, { headers: { 'Idempotency-Key': expect.any(String) } }));
    await waitFor(() => expect(onOperationComplete).toHaveBeenCalledWith({ bookingId: 'booking-test', operation: 'confirmed' }));
    await waitFor(() => expect(screen.queryByTestId('btn-confirm-booking')).not.toBeInTheDocument());
    expect(await screen.findByTestId('btn-checkin')).toBeInTheDocument();
  });

  it('reloads the reservation when it was cancelled before the confirmation arrived', async () => {
    get.mockResolvedValue({ data: { ...detail, booking: { ...detail.booking, status: 'pending' } } });
    axiosMock.put.mockRejectedValue({ response: { status: 409, data: { detail: 'Rezervasyon iptal edilmiş' } } });
    const onOperationComplete = vi.fn();
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}}
      onOperationComplete={onOperationComplete} allBookings={[]} />);
    const button = await screen.findByTestId('btn-confirm-booking');
    get.mockResolvedValue({ data: { ...detail, read_only: true, booking: { ...detail.booking, status: 'cancelled' } } });
    fireEvent.click(button);
    await waitFor(() => expect(screen.queryByTestId('btn-confirm-booking')).not.toBeInTheDocument());
    expect(axiosMock.put).toHaveBeenCalledOnce();
    expect(onOperationComplete).not.toHaveBeenCalled();
  });

  it('does not offer confirmation for confirmed or read-only reservations', async () => {
    const view = render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);
    await screen.findByTestId('btn-checkin');
    expect(screen.queryByTestId('btn-confirm-booking')).not.toBeInTheDocument();
    view.unmount();
    get.mockResolvedValue({ data: { ...detail, read_only: true, booking: { ...detail.booking, status: 'pending' } } });
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);
    await screen.findByText('Salt okunur');
    expect(screen.queryByTestId('btn-confirm-booking')).not.toBeInTheDocument();
  });

  it.each(['dirty', 'cleaning'])('requires explicit clean-and-check-in confirmation when the room is %s', async (status) => {
    get.mockResolvedValue({ data: { ...detail, room: { ...detail.room, status } } });
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    const notice = await screen.findByTestId('checkin-room-readiness');
    expect(within(notice).getByRole('status')).toHaveTextContent(status === 'dirty' ? 'Oda kirli' : 'Oda temizleniyor');
    fireEvent.click(screen.getByTestId('btn-checkin'));
    const dialog = (await screen.findByRole('button', { name: 'Temiz yap ve giriş yap' })).closest('[role=dialog]');
    expect(within(dialog).getByText(/Temiz olarak işaretleyip misafirin girişini yapalım mı/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Vazgeç' }));
    expect(post).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId('btn-checkin'));
    fireEvent.click(await screen.findByRole('button', { name: 'Temiz yap ve giriş yap' }));
    await waitFor(() => expect(post).toHaveBeenCalledExactlyOnceWith(
      '/frontdesk/checkin/booking-test?create_folio=true&force_clean=true', null, { timeout: 15000 },
    ));
  });

  it('refreshes room status if housekeeping changes after the reservation was opened', async () => {
    post.mockRejectedValue({ response: { status: 400, data: { detail: 'Room is not ready for check-in' } } });
    const onOperationComplete = vi.fn();
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}}
      onOperationComplete={onOperationComplete} allBookings={[]} />);
    fireEvent.click(await screen.findByTestId('btn-checkin'));

    get.mockResolvedValue({ data: { ...detail, room: { ...detail.room, status: 'dirty' } } });
    fireEvent.click(await screen.findByRole('button', { name: 'Girişi onayla' }));
    expect(await screen.findByTestId('checkin-room-readiness')).toBeInTheDocument();
    expect(post).toHaveBeenCalledExactlyOnceWith('/frontdesk/checkin/booking-test?create_folio=true', null, { timeout: 15000 });
    expect(onOperationComplete).not.toHaveBeenCalled();
  });

  it('keeps pending historical reservations read-only and unassigned arrivals in room assignment', async () => {
    get.mockResolvedValue({ data: { ...detail, read_only: true, booking: { ...detail.booking, status: 'pending' } } });
    const view = render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);
    await screen.findByText('Salt okunur');
    expect(screen.queryByTestId('btn-checkin')).not.toBeInTheDocument();
    view.unmount();

    get.mockResolvedValue({ data: { ...detail, room: null,
      booking: { ...detail.booking, status: 'pending', room_id: null, room_number: null } } });
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);
    const button = await screen.findByTestId('btn-checkin');
    expect(button).toHaveTextContent('Önce oda atayın');
    fireEvent.click(button);
    expect(post).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Girişi onayla' })).not.toBeInTheDocument();
  });

  it('shows only lifecycle-eligible mutation buttons for a confirmed booking', async () => {
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByTestId('btn-early-checkin')).toBeInTheDocument();
    expect(screen.getByTestId('btn-mark-noshow')).toBeInTheDocument();
    expect(screen.getByTestId('btn-cancel-reservation')).toBeInTheDocument();
    expect(screen.queryByTestId('btn-late-checkout')).not.toBeInTheDocument();
  });

  it('updates stay dates with an idempotent booking write and complete daily-rate plan', async () => {
    get.mockImplementation((url) => {
      if (url.includes('/unified-rate-manager/grid')) {
        return Promise.resolve({
          data: {
            grid: [{
              pms_room_type: 'Standard',
              dates: [
                { date: '2026-08-13', rate: 200 },
                { date: '2026-08-14', rate: 250 },
              ],
            }],
          },
        });
      }
      return Promise.resolve({
        data: {
          ...detail,
          booking: { ...detail.booking, total_amount: 200 },
          daily_rates: [{ date: '2026-08-13', rate: 200 }],
        },
      });
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    fireEvent.click(await screen.findByTestId('edit-stay-dates'));
    expect(screen.getByTestId('stay-date-editor')).toHaveClass('z-[80]');
    fireEvent.change(screen.getByLabelText('Çıkış tarihi'), { target: { value: '2026-08-15' } });
    fireEvent.click(screen.getByTestId('save-stay-dates'));

    await waitFor(() => expect(axiosMock.put).toHaveBeenNthCalledWith(
      1,
      '/pms/bookings/booking-test',
      {
        check_in: '2026-08-13',
        check_out: '2026-08-15',
        total_amount: 450,
        stay_rates: [
          { date: '2026-08-13', rate: 200 },
          { date: '2026-08-14', rate: 250 },
        ],
      },
      { headers: { 'Idempotency-Key': expect.any(String) } },
    ));
    expect(axiosMock.put).toHaveBeenCalledTimes(1);
  });

  it('gece sayısı değişince çıkış tarihini otomatik hesaplar ve elle seçilen tarihten geceyi günceller', async () => {
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    fireEvent.click(await screen.findByTestId('edit-stay-dates'));
    const nightInput = screen.getByTestId('stay-night-count');
    const checkoutInput = screen.getByLabelText('Çıkış tarihi');

    expect(nightInput).toHaveValue(1);
    fireEvent.change(nightInput, { target: { value: '4' } });
    expect(checkoutInput).toHaveValue('2026-08-17');

    fireEvent.change(checkoutInput, { target: { value: '2026-08-16' } });
    expect(nightInput).toHaveValue(3);
  });

  it('keeps a complimentary stay free when its checkout date changes', async () => {
    get.mockImplementation((url) => {
      if (url.includes('/unified-rate-manager/grid')) {
        return Promise.resolve({ data: { grid: [{ pms_room_type: 'Standard', dates: [{ date: '2026-08-14', rate: 2000 }] }] } });
      }
      return Promise.resolve({
        data: {
          ...detail,
          booking: { ...detail.booking, total_amount: 2000, is_complimentary: true, status: 'checked_in' },
          daily_rates: [{ date: '2026-08-13', rate: 0 }],
        },
      });
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);
    fireEvent.click(await screen.findByTestId('edit-stay-dates'));
    fireEvent.change(screen.getByLabelText('Çıkış tarihi'), { target: { value: '2026-08-15' } });
    fireEvent.click(screen.getByTestId('save-stay-dates'));

    await waitFor(() => expect(axiosMock.put).toHaveBeenNthCalledWith(
      1,
      '/pms/bookings/booking-test',
      { check_in: '2026-08-13', check_out: '2026-08-15', total_amount: 0,
        stay_rates: [{ date: '2026-08-13', rate: 0 }, { date: '2026-08-14', rate: 0 }] },
      { headers: { 'Idempotency-Key': expect.any(String) } },
    ));
    expect(axiosMock.put).toHaveBeenCalledTimes(1);
    expect(get).not.toHaveBeenCalledWith(expect.stringContaining('/unified-rate-manager/grid'));
  });

  it('shows late checkout but hides arrival and cancellation actions after check-in', async () => {
    get.mockResolvedValueOnce({
      data: { ...detail, booking: { ...detail.booking, status: 'checked_in' } },
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByTestId('btn-late-checkout')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('btn-late-checkout'));
    expect(await screen.findByRole('heading', { name: 'Geç Çıkış Ek Ücreti' })).toBeInTheDocument();
    expect(screen.getByLabelText('Hizmet tarihi')).toHaveValue('2026-08-14');
    expect(post).not.toHaveBeenCalled();
    expect(screen.queryByTestId('btn-early-checkin')).not.toBeInTheDocument();
    expect(screen.queryByTestId('btn-mark-noshow')).not.toBeInTheDocument();
    expect(screen.queryByTestId('btn-cancel-reservation')).not.toBeInTheDocument();
  });

  it('notifies an inline parent after a successful check-out', async () => {
    const onOperationComplete = vi.fn();
    get.mockResolvedValueOnce({
      data: { ...detail, booking: { ...detail.booking, status: 'checked_in' } },
    });

    render(
      <ReservationDetailModal
        bookingId="booking-test"
        onClose={() => {}}
        onOperationComplete={onOperationComplete}
        allBookings={[]}
      />,
    );

    fireEvent.click(await screen.findByTestId('btn-checkout'));

    await waitFor(() => expect(post).toHaveBeenCalledWith(
      '/pms/reservations/booking-test/checkout?auto_close_folios=true',
    ));
    await waitFor(() => expect(onOperationComplete).toHaveBeenCalledWith({
      bookingId: 'booking-test',
      operation: 'checked_out',
    }));
  });

  it('labels a future departure as early checkout and requires explicit confirmation', async () => {
    confirmDialog.mockResolvedValueOnce(false);
    get.mockResolvedValueOnce({
      data: {
        ...detail,
        business_date: '2026-09-26',
        booking: {
          ...detail.booking,
          status: 'checked_in',
          check_in: '2026-09-26',
          check_out: '2026-09-27',
        },
      },
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    const checkoutButton = await screen.findByTestId('btn-checkout');
    expect(checkoutButton).toHaveTextContent('Erken Çıkış Yap');
    fireEvent.click(checkoutButton);

    await waitFor(() => expect(confirmDialog).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Erken çıkışı onaylayın',
      message: expect.stringContaining('Erken çıkış yapmak istediğinize emin misiniz?'),
      confirmText: 'Evet, erken çıkış yap',
    })));
    expect(post).not.toHaveBeenCalled();

    confirmDialog.mockResolvedValue(true);
    fireEvent.click(checkoutButton);
    await waitFor(() => expect(post).toHaveBeenCalledWith(
      '/pms/reservations/booking-test/checkout?auto_close_folios=true&early_checkout=true',
    ));
  });

  it('uses the canonical full-detail booking id for check-out', async () => {
    const onOperationComplete = vi.fn();
    get.mockResolvedValueOnce({
      data: {
        ...detail,
        booking: { ...detail.booking, id: 'canonical-booking-id', status: 'checked_in' },
      },
    });

    render(
      <ReservationDetailModal
        bookingId="stale-list-reference"
        onClose={() => {}}
        onOperationComplete={onOperationComplete}
        allBookings={[]}
      />,
    );

    fireEvent.click(await screen.findByTestId('btn-checkout'));

    await waitFor(() => expect(post).toHaveBeenCalledWith(
      '/pms/reservations/canonical-booking-id/checkout?auto_close_folios=true',
    ));
    await waitFor(() => expect(onOperationComplete).toHaveBeenCalledWith({
      bookingId: 'canonical-booking-id',
      operation: 'checked_out',
    }));
  });

  it('routes an open-balance checkout to folios without opening a hidden confirmation', async () => {
    get.mockResolvedValueOnce({
      data: {
        ...detail,
        booking: { ...detail.booking, status: 'checked_in' },
        summary: { ...detail.summary, balance: 4760 },
      },
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    const paymentButton = await screen.findByTestId('btn-checkout');
    expect(paymentButton).toHaveTextContent('Önce folio bakiyesini tamamlayın');
    fireEvent.click(paymentButton);

    expect(confirmDialog).not.toHaveBeenCalled();
    expect(post).not.toHaveBeenCalled();
    expect(screen.getByRole('tab', { name: 'Folyolar' })).toHaveAttribute('data-state', 'active');
  });

  it('distinguishes the full reservation balance from a partially posted folio', async () => {
    get.mockResolvedValueOnce({
      data: {
        ...detail,
        booking: { ...detail.booking, status: 'checked_in', check_in: '2026-09-01T14:00:00+03:00', check_out: '2026-09-04T12:00:00+03:00' },
        summary: {
          ...detail.summary,
          balance: 5833.34,
          total_amount: 7500,
          reservation_total_due: 7500,
          unposted_room_amount: 1666.66,
        },
      },
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByTestId('financial-summary-card')).toHaveTextContent('7.500 TL');
    expect(screen.getByTestId('unposted-room-amount')).toHaveTextContent('1.666,66 TL');
    expect(screen.getAllByText('3 gece')).toHaveLength(2);
  });

  it('uses the same whole-stay amount in all payment headlines without counting prepayment twice', async () => {
    get.mockResolvedValueOnce({ data: {
      ...detail,
      booking: { ...detail.booking, status: 'checked_in' },
      summary: {
        accommodation_total: 19200, additional_charge_total: 2100, gross_total: 21300,
        complimentary_adjustment_total: 7300, total_discounts: 7300,
        total_payments: 5800, prepayment_total: 4800,
        balance: 3400, folio_balance: 3400, unposted_room_amount: 4800,
        reservation_total_due: 8200,
      },
    } });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByTestId('reservation-total-due')).toHaveTextContent('8.200 TL');
    expect(screen.getByTestId('workspace-payment-overview')).toHaveTextContent('Misafirden alınacak: 8.200 TL');
    expect(screen.getByTestId('ops-payment-alert')).toHaveTextContent('Misafirden alınacak: 8.200 TL');
    expect(screen.getByTestId('general-payment-info')).toHaveTextContent('Misafirden alınacak8.200 TL');
    expect(screen.getByTestId('general-payment-info')).not.toHaveTextContent('3.400 TL');
    expect(screen.getByTestId('posted-folio-balance')).toHaveTextContent('İşlenen harcamalardan kalan3.400 TL');
    expect(screen.getByTestId('unposted-room-amount')).toHaveTextContent('Hesaba henüz yazılmayan konaklama4.800 TL');
    expect(screen.getByTestId('payment-balance-breakdown')).toHaveTextContent('tekrar eklenmez');
    expect(screen.getByTestId('prepayment-total')).toHaveTextContent('Toplam tahsilatın içinde; yeniden düşülmez.');
    expect(screen.queryByText('Tahakkuk bekleyen konaklama')).not.toBeInTheDocument();
    expect(screen.queryByTestId('ops-payment-ok')).not.toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
  });

  it('does not mark a zero posted balance paid while a room night is still payable', async () => {
    get.mockResolvedValueOnce({ data: {
      ...detail,
      summary: { ...detail.summary, balance: 0, folio_balance: 0, unposted_room_amount: 4800, reservation_total_due: 4800 },
    } });
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByTestId('workspace-payment-overview')).toHaveTextContent('Misafirden alınacak: 4.800 TL');
    expect(screen.getByTestId('ops-payment-alert')).toHaveTextContent('4.800 TL');
    expect(screen.queryByTestId('ops-payment-ok')).not.toBeInTheDocument();
    expect(screen.queryByText('Ödeme tamamlandı')).not.toBeInTheDocument();
  });

  it('explains a fully prepaid unposted night without presenting its folio credit as a refund', async () => {
    get.mockResolvedValueOnce({ data: {
      ...detail,
      summary: {
        ...detail.summary, balance: -4800, folio_balance: -4800,
        unposted_room_amount: 4800, reservation_total_due: 0, prepayment_total: 4800, total_payments: 4800,
      },
    } });
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByTestId('reservation-total-due')).toHaveTextContent(/^0 TL$/);
    expect(screen.getByTestId('workspace-payment-overview')).toHaveTextContent('Ödenecek tutar yok: 0 TL');
    expect(screen.getByTestId('posted-folio-balance')).toHaveTextContent('Hesaptaki alacak4.800 TL');
    expect(screen.getByTestId('payment-balance-breakdown')).toHaveTextContent('Bu tutar yeniden tahsil edilmez.');
    expect(screen.queryByTestId('ops-payment-alert')).not.toBeInTheDocument();
    expect(screen.queryByText('Misafir alacağı: 4.800 TL')).not.toBeInTheDocument();
  });

  it('shows unavailable payment data as a warning rather than a paid zero', async () => {
    get.mockResolvedValueOnce({ data: { ...detail, summary: {} } });
    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByTestId('reservation-total-due')).toHaveTextContent('—');
    expect(screen.getByTestId('workspace-payment-overview')).toHaveTextContent('Ödeme bilgisi alınamadı');
    expect(screen.getByTestId('ops-payment-review')).toHaveTextContent('Ödeme bilgisi alınamadı');
    expect(screen.queryByTestId('ops-payment-ok')).not.toBeInTheDocument();
    expect(screen.queryByText('Ödeme tamamlandı')).not.toBeInTheDocument();
  });

  it('does not present a system pricing difference as remaining collection', async () => {
    get.mockResolvedValueOnce({
      data: {
        ...detail,
        booking: { ...detail.booking, status: 'checked_in', total_amount: 7500 },
        summary: {
          ...detail.summary,
          total_amount: 7500,
          total_payments: 7500,
          balance: 15.03,
          reservation_total_due: 15.03,
          pricing_reconciliation_required: true,
          pricing_reconciliation_difference: 15.03,
        },
      },
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByTestId('pricing-reconciliation-alert')).toHaveTextContent('15,03 TL');
    expect(screen.getByTestId('financial-summary-card')).toHaveTextContent('Fiyat / tahakkuk farkı');
    expect(screen.getByTestId('workspace-payment-overview')).toHaveTextContent('Fiyat / tahakkuk farkı: 15,03 TL');
    expect(screen.getByTestId('ops-payment-review')).toHaveTextContent('Fiyat / tahakkuk farkı');
    expect(screen.queryByTestId('ops-payment-ok')).not.toBeInTheDocument();
    expect(screen.queryByText('Rezervasyon toplamından kalan')).not.toBeInTheDocument();
  });

  it('shows a reconciled historical Comp adjustment without blocking checkout', async () => {
    get.mockResolvedValueOnce({
      data: {
        ...detail,
        booking: { ...detail.booking, status: 'checked_in', total_amount: 0, is_complimentary: true },
        summary: {
          ...detail.summary,
          balance: 0,
          reservation_total_due: 0,
          accommodation_total: 4800,
          gross_total: 4800,
          total_discounts: 4800,
          complimentary_adjustment_total: 4800,
          pricing_reconciliation_required: false,
          pricing_reconciliation_difference: 0,
        },
      },
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByTestId('financial-summary-card')).toHaveTextContent('İkram / indirim');
    expect(screen.getByTestId('financial-summary-card')).toHaveTextContent('Konaklamanın tamamı için kalan ödeme yok.');
    expect(screen.queryByTestId('pricing-reconciliation-alert')).not.toBeInTheDocument();
    expect(screen.getByTestId('btn-checkout')).not.toHaveTextContent('mutabakat');
  });

  it.each(['Etstur', 'exely'])('repairs an unpaid double-taxed %s charge without cancelling the booking', async channel => {
    get.mockResolvedValue({
      data: {
        ...detail,
        booking: { ...detail.booking, status: 'checked_in', channel },
        summary: {
          ...detail.summary,
          balance: 5320,
          total_amount: 4750,
          channel_pricing_issue: {
            code: 'CHANNEL_TOTAL_TAXED_TWICE',
            observed_total: 5320,
            expected_total: 4750,
            overcharge: 570,
            repairable: true,
          },
        },
      },
    });
    post.mockResolvedValueOnce({ data: { success: true, total_reduction: 570 } });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    fireEvent.click(await screen.findByTestId('repair-channel-pricing'));

    await waitFor(() => expect(confirmDialog).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Rezervasyon fiyatını düzelt',
    })));
    await waitFor(() => expect(post).toHaveBeenCalledWith(
      '/pms/reservations/booking-test/repair-channel-pricing',
      { reason: 'Vergi dahil nihai rezervasyon tutarına mükerrer vergi eklenmesinin düzeltilmesi' },
    ));
    expect(post).not.toHaveBeenCalledWith(expect.stringContaining('cancel'), expect.anything());
  });

  it('reverses an auto-posted tax separately from a fully paid reservation', async () => {
    get.mockResolvedValue({
      data: {
        ...detail,
        booking: { ...detail.booking, status: 'checked_in', total_amount: 7500 },
        summary: {
          ...detail.summary,
          balance: 15.03,
          total_amount: 7500,
          total_payments: 7500,
          channel_pricing_issue: {
            code: 'AUTOMATIC_ACCOMMODATION_TAX_DUPLICATE',
            observed_total: 7515.03,
            expected_total: 7500,
            overcharge: 15.03,
            repairable: true,
          },
        },
      },
    });
    post.mockResolvedValueOnce({ data: { success: true, total_reduction: 15.03 } });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    fireEvent.click(await screen.findByTestId('repair-channel-pricing'));

    await waitFor(() => expect(confirmDialog).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Mükerrer konaklama vergisini düzelt',
    })));
    await waitFor(() => expect(post).toHaveBeenCalledWith(
      '/pms/reservations/booking-test/repair-automatic-accommodation-tax',
      { reason: 'Vergi dahil rezervasyona ikinci kez eklenen otomatik konaklama vergisinin terslenmesi' },
    ));
  });

  it('hides all lifecycle mutations for a checked-out booking', async () => {
    get.mockResolvedValueOnce({
      data: { ...detail, booking: { ...detail.booking, status: 'checked_out' } },
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    await screen.findByRole('button', { name: 'Not Ekle' });
    expect(screen.queryByTestId('btn-early-checkin')).not.toBeInTheDocument();
    expect(screen.queryByTestId('btn-late-checkout')).not.toBeInTheDocument();
    expect(screen.queryByTestId('btn-room-change')).not.toBeInTheDocument();
    expect(screen.queryByTestId('btn-mark-noshow')).not.toBeInTheDocument();
    expect(screen.queryByTestId('btn-cancel-reservation')).not.toBeInTheDocument();
  });

  it('keeps a historical legacy reservation read-only but allows resolving pending status', async () => {
    get.mockResolvedValueOnce({
      data: { ...detail, read_only: true },
    });

    render(<ReservationDetailModal bookingId="booking-test" onClose={() => {}} allBookings={[]} />);

    expect(await screen.findByText('Salt okunur')).toBeInTheDocument();
    expect(screen.queryByTestId('btn-checkin')).not.toBeInTheDocument();
    expect(screen.queryByTestId('btn-early-checkin')).not.toBeInTheDocument();
    expect(screen.queryByTestId('btn-room-change')).not.toBeInTheDocument();
    expect(screen.getByTestId('btn-mark-noshow')).toBeInTheDocument();
    expect(screen.getByTestId('btn-cancel-reservation')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Not Ekle' })).toBeDisabled();
  });

  it('retries transient detail failures and keeps a safe calendar summary visible', async () => {
    get.mockRejectedValue({ response: { status: 503 } });
    const calendarBooking = {
      id: 'booking-test', guest_name: 'TEST GUEST', room_number: '106',
      check_in: '2026-08-13', check_out: '2026-08-14', status: 'confirmed',
    };

    render(
      <ReservationDetailModal
        bookingId="booking-test"
        onClose={() => {}}
        allBookings={[calendarBooking]}
      />,
    );

    expect(await screen.findByText('Rezervasyon özeti')).toBeInTheDocument();
    expect(screen.getByText(/HTTP 503/)).toBeInTheDocument();
    expect(screen.getByText('TEST GUEST')).toBeInTheDocument();
    expect(screen.getByTestId('retry-reservation-detail')).toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(3);
    expect(screen.queryByTestId('btn-checkin')).not.toBeInTheDocument();
  });

  it('does not retry a missing reservation and offers an explicit retry action', async () => {
    get.mockRejectedValue({ response: { status: 404 } });

    render(
      <ReservationDetailModal
        bookingId="missing-booking"
        onClose={() => {}}
        allBookings={[]}
      />,
    );

    expect(await screen.findByTestId('reservation-detail-load-error')).toBeInTheDocument();
    expect(screen.getByText(/HTTP 404/)).toBeInTheDocument();
    expect(screen.getByText(/herhangi bir değişiklik yapılmadı/i)).toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(1);
  });
});
