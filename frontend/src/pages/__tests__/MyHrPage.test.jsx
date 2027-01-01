import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import axios from 'axios';
import { beforeEach, expect, it, vi } from 'vitest';
import MyHrPage from '../MyHrPage';

vi.mock('axios');
const data = {
  currency: 'TRY', balance: { remaining: 12, used: 2, total: 14, entitlement_source: 'statutory' }, shifts: [], advances: [],
  leaves: [{ id: 'l1', leave_type: 'annual', start_date: '2027-02-01', end_date: '2027-02-02', total_days: 2, status: 'pending' }],
};

beforeEach(() => {
  vi.clearAllMocks();
  axios.get.mockResolvedValue({ data });
  axios.post.mockResolvedValue({ data: { success: true } });
});

it('shows the balance and sends a leave request', async () => {
  render(<MyHrPage />);
  expect(await screen.findByText('12 gün')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Başlangıç'), { target: { value: '2027-03-01' } });
  fireEvent.change(screen.getByLabelText('Bitiş'), { target: { value: '2027-03-02' } });
  fireEvent.click(screen.getByRole('button', { name: 'İzin iste' }));
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/my-hr/leave', { leave_type: 'annual', start_date: '2027-03-01', end_date: '2027-03-02', reason: null }));
});

it('reads a Turkish amount and keeps the page usable when loading fails', async () => {
  const { unmount } = render(<MyHrPage />);
  fireEvent.change(await screen.findByLabelText('Tutar (TRY)'), { target: { value: '1.500,50' } });
  fireEvent.change(screen.getByLabelText('Neden'), { target: { value: 'Kira' } });
  fireEvent.click(screen.getByRole('button', { name: 'Avans iste' }));
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/my-hr/advance', expect.objectContaining({ amount: 1500.5, reason: 'Kira' })));
  unmount();
  axios.get.mockRejectedValueOnce({ response: { data: { detail: 'Personel kaydınız bulunamadı.' } } });
  render(<MyHrPage />);
  expect(await screen.findByRole('alert')).toBeTruthy();
});
