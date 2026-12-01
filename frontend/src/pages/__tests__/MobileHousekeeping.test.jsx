import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import MobileHousekeeping from '@/pages/MobileHousekeeping';
import tr from '@/locales/tr.json';

vi.mock('axios', () => ({ default: { get: vi.fn(), put: vi.fn() } }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key, fallback) => key.split('.').reduce((value, part) => value?.[part], tr) ?? fallback ?? key,
  }),
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() } }));

const room = { id: 'r1', room_number: '101', room_type: 'Standard', status: 'occupied', housekeeping_status: 'dirty' };
const housekeeper = { role: 'housekeeping', effective_permissions: ['view_hk_board', 'update_room_status'] };

const mount = (user = housekeeper) => render(<MemoryRouter><MobileHousekeeping user={user} /></MemoryRouter>);

beforeEach(() => {
  axios.get.mockImplementation(async (path) => {
    if (path === '/pms/housekeeping/rooms') return { data: { rooms: [room], summary: { dirty: 1 } } };
    throw new Error('The optional section is unavailable');
  });
  axios.put.mockResolvedValue({ data: { updated_count: 1, conflicted_room_ids: [] } });
});
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it('shows the housekeeping status of occupied rooms when ancillary requests fail', async () => {
  mount();
  fireEvent.click(await screen.findByRole('button', { name: /Kirli Odalar/ }));
  expect(screen.getByText('Oda 101')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Başla' })).toBeVisible();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Toplu İşlem Modu' })).not.toBeInTheDocument();
});

it('updates only housekeeping status through the dedicated single-room operation', async () => {
  mount();
  fireEvent.click(await screen.findByRole('button', { name: /Kirli Odalar/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Başla' }));
  fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Onayla' }));
  await waitFor(() => expect(axios.put).toHaveBeenCalledExactlyOnceWith(
    '/pms/housekeeping/rooms/r1/status', { status: 'cleaning' },
  ));
});

it('lets a permitted administrator update a batch using the protected bulk operation', async () => {
  mount({ role: 'admin', effective_permissions: ['system_settings'] });
  fireEvent.click(await screen.findByRole('button', { name: 'Toplu İşlem Modu' }));
  fireEvent.click(screen.getByRole('button', { name: /Kirli Odalar/ }));
  fireEvent.click(screen.getByRole('checkbox', { name: '101 numaralı odayı seç' }));
  fireEvent.click(screen.getByRole('button', { name: 'Temiz', exact: true }));
  await waitFor(() => expect(axios.put).toHaveBeenCalledExactlyOnceWith(
    '/pms/housekeeping/rooms/bulk-status', null, { params: { room_ids: ['r1'], status: 'clean' } },
  ));
});

it('reports a room list failure without displaying invented zero counts', async () => {
  axios.get.mockRejectedValue(new Error('Unavailable'));
  mount();
  expect(await screen.findByRole('alert')).toHaveTextContent('Oda durumları yüklenemedi');
  expect(screen.queryByText('Kirli', { selector: 'span' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Yenile' })).toBeVisible();
});

it('labels a photo room by its housekeeping status even while the room is occupied', async () => {
  mount();
  fireEvent.click(await screen.findByRole('button', { name: 'Fotoğraf' }));
  expect(screen.getByRole('combobox', { name: 'Oda Seç' })).toHaveValue('r1');
  expect(screen.getByRole('option', { name: 'Oda 101 • Kirli' })).toBeVisible();
});
