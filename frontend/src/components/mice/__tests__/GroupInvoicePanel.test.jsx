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
  render(<GroupInvoicePanel blockId="g" />);
  fireEvent.click(screen.getByText('Grup ana folyosunu göster'));
  fireEvent.click(await screen.findByText('Grup için iç fatura oluştur'));
  await waitFor(() => expect(screen.getByText('INV-1')).toBeInTheDocument());
  expect(axios.get).toHaveBeenCalledWith('/groups/master-folio/g');
  expect(axios.post).toHaveBeenCalledWith('/accounting/invoices/from-folio', {
    folio_id: 'f', invoice_currency: 'EUR', include_efatura: false,
    expected_customer: 'Kuruluş', expected_total: 185, expected_charge_ids: ['c'],
  });
  expect(screen.queryByText('Grup için iç fatura oluştur')).toBeNull();
});
