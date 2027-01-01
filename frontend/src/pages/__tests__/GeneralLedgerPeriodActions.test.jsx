import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import { MemoryRouter } from 'react-router-dom';

import GeneralLedgerModule, { GL_ENDPOINTS } from '@/pages/GeneralLedgerModule';

const renderModule = () => render(<MemoryRouter><GeneralLedgerModule /></MemoryRouter>);

vi.mock('axios', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
  },
}));

const period = (periodNo, status = 'open') => ({
  id: `tenant-A:2026:${periodNo}`,
  name: `2026-${String(periodNo).padStart(2, '0')}`,
  fiscal_year: 2026,
  period_no: periodNo,
  start_date: `2026-${String(periodNo).padStart(2, '0')}-01`,
  end_date: `2026-${String(periodNo).padStart(2, '0')}-28`,
  status,
});

describe('GeneralLedgerModule period action dialogs', () => {
  let periods;
  afterEach(() => vi.restoreAllMocks());

  beforeEach(() => {
    vi.clearAllMocks();
    periods = [period(1)];
    axios.get.mockImplementation((url) => {
      if (url === GL_ENDPOINTS.accounts) return Promise.resolve({ data: { accounts: [] } });
      if (url === GL_ENDPOINTS.trialBalance) return Promise.resolve({ data: { rows: [], totals: { balanced: true } } });
      if (url === GL_ENDPOINTS.periods) return Promise.resolve({ data: { periods } });
      if (url === `${GL_ENDPOINTS.yearEnd}/2026`) return Promise.resolve({ data: { closed: false } });
      return Promise.resolve({ data: {} });
    });
    axios.post.mockResolvedValue({ data: {} });
  });

  it('collects a period-close reason in an application dialog before posting', async () => {
    const user = userEvent.setup();
    const legacyPrompt = vi.spyOn(window, 'prompt');
    renderModule();

    await user.click(screen.getByRole('tab', { name: 'Mali Dönemler' }));
    await user.click(await screen.findByRole('button', { name: 'Dönemi Kapat' }));

    const dialog = within(screen.getByTestId('gl-period-action-dialog'));
    expect(legacyPrompt).not.toHaveBeenCalled();
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.change(dialog.getByLabelText('Gerekçe'), { target: { value: 'Test dönem kapanışı' } });
    fireEvent.click(dialog.getByRole('button', { name: 'Kapat ve Onayla' }));

    await waitFor(() => expect(axios.post).toHaveBeenCalledWith(
      `${GL_ENDPOINTS.periods}/tenant-A:2026:1/close`,
      { reason: 'Test dönem kapanışı' },
    ));
  // Full-coverage CI also mounts the complete ledger and Radix focus scopes.
  // Keep a bounded budget for this integration flow, not a global timeout.
  }, 15000);

  it('collects the year-end reason before creating the closing and carry-forward entries', async () => {
    const user = userEvent.setup();
    periods = Array.from({ length: 12 }, (_, index) => period(index + 1, index < 11 ? 'closed' : 'open'));
    axios.post.mockResolvedValue({ data: { closure: { closing_entry_no: 'YEV-2026-CLOSE' } } });
    renderModule();

    await user.click(screen.getByRole('tab', { name: 'Mali Dönemler' }));
    await user.click(await screen.findByRole('button', { name: 'Yıl Sonunu Kapat ve Devret' }));
    fireEvent.change(screen.getByLabelText('Gerekçe'), { target: { value: 'Test yıl sonu kapanışı' } });
    fireEvent.click(screen.getByRole('button', { name: 'Kapat ve Onayla' }));

    await waitFor(() => expect(axios.post).toHaveBeenCalledWith(GL_ENDPOINTS.closeYear, {
      fiscal_year: new Date().getFullYear(),
      reason: 'Test yıl sonu kapanışı',
    }));
  // Same full-ledger mount as the period-close flow above; it needs the same bounded budget.
  }, 15000);

  it('shows the ERP closing center blockers before the period action', async () => {
    const user = userEvent.setup();
    axios.get.mockImplementation((url) => {
      if (url === GL_ENDPOINTS.accounts) return Promise.resolve({ data: { accounts: [] } });
      if (url === GL_ENDPOINTS.trialBalance) return Promise.resolve({ data: { rows: [], totals: { balanced: true } } });
      if (url === GL_ENDPOINTS.periods) return Promise.resolve({ data: { periods } });
      if (url === `${GL_ENDPOINTS.yearEnd}/2026`) return Promise.resolve({ data: { closed: false } });
      if (url.endsWith('/closing-center')) return Promise.resolve({ data: {
        ready_to_close: false,
        summary: { ready: 5, blocked: 1, warning: 1 },
        checks: [
          { code: 'cashier', label: 'Kasa vardiyaları', status: 'blocked', message: '1 kasa vardiyası açık' },
          { code: 'bank', label: 'Banka mutabakatı', status: 'warning', message: '2 banka hareketi eşleşmemiş' },
        ],
      } });
      return Promise.resolve({ data: {} });
    });
    renderModule();

    await user.click(screen.getByRole('tab', { name: 'Mali Dönemler' }));
    await user.click(await screen.findByRole('button', { name: 'Kapanışı Kontrol Et' }));

    expect(await screen.findByText('1 engel var')).toBeInTheDocument();
    expect(screen.getByText('1 kasa vardiyası açık')).toBeInTheDocument();
    expect(axios.get).toHaveBeenCalledWith(`${GL_ENDPOINTS.closingCenter}/tenant-A:2026:1/closing-center`);
  });
});
