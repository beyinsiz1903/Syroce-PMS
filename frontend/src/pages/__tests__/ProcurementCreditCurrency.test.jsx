import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import ProcurementPage, { comparableOpenCommitment } from '../ProcurementPage';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: key => key, i18n: { language: 'tr' } }) }));
vi.mock('@/components/EntityHistoryDrawer', () => ({ default: () => null }));
vi.mock('../ProcurementB2BTab', () => ({ default: () => null }));

// Review of #1371 (Codex): an EUR 100 open order against a TRY 100 limit
// was shown as 100 % used.
it('does not report 100 EUR as 100 percent utilization of a 100 TRY credit limit', async () => {
  const supplier = { id: 's', name: 'Artificial supplier', active: true, currency: 'TRY', credit_limit: 100,
    open_commitment: 100, open_commitment_by_currency: { EUR: 100 } };
  axios.get.mockImplementation(async url => ({ data: url.startsWith('/procurement/suppliers') ? { items: [supplier] } : {} }));
  render(<MemoryRouter><ProcurementPage user={{ role: 'admin' }} tenant={{ currency: 'TRY' }} /></MemoryRouter>);
  await screen.findAllByText('Artificial supplier');
  expect(screen.queryByText('100%')).not.toBeInTheDocument();
});

describe('comparableOpenCommitment', () => {
  it('compares only amounts in the limit currency', () => {
    expect(comparableOpenCommitment({ currency: 'TRY', open_commitment: 100, open_commitment_by_currency: { EUR: 100 } })).toBeNull();
    expect(comparableOpenCommitment({ limit_currency: 'EUR', open_commitment_by_currency: { EUR: 60 } })).toBe(60);
    expect(comparableOpenCommitment({ currency: 'TRY', open_commitment_by_currency: { TRY: 40, USD: 5 } })).toBeNull();
    expect(comparableOpenCommitment({ open_commitment: 0, open_commitment_by_currency: {} }, 'TRY')).toBe(0);
  });
});

it('opens a new purchase order before a supplier credit lookup exists', async () => {
  const { default: userEvent } = await import('@testing-library/user-event');
  const employee = userEvent.setup();
  const supplier = { id: 's', name: 'QA supplier', active: true, currency: 'EUR', credit_limit: 2000 };
  axios.get.mockImplementation(async url => ({ data: url.startsWith('/procurement/suppliers') ? { items: [supplier] } : {} }));
  render(<MemoryRouter><ProcurementPage user={{ role: 'admin' }} tenant={{ currency: 'TRY' }} /></MemoryRouter>);
  await employee.click(await screen.findByRole('tab', { name: 'procurement.tabs.pos' }));
  await employee.click(await screen.findByText('procurement.poList.newPO'));
  expect(await screen.findByRole('option', { name: 'procurement.poModal.supplierOptionCredit' })).toBeInTheDocument();
});

it('shows a confirmed supplier journal on the open order immediately', async () => {
  const { default: userEvent } = await import('@testing-library/user-event');
  const employee = userEvent.setup();
  const po = { id: 'po-1', po_no: 'PO-1', status: 'received', currency: 'TRY', total_amount: 1100, lines: [],
    matched_invoice: { invoice_no: 'BILL-1', total_amount: 1100, currency: 'TRY' } };
  axios.get.mockImplementation(async url => ({
    data: url === '/procurement/purchase-orders/po-1' ? po : { items: url.startsWith('/procurement/purchase-orders') ? [po] : [] }
  }));
  axios.post.mockResolvedValue({ data: { journal_entry_id: 'journal-1' } });
  render(<MemoryRouter><ProcurementPage user={{ role: 'admin' }} tenant={{ currency: 'TRY' }} /></MemoryRouter>);
  await employee.click(await screen.findByRole('tab', { name: 'procurement.tabs.pos' }));
  await employee.click(await screen.findByText('procurement.poList.actions.details'));
  expect(await screen.findByText(/BILL-1.*Muhasebe aktarımı bekliyor/)).toBeInTheDocument();
  await employee.click(screen.getByRole('button', { name: 'Faturayı Muhasebeleştir' }));
  expect(await screen.findByText(/BILL-1.*Muhasebeleşti/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Faturayı Muhasebeleştir' })).not.toBeInTheDocument();
});
