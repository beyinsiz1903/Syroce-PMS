import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';

import FnBCostingModule from '../FnBCostingModule';

vi.mock('axios', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
  },
}));

describe('FnBCostingModule durable data contract', () => {
  beforeEach(() => {
    axios.get.mockImplementation((url) => {
      if (url === '/night-audit/business-date') return Promise.resolve({data: {business_date: '2026-08-13'}});
      if (url === '/pos/outlets') return Promise.resolve({data: {outlets: [{id:'cafe', outlet_name:'Teras Kafe'}]}});
      if (url === '/fnb-cost/variance') {
        return Promise.resolve({
          data: {
            period: { start: '2026-08-07', end: '2026-08-13' },
            rows: [],
            totals: { theoretical_cost: 0, actual_cost: 0, variance_cost: 0 },
          },
        });
      }
      if (url === '/fnb-cost/recipes') {
        return Promise.resolve({ data: { recipes: [] } });
      }
      return Promise.reject(new Error(`unexpected request: ${url}`));
    });
  });

  it('loads real variance and recipe endpoints instead of seeded sample data', async () => {
    render(<FnBCostingModule />);

    await waitFor(() => expect(axios.get).toHaveBeenCalledTimes(4));
    expect(axios.get).toHaveBeenCalledWith('/fnb-cost/variance', {
      params: { start: '2026-08-07', end: '2026-08-13' },
    });
    expect(axios.get).toHaveBeenCalledWith('/fnb-cost/recipes');
    fireEvent.click(screen.getByRole('button', { name: /ürün reçeteleri/i }));
    expect(screen.getByText('Kayıtlı reçete bulunamadı.')).toBeInTheDocument();
    expect(screen.queryByText(/cheeseburger/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/dana kıyma/i)).not.toBeInTheDocument();
  });

  it('requires a refreshed outlet preview and posts the displayed actual cost', async () => {
    const fallback = axios.get.getMockImplementation();
    axios.get.mockImplementation((url, options) => {
      if (url === '/fnb-cost/variance' && options.params.outlet_id === 'cafe') {
        return Promise.resolve({data: {period: options.params, outlet_id: 'cafe',
          rows: [{name: 'Maden suyu', actual_qty: 2, cost_known: true}],
          totals: {actual_cost: 65, theoretical_cost: 60, variance_cost: 5}}});
      }
      return fallback(url, options);
    });
    axios.post.mockResolvedValue({data: {journal_entry_id: 'journal'}});
    render(<FnBCostingModule />);
    fireEvent.change(await screen.findByLabelText('Satış noktası'), {target: {value: 'cafe'}});
    const post = screen.getByRole('button', {name: /SMM.*Muhasebeleştir/});
    expect(post).toBeDisabled();
    fireEvent.click(screen.getByRole('button', {name: /Analizi Yenile/}));
    await waitFor(() => expect(post).toBeEnabled());
    fireEvent.click(post);
    fireEvent.click(screen.getByRole('button', {name: 'Muhasebeye Gönder'}));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/fnb-cost/post-to-gl', null,
      {params: {start:'2026-08-07', end:'2026-08-13', outlet_id:'cafe', expected_cost:65}}));
  });
});
