import { render, screen } from '@testing-library/react';
import axios from 'axios';
import { createInstance } from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { expect, it, vi } from 'vitest';

import turkish from '@/locales/tr.json';
import RevenueAutopilotMonitor from '../RevenueAutopilotMonitor';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));

it('localizes a stored pricing run and displays its effective mode', async () => {
  const i18n = createInstance();
  await i18n.init({
    lng: 'tr',
    resources: { tr: { translation: turkish } },
  });
  axios.get.mockResolvedValueOnce({
    data: {
      has_run: true,
      last_auto_run_completed_at: '2026-12-09T02:00:08Z',
      last_auto_run_status: 'completed',
      mode: 'full_auto',
      effective_mode: 'supervised',
      emission_gated: true,
      avg_occupancy: 12.8,
      demand_trend: 'decreasing',
      competitors_checked: 0,
      rate_events_emitted: 0,
      optimal_prices: [
        {
          room_type: 'Deluxe',
          current_price: 6800,
          optimal_price: 6800,
          change_pct: 0,
          applied_rule: "Oda tipi 'Deluxe' rakip verisi yok -> taban 6800.0 x talep carpani 1.0 (doluluk %12.8)",
        },
        {
          room_type: 'Suite',
          current_price: 15000,
          optimal_price: 16000,
          change_pct: 6.7,
          applied_rule: "Oda tipi 'Suite' (tipe ozel rakip yok) genel rakip ort. 16000.0 x talep carpani 1.0 (doluluk %12.8)",
        },
        {
          room_type: 'Superior',
          current_price: 9000,
          optimal_price: 8800,
          change_pct: -2.2,
          applied_rule: "Oda tipi 'Superior' rakip ort. 8800.0 x talep carpani 1.0 (doluluk %12.8)",
        },
      ],
    },
  });
  render(<I18nextProvider i18n={i18n}><RevenueAutopilotMonitor /></I18nextProvider>);

  expect(screen.getByRole('heading', { name: 'Otopilot Çalışma Sonuçları' })).toBeInTheDocument();
  expect(await screen.findByText('Denetimli')).toBeInTheDocument();
  expect(screen.getByText('Otomatik güncellemeler bu çalışma için kapalıydı.')).toBeInTheDocument();
  expect(screen.getByText('%12,8')).toBeInTheDocument();
  expect(screen.getByText('Talep düzeyi düşük')).toBeInTheDocument();
  expect(screen.getByText('0 rakip fiyat kaydı incelendi')).toBeInTheDocument();
  expect(screen.getByText(/taban fiyatı \(6\.800,00\) × 1,0/)).toBeInTheDocument();
  expect(screen.getByText(/Tüm rakip fiyatlarının ortalaması \(16\.000,00\)/)).toBeInTheDocument();
  expect(screen.getByText(/Oda tipine ait rakip fiyatlarının ortalaması \(8\.800,00\)/)).toBeInTheDocument();
  expect(screen.queryByText(/RATE_UPDATED|full_auto|decreasing|talep carpani/)).not.toBeInTheDocument();
});
