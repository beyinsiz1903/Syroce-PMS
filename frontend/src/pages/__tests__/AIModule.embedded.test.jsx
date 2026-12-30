import { render, screen } from '@testing-library/react';
import axios from 'axios';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key, fallback) => fallback || key }) }));
vi.mock('@/components/Layout', () => ({
  default: ({ children }) => <div data-testid="app-shell">{children}</div>,
}));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn().mockResolvedValue({ data: {} }) } }));

import AIModule from '../AIModule';

const open = module => render(
  <MemoryRouter initialEntries={[`/app/ai?module=${module}`]}>
    <AIModule user={{}} tenant={{ currency: 'TRY' }} onLogout={() => {}} embedded />
  </MemoryRouter>,
);

describe('AI Hub', () => {
  beforeEach(() => {
    axios.get.mockReset();
    axios.get.mockResolvedValue({ data: {} });
  });

  it.each([
    ['dynamic-pricing', 'Dinamik Fiyatlandırma'],
    ['predictive-analytics', 'Tahmine Dayalı Analiz'],
    ['revenue-autopilot', 'Gelir Otopilotu'],
  ])('renders %s without a second application menu', async (module, heading) => {
    open(module);
    expect(await screen.findByRole('heading', { level: 1, name: heading }, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.queryByTestId('app-shell')).not.toBeInTheDocument();
  });

  it('shows the recommendation in the hotel currency', async () => {
    axios.get.mockImplementation(url => Promise.resolve({
      data: url === '/pricing/ai-recommendation'
        ? { recommended_price: 900, current_price: 1000, price_change_pct: -10 }
        : {},
    }));
    open('overview');
    expect((await screen.findByText(/900,00/)).textContent).toContain('₺');
    expect(screen.getByText('%-10')).toBeInTheDocument();
  });
});
