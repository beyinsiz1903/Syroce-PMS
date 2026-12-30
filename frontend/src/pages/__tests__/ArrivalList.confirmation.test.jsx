import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const { get, post, put, confirmDialog, toast } = vi.hoisted(() => ({
  get: vi.fn(), post: vi.fn(), put: vi.fn(), confirmDialog: vi.fn(),
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));
vi.mock('axios', () => ({ default: { get, post, put, patch: vi.fn() } }));
vi.mock('@/lib/dialogs', () => ({ confirmDialog }));
vi.mock('sonner', () => ({ toast }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key) => key }) }));
vi.mock('react-router-dom', () => ({ useNavigate: () => vi.fn() }));
vi.mock('@/components/QuickIdScanDialog', () => ({ default: () => null }));
vi.mock('@/components/BatchRoomAssignment', () => ({ default: () => null }));
vi.mock('@/components/IdPhotoViewerButton', () => ({ default: () => null }));

import ArrivalList from '../ArrivalList';

const web = {
  id: 'web-booking-1', guest_name: 'Web Guest', status: 'pending', room_id: 'r1', room_number: '101', adults: 2, children: 0,
  check_in: '2026-10-26T14:00:00', check_out: '2026-10-28T11:00:00', total_amount: 5000, currency: 'TRY',
};
const phone = { ...web, id: 'phone-booking-1', guest_name: 'Phone Guest', status: 'confirmed', room_number: '102' };
let rows;

beforeEach(() => {
  vi.clearAllMocks();
  rows = [web, phone];
  get.mockImplementation(async () => ({ data: { bookings: rows } }));
  put.mockResolvedValue({ data: {} });
  confirmDialog.mockResolvedValue(true);
});
afterEach(() => cleanup());

it('marks only the unconfirmed web booking and confirms it from the list', async () => {
  render(<ArrivalList user={{}} tenant={{ currency: 'TRY' }} />);
  const badges = await screen.findAllByText('Onay bekliyor');
  expect(badges).toHaveLength(1);
  expect(screen.queryByTestId('btn-confirm-arrival-phone-booking-1')).not.toBeInTheDocument();

  rows = [{ ...web, status: 'confirmed' }, phone];
  fireEvent.click(screen.getByTestId('btn-confirm-arrival-web-booking-1'));
  await waitFor(() => expect(put).toHaveBeenCalledExactlyOnceWith('/pms/bookings/web-booking-1',
    { status: 'confirmed' }, { headers: { 'Idempotency-Key': expect.any(String) } }));
  await waitFor(() => expect(screen.queryByText('Onay bekliyor')).not.toBeInTheDocument());
  expect(toast.success).toHaveBeenCalledWith('Rezervasyon onaylandı');
});

it('changes nothing when staff cancel the prompt and shows the reason when the server refuses', async () => {
  render(<ArrivalList user={{}} tenant={{ currency: 'TRY' }} />);
  const button = await screen.findByTestId('btn-confirm-arrival-web-booking-1');
  confirmDialog.mockResolvedValueOnce(false);
  fireEvent.click(button);
  await waitFor(() => expect(confirmDialog).toHaveBeenCalledOnce());
  expect(put).not.toHaveBeenCalled();

  put.mockRejectedValue({ response: { status: 409, data: { detail: 'Rezervasyon iptal edilmiş' } } });
  fireEvent.click(button);
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  expect(toast.success).not.toHaveBeenCalled();
  await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
  expect(within(document.body).getByText('Web Guest')).toBeInTheDocument();
});
