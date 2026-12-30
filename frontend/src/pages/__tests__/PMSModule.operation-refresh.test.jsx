import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), put: vi.fn() } }));
const { translate, hasModule } = vi.hoisted(() => ({ translate: (key, options) => typeof options === 'string' ? options : options?.defaultValue || key, hasModule: () => true }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: translate, i18n: { language: 'tr' } }) }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() } }));
vi.mock('@/components/Layout', () => ({ default: ({ children }) => <main>{children}</main> }));
vi.mock('@/context/EntitlementContext', () => ({ useEntitlements: () => ({ hasModule }) }));
vi.mock('@/config/navItems', () => ({ NAV_ITEMS: [] }));
vi.mock('@/components/GlobalSearch', () => ({ default: () => null }));
vi.mock('@/utils/moduleAccess', async (importOriginal) => ({
  ...await importOriginal(), canAccessPmsTab: () => true, canAccessNavItem: () => true,
}));
vi.mock('@/components/pms/FrontdeskTab', () => ({ default: ({ inhouse, setReservationDetailId }) => (
  <section data-testid="board">{inhouse.map(row => row.guest_name).join(',')}
    <button type="button" onClick={() => setReservationDetailId('b1')}>Rezervasyonu aç</button>
  </section>
) }));
vi.mock('@/components/pms/BookingsTab', () => ({ default: () => <section>Rezervasyon listesi</section> }));
vi.mock('@/pages/ReservationDetailModal', () => ({ default: ({ onClose, onOperationComplete }) => (
  <section role="dialog" aria-label="Rezervasyon">
    <button type="button" onClick={() => onOperationComplete({ operation: 'checked_in' })}>İşlem bitti</button>
    <button type="button" onClick={onClose}>Paneli kapat</button>
  </section>
) }));
import PMSModule from '../PMSModule';

let guestName;
const reads = prefix => axios.get.mock.calls.filter(([url]) => url.startsWith(prefix)).length;

beforeEach(() => {
  guestName = 'Önceki durum';
  window.location.hash = 'frontdesk';
  axios.get.mockReset().mockImplementation(url => {
    if (url === '/night-audit/business-date') return Promise.resolve({ data: { business_date: '2026-12-28' } });
    if (url === '/frontdesk/inhouse') return Promise.resolve({ data: [{ id: 'b1', guest_name: guestName }] });
    return Promise.resolve({ data: [] });
  });
});
afterEach(() => { cleanup(); window.location.hash = ''; });

const mount = async () => {
  render(<MemoryRouter><PMSModule tenant={{ id: 't1', subscription_plan: 'core_small_hotel' }}
    user={{ id: 'u1', role: 'admin', effective_permissions: ['view_bookings'] }} /></MemoryRouter>);
  await waitFor(() => expect(screen.getByTestId('board')).toHaveTextContent('Önceki durum'));
};

it('updates the front desk board after an operation in the reservation panel', async () => {
  await mount();
  fireEvent.click(screen.getByRole('button', { name: 'Rezervasyonu aç' }));
  guestName = 'Giriş yapan misafir';
  fireEvent.click(await screen.findByRole('button', { name: 'İşlem bitti' }));
  await waitFor(() => expect(screen.getByTestId('board')).toHaveTextContent('Giriş yapan misafir'));
});

it('updates both the reservation and front desk lists when the panel closes', async () => {
  await mount();
  fireEvent.click(screen.getByRole('button', { name: 'Rezervasyonu aç' }));
  const bookingReads = reads('/pms/bookings?');
  guestName = 'Oda değişti';
  fireEvent.click(await screen.findByRole('button', { name: 'Paneli kapat' }));
  await waitFor(() => expect(screen.getByTestId('board')).toHaveTextContent('Oda değişti'));
  expect(reads('/pms/bookings?')).toBe(bookingReads + 1);
  expect(screen.queryByRole('dialog', { name: 'Rezervasyon' })).not.toBeInTheDocument();
});

it('refreshes the front desk board with the Yenile button', async () => {
  await mount();
  guestName = 'Güncel misafir';
  fireEvent.click(screen.getByRole('button', { name: 'Yenile' }));
  await waitFor(() => expect(screen.getByTestId('board')).toHaveTextContent('Güncel misafir'));
});
