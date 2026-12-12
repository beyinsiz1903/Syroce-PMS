import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

const { get, post, toastError, toastSuccess, toastInfo, toastFn } = vi.hoisted(() => {
  const toastError = vi.fn();
  const toastSuccess = vi.fn();
  const toastInfo = vi.fn();
  return {
    get: vi.fn(),
    post: vi.fn(),
    toastError,
    toastSuccess,
    toastInfo,
    toastFn: Object.assign(vi.fn(), { error: toastError, success: toastSuccess, info: toastInfo }),
  };
});

vi.mock('axios', () => ({ default: { get, post } }));
vi.mock('sonner', () => ({ toast: toastFn }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key) => key }),
}));

import GroupBookings from '@/pages/GroupBookings';

const group = {
  id: 'group-test',
  group_name: 'Test Grubu',
  total_rooms: 2,
  total_amount: 1000,
  total_paid: 0,
  bookings: [
    { id: 'booking-one', guest_name: 'Test One', room_number: '101', status: 'confirmed' },
    { id: 'booking-two', guest_name: 'Test Two', room_number: '102', status: 'confirmed' },
  ],
};

describe('GroupBookings bulk lifecycle actions', () => {
  beforeEach(() => {
    get.mockReset();
    post.mockReset();
    toastError.mockReset();
    toastSuccess.mockReset();
    toastInfo.mockReset();
    toastFn.mockReset();
    get.mockResolvedValue({ data: { groups: [group] } });
  });

  afterEach(() => cleanup());

  it('does not mutate before explicit bulk check-in confirmation', async () => {
    render(<GroupBookings />);

    fireEvent.click(await screen.findByTestId('group-checkin-group-test'));

    expect(post).not.toHaveBeenCalled();
    expect(screen.getByTestId('bulk-action-confirmation')).toBeInTheDocument();
    expect(screen.getByText('Toplu Giriş Onayı')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Vazgeç' }));
    expect(post).not.toHaveBeenCalled();
  });

  it('keeps empty groups out of bulk actions even when their legacy room count is nonzero', async () => {
    get.mockResolvedValue({ data: { groups: [{ ...group, bookings: [], booking_ids: ['missing-booking'] }] } });
    render(<GroupBookings />);
    const checkIn = await screen.findByTestId('group-checkin-group-test');
    expect(screen.getByText('Bağlı rezervasyon yok')).toBeInTheDocument();
    expect(checkIn).toBeDisabled();
    expect(screen.getByTestId('group-checkout-group-test')).toBeDisabled();
    fireEvent.click(checkIn);
    expect(screen.queryByTestId('bulk-action-confirmation')).not.toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
  });

  it('reports an already completed group arrival separately from failures', async () => {
    post.mockResolvedValue({ data: { checked_in_count: 1, already_checked_in_count: 1, errors: [] } });
    render(<GroupBookings />);
    fireEvent.click(await screen.findByTestId('group-checkin-group-test'));
    fireEvent.click(screen.getByRole('button', { name: 'Toplu Girişi Onayla' }));
    await waitFor(() => expect(toastInfo).toHaveBeenCalledWith('1 rezervasyonun girişi daha önce tamamlanmış'));
    expect(toastSuccess).toHaveBeenCalledWith('1 rezervasyonun girişi tamamlandı');
    expect(toastError).not.toHaveBeenCalled();
  });

  it('sends exactly one request after explicit bulk checkout confirmation', async () => {
    post.mockResolvedValue({ data: { checked_out_count: 2, errors: [] } });
    render(<GroupBookings />);

    fireEvent.click(await screen.findByTestId('group-checkout-group-test'));
    expect(post).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Toplu Çıkışı Onayla' }));

    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post).toHaveBeenCalledWith('/pms/group-bookings/group-test/check-out-all');
  });

  it('shows unsettled payer windows for the reservation kept open', async () => {
    post.mockResolvedValue({ data: { checked_out_count: 1, already_checked_out_count: 0, errors: [{
      booking_id: 'booking-two', error: 'Ödeyen folyolarında kapatılmamış bakiye var',
      folios: [{ folio_id: 'company-window', folio_number: 'F-102', payor_type: 'company', currency: 'TRY', balance: 250 }],
    }] } });
    render(<GroupBookings />);
    fireEvent.click(await screen.findByTestId('group-checkout-group-test'));
    fireEvent.click(screen.getByRole('button', { name: 'Toplu Çıkışı Onayla' }));
    expect(await screen.findByText('F-102 · Şirket')).toBeInTheDocument();
    expect(screen.getByText('Test Two')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'groupCheckoutSettlement.openReservation' })).toBeInTheDocument();
    expect(toastSuccess).toHaveBeenCalledWith('1 rezervasyonun çıkışı tamamlandı');
  });

  it('redacts booking identifiers and raw backend status from bulk errors', async () => {
    post.mockResolvedValue({
      data: {
        checked_in_count: 0,
        errors: [{
          booking_id: 'private-booking-identifier',
          error: 'Booking private-booking-identifier has current status checked_out',
        }],
      },
    });
    render(<GroupBookings />);

    fireEvent.click(await screen.findByTestId('group-checkin-group-test'));
    fireEvent.click(screen.getByRole('button', { name: 'Toplu Girişi Onayla' }));

    await waitFor(() => expect(toastError).toHaveBeenCalled());
    const [, options] = toastError.mock.calls[0];
    expect(options.description).toContain('Rezervasyon durumu işlem için uygun değil');
    expect(options.description).not.toContain('private-booking-identifier');
    expect(options.description).not.toContain('checked_out');
  });
});
