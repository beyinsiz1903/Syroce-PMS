import { fireEvent, render, screen } from '@testing-library/react';
import { createInstance } from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { expect, it, vi } from 'vitest';

import api from '@/api/axios';
import turkish from '@/locales/tr.json';
import HurdleRatesPage from '../HurdleRatesPage';

vi.mock('@/api/axios', () => ({ default: { get: vi.fn() } }));

it('shows the Turkish rate rules page and describes a below-minimum offer without API jargon', async () => {
  const i18n = createInstance();
  await i18n.init({
    lng: 'tr',
    resources: { tr: { translation: turkish } },
  });
  api.get.mockResolvedValueOnce({ data: [] }).mockResolvedValueOnce({
    data: {
      allowed: false,
      reason: 'Teklif 900 < hurdle 1000 TRY',
      applied_hurdle: { name: 'Hafta sonu', min_rate: 1000, currency: 'TRY', specificity: 3 },
    },
  });

  render(<I18nextProvider i18n={i18n}><HurdleRatesPage /></I18nextProvider>);

  expect(screen.getByRole('heading', { name: 'Fiyat Kuralları' })).toBeInTheDocument();
  expect(await screen.findByText('Henüz fiyat kuralı tanımlanmadı.')).toBeInTheDocument();
  fireEvent.mouseDown(screen.getByRole('tab', { name: 'Fiyat Kontrolü' }), { button: 0, ctrlKey: false });
  fireEvent.change(screen.getByLabelText('Tarih'), { target: { value: '2026-12-10' } });
  fireEvent.change(screen.getByLabelText('Teklif Fiyatı'), { target: { value: '900' } });
  fireEvent.click(screen.getByRole('button', { name: 'Fiyatı Kontrol Et' }));

  expect(await screen.findByText('Teklif asgari fiyatın altında')).toBeInTheDocument();
  expect(screen.getByText('Hafta sonu')).toBeInTheDocument();
  expect(screen.queryByText(/hurdle|specificity/i)).not.toBeInTheDocument();
});
