import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import axios from 'axios';
import OperationalEventDashboard from '../OperationalEventDashboard';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));

it('replaces the open shift alert with its closure on the next feed refresh', async () => {
  const task = { id: 'demo', title: 'Minibar kontrolü', room_number: '118', due_at: '2026-12-04T15:00:00Z' };
  let deadlines = { active: [task], closed: [] };
  axios.get.mockImplementation(async url => ({ data: url.endsWith('/deadline-alerts') ? deadlines : {} }));
  render(<MemoryRouter><OperationalEventDashboard /></MemoryRouter>);
  const panel = () => within(screen.getByRole('region', { name: 'Görev süresi uyarıları' }));
  await screen.findByText('Görev gecikti');
  expect(panel().getByText(/Minibar kontrolü/)).toBeVisible();
  deadlines = { active: [], closed: [{ ...task, status: 'completed', deadline_closed_at: '2026-12-04T15:01:00Z' }] };
  fireEvent.click(screen.getByRole('button', { name: 'Yenile' }));
  await screen.findByText('Gecikme kapandı');
  expect(panel().queryByText('Görev gecikti')).toBeNull();
  expect(panel().getByText(/Görev tamamlandı/)).toBeVisible();
});
