import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
const { get, post, put, toast } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock('axios', () => ({ default: { get, post, put } }));
vi.mock('sonner', () => ({ toast }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: key => key, i18n: { language: 'tr' } }) }));
import UpsellStore from '../UpsellStore';
import ExtraServicesDialog from '@/components/pms/ExtraServicesDialog';
afterEach(() => { cleanup(); vi.clearAllMocks(); });

it('asks the hotel for an extra and shows its answer', async () => {
  const offers = [{ id: 'p1', name: 'Transfer', price: 1200, currency: 'TRY' }, { id: 'p2', name: 'Çiçek', price: 500, currency: 'TRY' }];
  get.mockResolvedValue({ data: { offers, purchased: [{ id: 'q', offer_id: 'p2', offer_name: 'Çiçek', amount: 500, currency: 'TRY', status: 'accepted' }] } });
  post.mockResolvedValue({ data: {} });
  render(<MemoryRouter initialEntries={['/guest/upsell/b1']}><Routes><Route path="/guest/upsell/:bookingId" element={<UpsellStore />} /></Routes></MemoryRouter>);
  expect(await screen.findByText('Onaylandı')).toBeInTheDocument();
  get.mockResolvedValue({ data: { offers, purchased: [{ id: 'r', offer_id: 'p1', offer_name: 'Transfer', amount: 1200, currency: 'TRY', status: 'requested' }] } });
  fireEvent.click(screen.getAllByRole('button', { name: 'Otelden iste' })[0]);
  await waitFor(() => expect(post).toHaveBeenCalledWith('/guest/purchase-upsell/b1', { offer_id: 'p1' }));
  expect(await screen.findByRole('button', { name: 'Otelin yanıtı bekleniyor' })).toBeDisabled();
});

it('saves the VAT percentage as a rate and refuses a missing price', async () => {
  get.mockResolvedValue({ data: { products: [], currency: 'TRY', categories: [{ value: 'other', label: 'Diğer' }] } });
  post.mockResolvedValue({ data: {} });
  render(<ExtraServicesDialog open onOpenChange={() => {}} />);
  fireEvent.click(await screen.findByTestId('btn-add-extra-service'));
  fireEvent.change(screen.getByLabelText('Hizmet adı'), { target: { value: 'Transfer' } });
  fireEvent.change(screen.getByLabelText('KDV oranı (%)'), { target: { value: '10' } });
  fireEvent.submit(screen.getByLabelText('Hizmet adı').closest('form'));
  expect(toast.error).toHaveBeenCalledWith('Sıfırdan büyük bir fiyat girin');
  fireEvent.change(screen.getByLabelText(/KDV dahil fiyat/), { target: { value: '1200,50' } });
  fireEvent.submit(screen.getByLabelText('Hizmet adı').closest('form'));
  await waitFor(() => expect(post).toHaveBeenCalledWith('/ai/upsell/products', expect.objectContaining({ price: 1200.5, tax_rate: 0.1, category: 'other' })));
});
