import React from 'react';
import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axios from 'axios';
import GolfTaxSettings from '../GolfTaxSettings';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
beforeEach(() => vi.resetAllMocks());

it('confirms both course rates and previews the historic gross before applying a correction', async () => {
  const operator = userEvent.setup();
  const fee = {
    id: 'fee',
    charge_category: 'golf',
    description: 'Oda 104',
    total: 2400,
    currency: 'TRY',
  };
  let tariff = null,
    pending = [fee];
  axios.get.mockImplementation(async () => ({ data: { business_date: '2026-11-16', tariff, pending } }));
  const lines = [
    { department: 'green_fee', gross: 1800, vat_rate: 20, vat: 300 },
    { department: 'cart_rental', gross: 600, vat_rate: 20, vat: 100 },
  ];
  axios.post.mockImplementation(async (path, body) => {
    if (path.endsWith('/tax-tariffs')) {
      tariff = body;
      return { data: tariff };
    }
    if (path.endsWith('/preview'))
      return {
        data: {
          source_id: fee.id,
          run_id: 'open:2026-11-16',
          preview_hash: 'a'.repeat(64),
          net: 2000,
          vat: 400,
          gross: 2400,
          patch: { golf_tax: { lines } },
        },
      };
    if (path.endsWith('/apply')) {
      pending = [];
      return { data: { review_id: 'audit', status: 'applied' } };
    }
    throw Error('Unexpected request');
  });
  render(<GolfTaxSettings course={{ id: 'c', currency: 'TRY' }} />);
  await operator.click(screen.getByText('Saha ve Golf Arabası KDV Tarifesi'));
  fireEvent.change(await screen.findByLabelText('Saha KDV (%)'), { target: { value: '20' } });
  fireEvent.change(screen.getByLabelText('Araç kiralama KDV (%)'), { target: { value: '20' } });
  await operator.type(screen.getByLabelText('Tarife dayanağı'), 'Belgeli ticari demo tarife');
  await operator.click(screen.getByRole('button', { name: 'KDV Tarifesini Kaydet' }));
  await waitFor(() =>
    expect(axios.post).toHaveBeenCalledWith(
      '/golf/courses/c/tax-tariffs',
      expect.objectContaining({
        green_vat_rate: '20',
        cart_vat_rate: '20',
        valid_from: '2026-11-16',
        currency: 'TRY',
      }),
    ),
  );
  await operator.type(screen.getByLabelText('Vergi kararının dayanağı'), 'Satışta kayıtlı iki bileşen');
  await operator.click(screen.getByRole('button', { name: 'Vergi ayrımını önizle' }));
  expect(await screen.findByText(/Araç ·/)).toBeInTheDocument();
  await operator.click(screen.getByRole('button', { name: 'Bu vergi ayrımını kaydet' }));
  await waitFor(() => expect(screen.queryByText('Hizmet kaydının vergi bilgisi eksik')).toBeNull());
  expect(axios.post).toHaveBeenCalledWith(
    '/gl/integrations/operational/night-audit/open%3A2026-11-16/tax-review/apply',
    expect.objectContaining({ source_id: 'fee', expected_preview_hash: 'a'.repeat(64) }),
  );
});
