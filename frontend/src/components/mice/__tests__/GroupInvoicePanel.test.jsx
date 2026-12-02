import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import axios from 'axios';
import GroupInvoicePanel from '../GroupInvoicePanel';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));

it('confirms the organization and posted gross independently of outstanding balance', async () => {
  axios.get.mockResolvedValue({ data: { block_name: 'Kongre', organization: 'Kuruluş',
    folio: { id: 'f', currency: 'EUR', total_charges: 185, balance: 85 },
    charges: [{ id: 'c', description: 'Banket', total: 185 }] } });
  axios.post.mockResolvedValue({ data: { invoice: { id: 'i', invoice_number: 'INV-1' } } });
  render(<GroupInvoicePanel blockId="g" canIssue />);
  fireEvent.click(await screen.findByText('Grup için iç fatura oluştur'));
  await waitFor(() => expect(screen.getByText('INV-1')).toBeInTheDocument());
  expect(axios.get).toHaveBeenCalledWith('/groups/master-folio/g');
  expect(axios.post).toHaveBeenCalledWith('/accounting/invoices/from-folio', {
    folio_id: 'f', invoice_currency: 'EUR', include_efatura: false,
    expected_customer: 'Kuruluş', expected_total: 185, expected_charge_ids: ['c'],
  });
  expect(screen.queryByText('Grup için iç fatura oluştur')).toBeNull();
});

it('shows banquet charges with no room pickup and leaves sales staff in read-only mode', async () => {
  axios.get.mockResolvedValue({ data: { block_name: 'Kongre', organization: 'Test kurum',
    folio: { id: 'group-folio', currency: 'TRY', total_charges: 3240, balance: 3240 },
    charges: [{ id: 'revised-beo', description: 'Revize salon kirası', total: 3240 }] } });
  render(<GroupInvoicePanel blockId="group-without-bookings" />);
  const row = await screen.findByText(/Revize salon kirası/);
  expect(row).toHaveTextContent(/3[.,]240/);
  expect(screen.getByText(/Fatura toplamı/)).toHaveTextContent(/3[.,]240/);
  expect(screen.queryByRole('button', { name: 'Grup için iç fatura oluştur' })).toBeNull();
});
