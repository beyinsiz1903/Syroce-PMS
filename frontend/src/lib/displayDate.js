import { hotelEventDay } from './hotelEventTime';

const dotted = (day) => day.split('-').reverse().join('.');

// A stay, service or due date is a calendar day, not an instant: show the day
// that was stored, whatever language or time zone the browser runs in.
export function formatCalendarDay(value, fallback = '—') {
  if (value instanceof Date) return Number.isFinite(value.getTime()) ? dotted(hotelEventDay(value)) : fallback;
  const day = String(value ?? '').match(/^\d{4}-\d{2}-\d{2}/)?.[0];
  return day ? dotted(day) : fallback;
}

// A recorded moment shown as a day: the hotel's day, not the browser's.
export function formatHotelEventDay(value, fallback = '—') {
  if (/^\d{4}-\d{2}-\d{2}$/.test(String(value ?? ''))) return formatCalendarDay(value, fallback);
  const day = hotelEventDay(value ?? '');
  return day ? dotted(day) : fallback;
}
