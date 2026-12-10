import { render, screen, waitFor } from '@testing-library/react';
import axios from 'axios';
import { expect, it, vi } from 'vitest';

import PmsOperationWorkflows from '../PmsOperationWorkflows';

vi.mock('axios');

it('loads evening preparation tasks for the actual PMS business day', async () => {
  axios.get.mockImplementation(async (url) => {
    if (url === '/night-audit/business-date') return { data: { business_date: '2026-11-19' } };
    if (url === '/turndown/tasks') return { data: { items: [] } };
    throw new Error(`Unexpected request: ${url}`);
  });

  render(<PmsOperationWorkflows workspace="turndown" />);

  await waitFor(() => expect(screen.getByLabelText('Hizmet tarihi')).toHaveValue('2026-11-19'));
  expect(axios.get).toHaveBeenCalledWith('/turndown/tasks', expect.objectContaining({
    params: { service_date: '2026-11-19' },
  }));
  expect(await screen.findByText('Bu tarih için akşam hazırlığı görevi yok.')).toBeInTheDocument();
});
