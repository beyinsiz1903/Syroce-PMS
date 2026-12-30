import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import { toast } from 'sonner';
import HRHub from '@/pages/HRHub';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), isCancel: () => false } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key) => key }) }));
const { hasFeature } = vi.hoisted(() => ({ hasFeature: vi.fn() }));
vi.mock('@/context/EntitlementContext', () => ({
  useEntitlements: () => ({ hasFeature }),
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock('@/lib/dialogs', () => ({ promptDialog: vi.fn(async () => 'QA'), confirmDialog: vi.fn() }));

beforeEach(() => {
  vi.clearAllMocks();
  hasFeature.mockReturnValue(true);
  axios.post.mockReset();
  axios.get.mockImplementation(async (url) => {
    if (url === '/hr/staff') return { data: { staff: [{ id: 'qa', name: 'QA Test Personeli' }], total: 1, total_pages: 1 } };
    if (url === '/hr/leave-requests') return { data: { items: [], total: 0, counts: { pending: 17, approved: 23, rejected: 11 } } };
    if (url === '/hr/leave-balance/qa') return { data: { annual: { entitlement: 19, carry_over: 0, used: 2, remaining: 17 } } };
    if (url === '/hr/overtime-requests') return { data: { items: [], counts: { pending: 9, approved: 0, rejected: 0 } } };
    return { data: { items: [], records: [], summary: [] } };
  });
});
afterEach(cleanup);

it.each([false, true])('submits overtime and preserves input on API failure: %s', async (fails) => {
  const user = userEvent.setup();
  if (fails) axios.post.mockRejectedValue({ response: { data: { detail: 'Yetkiniz yok' } } });
  else axios.post.mockResolvedValue({ data: { success: true } });
  render(<MemoryRouter><HRHub /></MemoryRouter>);
  await user.click(screen.getByRole('tab', { name: /Mesai Onayı/ }));
  const staffSelect = screen.getByLabelText('Personel', { exact: true });
  await within(staffSelect).findByRole('option', { name: 'QA Test Personeli' });
  await user.selectOptions(staffSelect, 'qa');
  fireEvent.change(screen.getByLabelText('Mesai Tarihi'), { target: { value: '2026-09-11' } });
  fireEvent.change(screen.getByLabelText('Mesai Süresi (saat)'), { target: { value: '1.5' } });
  await user.click(screen.getByLabelText('Mesai Gerekçesi'));
  await user.paste('QA mesai testi');
  const previousLoads = axios.get.mock.calls.filter(([url]) => url === '/hr/overtime-requests').length;
  await user.click(screen.getByRole('button', { name: 'Mesai Talebi Oluştur' }));
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/hr/overtime-request', {
    staff_id: 'qa', work_date: '2026-09-11', hours: 1.5, reason: 'QA mesai testi',
  }));
  if (fails) {
    expect(toast.error).toHaveBeenCalledWith('Yetkiniz yok');
    expect(screen.getByLabelText('Mesai Gerekçesi')).toHaveValue('QA mesai testi');
  } else {
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Mesai talebi oluşturuldu'));
    expect(screen.getByLabelText('Mesai Gerekçesi')).toHaveValue('');
    expect(axios.get.mock.calls.filter(([url]) => url === '/hr/overtime-requests').length).toBeGreaterThan(previousLoads);
  }
// These routed integration tests mount the full HR workspace under CI coverage.
}, 15000);

it('renders staff balances and server leave counts in the routed HR screen', async () => {
  render(<MemoryRouter><HRHub /></MemoryRouter>);
  await userEvent.click(screen.getByRole('tab', { name: 'İzin', exact: true }));
  const staffRow = await screen.findByRole('row', { name: /QA Test Personeli/ });
  await waitFor(() => expect(within(staffRow).getByText('17 gün')).toBeInTheDocument());
  expect(screen.queryByText('Personel yok')).not.toBeInTheDocument();
  expect(screen.getByText('23')).toBeInTheDocument();
  expect(screen.getByText('11')).toBeInTheDocument();
});

it('loads overtime on entry and again on re-entry', async () => {
  render(<MemoryRouter><HRHub /></MemoryRouter>);
  await userEvent.click(screen.getByRole('tab', { name: 'Mesai Onayı' }));
  await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/hr/overtime-requests'));
  expect(within(screen.getByRole('tabpanel', { name: /Mesai Onayı/ })).getByText('9')).toBeInTheDocument();
  await userEvent.click(screen.getByRole('tab', { name: 'İzin', exact: true }));
  await userEvent.click(screen.getByRole('tab', { name: /Mesai Onayı/ }));
  await waitFor(() => expect(axios.get.mock.calls.filter(([url]) => url === '/hr/overtime-requests')).toHaveLength(2));
  await userEvent.click(screen.getByTestId('btn-refresh-hr'));
  await waitFor(() => expect(axios.get.mock.calls.filter(([url]) => url === '/hr/overtime-requests')).toHaveLength(3));
});

it('loads saved payroll runs without requiring a new preview', async () => {
  render(<MemoryRouter><HRHub /></MemoryRouter>);
  await userEvent.click(screen.getByRole('tab', { name: 'Bordro', exact: true }));
  await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/hr/payroll/runs', { params: { month: expect.stringMatching(/^\d{4}-\d{2}$/) } }));
});

it('shows deducted leave days next to calendar days and says both after approval', async () => {
  const originalGet = axios.get.getMockImplementation();
  axios.get.mockImplementation((url, ...args) => (url === '/hr/leave-requests'
    ? Promise.resolve({ data: { total: 2, counts: { pending: 0, approved: 0, rejected: 0 }, items: [
      { id: 'yil', staff_name: 'Yılbaşı İzni', leave_type: 'annual', start_date: '2026-12-31', end_date: '2027-01-04', total_days: 5, chargeable_days: 3, status: 'dept_approved' },
      { id: 'rapor', staff_name: 'Raporlu Personel', leave_type: 'sick', start_date: '2026-12-28', end_date: '2026-12-29', total_days: 2, chargeable_days: 2, status: 'approved' },
    ] } })
    : originalGet(url, ...args)));
  axios.post.mockResolvedValue({ data: { success: true, status: 'approved', on_leave_shifts_created: 5, total_days: 5, chargeable_days: 3 } });

  render(<MemoryRouter initialEntries={['/hr?tab=leave']}><HRHub user={{ role: 'admin' }} /></MemoryRouter>);

  const row = await screen.findByRole('row', { name: /Yılbaşı İzni/ });
  expect(within(row).getByText('3')).toBeInTheDocument();
  expect(within(row).getByText('5 takvim günü')).toBeInTheDocument();
  expect(within(screen.getByRole('row', { name: /Raporlu Personel/ })).queryByText(/takvim günü/)).not.toBeInTheDocument();
  expect(screen.queryByText(/POST \/hr/)).not.toBeInTheDocument();

  await userEvent.click(within(row).getByTestId('btn-hr-final-yil'));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(
    'İzin onaylandı • izinden 3 gün düşüldü, vardiya planında 5 takvim günü kapatıldı',
  ));
});

it('says the staff list is loading instead of empty, then shows Turkish department names', async () => {
  const pendingStaff = [];
  const originalGet = axios.get.getMockImplementation();
  axios.get.mockImplementation((url, ...args) => {
    if (url === '/hr/staff') return new Promise((resolve) => { pendingStaff.push(resolve); });
    if (url === '/hr/attendance/records') return Promise.resolve({ data: { records: [
      { id: 'r1', staff_id: 'qa', staff_name: 'Kayıtlı Personel', department: 'front_desk', date: '2026-12-30', clock_in: '2026-12-30T05:00:00+00:00' },
    ], range: {} } });
    return originalGet(url, ...args);
  });

  render(<MemoryRouter><HRHub /></MemoryRouter>);

  expect(screen.getByRole('option', { name: 'Personel yükleniyor…' })).toBeInTheDocument();
  expect(screen.queryByText('Personel listesi boş')).not.toBeInTheDocument();
  expect(within(await screen.findByRole('row', { name: /Kayıtlı Personel/ })).getByText('Resepsiyon')).toBeInTheDocument();

  await act(async () => pendingStaff.forEach((resolve) => resolve({ data: { staff: [] } })));
  expect(await screen.findByText('Personel listesi boş')).toBeInTheDocument();
});

function CurrentSearch() {
  return <output data-testid="hr-search">{useLocation().search}</output>;
}

it('opens advances from payroll and loads the requests for the selected panel', async () => {
  render(<MemoryRouter initialEntries={['/hr?tab=payroll']}><HRHub /><CurrentSearch /></MemoryRouter>);

  expect(screen.getByRole('tab', { name: 'Bordro', selected: true })).toBeInTheDocument();
  expect(axios.get).not.toHaveBeenCalledWith('/hr/advances');

  await userEvent.click(screen.getByRole('tab', { name: 'Avanslar' }));

  const panel = await screen.findByRole('tabpanel', { name: 'Avanslar' });
  expect(await within(panel).findByText('Kayıtlı avans talebi bulunmuyor.')).toBeInTheDocument();
  expect(screen.getByTestId('hr-search')).toHaveTextContent('?tab=advances');
  expect(axios.get).toHaveBeenCalledWith('/hr/advances');
});

it('opens the advances panel from its URL', async () => {
  render(<MemoryRouter initialEntries={['/hr?tab=advances']}><HRHub /></MemoryRouter>);
  expect(screen.getByRole('tab', { name: 'Avanslar', selected: true })).toBeInTheDocument();
  expect(await screen.findByRole('heading', { name: 'Avans Talepleri' })).toBeInTheDocument();
});

it('returns to attendance when advances is linked without the payroll feature', async () => {
  hasFeature.mockImplementation((_module, feature) => feature !== 'payroll');
  render(<MemoryRouter initialEntries={['/hr?tab=advances']}><HRHub /></MemoryRouter>);

  expect(await screen.findByRole('tab', { name: 'Devam', selected: true })).toBeInTheDocument();
  expect(screen.queryByRole('tab', { name: 'Avanslar' })).not.toBeInTheDocument();
  expect(axios.get).not.toHaveBeenCalledWith('/hr/advances');
});

it('keeps recruitment mutations hidden for a read-only HR/finance session', async () => {
  const originalGet = axios.get.getMockImplementation();
  axios.get.mockImplementation((url, ...args) => {
    if (url === '/hr/job-postings') {
      return Promise.resolve({ data: { items: [{ id: 'job-ro', title: 'Salt Okunur Pozisyon', department: 'front_desk', status: 'active', applicants_count: 1 }] } });
    }
    if (url === '/hr/job-postings/job-ro/applicants') {
      return Promise.resolve({ data: { items: [{ id: 'candidate-ro', name: 'Aday Görüntüleme', status: 'interview' }], counts: { interview: 1 } } });
    }
    return originalGet(url, ...args);
  });

  render(<MemoryRouter><HRHub user={{ role: 'finance', granted_permissions: [] }} /></MemoryRouter>);
  await userEvent.click(screen.getByRole('tab', { name: 'Personel Talebi' }));
  expect(screen.queryByText('Yeni Personel Talebi')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: "Talep Oluştur (HR'a Gönder)" })).not.toBeInTheDocument();
  const row = await screen.findByRole('row', { name: /Salt Okunur Pozisyon/ });
  await userEvent.click(within(row).getByRole('button', { name: 'Adayları Gör' }));

  expect(await screen.findByTestId('hr-readonly-notice')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Adayı Kaydet' })).not.toBeInTheDocument();
  expect(screen.getByText('Görüşme')).toBeInTheDocument();
});

it.each([['Onayla', 'approve', 'active', 'Açık'], ['Reddet', 'reject', 'rejected', 'Reddedildi']])(
  'refreshes the actual routed job list before reporting %s success', async (button, action, status, label) => {
    let resolveRefresh;
    let decided = false;
    const originalGet = axios.get.getMockImplementation();
    const job = { id: 'job-qa', title: 'QA Pozisyon', status: 'pending_approval' };
    axios.get.mockImplementation((url, ...args) => {
      if (url !== '/hr/job-postings') return originalGet(url, ...args);
      if (!decided) return Promise.resolve({ data: { items: [job] } });
      return new Promise((resolve) => { resolveRefresh = resolve; });
    });
    axios.post.mockImplementation(async () => { decided = true; return { data: {} }; });
    render(<MemoryRouter><HRHub /></MemoryRouter>);
    await userEvent.click(screen.getByRole('tab', { name: 'Personel Talebi' }));
    const row = await screen.findByRole('row', { name: /QA Pozisyon/ });
    await userEvent.click(within(row).getByRole('button', { name: button, exact: true }));
    await waitFor(() => expect(resolveRefresh).toBeTypeOf('function'));
    expect(axios.post).toHaveBeenCalledWith(`/hr/job-posting/job-qa/${action}`, { note: 'QA' });
    expect(toast.success).not.toHaveBeenCalled();
    await act(async () => resolveRefresh({ data: { items: [{ ...job, status }] } }));
    expect(within(row).getByText(label)).toBeInTheDocument();
    expect(toast.success).toHaveBeenCalled();
  }
);
