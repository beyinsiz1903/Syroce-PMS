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
});
