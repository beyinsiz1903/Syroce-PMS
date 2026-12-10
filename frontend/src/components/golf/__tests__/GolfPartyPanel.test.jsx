import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import GolfPartyPanel from '../GolfPartyPanel';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));

it('books four individual accounts at the displayed property hour and quoted total', async () => {
  const tee = '2026-12-03T04:10:00+00:00';
  const players = [1, 2, 3, 4].map(i => ({ id: `p${i}`, name: `Player ${i}`, guest_id: `g${i}` }));
  const accounts = players.map((p, i) => ({
    guest_id: p.guest_id, reservation_id: `r${i}`, folio_id: `f${i}`, room_number: String(101 + i), currency: 'TRY',
  }));
  axios.get.mockImplementation(async path => ({ data: {
    '/golf/tee-sheet': { slots: [{ tee_time: tee, capacity: 4, booked: 0 }] },
    '/golf/room-accounts': { accounts }, '/golf/bookings': { bookings: [] },
  }[path] }));
  axios.post.mockResolvedValue({ data: { id: 'one-tee' } });
  render(<MemoryRouter><GolfPartyPanel courses={[{ id: 'c', name: 'Course', green_fee: 100, cart_fee: 30, currency: 'TRY' }]}
    players={players} timezone="Europe/Istanbul" /></MemoryRouter>);
  const dateInput = screen.getByLabelText('Oyun Tarihi');
  fireEvent.input(dateInput, { target: { value: '2026-12-03' } });
  await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/golf/tee-sheet', { params: { course_id: 'c', date: '2026-12-03' } }));
  await screen.findByRole('option', { name: '07:10 · 4 kişilik yer' });
  fireEvent.change(screen.getByLabelText(/Başlangıç Saati/), { target: { value: tee } });
  for (let i = 0; i < 4; i++) {
    fireEvent.change(screen.getByRole('combobox', { name: new RegExp(`^Oyuncu ${i + 1}(?:Oyuncu seçin|$)`) }), { target: { value: players[i].id } });
    fireEvent.change(screen.getByLabelText(new RegExp(`Oyuncu ${i + 1} folyosu`)), { target: { value: accounts[i].folio_id } });
  }
  fireEvent.change(screen.getByLabelText('Oyuncu 1 golf arabası sayısı'), { target: { value: '1' } });
  const save = screen.getByRole('button', { name: 'Grup Rezervasyonunu Kaydet' });
  fireEvent.change(screen.getByLabelText('Oyuncu 2 golf arabası sayısı'), { target: { value: '4' } });
  expect(save).toBeDisabled();
  fireEvent.submit(save.closest('form'));
  expect(axios.post).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('Oyuncu 2 golf arabası sayısı'), { target: { value: '0' } });
  // A native date picker can still contain an uncommitted edit when the form submits.
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(dateInput, '2026-12-04');
  fireEvent.submit(save.closest('form'));
  expect(axios.post).not.toHaveBeenCalled();
  await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/golf/tee-sheet', { params: { course_id: 'c', date: '2026-12-04' } }));
  fireEvent.input(dateInput, { target: { value: '2026-12-03' } });
  await waitFor(() => expect(dateInput).toHaveAttribute('value', '2026-12-03'));
  await waitFor(() => expect(screen.getByLabelText(/Başlangıç Saati/)).toBeEnabled());
  fireEvent.change(screen.getByLabelText(/Başlangıç Saati/), { target: { value: tee } });
  fireEvent.click(save);
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/golf/bookings', expect.objectContaining({
    tee_time: tee, expected_price: 430, party_size: 4, cart_count: 1, request_id: expect.any(String),
    payer_accounts: accounts.map((a, i) => ({ reservation_id: a.reservation_id, folio_id: a.folio_id, player_id: players[i].id, cart_count: i === 0 ? 1 : 0 })),
  })));
});
