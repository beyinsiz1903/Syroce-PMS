import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: key => key }) }));
const get = vi.fn();
vi.mock('axios', () => ({ default: { get: (...args) => get(...args), post: () => Promise.resolve({ data: { solutions: [] } }) } }));

import EnhancedFrontDesk from '@/components/EnhancedFrontDesk';

afterEach(cleanup);

describe('EnhancedFrontDesk arrivals', () => {
  it('lists the guests arriving on the open business day', async () => {
    const rows = [
      { id: 'a', guest_name: 'Ada', status: 'confirmed', check_in: '2026-12-31T14:00:00', check_out: '2027-01-02' },
      { id: 'b', guest_name: 'Grace', status: 'cancelled', check_in: '2026-12-31', check_out: '2027-01-02' },
      { id: 'c', guest_name: 'Linus', status: 'checked_in', check_in: '2026-12-29', check_out: '2027-01-02' },
    ];
    get.mockImplementation(url => {
      if (url === '/night-audit/business-date') return Promise.resolve({ data: { business_date: '2026-12-31' } });
      const range = new URL(url, 'http://x').searchParams;
      // Same rule as the server: the end day itself is not part of the range.
      const inRange = row => row.check_in.slice(0, 10) < range.get('end_date') && row.check_out > range.get('start_date');
      return Promise.resolve({ data: rows.filter(inRange) });
    });
    render(<EnhancedFrontDesk />);
    expect(await screen.findByTestId('fd-arrival-a')).toBeInTheDocument();
    expect(screen.queryByTestId('fd-arrival-b')).toBeNull();
    expect(screen.queryByTestId('fd-arrival-c')).toBeNull();
    expect(get.mock.calls.at(-1)[0]).toBe('/pms/bookings?start_date=2026-12-31&end_date=2027-01-01');
  });
});
