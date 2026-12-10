import { render, screen, fireEvent } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import axios from 'axios';
import GolfIndividualBookings from '../GolfIndividualBookings';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));

it('shows the new reservation on its local day and progresses the same record through checkout', async () => {
  let booking = {
    id: 'one', lead_player: 'Ada', course_name: 'East', party_size: 1, charge_to_room: true,
    tee_time: '2026-12-09T21:30:00+00:00', status: 'confirmed',
  };
  axios.get.mockImplementation(async (_, { params }) => ({
    data: { bookings: params.date_from === '2026-12-10' ? [booking] : [] },
  }));
  axios.post.mockImplementation(async (_, { status }) => {
    booking = { ...booking, status };
    return { data: { ok: true, status } };
  });

  render(<GolfIndividualBookings courses={[]} timezone="Europe/Istanbul" latestBooking={booking} />);
  expect(await screen.findByText(/00:30 · East/)).toBeInTheDocument();
  expect(axios.get).toHaveBeenCalledWith('/golf/bookings', expect.objectContaining({
    params: expect.objectContaining({ individual: true, date_from: '2026-12-10', date_to: '2026-12-10' }),
  }));
  fireEvent.click(screen.getByRole('button', { name: 'Giriş yap' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Turu tamamla' }));
  expect(axios.post).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: 'Onayla ve tamamla' }));
  expect(await screen.findByText('Tamamlandı')).toBeInTheDocument();
  expect(axios.post).toHaveBeenNthCalledWith(1, '/golf/bookings/one/status', { status: 'checked_in' });
  expect(axios.post).toHaveBeenNthCalledWith(2, '/golf/bookings/one/status', { status: 'completed' });
});
