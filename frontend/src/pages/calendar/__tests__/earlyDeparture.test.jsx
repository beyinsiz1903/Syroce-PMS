import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import CalendarGrid from '../CalendarGrid';
import { calculateBookingSpan, computeUnassignedLanes, roomReleaseDate } from '../calendarHelpers';

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key) => key }) }));

const stay = (extra = {}) => ({
  id: 'old', room_id: 'r1', guest_name: 'Eski Misafir', status: 'checked_out', adults: 2,
  check_in: '2026-09-10', check_out: '2026-09-14', checked_out_business_date: '2026-09-12', ...extra,
});

describe('a guest who leaves early', () => {
  it('holds the room only until the day they left', () => {
    expect(roomReleaseDate(stay())).toBe('2026-09-12');
    expect(calculateBookingSpan(stay(), new Date('2026-09-09T00:00:00Z'), 7)).toBe(2);
  });

  it('keeps the booked dates while in house or after a late departure', () => {
    expect(roomReleaseDate(stay({ status: 'checked_in' }))).toBe('2026-09-14');
    expect(roomReleaseDate(stay({ checked_out_business_date: '2026-09-15' }))).toBe('2026-09-14');
    expect(roomReleaseDate(stay({ checked_out_business_date: null }))).toBe('2026-09-14');
  });

  it('leaves room to click when they arrive and leave the same day', () => {
    const sameDay = stay({ checked_out_business_date: '2026-09-10' });
    const next = { ...stay(), id: 'new', status: 'confirmed', check_out: '2026-09-11' };
    const { lanes } = computeUnassignedLanes([sameDay, next]);
    expect(lanes.old).not.toBe(lanes.new);

    const dates = [9, 10, 11, 12].map((day) => new Date(`2026-09-${String(day).padStart(2, '0')}T00:00:00Z`));
    render(
      <CalendarGrid rooms={[{ id: 'r1', room_number: '101', room_type: 'standard', status: 'dirty' }]}
        bookings={[sameDay]} roomBlocks={[]} dateRange={dates} daysToShow={4} currentDate={dates[0]}
        collapsedTypes={new Set()} setCollapsedTypes={vi.fn()} conflicts={[]} onCellClick={vi.fn()} />,
    );
    const cellWidth = parseFloat(screen.getByTestId('calendar-cell-101-2026-09-10').parentElement.style.width) / 4;
    expect(parseFloat(screen.getByTestId('booking-bar-old').style.width)).toBeLessThan(cellWidth / 2);
    fireEvent.click(screen.getByTestId('calendar-cell-101-2026-09-10'));
  });
});
