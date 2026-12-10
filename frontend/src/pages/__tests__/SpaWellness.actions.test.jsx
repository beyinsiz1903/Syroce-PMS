import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import { MemoryRouter } from 'react-router-dom';
import { confirmDialog } from '@/lib/dialogs';
import SpaWellness from '@/pages/SpaWellness';
vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), patch: vi.fn() } }));
vi.mock('@/lib/dialogs', () => ({ confirmDialog: vi.fn() }));
vi.mock('@/lib/idle', () => ({ runIdle: fn => { void fn(); } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: key => key }) }));
let appointmentStatus = 'scheduled';
vi.mock('@/context/EntitlementContext', () => ({ useEntitlements: () => ({ getLimit: () => 100, hasFeature: () => true, hasModule: () => true, loading: false, isSuperAdmin: true }) }));
beforeEach(() => {
  vi.clearAllMocks();
  appointmentStatus = 'scheduled';
  axios.get.mockImplementation(async url => {
    if (url === '/spa/appointments') return { data: { appointments: [{
      id: 'a', guest_name: 'Şule Acar', status: appointmentStatus, starts_at: '2026-11-12T12:00:00Z',
      therapist_id: 't1', price: 1000, currency: 'TRY',
    }] } };
    if (url === '/spa/daily-summary') return { data: { timezone: 'Europe/Istanbul', total: 1 } };
    if (url === '/spa/therapists') return { data: { therapists: [{ id: 't1', name: 'Ayşe' }, { id: 't2', name: 'Deniz' }] } };
    return { data: {} };
  });
  axios.post.mockResolvedValue({ data: {} });
});
afterEach(cleanup);
const mount = () => render(<MemoryRouter><SpaWellness /></MemoryRouter>);
it('requires explicit completion confirmation before posting a sale', async () => {
  mount();
  const complete = await screen.findByRole('button', { name: 'Şule Acar — Hizmeti tamamla' });
  confirmDialog.mockResolvedValueOnce(false);
  fireEvent.click(complete);
  await waitFor(() => expect(confirmDialog).toHaveBeenCalledTimes(1));
  expect(axios.post).not.toHaveBeenCalled();
  confirmDialog.mockResolvedValueOnce(true);
  fireEvent.click(complete);
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/spa/appointments/a/status', { status: 'completed' }));
  expect(confirmDialog.mock.calls[1][0].message).toContain('satış');
});
it('requests the selected day for the SPA summary', async () => {
  const { container } = mount();
  await screen.findByText('Şule Acar');
  fireEvent.change(container.querySelector('input[type="date"]'), { target: { value: '2026-11-12' } });
  await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/spa/daily-summary', { params: { date: '2026-11-12' } }));
  expect(screen.getByText('Seçilen gün toplamı')).toBeInTheDocument();
});

it('keeps the supported cancellation action available for an in-progress service', async () => {
  appointmentStatus = 'in_progress';
  mount();
  fireEvent.click(await screen.findByRole('button', { name: 'Şule Acar — Randevuyu iptal et' }));
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/spa/appointments/a/status', { status: 'cancelled' }));
  expect(confirmDialog).not.toHaveBeenCalled();
});

it('marks an unstarted appointment as no-show without posting a completed service', async () => {
  mount();
  fireEvent.click(await screen.findByRole('button', { name: 'Şule Acar — Gelmedi olarak işaretle' }));
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/spa/appointments/a/status', { status: 'no_show' }));
  expect(axios.post).toHaveBeenCalledTimes(1);
  expect(confirmDialog).not.toHaveBeenCalled();
});
it.each(['in_progress', 'completed', 'cancelled', 'no_show'])('does not offer no-show for %s appointments', async status => {
  appointmentStatus = status;
  mount();
  await screen.findByText('Şule Acar');
  expect(screen.queryByRole('button', { name: 'Şule Acar — Gelmedi olarak işaretle' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Şule Acar — Randevuyu yeniden planla' })).not.toBeInTheDocument();
});

it('reschedules the same appointment using the hotel time and selected therapist', async () => {
  axios.patch.mockResolvedValueOnce({ data: { id: 'a' } });
  mount();
  const edit = await screen.findByRole('button', { name: 'Şule Acar — Randevuyu yeniden planla' });
  await waitFor(() => expect(edit).toBeEnabled());
  fireEvent.click(edit);
  const time = screen.getByLabelText('Başlangıç tarihi ve saati');
  expect(time).toHaveValue('2026-11-12T15:00');
  fireEvent.change(time, { target: { value: '2026-11-13T16:30' } });
  fireEvent.change(screen.getByLabelText('Terapist', { selector: '#spa-reschedule-therapist' }), { target: { value: 't2' } });
  fireEvent.click(screen.getByRole('button', { name: 'Değişiklikleri kaydet' }));

  await waitFor(() => expect(axios.patch).toHaveBeenCalledWith('/spa/appointments/a/schedule', {
    starts_at: '2026-11-13T13:30:00.000Z', therapist_id: 't2',
  }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Randevuyu yeniden planla' })).not.toBeInTheDocument());
  expect(axios.post).not.toHaveBeenCalled();
});

it('keeps the dialog open with the server conflict when only the therapist changes', async () => {
  axios.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: 'Terapist çakışması: Test' } } });
  mount();
  const edit = await screen.findByRole('button', { name: 'Şule Acar — Randevuyu yeniden planla' });
  await waitFor(() => expect(edit).toBeEnabled());
  fireEvent.click(edit);
  fireEvent.change(screen.getByLabelText('Terapist', { selector: '#spa-reschedule-therapist' }), { target: { value: 't2' } });
  fireEvent.click(screen.getByRole('button', { name: 'Değişiklikleri kaydet' }));

  expect(await screen.findByRole('alert')).toHaveTextContent('Terapist çakışması');
  expect(axios.patch).toHaveBeenCalledWith('/spa/appointments/a/schedule', { therapist_id: 't2' });
  expect(screen.getByRole('dialog', { name: 'Randevuyu yeniden planla' })).toBeInTheDocument();
});
