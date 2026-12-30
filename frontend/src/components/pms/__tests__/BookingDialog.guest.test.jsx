import { useState } from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import BookingDialog from '../BookingDialog';
import tr from '@/locales/tr.json';

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('axios', () => ({ default: { get, put, post: vi.fn() } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key, fallback) => key.split('.').reduce((o, k) => o?.[k], tr) || fallback || key }) }));

const room = { id: 'r1', room_number: '101', room_type: 'Standart', available: true };
const sevda = { id: 'g1', name: 'Sevda Örnek', email: 'sevda@example.test', phone: '05320001122' };
let search;

function Harness({ initial = {}, guests = [], onCreate, onOpenDialog = vi.fn() }) {
  const [newBooking, setNewBooking] = useState({ check_in: '2027-01-13', check_out: '2027-01-15', currency: 'TRY', children: 0, guest_id: '', ...initial });
  return <>
    <output data-testid="guest-id">{newBooking.guest_id}</output>
    <BookingDialog open onClose={vi.fn()} guests={guests} rooms={[room]} companies={[]} ratePlans={[]} packages={[]}
      newBooking={newBooking} setNewBooking={setNewBooking}
      multiRoomBooking={[{ id: 'line', room_id: 'r1', adults: 1, children: 0, total_amount: 190 }]}
      handleCreateBooking={onCreate} updateMultiRoomField={vi.fn()} addRoomToMultiBooking={vi.fn()} setOpenDialog={onOpenDialog} isLite />
  </>;
}

const submit = () => screen.getByRole('button', { name: 'Rezervasyonu oluştur' });
const searchBox = () => screen.getByTestId('booking-dialog-guest-search');
const ready = () => waitFor(() => expect(submit()).toBeEnabled());

beforeEach(() => {
  search = vi.fn(async () => ({ data: [sevda] }));
  put.mockReset(); put.mockResolvedValue({ data: {} });
  get.mockReset();
  get.mockImplementation((url, config) => {
    if (url === '/pms/rooms/availability') return Promise.resolve({ data: [room] });
    if (url === '/pms/guests/search') return search(config);
    if (url.startsWith('/kbs/guests/')) return Promise.resolve({ data: { ready: false, missing_fields: ['id_number'] } });
    return Promise.resolve({ data: [] });
  });
});
afterEach(cleanup);

it.each(['Sevda', 'sevda@example.test'])('finds and selects a saved guest by %s', async term => {
  render(<Harness onCreate={vi.fn()} />); await ready();
  fireEvent.change(searchBox(), { target: { value: term } });
  fireEvent.click(await screen.findByText('Sevda Örnek'));
  expect(search).toHaveBeenCalledWith(expect.objectContaining({ params: { q: term, limit: 10 } }));
  expect(screen.getByTestId('guest-id')).toHaveTextContent('g1');
});

it('shows already loaded guests at once and keeps them when the server search fails', async () => {
  search.mockRejectedValue(new Error('offline'));
  render(<Harness guests={[sevda]} onCreate={vi.fn()} />); await ready();
  fireEvent.change(searchBox(), { target: { value: 'sevda ornek' } });
  expect(screen.getByText('Sevda Örnek')).toBeInTheDocument();
  expect(await screen.findByTestId('booking-dialog-guest-search-failed')).toHaveTextContent('tamamlanamadı');
  expect(screen.getByText('Sevda Örnek')).toBeInTheDocument();
  search.mockResolvedValue({ data: [sevda] });
  fireEvent.click(screen.getByRole('button', { name: 'Yeniden ara' }));
  await waitFor(() => expect(screen.queryByTestId('booking-dialog-guest-search-failed')).not.toBeInTheDocument());
});

it('saves a new guest reservation without any identity number', async () => {
  const onCreate = vi.fn();
  render(<Harness onCreate={onCreate} />); await ready();
  fireEvent.change(searchBox(), { target: { value: 'Yeni Misafir' } });
  expect(screen.queryByTestId('booking-dialog-blockers')).not.toBeInTheDocument();
  expect(submit()).toBeEnabled();
  fireEvent.click(submit());
  await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(1));
  expect(onCreate.mock.calls[0].slice(1)).toEqual(['Yeni Misafir', {}]);
  expect(put).not.toHaveBeenCalled();
});

it('saves a selected guest without identity and does not touch the guest card', async () => {
  const onCreate = vi.fn();
  render(<Harness initial={{ guest_id: 'g1', guest_profile: sevda }} onCreate={onCreate} />); await ready();
  expect(screen.getByTestId('booking-dialog-selected-guest')).toHaveTextContent('Sevda Örnek');
  fireEvent.click(submit());
  await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(1));
  expect(onCreate.mock.calls[0][1]).toBeNull();
  expect(put).not.toHaveBeenCalled();
});

it('preselects the guest by id from the loaded list', async () => {
  render(<Harness initial={{ guest_id: 'g1' }} guests={[sevda]} onCreate={vi.fn()} />);
  await waitFor(() => expect(screen.getByTestId('booking-dialog-selected-guest')).toHaveTextContent('Sevda Örnek'));
});

it('says why saving is blocked', async () => {
  render(<Harness initial={{ check_out: '' }} onCreate={vi.fn()} />);
  expect(submit()).toBeDisabled();
  expect(screen.getByTestId('booking-dialog-blockers')).toHaveTextContent('Giriş ve çıkış tarihlerini girin.');
});
