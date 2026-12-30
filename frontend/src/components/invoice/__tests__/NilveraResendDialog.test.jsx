import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import axios from 'axios';
import NilveraResendDialog from '../NilveraResendDialog';

vi.mock('axios', () => ({ default: { post: vi.fn() } }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const invoice = { id: 'a1', invoice_number: 'INV-1', customer_name: 'Ayşe Yılmaz', customer_tax_number: '123' };
beforeEach(() => vi.resetAllMocks());

describe('Nilvera resend', () => {
  it('sends the corrected buyer and leaves out empty fields', async () => {
    axios.post.mockResolvedValue({ data: { message: 'e-Arşiv gönderimi kuyruğa alındı' } });
    const onSent = vi.fn();
    render(<NilveraResendDialog invoice={invoice} onClose={() => {}} onSent={onSent} />);
    fireEvent.change(screen.getByLabelText('VKN / TCKN'), { target: { value: ' 10000000146 ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Yeniden gönder' }));
    await waitFor(() => expect(onSent).toHaveBeenCalled());
    expect(axios.post).toHaveBeenCalledWith('/accounting/invoices/a1/send-nilvera',
      { buyer_legal_name: 'Ayşe Yılmaz', buyer_tax_number: '10000000146' });
  });

  it('keeps the form open with the server reason when it is refused', async () => {
    axios.post.mockRejectedValue({ response: { status: 422, data: { detail: 'Alıcı VKN 10, TCKN 11 haneli olmalı' } } });
    const onSent = vi.fn();
    render(<NilveraResendDialog invoice={invoice} onClose={() => {}} onSent={onSent} />);
    fireEvent.click(screen.getByRole('button', { name: 'Yeniden gönder' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Alıcı VKN 10');
    expect(onSent).not.toHaveBeenCalled();
  });
});
