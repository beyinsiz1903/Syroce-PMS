import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import InvoiceFormDialog from '../InvoiceFormDialog';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: key => key }) }));
vi.mock('@/context/CurrencyContext', () => ({ useCurrency: () => ({ code: 'TRY' }) }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

beforeEach(() => {
  vi.clearAllMocks();
  axios.get.mockResolvedValue({ data: {} });
});

it('says which field is missing instead of silently ignoring the button', () => {
  render(<InvoiceFormDialog open onClose={vi.fn()} />);
  expect(screen.queryByText('Vade tarihini seçin.')).not.toBeInTheDocument();

  fireEvent.click(screen.getByTestId('submit-invoice-btn'));

  expect(screen.getByText('Vade tarihini seçin.')).toBeInTheDocument();
  expect(screen.getByRole('alert')).toHaveTextContent('yıldızlı alanları doldurun');
  expect(screen.getByLabelText('invoice.dueDate *')).toHaveAttribute('aria-invalid', 'true');
  expect(axios.post).not.toHaveBeenCalled();

  fireEvent.change(screen.getByLabelText('invoice.dueDate *'), { target: { value: '2026-12-31' } });
  expect(screen.queryByText('Vade tarihini seçin.')).not.toBeInTheDocument();
});

it('tells the clerk that this invoice is not linked to a stay', () => {
  render(<InvoiceFormDialog open onClose={vi.fn()} />);
  expect(screen.getByText(/bir rezervasyona veya folyoya bağlanmaz/)).toBeInTheDocument();
});
