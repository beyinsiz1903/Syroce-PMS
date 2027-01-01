import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import axios from 'axios';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import GuestAccess from '../GuestAccess';

vi.mock('axios');
vi.mock('react-i18next', () => ({ useTranslation: () => ({ i18n: { language: 'tr' } }) }));

const show = onLogin => render(<MemoryRouter><GuestAccess onLogin={onLogin} /></MemoryRouter>);
const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => vi.resetAllMocks());

it('opens the account only after the e-mailed code', async () => {
  const onLogin = vi.fn();
  axios.post.mockResolvedValueOnce({ data: {} })
    .mockResolvedValueOnce({ data: { access_token: 't', user: { role: 'guest' }, tenant: null, refresh_token: 'r' } });
  show(onLogin);
  fireEvent.click(screen.getByText('Hesabınız yok mu? Kaydolun'));
  type('Ad soyad', 'Ada');
  type('E-posta', ' Ada@Example.com ');
  type('Şifre', 'uzun-bir-sifre');
  fireEvent.click(screen.getByTestId('guest-signup-submit'));
  await screen.findByLabelText('Doğrulama kodu');
  expect(axios.post.mock.calls[0][1]).toMatchObject({ email: 'ada@example.com', user_type: 'guest' });
  expect(onLogin).not.toHaveBeenCalled();
  type('Doğrulama kodu', '123456');
  fireEvent.click(screen.getByTestId('guest-code-submit'));
  await waitFor(() => expect(onLogin).toHaveBeenCalledWith('t', { role: 'guest' }, null, 'r'));
});

it('sends hotel staff to their own sign-in', async () => {
  const onLogin = vi.fn();
  axios.post.mockResolvedValue({ data: { access_token: 't', user: { role: 'admin' } } });
  show(onLogin);
  type('E-posta', 'a@b.com');
  type('Şifre', 'x');
  fireEvent.click(screen.getByTestId('guest-login-submit'));
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/auth/logout'));
  expect(onLogin).not.toHaveBeenCalled();
});
