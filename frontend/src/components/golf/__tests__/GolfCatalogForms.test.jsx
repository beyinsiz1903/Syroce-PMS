import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import axios from 'axios';

import GolfCatalogForms from '../GolfCatalogForms';

vi.mock('axios', () => ({ default: { post: vi.fn() } }));

it('saves the golf cart rental fee separately from the member and outside player rates', async () => {
  axios.post.mockResolvedValue({ data: { id: 'course' } });
  render(<GolfCatalogForms courses={[]} players={[]} refresh={vi.fn()} />);

  fireEvent.click(screen.getByText('Saha ekle'));
  fireEvent.change(screen.getByLabelText('Saha adı'), { target: { value: 'Örnek Saha' } });
  fireEvent.change(screen.getByLabelText('Dış oyuncu saha ücreti'), { target: { value: '1800' } });
  fireEvent.change(screen.getByLabelText('Üye saha ücreti'), { target: { value: '1200' } });
  fireEvent.change(screen.getByLabelText('Golf arabası kiralama ücreti'), { target: { value: '600' } });
  fireEvent.click(screen.getByRole('button', { name: 'Sahayı kaydet' }));

  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/golf/courses', expect.objectContaining({
    name: 'Örnek Saha', green_fee: 1800, member_green_fee: 1200, cart_fee: 600,
  })));
});
