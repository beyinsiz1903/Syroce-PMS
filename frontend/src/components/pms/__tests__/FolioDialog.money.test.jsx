import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import FolioDialog from '../FolioDialog';

const { post, error, warning } = vi.hoisted(() => ({ post: vi.fn(), error: vi.fn(), warning: vi.fn() }));
vi.mock('axios', () => ({ default: { post } }));
vi.mock('sonner', () => ({ toast: { error, warning, success: vi.fn() } }));
const folio = { charges: [], payments: [], total_charges: 0, total_paid: 0, balance: 100, unposted_room_amount: 100, currency: 'USD' };
const paymentUser = { effective_permissions: ['view_folio', 'post_payment'] };
beforeEach(() => { post.mockReset().mockResolvedValue({ data: {} }); error.mockReset(); warning.mockReset(); });

it('shows folio balances without forms when the user can only view the folio', () => {
  render(<FolioDialog user={{ effective_permissions: ['view_folio'] }} open folio={folio} bookingId="b" onClose={vi.fn()} />);
  expect(screen.getByText('Henüz tahakkuk etmemiş konaklama:')).toBeInTheDocument();
  expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument();
});

it('explains unposted room amount and never substitutes a missing foreign rate', () => {
  render(<FolioDialog user={paymentUser} open folio={folio} bookingId="b" onClose={vi.fn()} />);
  expect(screen.getByText('Henüz tahakkuk etmemiş konaklama:')).toBeInTheDocument();
  expect(screen.getAllByRole('spinbutton')).toHaveLength(2);
  fireEvent.change(screen.getByLabelText('Folyo tahsilat tutarı'), { target: { value: '10' } });
  fireEvent.submit(screen.getByLabelText('Folyo tahsilat tutarı').closest('form'));
  expect(post).not.toHaveBeenCalled();
  expect(error).toHaveBeenCalledWith(expect.stringContaining('TL kuru gerekli'));
});

it('sends the folio currency and explicit transaction-time rate exactly once', async () => {
  render(<FolioDialog user={paymentUser} open folio={folio} bookingId="b" onClose={vi.fn()} />);
  fireEvent.change(screen.getByLabelText('Folyo tahsilat tutarı'), { target: { value: '10' } });
  fireEvent.change(screen.getByLabelText('Tahsilat TL kuru'), { target: { value: '40' } });
  const form = screen.getByLabelText('Folyo tahsilat tutarı').closest('form');
  fireEvent.submit(form); fireEvent.submit(form);
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  expect(post).toHaveBeenCalledWith('/frontdesk/folio/b/payment', expect.objectContaining({ amount: 10, currency: 'USD', received_to_try_rate: 40 }), expect.any(Object));
});

it('shows readable payment methods and charge types instead of stored codes', () => {
  render(<FolioDialog user={paymentUser} open bookingId="b" onClose={vi.fn()} folio={{ ...folio, currency: 'TRY',
    payments: [{ method: 'bank_transfer', amount: 500 }],
    charges: [{ description: 'Kahvaltı', charge_type: 'food', total: 100, amount: 100, quantity: 1 }] }} />);
  expect(screen.getByText('Havale / EFT')).toBeInTheDocument();
  expect(screen.getByText('Yiyecek ve içecek')).toBeInTheDocument();
  expect(screen.queryByText('bank_transfer')).not.toBeInTheDocument();
});

it('reports a failed reload without presenting the saved payment as failed', async () => {
  render(<FolioDialog user={paymentUser} open folio={{ ...folio, currency: 'TRY' }} bookingId="b" onClose={vi.fn()}
    onFolioUpdated={vi.fn().mockRejectedValue(new Error('read unavailable'))} />);
  const amount = screen.getByLabelText('Folyo tahsilat tutarı');
  fireEvent.change(amount, { target: { value: '10' } });
  fireEvent.submit(amount.closest('form'));
  await waitFor(() => expect(warning).toHaveBeenCalledWith(expect.stringContaining('İşlem kaydedildi')));
  expect(error).not.toHaveBeenCalled();
  expect(amount).toHaveValue(0);
});
