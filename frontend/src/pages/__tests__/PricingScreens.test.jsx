import { render, screen, waitFor, within } from '@testing-library/react';
import axios from 'axios';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn() } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key, fallback) => fallback || key }) }));

import api from '@/api/axios';
import DynamicPricing from '../DynamicPricing';
import PredictiveAnalytics from '../PredictiveAnalytics';

const wrap = page => render(<MemoryRouter>{page}</MemoryRouter>);
const day = (date, dayOfWeek, level = 'low', price = 900) => ({
  date, day_of_week: dayOfWeek, occupancy_forecast: 10, demand_level: level, recommended_price: price,
});

describe('Tahminler', () => {
  let forecast;

  beforeEach(() => {
    axios.get.mockResolvedValue({ data: [{ room_type: 'Standart' }] });
    api.get.mockImplementation(url => Promise.resolve({
      data: url === '/predictions/demand-forecast' ? { daily_forecast: forecast } : { predictions: [] },
    }));
  });

  it('shows the date and the full weekday so Friday and Saturday stay distinct', async () => {
    forecast = [day('2027-01-01', 'Cuma'), day('2027-01-02', 'Cumartesi')];
    wrap(<PredictiveAnalytics embedded tenant={{ currency: 'TRY' }} />);
    const friday = (await screen.findByText('Cuma')).closest('tr');
    expect(within(friday).getByText(/01\.01\.2027/)).toBeInTheDocument();
    expect(within(screen.getByText('Cumartesi').closest('tr')).getByText(/02\.01\.2027/)).toBeInTheDocument();
  });

  it('does not advise a price increase when no high-demand day exists', async () => {
    forecast = [day('2027-01-04', 'Pazartesi')];
    wrap(<PredictiveAnalytics embedded tenant={{ currency: 'TRY' }} />);
    expect(await screen.findByText(/yüksek talep günü görünmüyor/)).toBeInTheDocument();
    expect(screen.queryByText(/15-20/)).not.toBeInTheDocument();
  });

  it('names the high-demand days and never shows a missing price as zero', async () => {
    forecast = [day('2027-01-04', 'Pazartesi', 'high', null)];
    wrap(<PredictiveAnalytics embedded tenant={{ currency: 'TRY' }} />);
    expect(await screen.findByText('Taban fiyat girilmemiş')).toBeInTheDocument();
    expect(screen.getByText(/yüksek talep günü var: 04\.01\.2027/)).toBeInTheDocument();
  });
});

describe('Dinamik Fiyatlandırma', () => {
  beforeEach(() => axios.get.mockReset());

  it('asks for the price of a room type that really exists in the hotel', async () => {
    axios.get.mockImplementation(url => Promise.resolve({
      data: url === '/pms/rooms'
        ? [{ room_type: 'Süit' }, { room_type: 'Aile Odası' }, { room_type: 'Süit' }]
        : { recommended_price: 900, current_price: 1000, price_change_pct: -10, demand_level: 'low', applied_rules: [] },
    }));
    wrap(<DynamicPricing embedded tenant={{ currency: 'TRY' }} />);
    await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/pricing/ai-recommendation', {
      params: { room_type: 'Aile Odası', target_date: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/) },
    }));
    expect(await screen.findByText('Fiyat Önerisi')).toBeInTheDocument();
  });

  it('explains what to set up when the hotel has no rooms', async () => {
    axios.get.mockResolvedValue({ data: [] });
    wrap(<DynamicPricing embedded tenant={{}} />);
    expect(await screen.findByText(/Bu otelde kayıtlı oda yok/)).toBeInTheDocument();
    expect(axios.get).toHaveBeenCalledTimes(1);
  });
});
