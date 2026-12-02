import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterAll, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import SpaDiningPackages from '../SpaDiningPackages';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
vi.mock('@/components/MaybeLayout', () => ({ default: ({ children }) => children }));
const pkg = { id: 'zen', name: 'Zen & Dine', price: 3200, currency: 'TRY', tax_tariff: { id: 'approved' } };
const catalog = { packages: [pkg], business_date: '2026-11-15', can_manage_tariffs: false, can_schedule: true };
const resources = { timezone: 'Europe/Istanbul', therapists: [{ id: 't', name: 'Terapist A' }], rooms: [{ id: 'r', name: 'Spa A' }],
  tables: [{ id: 'table', outlet_id: 'o', table_number: '8', outlet_name: 'Restoran A' }], stays: [] };
function mockHotel(current = catalog) {
  const responses = { '/spa-dining/packages': current, '/spa-dining/resources': resources, '/spa-dining/bookings': { bookings: [] },
    '/frontdesk/inhouse': [{ id: 'stay', status: 'checked_in', currency: 'TRY', room_number: '105', guest_name: 'Test Konuk' }],
    '/folio/booking/stay': ['first', 'second'].map(id => ({ id, booking_id: 'stay', status: 'open', currency: 'TRY', folio_number: id })) };
  axios.get.mockImplementation(path => Promise.resolve({ data: responses[path] }));
}
beforeAll(() => vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} }));
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => { vi.clearAllMocks(); axios.post.mockResolvedValue({ data: {} }); });
const change = (field, value) => fireEvent.change(field, { target: { value } });

it('keeps the edited facility-local time and uses only the chosen folio and quoted tariff', async () => {
  mockHotel(); render(<SpaDiningPackages embedded />);
  const table = await screen.findByRole('option', { name: 'Restoran A · Masa 8' });
  change(screen.getByPlaceholderText('Örn: Jane Doe'), 'Test Konuk');
  change(screen.getByLabelText('Terapist'), 't');
  change(screen.getByLabelText('Terapi odası'), 'r');
  change(screen.getByLabelText('Restoran ve masa'), table.value);
  const start = screen.getByLabelText('Başlangıç Zamanı (SPA)');
  fireEvent.input(start, { target: { value: '2026-11-15T15:30' } });
  fireEvent.click(screen.getByRole('switch'));
  expect(start).toHaveValue('2026-11-15T15:30');
  await screen.findByRole('option', { name: /Test Konuk/ });
  change(screen.getByLabelText('Konaklayan misafir'), 'stay');
  await screen.findByRole('option', { name: /second/ });
  const complete = screen.getByRole('button', { name: 'Rezervasyonu Tamamla' });
  expect(complete).toBeDisabled();
  change(screen.getByLabelText('Masrafın yazılacağı hesap'), 'second');
  fireEvent.click(complete);
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/spa-dining/bookings', expect.objectContaining({
    reservation_id: 'stay', folio_id: 'second', expected_tariff_id: 'approved', starts_at: '2026-11-15T12:30:00.000Z' })));
});

it('blocks unpriced room charges and lets finance set an evidenced tariff without access to stay data', async () => {
  mockHotel({ ...catalog, packages: [{ ...pkg, tax_tariff: null }] });
  const view = render(<SpaDiningPackages embedded />);
  await screen.findByRole('option', { name: /Zen & Dine/ });
  fireEvent.click(screen.getByRole('switch'));
  expect(await screen.findByRole('alert')).toHaveTextContent('KDV tarifesini');
  expect(screen.getByRole('button', { name: 'Rezervasyonu Tamamla' })).toBeDisabled();
  view.unmount();
  mockHotel({ ...catalog, can_manage_tariffs: true, can_schedule: false });
  axios.get.mockClear();
  render(<SpaDiningPackages embedded />);
  fireEvent.click(await screen.findByText('Paket KDV tarifesi'));
  expect(screen.queryByRole('switch')).not.toBeInTheDocument();
  expect(axios.get).toHaveBeenCalledTimes(1);
  for (const [label, value] of [['Spa brüt bedeli (TRY)', '1920'], ['Spa KDV oranı (%)', '20'],
    ['Restoran KDV oranı (%)', '10'], ['Tarifenin dayanağı', 'Synthetic finance tariff']]) change(screen.getByLabelText(label), value);
  fireEvent.click(screen.getByRole('button', { name: 'Tarihli tarifeyi kaydet' }));
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/spa-dining/packages/zen/tax-tariffs', {
    currency: 'TRY', valid_from: '2026-11-15', spa_gross: '1920', spa_vat_rate: '20', dining_vat_rate: '10', reference: 'Synthetic finance tariff' }));
});
