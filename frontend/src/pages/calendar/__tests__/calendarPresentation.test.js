import { describe, expect, it } from 'vitest';
import {
  formatCalendarMonthRange,
  formatRoomTypeLabel,
  normalizeRoomTypeKey,
} from '../CalendarGrid';

describe('calendar presentation normalization', () => {
  it('groups room types case-insensitively', () => {
    expect(normalizeRoomTypeKey('Standard')).toBe('standard');
    expect(normalizeRoomTypeKey(' standard ')).toBe('standard');
  });

  it('shows the room type name as the hotel wrote it', () => {
    expect(formatRoomTypeLabel('TEST Deluxe')).toBe('TEST Deluxe');
    expect(formatRoomTypeLabel(' TEST Standart ')).toBe('TEST Standart');
    expect(formatRoomTypeLabel('ışıklı oda')).toBe('Işıklı oda');
    expect(formatRoomTypeLabel('')).toBe('Standart');
  });

  it('shows both months when the visible range crosses a month boundary', () => {
    expect(formatCalendarMonthRange([
      new Date('2026-09-24T00:00:00'),
      new Date('2026-10-07T00:00:00'),
    ])).toBe('EYLÜL — EKİM 2026');
  });

  it('shows both years when the visible range crosses a year boundary', () => {
    expect(formatCalendarMonthRange([
      new Date('2026-12-28T00:00:00'),
      new Date('2027-01-10T00:00:00'),
    ])).toBe('ARALIK 2026 — OCAK 2027');
  });

  it('keeps an upper-case room type in the same group as its mixed-case spelling', () => {
    expect(normalizeRoomTypeKey('SUITE')).toBe(normalizeRoomTypeKey('Suite'));
    expect(normalizeRoomTypeKey('AİLE ODASI')).toBe(normalizeRoomTypeKey('Aile Odası'));
  });
});
