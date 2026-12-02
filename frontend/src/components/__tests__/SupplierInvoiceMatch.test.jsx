import React from 'react';
import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axios from 'axios';
import SupplierInvoiceMatch from '../SupplierInvoiceMatch';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
beforeEach(() => vi.resetAllMocks());

it('keeps an independent vendor document and shows the matching receipts and posting outcome', async () => {
  const submit = vi.fn();
  const operator = userEvent.setup();
  render(
    <SupplierInvoiceMatch
      po={{ id: 'order', lines: [{ item_name: 'Havlu' }] }}
      suppliers={[{ id: 'vendor', name: 'Test Tekstil' }]}
      onMatched={submit}
    />,
  );
  await operator.click(screen.getByText('Tedarikçi faturasıyla üçlü eşleştirme'));
  await operator.selectOptions(screen.getByLabelText('Faturadaki tedarikçi'), 'vendor');
  await operator.type(screen.getByLabelText('Tedarikçi fatura numarası'), 'TEST-01');
  for (const [label, value] of [
    ['Fatura tarihi', '2026-11-16'],
    ['Vade tarihi', '2026-12-16'],
    ['Fatura para birimi', 'try'],
    ['Fatura matrahı', '1000'],
    ['Fatura KDV toplamı', '100'],
    ['Faturadaki miktar', '10'],
    ['Faturadaki net birim fiyat', '100'],
  ])
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  axios.post.mockRejectedValueOnce({ response: { data: { detail: 'Fiyat farklı' } } });
  await operator.click(screen.getByRole('button', { name: 'Eşleştir ve faturayı kaydet' }));
  expect(await screen.findByText('Fiyat farklı')).toBeInTheDocument();
  expect(submit).not.toHaveBeenCalled();
  expect(screen.getByLabelText('Tedarikçi fatura numarası').value).toBe('TEST-01');
  axios.post.mockResolvedValueOnce({
    data: {
      invoice: {
        invoice_no: 'TEST-01',
        three_way_match: { receipt_ids: ['a', 'b'] },
        gl_journal_entry_id: 'j',
      },
    },
  });
  await operator.click(screen.getByRole('button', { name: 'Eşleştir ve faturayı kaydet' }));
  expect(await screen.findByText(/2 mal kabulü · Yevmiye kaydedildi/)).toBeInTheDocument();
  expect(axios.post).toHaveBeenCalledWith(
    '/ap/invoices',
    expect.objectContaining({
      supplier_id: 'vendor',
      po_id: 'order',
      subtotal: 1000,
      tax: 100,
      currency: 'TRY',
      lines: [{ po_line_idx: 0, quantity: '10', unit_cost: '100' }],
    }),
  );
  expect(submit).toHaveBeenCalledTimes(1);
});
