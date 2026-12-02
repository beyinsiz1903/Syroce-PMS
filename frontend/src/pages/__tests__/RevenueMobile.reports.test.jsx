import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import axios from 'axios';
import RevenueMobile from '../RevenueMobile';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));

it('keeps a healthy channel report visible when the segment report fails', async () => {
  axios.get.mockImplementation(async path => {
    if (path.endsWith('/segment-distribution')) throw new Error('segment unavailable');
    return { data: path.endsWith('/channel-distribution') ? {
      summary: { total_gross_revenue: 500, total_net_revenue: 455, total_commission: 45 },
      channels: [],
    } : {} };
  });
  render(<MemoryRouter><RevenueMobile /></MemoryRouter>);
  expect(await screen.findByRole('alert')).toHaveTextContent('Segment');
  fireEvent.click(screen.getByRole('button', { name: 'Kanal' }));
  expect(await screen.findByText(/455/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Segment' }));
  expect(screen.queryByText(/Toplam:/)).toBeNull();
});
