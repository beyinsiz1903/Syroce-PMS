import { describe, expect, it } from 'vitest';
import { formatCalendarDay, formatHotelEventDay } from '../displayDate';

describe('display dates', () => {
  it('shows the stored calendar day in the Turkish order for any browser locale', () => {
    expect(formatCalendarDay('2026-12-28')).toBe('28.12.2026');
    expect(formatCalendarDay('2026-12-28T00:00:00+00:00')).toBe('28.12.2026');
    expect(formatCalendarDay('2026-12-28T23:30:00Z')).toBe('28.12.2026');
  });

  it('shows a recorded moment on the hotel day, not the UTC day', () => {
    expect(formatHotelEventDay('2026-12-28T22:30:00Z')).toBe('29.12.2026');
    expect(formatHotelEventDay('2026-12-28')).toBe('28.12.2026');
  });

  it('never prints Invalid Date', () => {
    for (const value of [null, undefined, '', 'bilinmiyor']) {
      expect(formatCalendarDay(value)).toBe('—');
      expect(formatHotelEventDay(value, '-')).toBe('-');
    }
  });
});
