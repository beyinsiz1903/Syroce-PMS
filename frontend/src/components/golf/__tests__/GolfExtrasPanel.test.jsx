import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import GolfExtrasPanel from '../GolfExtrasPanel';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() } }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock('@/components/spa/SpaExtrasPanels', () => ({ ActivityRequestsPanel: () => null }));

const items = [{ id: 'clubs', name: 'Sopa seti A', kind: 'club_set', price: '750', currency: 'TRY' },
  { id: 'cad', name: 'Caddie hizmeti', kind: 'caddie', price: '1000', currency: 'TRY' }];
const account = (n, extra = {}) => ({
  folio_id: `f${n}`, reservation_id: `r${n}`, room_number: `10${n}`, booking_number: `SYR-${n}`, folio_number: `F-${n}`, currency: 'TRY', ...extra,
});
const tee = { id: 'tee', lead_player: 'Ada', tee_time: '2027-01-04T06:00:00+00:00', status: 'confirmed', currency: 'TRY' };
let booking;
let accounts;

beforeEach(() => {
  vi.clearAllMocks();
  accounts = [];
  axios.get.mockImplementation(async (path) => ({ data: {
    '/golf/rental-items': { items }, '/golf/caddies': { caddies: [{ id: 'ali', name: 'Ali' }] },
    '/golf/bookings': { bookings: [booking] }, '/golf/bookings/tee/rentals': { rentals: [] },
    '/golf/bookings/tee/accounts': { accounts },
  }[path] }));
  axios.post.mockResolvedValue({ data: {} });
});
afterEach(() => cleanup());

async function openBooking() {
  render(<GolfExtrasPanel courses={[]} timezone="Europe/Istanbul" />);
  await screen.findByRole('button', { name: 'Rezervasyona kiralama' });
  fireEvent.change(screen.getByLabelText('Gün'), { target: { value: '2027-01-04' } });
  await screen.findByRole('option', { name: /Ada/ });
  fireEvent.change(screen.getByLabelText('Tee rezervasyonu'), { target: { value: 'tee' } });
  await screen.findByRole('option', { name: 'Sopa seti A' });
}
const pick = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const submit = () => fireEvent.submit(screen.getByRole('button', { name: 'Ekle' }).closest('form'));

it('adds a caddie for an in-house guest on their only open folio', async () => {
  booking = { ...tee, reservation_id: 'r1' };
  accounts = [account(1)];
  await openBooking();
  await waitFor(() => expect(screen.getByLabelText('Hesap')).toHaveValue('f1'));
  pick('Kalem', 'cad');
  pick('Caddie', 'ali');
  submit();
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/golf/bookings/tee/rentals', {
    item_id: 'cad', quantity: 1, caddie_id: 'ali', reservation_id: 'r1', folio_id: 'f1', request_id: expect.any(String),
  }));
});

it('makes staff choose when the guest has several open folios', async () => {
  booking = { ...tee, reservation_id: 'r1' };
  accounts = [account(1), { ...account(1), folio_id: 'f1b', folio_number: 'F-1B' }];
  await openBooking();
  await screen.findByRole('option', { name: /F-1B/ });
  expect(screen.getByLabelText('Hesap')).toHaveValue('');
  pick('Kalem', 'clubs');
  submit();
  expect(axios.post).not.toHaveBeenCalled();
  pick('Hesap', 'f1b');
  submit();
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/golf/bookings/tee/rentals',
    expect.objectContaining({ reservation_id: 'r1', folio_id: 'f1b' })));
});

it('lets a group pick the player who pays', async () => {
  const payers = [{ player_name: 'Ada', reservation_id: 'r1', folio_id: 'f1' }, { player_name: 'Can', reservation_id: 'r2', folio_id: 'f2' }];
  booking = { ...tee, payer_accounts: payers };
  accounts = [account(1, { player_name: 'Ada' }), account(2, { player_name: 'Can' })];
  await openBooking();
  await screen.findByRole('option', { name: /Can · Oda 102/ });
  expect(screen.getByLabelText('Hesap')).toHaveValue('');
  expect(screen.queryByText(/dış misafir satışı/)).not.toBeInTheDocument();
  pick('Kalem', 'clubs');
  pick('Hesap', 'f2');
  submit();
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/golf/bookings/tee/rentals',
    expect.objectContaining({ reservation_id: 'r2', folio_id: 'f2' })));
});

it('says when the guest has no open account and still allows a separate sale', async () => {
  booking = { ...tee, reservation_id: 'r1' };
  await openBooking();
  expect(await screen.findByText(/açık oda hesabı yok/)).toBeInTheDocument();
  pick('Kalem', 'clubs');
  submit();
  expect(axios.post).not.toHaveBeenCalled();
  pick('Hesap', 'separate');
  submit();
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/golf/bookings/tee/rentals',
    expect.objectContaining({ reservation_id: null, folio_id: null })));
});

it('keeps walk-in rentals as a separate sale without asking for a room', async () => {
  booking = tee;
  await openBooking();
  expect(screen.queryByLabelText('Hesap')).not.toBeInTheDocument();
  expect(screen.getByText(/dış misafir satışı/)).toBeInTheDocument();
  pick('Kalem', 'clubs');
  submit();
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/golf/bookings/tee/rentals',
    expect.objectContaining({ item_id: 'clubs', reservation_id: null, folio_id: null })));
  expect(axios.get).not.toHaveBeenCalledWith('/golf/bookings/tee/accounts');
});
