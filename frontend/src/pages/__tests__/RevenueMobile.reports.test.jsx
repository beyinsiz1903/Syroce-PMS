import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createInstance } from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import axios from 'axios';
import turkish from '@/locales/tr.json';
import RevenueMobile from '../RevenueMobile';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));

it('keeps a healthy channel report visible when the segment report fails', async () => {
  const i18n = createInstance();
  await i18n.init({ lng: 'tr', resources: { tr: { translation: turkish } } });
  const queryClient = new QueryClient();
  const user = userEvent.setup();
  axios.get.mockImplementation(async path => {
    if (path.endsWith('/segment-distribution')) throw new Error('segment unavailable');
    return { data: path.endsWith('/channel-distribution') ? {
      summary: { total_gross_revenue: 500, total_net_revenue: 455, total_commission: 45 },
      channels: [],
    } : {} };
  });
  render(
    <I18nextProvider i18n={i18n}>
      <QueryClientProvider client={queryClient}>
        <MemoryRouter><RevenueMobile user={{ id: 'revenue-user', tenant_id: 'demo' }} /></MemoryRouter>
      </QueryClientProvider>
    </I18nextProvider>,
  );

  await user.click(screen.getByRole('tab', { name: 'Segment' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Segment yüklenemedi.');
  expect(screen.queryByText('₺0,00')).not.toBeInTheDocument();
  await user.click(screen.getByRole('tab', { name: 'Kanal' }));
  expect(await screen.findByText(/455/)).toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  await user.click(screen.getByRole('tab', { name: 'Segment' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Segment yüklenemedi.');
  expect(screen.queryByText('₺0,00')).not.toBeInTheDocument();
});
