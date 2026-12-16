import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';

import BankReconciliationModule from '../BankReconciliationModule';
import tr from '@/locales/tr.json';

vi.mock('react-i18next', () => {
  const translate = (key, options) => {
    const phrase = key.split('.').reduce((value, field) => value?.[field], tr);
    return (phrase || key).replace(/{{(\w+)}}/g, (_, field) => options?.[field] ?? '');
  };
  return { useTranslation: () => ({ t: translate }) };
});

vi.mock('axios', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
  },
}));

describe('BankReconciliationModule', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    axios.get.mockImplementation((url) => {
      if (url === '/banking/transactions') return Promise.resolve({ data: [] });
      if (url === '/banking/open-invoices') return Promise.resolve({ data: [] });
      return Promise.reject(new Error(`unexpected request: ${url}`));
    });
  });

  it('loads durable tenant data and never renders seeded financial examples', async () => {
    render(<BankReconciliationModule />);

    await waitFor(() => expect(axios.get).toHaveBeenCalledTimes(2));
    expect(axios.get).toHaveBeenCalledWith('/banking/transactions');
    expect(axios.get).toHaveBeenCalledWith('/banking/open-invoices');
    expect(screen.getByRole('button', { name: /yenile/i })).toBeInTheDocument();
    expect(screen.queryByText(/simülasyon/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/booking\.com/i)).not.toBeInTheDocument();
  });

  it('only enables importing a preview tied to the selected file and account', async () => {
    axios.get.mockImplementation(async url => ({
      data: url === '/banking/statement-accounts' ? [{ id: 'a', name: 'Test Banka', currency: 'TRY' }] : [],
    }));
    axios.post.mockResolvedValueOnce({ data: {
      preview_token: 'server-token', currency: 'TRY', new_count: 1, duplicate_count: 0,
      credit_minor: 4025, debit_minor: 0, rows: [{ id: 'r', date: '2026-10-18', reference: 'X-01', amount: 40.25, currency: 'TRY' }],
    } }).mockResolvedValueOnce({ data: { imported_count: 1, duplicate_count: 0 } });
    render(<BankReconciliationModule user={{ effective_permissions: ['post_payment'] }} />);

    const input = screen.getByLabelText('CSV dosyası');
    await waitFor(() => expect(input).toBeEnabled());
    const file = new File(['referans;tarih;tutar;para_birimi;aciklama'], 'ekstre.csv', { type: 'text/csv' });
    fireEvent.change(input, { target: { files: [file] } });
    fireEvent.click(screen.getByRole('button', { name: 'Ekstreyi önizle' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Hareketleri kaydet' }));
    await screen.findByText('1 hareket kaydedildi. 0 kayıt zaten mevcut.');
    expect(axios.post.mock.calls.map(([url]) => url)).toEqual(['/banking/statements/preview', '/banking/statements/import']);
    const form = axios.post.mock.calls[1][1];
    expect(form.get('account_id')).toBe('a');
    expect(form.get('preview_token')).toBe('server-token');
    expect(form.get('file').name).toBe('ekstre.csv');
  });

  it('shows the split before posting one receipt against two invoices', async () => {
    axios.get.mockImplementation(async url => ({
      data: url === '/banking/transactions' ? [{
        id: 'receipt', status: 'unmatched', reference: 'BANK-001', amount: 125.25, currency: 'TRY',
      }] : url === '/banking/open-invoices' ? [
        { id: 'first', number: 'INV-A', client_name: 'Firma', amount: 100, currency: 'TRY' },
        { id: 'second', number: 'INV-B', client_name: 'Firma', amount: 80, currency: 'TRY' },
      ] : [],
    }));
    axios.post.mockResolvedValue({ data: { status: 'success' } });
    render(<BankReconciliationModule user={{ effective_permissions: ['post_payment'] }} />);

    fireEvent.click(await screen.findByRole('button', { name: /BANK-001/ }));
    fireEvent.click(screen.getByRole('button', { name: /INV-A/ }));
    fireEvent.click(screen.getByRole('button', { name: /INV-B/ }));
    fireEvent.click(screen.getByRole('button', { name: tr.bankStatement.reviewMatch }));
    expect(screen.getAllByText(tr.bankStatement.appliedAmount)).toHaveLength(2);
    expect(screen.queryByText(/54[.,]75/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: tr.bankStatement.confirm }));
    await screen.findByText('Tahsilat 2 faturaya dağıtıldı.');
    expect(axios.post).toHaveBeenCalledWith('/banking/reconcile-distribution', {
      transaction_id: 'receipt',
      allocations: [
        { invoice_id: 'first', amount_minor: 10000, expected_outstanding_minor: 10000 },
        { invoice_id: 'second', amount_minor: 2525, expected_outstanding_minor: 8000 },
      ],
    });
  });

  it('requires a reason to fix the matching invoice without posting a second receipt', async () => {
    axios.get.mockImplementation(async url => ({
      data: url === '/banking/transactions'
        ? [{ id: 'matched', status: 'matched', reference: 'BANK-X', amount: 20, currency: 'TRY', can_reallocate: true }]
        : url === '/banking/open-invoices'
          ? [{ id: 'invoice-b', number: 'INV-B', client_name: 'Firma', amount: 60, currency: 'TRY' }]
          : url.endsWith('/reallocation')
            ? { revision: 2, invoices: [{ id: 'invoice-a', number: 'INV-A', client_name: 'Firma', amount: 20, currency: 'TRY' }] }
            : [],
    }));
    axios.post.mockResolvedValue({ data: { revision: 3 } });
    render(<BankReconciliationModule user={{ effective_permissions: ['post_payment', 'void_payment'] }} />);
    fireEvent.click(await screen.findByRole('button', { name: /Fatura eşleşmesini düzelt BANK-X/ }));
    expect(await screen.findByRole('button', { name: /INV-A/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /INV-B/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Düzeltmeyi incele' }));
    const save = screen.getByRole('button', { name: 'Düzeltmeyi kaydet' });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Düzeltme nedeni'), { target: { value: 'Yanlış fatura' } });
    fireEvent.click(save);
    await screen.findByText('Tahsilatın fatura eşleşmesi düzeltildi.');
    expect(axios.post).toHaveBeenCalledOnce();
    expect(axios.post).toHaveBeenCalledWith('/banking/reallocate', {
      transaction_id: 'matched', expected_revision: 2,
      allocations: [{ invoice_id: 'invoice-b', amount_minor: 2000, expected_outstanding_minor: 6000 }],
      reason: 'Yanlış fatura', request_id: expect.any(String),
    });
  });

});
