/**
 * Calendar utility functions - extracted from ReservationCalendar.js
 * Pure functions with no React dependency
 */

import { isWebsiteChannel } from '../../utils/bookingSource';

// Convert any date value to YYYY-MM-DD string (timezone-safe)
export const toDateStringUTC = (value) => {
  if (typeof value === 'string') {
    return value.slice(0, 10);
  }
  const d = new Date(value);
  const year = d.getUTCFullYear();
  const month = String(d.getUTCMonth() + 1).padStart(2, '0');
  const day = String(d.getUTCDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
};

// The room-block endpoint deliberately returns a JSON array.  Older callers
// also accepted a { blocks: [...] } envelope, so keep one normalization point
// for both shapes instead of silently replacing a valid array with [].
export const normalizeRoomBlocksResponse = (data) => (
  Array.isArray(data) ? data : data?.blocks || []
);

// Apply both sides of a confirmed room swap in one immutable state update.
// The API remains authoritative, but the board should not require a manual
// browser refresh before showing the result.
export const applyRoomSwap = (bookings = [], sourceBooking, targetBooking) => {
  if (!sourceBooking?.id || !targetBooking?.id) return bookings;
  return bookings.map((booking) => {
    if (booking.id === sourceBooking.id) {
      return { ...booking, room_id: targetBooking.room_id };
    }
    if (booking.id === targetBooking.id) {
      return { ...booking, room_id: sourceBooking.room_id };
    }
    return booking;
  });
};

// A resize handle is dropped on the final occupied night. Checkout remains
// exclusive, so the persisted checkout date is the following calendar day.
export const checkoutAfterCalendarNight = (value) => {
  const day = toDateStringUTC(value);
  const parsed = new Date(`${day}T00:00:00Z`);
  if (Number.isNaN(parsed.getTime())) return '';
  parsed.setUTCDate(parsed.getUTCDate() + 1);
  return toDateStringUTC(parsed);
};

export const validateStayResize = (booking, targetNight, minimumCheckout = '') => {
  const status = String(booking?.status || '').toLowerCase();
  if (['checked_out', 'cancelled', 'no_show'].includes(status)) {
    return { ok: false, error: 'Tamamlanmış veya iptal edilmiş rezervasyonların tarihleri değiştirilemez.' };
  }

  const checkIn = toDateStringUTC(booking?.check_in);
  const currentCheckOut = toDateStringUTC(booking?.check_out);
  const newCheckOut = checkoutAfterCalendarNight(targetNight);
  if (!checkIn || !newCheckOut || newCheckOut <= checkIn) {
    return { ok: false, error: 'Çıkış tarihi giriş tarihinden sonra olmalıdır.' };
  }
  if (minimumCheckout && newCheckOut < minimumCheckout) {
    return { ok: false, error: `Çıkış tarihi ${minimumCheckout} tarihinden önce olamaz.` };
  }
  if (newCheckOut === currentCheckOut) return { ok: false, unchanged: true };
  return { ok: true, newCheckOut, extending: newCheckOut > currentCheckOut };
};

// Check if booking overlaps with date
export const isBookingOnDate = (booking, date) => {
  const dayStr = toDateStringUTC(date);
  const checkIn = toDateStringUTC(booking.check_in);
  const checkOut = toDateStringUTC(booking.check_out);
  return dayStr >= checkIn && dayStr < checkOut;
};

// Hedef hücreye bırakılan bir rezervasyon için yalnızca o gece gerçekten
// konaklayan aktif kayıtlar takas adayıdır. Özellikle aynı gün çıkış yapan
// önceki kayıt, saat bilgisi öğlene kadar sürse bile sonraki gecenin oda
// takasını engellememelidir.
export const ACTIVE_ROOM_BOOKING_STATUSES = new Set([
  'confirmed',
  'guaranteed',
  'checked_in',
  'pending',
]);

export const getActiveBookingsForRoomOnDate = (roomId, date, bookings = []) => (
  bookings.filter((booking) => (
    booking.room_id === roomId
    && ACTIVE_ROOM_BOOKING_STATUSES.has(String(booking.status || '').toLowerCase())
    && isBookingOnDate(booking, date)
  ))
);

// Find genuine room conflicts using hotel-night dates, not arrival/departure
// clock times. A stay is the half-open interval [check_in_date, check_out_date):
// its checkout day is therefore available for the next guest's check-in.
// This mirrors the backend's atomic booking guard and the calendar cell logic.
export const findCalendarConflicts = (bookings = [], rooms = []) => {
  if (!bookings.length || !rooms.length) return [];

  const skippedStatuses = new Set(['cancelled', 'checked_out', 'no_show']);
  const bookingsByRoom = new Map();
  for (const booking of bookings) {
    if (skippedStatuses.has(booking.status) || !booking.room_id) continue;
    const roomBookings = bookingsByRoom.get(booking.room_id) || [];
    roomBookings.push(booking);
    bookingsByRoom.set(booking.room_id, roomBookings);
  }

  const conflicts = [];
  for (const room of rooms) {
    const roomBookings = bookingsByRoom.get(room.id);
    if (!roomBookings || roomBookings.length < 2) continue;

    for (let i = 0; i < roomBookings.length; i++) {
      const booking1 = roomBookings[i];
      const start1 = toDateStringUTC(booking1.check_in);
      const end1 = toDateStringUTC(booking1.check_out);
      if (!start1 || !end1 || start1 >= end1) continue;

      for (let j = i + 1; j < roomBookings.length; j++) {
        const booking2 = roomBookings[j];
        const start2 = toDateStringUTC(booking2.check_in);
        const end2 = toDateStringUTC(booking2.check_out);
        if (!start2 || !end2 || start2 >= end2) continue;

        if (start1 < end2 && start2 < end1) {
          conflicts.push({
            type: 'overbooking',
            room_id: room.id,
            room_number: room.room_number,
            booking1_id: booking1.id,
            booking2_id: booking2.id,
            guest1: booking1.guest_name,
            guest2: booking2.guest_name,
            overlap_start: start1 > start2 ? start1 : start2,
            overlap_end: end1 < end2 ? end1 : end2,
          });
        }
      }
    }
  }
  return conflicts;
};

// Check if booking starts on this date
export const isBookingStart = (booking, date) => {
  return toDateStringUTC(date) === toDateStringUTC(booking.check_in);
};

// Check if room is occupied on specific day
export const isRoomOccupiedOnDay = (roomId, day, bookings) => {
  const dayStr = toDateStringUTC(day);
  return bookings.some(b => {
    if (b.room_id !== roomId) return false;
    if (b.status === 'cancelled' || b.status === 'checked_out' || b.status === 'no_show') return false;
    const checkIn = toDateStringUTC(b.check_in);
    const checkOut = toDateStringUTC(b.check_out);
    return dayStr >= checkIn && dayStr < checkOut;
  });
};

// Get booking for room on specific date
// NOT: checked_out olan geçmiş rezervasyonlar takvimde turuncu kart olarak gösterilir
// (HotelRunner stili). Sadece cancelled / no_show gösterilmez.
export const getBookingForRoomOnDate = (roomId, date, bookings) => {
  const dayStr = toDateStringUTC(date);
  return bookings.find(booking => {
    if (booking.room_id !== roomId) return false;
    if (booking.status === 'cancelled' || booking.status === 'no_show') return false;
    const checkIn = toDateStringUTC(booking.check_in);
    const checkOut = toDateStringUTC(booking.check_out);
    return dayStr >= checkIn && dayStr < checkOut;
  });
};

// Room statuses that mark the room itself as unsellable (out of order / out of
// service / maintenance) regardless of the booking calendar. Mirror of the
// mobile grid helper so web ve mobil aynı önceliği paylaşır.
export const BLOCKED_ROOM_STATUSES = new Set([
  'out_of_order',
  'out_of_service',
  'maintenance',
  'ooo',
  'oos',
]);

export const isBlockedRoomStatus = (status) =>
  BLOCKED_ROOM_STATUSES.has((status || '').toLowerCase());

// Normalizes the backend's explicit occupancy discriminator to a status string,
// or null when the field is absent/unrecognized (so callers fall back to the
// legacy free-text `reason` heuristic). Tolerant of casing/whitespace.
export const normalizeOccupancyStatus = (value) => {
  switch ((value || '').trim().toLowerCase()) {
    case 'free':
      return 'free';
    case 'occupied':
      return 'occupied';
    case 'blocked':
      return 'blocked';
    default:
      return null;
  }
};

// Resolve a room's occupancy ('free' | 'occupied' | 'blocked') from an
// availability payload. OOO/OOS room status wins over everything; otherwise we
// trust the backend's explicit `occupancy_status` discriminator (occupied >
// blocked > free) when present. Only when it is missing do we fall back to the
// legacy free-text `reason` heuristic ("booked" -> occupied, else blocked) so
// localized reason metni (ör. "rezerve") doluluğu yanlış göstermesin.
export const roomOccupancyStatus = (room) => {
  if (!room) return 'free';
  if (isBlockedRoomStatus(room.status)) return 'blocked';
  const explicit = normalizeOccupancyStatus(room.occupancy_status);
  if (explicit) return explicit;
  if (room.available === false) {
    const reason = (room.reason || '').toLowerCase();
    return reason.includes('booked') ? 'occupied' : 'blocked';
  }
  return 'free';
};

// Derive a calendar GRID cell's occupancy ('free' | 'occupied' | 'blocked')
// from the signals the grid already computes per room-day (an active booking
// covering that day, an active room block on that date, and the room's own
// OOO/OOS status). Mirrors roomOccupancyStatus önceliğini — OOO/OOS oda durumu
// her şeyin önünde, sonra occupied > blocked > free — böylece ana takvim
// ızgarası, "Oda Bul" müsaitlik ekranı ve mobil grid aynı sıralamayı paylaşır.
export const cellOccupancyStatus = ({ covered, blocked, roomStatus } = {}) => {
  if (isBlockedRoomStatus(roomStatus)) return 'blocked';
  if (covered) return 'occupied';
  if (blocked) return 'blocked';
  return 'free';
};

// Subtle background tint classes for a grid cell's occupancy status. Tutulan
// alfa düşük (/30-/40) ki rezervasyon barları, blok şeridi ve past/today/weekend
// tonları üzerine net binsin (overlay olarak uygulanır, taban bg ezilmez).
// Renkler dosyadaki nokta göstergeleriyle tutarlı: free=yeşil, occupied=kırmızı,
// blocked=gri. emoji yok.
export const getCellOccupancyTint = (status) => {
  switch (status) {
    case 'occupied':
      return 'bg-rose-100/40';
    case 'blocked':
      return 'bg-slate-300/40';
    case 'free':
      return 'bg-emerald-50/40';
    default:
      return '';
  }
};

// Get room block for room on specific date
export const getRoomBlockForDate = (roomId, date, roomBlocks) => {
  const dayStr = toDateStringUTC(date);
  return roomBlocks.find(block => {
    if (block.room_id !== roomId || block.status !== 'active') return false;
    const blockStart = toDateStringUTC(block.start_date);
    const blockEnd = block.end_date ? toDateStringUTC(block.end_date) : '9999-12-31';
    // Room blocks use the same half-open date interval as bookings and
    // room-night locks: [start_date, end_date).  This keeps a block released
    // for the date selected as "tekrar satışa açılma" in the UI.
    return dayStr >= blockStart && dayStr < blockEnd;
  });
};

// Check if block starts on this date
export const isRoomBlockedForSaleOnDate = (room, date, roomBlocks = []) => {
  const day = toDateStringUTC(date);
  return isBlockedRoomStatus(room.status) || roomBlocks.some(block => (
    block.room_id === room.id && block.status === 'active' && !block.allow_sell
    && day >= toDateStringUTC(block.start_date)
    && (!block.end_date || day < toDateStringUTC(block.end_date))
  ));
};

export const getRoomTypeCapacityForDate = (rooms, date, roomBlocks = []) => {
  // Count rooms, not block records: overlapping blocks consume one room only.
  const blocked = rooms.filter(room => isRoomBlockedForSaleOnDate(room, date, roomBlocks)).length;
  return { total: rooms.length, blocked, sellable: rooms.length - blocked };
};

export const isBlockStart = (block, date) => {
  return toDateStringUTC(date) === toDateStringUTC(block.start_date);
};

// Calculate block span (visible days)
export const calculateBlockSpan = (block, startDate, daysToShow) => {
  const blockStart = toDateStringUTC(block.start_date);
  const blockEnd = block.end_date ? toDateStringUTC(block.end_date) : '9999-12-31';
  const rangeStart = toDateStringUTC(startDate);
  const rangeEndDate = new Date(startDate);
  rangeEndDate.setDate(rangeEndDate.getDate() + daysToShow);
  const rangeEnd = toDateStringUTC(rangeEndDate);
  const visibleStart = blockStart > rangeStart ? blockStart : rangeStart;
  const visibleEnd = blockEnd < rangeEnd ? blockEnd : rangeEnd;
  const startMs = new Date(visibleStart).getTime();
  const endMs = new Date(visibleEnd).getTime();
  const days = Math.ceil((endMs - startMs) / (1000 * 60 * 60 * 24));
  return Math.max(1, Math.min(days, daysToShow));
};

// The day a stay stops holding the room. After an early departure the booked
// check-out stays on the record, but the room is free from the day the guest left.
export const roomReleaseDate = (booking) => {
  const booked = toDateStringUTC(booking?.check_out);
  if (String(booking?.status || '').toLowerCase() !== 'checked_out') return booked;
  const left = booking.checked_out_business_date || booking.checked_out_at;
  const departed = left ? toDateStringUTC(left) : '';
  if (!departed || departed >= booked) return booked;
  const arrived = toDateStringUTC(booking.check_in);
  return departed < arrived ? arrived : departed;
};

// Arrived and left the same day: no night was used, the card takes half a cell.
export const leftOnArrivalDay = (booking) =>
  String(booking?.status || '').toLowerCase() === 'checked_out'
  && roomReleaseDate(booking) === toDateStringUTC(booking.check_in);

// Calculate booking span width (visible days)
export const calculateBookingSpan = (booking, startDate, daysToShow) => {
  const checkIn = toDateStringUTC(booking.check_in);
  const checkOut = roomReleaseDate(booking);
  const rangeStart = toDateStringUTC(startDate);
  const rangeEndDate = new Date(startDate);
  rangeEndDate.setDate(rangeEndDate.getDate() + daysToShow);
  const rangeEnd = toDateStringUTC(rangeEndDate);
  const effectiveStart = checkIn < rangeStart ? rangeStart : checkIn;
  const effectiveEnd = checkOut > rangeEnd ? rangeEnd : checkOut;
  const startMs = new Date(effectiveStart).getTime();
  const endMs = new Date(effectiveEnd).getTime();
  const nights = Math.ceil((endMs - startMs) / (1000 * 60 * 60 * 24));
  return Math.max(1, nights);
};

// Status color mapping
export const getStatusColor = (status) => {
  const colors = {
    confirmed: 'bg-blue-600',
    checked_in: 'bg-green-600',
    checked_out: 'bg-amber-500',
    cancelled: 'bg-red-500',
    guaranteed: 'bg-cyan-600'
  };
  return colors[status] || 'bg-blue-500';
};

// Market segment color
export const getSegmentColor = (segment) => {
  const colors = {
    corporate: 'bg-blue-600',
    'ota': 'bg-indigo-600',
    'walk_in': 'bg-amber-500',
    'walk-in': 'bg-amber-500',
    group: 'bg-green-600',
    leisure: 'bg-pink-500',
    government: 'bg-indigo-600',
    default: 'bg-blue-500'
  };
  return colors[segment?.toLowerCase()] || colors.default;
};

// Rate type info
export const getRateTypeInfo = (booking) => {
  const rateTypes = {
    'corp_std': { label: 'CORP-STD', color: 'text-blue-300' },
    'corp_pref': { label: 'CORP-PREF', color: 'text-blue-200' },
    'gov': { label: 'GOV', color: 'text-indigo-300' },
    'leisure': { label: 'RACK', color: 'text-pink-300' },
    'ota': { label: 'OTA', color: 'text-indigo-300' },
    'group': { label: 'GROUP', color: 'text-green-300' }
  };
  return rateTypes[booking.rate_type] || { label: booking.rate_type?.toUpperCase() || 'STD', color: 'text-gray-300' };
};

/**
 * Flatten the unified Syroce rate grid into one visible room-type/day rate.
 * The reservation calendar has no rate-plan row, so when several plans exist
 * it shows the lowest configured positive selling rate. Reservation totals
 * are intentionally not an input: an OTA booking must never rewrite the
 * hotel's public calendar price label.
 */
export const buildCalendarRateLookup = (grid = []) => {
  const lookup = {};
  for (const row of Array.isArray(grid) ? grid : []) {
    const roomType = row?.pms_room_type || row?.room_type_name;
    if (!roomType) continue;
    for (const day of Array.isArray(row?.dates) ? row.dates : []) {
      const rate = Number(day?.rate);
      if (!day?.date || !Number.isFinite(rate) || rate <= 0) continue;
      const key = `${roomType}|${day.date}`;
      if (lookup[key] == null || rate < lookup[key]) lookup[key] = rate;
    }
  }
  return lookup;
};

// Resolve the same published selling rate that the room board shows for a
// concrete room-night. A room's base_price is only a fallback when the rate
// grid has no value for that date.
export const getCalendarRoomNightRate = (dailyRates = {}, room = {}, date, fallback = 0) => {
  const roomType = room?.room_type || room?.room_type_name || '';
  const configured = Number(dailyRates[`${roomType}|${toDateStringUTC(date)}`]);
  if (Number.isFinite(configured) && configured > 0) return configured;

  const baseRate = Number(room?.base_price);
  if (Number.isFinite(baseRate) && baseRate > 0) return baseRate;
  return fallback;
};

// Sum published nightly rates across a stay. This lets a multi-night quick
// booking follow the visible room-board prices when individual dates differ.
export const getCalendarStayTotal = (dailyRates = {}, room = {}, checkIn, checkOut, fallback = 0) => {
  const start = toDateStringUTC(checkIn);
  const end = toDateStringUTC(checkOut);
  if (!start || !end || start >= end) return 0;

  const cursor = new Date(`${start}T00:00:00Z`);
  let total = 0;
  while (toDateStringUTC(cursor) < end) {
    total += getCalendarRoomNightRate(dailyRates, room, cursor, fallback);
    cursor.setUTCDate(cursor.getUTCDate() + 1);
  }
  return total;
};

// Booking arrival/stayover/departure status
export const getBookingStatus = (booking, date) => {
  const dayStr = toDateStringUTC(date);
  const checkInStr = toDateStringUTC(booking.check_in);
  const checkOutStr = toDateStringUTC(booking.check_out);
  if (dayStr === checkInStr) return 'arrival';
  if (dayStr === checkOutStr) return 'departure';
  if (dayStr > checkInStr && dayStr < checkOutStr) return 'stayover';
  return null;
};

// Status label
export const getStatusLabel = (status) => {
  const labels = {
    pending: 'Beklemede',
    confirmed: 'Onaylandı',
    checked_in: 'Otelde',
    checked_out: 'Çıkış Yapıldı',
    cancelled: 'İptal Edildi',
    guaranteed: 'Garantili'
  };
  return labels[status] || status;
};

// OTA info
export const getOTAInfo = (channel) => {
  const otaData = {
    'booking_com': { label: 'BKG', name: 'Booking.com', color: 'bg-indigo-600' },
    'expedia': { label: 'EXP', name: 'Expedia', color: 'bg-blue-600' },
    'airbnb': { label: 'ABNB', name: 'Airbnb', color: 'bg-red-600' },
    'agoda': { label: 'AGD', name: 'Agoda', color: 'bg-indigo-600' },
    'hotels_com': { label: 'HTL', name: 'Hotels.com', color: 'bg-rose-600' },
    'direct': { label: 'DIR', name: 'Direct', color: 'bg-green-600' },
    'phone': { label: 'TEL', name: 'Phone', color: 'bg-gray-600' },
    'walk_in': { label: 'WLK', name: 'Walk-in', color: 'bg-amber-600' }
  };
  return otaData[channel] || { label: 'OTA', name: 'OTA', color: 'bg-gray-600' };
};

// Calendar bars deliberately use only three operational colors. Dates, OTA
// source and urgency must not change a reservation's color; the lifecycle
// status is the single source of truth.
export const getBookingStatusColor = (booking) => {
  if (booking.status === 'checked_in') return { bg: '#16a34a', border: '#15803d' };
  if (booking.status === 'checked_out') return { bg: '#dc2626', border: '#b91c1c' };
  return { bg: '#2563eb', border: '#1d4ed8' };
};

export const applyBookingOperation = (bookings, { bookingId, operation }, timestamp = new Date().toISOString()) => (
  bookings.map((booking) => {
    if (booking.id !== bookingId) return booking;
    if (operation === 'checked_in') {
      return { ...booking, status: 'checked_in', checked_in_at: booking.checked_in_at || timestamp };
    }
    if (operation === 'checked_out') {
      return { ...booking, status: 'checked_out', checked_out_at: booking.checked_out_at || timestamp };
    }
    if (operation === 'confirmed') return { ...booking, status: 'confirmed' };
    if (operation === 'no_show') return { ...booking, status: 'no_show' };
    if (operation === 'cancelled') return { ...booking, status: 'cancelled' };
    return booking;
  })
);

// Source-based booking card color mapping (legacy, kept for compatibility)
export const getSourceColor = (booking) => {
  const channel = (booking.ota_channel || booking.source_channel || booking.channel || booking.source || '').toLowerCase();
  if ((channel === 'agency' || booking.agency_id) && booking.agency_name) {
    return { bg: '#0F766E', border: '#115E59', label: booking.agency_name };
  }
  if (channel === 'agency') return { bg: '#0F766E', border: '#115E59', label: 'Acente' };
  if (isWebsiteChannel(channel)) return { bg: '#374151', border: '#1F2937', label: 'Web Sitesi' };
  if (channel.includes('expedia')) return { bg: '#F97316', border: '#EA580C', label: 'Expedia' };
  if (channel.includes('booking')) return { bg: '#1D4ED8', border: '#1E40AF', label: 'Booking.com' };
  if (channel.includes('tatilbudur')) return { bg: '#2563EB', border: '#1D4ED8', label: 'Tatilbudur.com' };
  if (channel.includes('airbnb')) return { bg: '#E11D48', border: '#BE123C', label: 'Airbnb' };
  if (channel.includes('agoda')) return { bg: '#7C3AED', border: '#6D28D9', label: 'Agoda' };
  if (channel.includes('hotels')) return { bg: '#BE123C', border: '#9F1239', label: 'Hotels.com' };
  if (channel.includes('online')) return { bg: '#2563EB', border: '#1D4ED8', label: 'Online' };
  if (channel.includes('setur')) return { bg: '#0D9488', border: '#0F766E', label: 'Setur' };
  if (channel.includes('etstur') || channel === 'ets') return { bg: '#0891B2', border: '#0E7490', label: 'Etstur' };
  if (channel.includes('odamax')) return { bg: '#F59E0B', border: '#D97706', label: 'Odamax' };
  if (channel.includes('tatilsepeti')) return { bg: '#EF4444', border: '#DC2626', label: 'Tatilsepeti' };
  if (channel.includes('jolly')) return { bg: '#8B5CF6', border: '#7C3AED', label: 'Jolly' };
  if (channel.includes('hotelrunner')) return { bg: '#3B82F6', border: '#2563EB', label: 'HotelRunner' };
  if (channel === 'direct' || channel === 'phone' || channel === 'walk_in' || channel === 'walk-in') return { bg: '#374151', border: '#1F2937', label: 'Kesin' };
  return { bg: '#374151', border: '#1F2937', label: 'Kesin' };
};

// Turkish day names
export const turkishDayNames = ['Paz', 'Pzt', 'Sal', 'Çar', 'Per', 'Cum', 'Cts'];

export const formatDateWithDay = (date) => {
  const dayName = turkishDayNames[date.getUTCDay()];
  const dayNum = String(date.getUTCDate()).padStart(2, '0');
  return { dayName, dayNum };
};

export const isWeekend = (date) => {
  const day = date.getUTCDay();
  return day === 0 || day === 6;
};

export const isToday = (date) => {
  const today = new Date();
  return date.toDateString() === today.toDateString();
};

// Check if date is before today (for visual styling of past dates)
export const isPastDate = (date) => {
  const dateStr = toDateStringUTC(date);
  const today = new Date().toISOString().slice(0, 10);
  return dateStr < today;
};

// Heatmap
export const getHeatmapColor = (intensity) => {
  const colors = {
    'critical': 'bg-red-100 border-red-300',
    'high': 'bg-amber-100 border-amber-300',
    'moderate': 'bg-yellow-100 border-yellow-300',
    'medium': 'bg-green-100 border-green-300',
    'low': 'bg-white'
  };
  return colors[intensity] || colors.low;
};

// Get unassigned bookings for a room type
export const getUnassignedBookingsForType = (roomType, bookings, dateRange) => {
  const rangeStart = dateRange.length > 0 ? toDateStringUTC(dateRange[0]) : '';
  const rangeEnd = dateRange.length > 0 ? toDateStringUTC(dateRange[dateRange.length - 1]) : '';
  const rtLower = roomType.toLowerCase();
  return bookings.filter(booking => {
    if (booking.status === 'cancelled' || booking.status === 'checked_out' || booking.status === 'no_show') return false;
    if (booking.room_id) return false;
    // Match by room_type OR room_type_id (OTA imports may use provider room names)
    const bType = (booking.room_type || '').toLowerCase();
    const bTypeId = (booking.room_type_id || '').toLowerCase();
    if (bType !== rtLower && bTypeId !== rtLower) return false;
    if (rangeStart && rangeEnd) {
      const checkIn = toDateStringUTC(booking.check_in);
      const checkOut = toDateStringUTC(booking.check_out);
      if (checkIn > rangeEnd || checkOut <= rangeStart) return false;
    }
    return true;
  });
};

// Compute lane allocation for unassigned bookings
export const computeUnassignedLanes = (unassignedBookings) => {
  if (!unassignedBookings.length) return { lanes: {}, maxLane: 0 };
  const sorted = [...unassignedBookings].sort((a, b) => {
    const aIn = toDateStringUTC(a.check_in);
    const bIn = toDateStringUTC(b.check_in);
    if (aIn !== bIn) return aIn < bIn ? -1 : 1;
    const aOut = toDateStringUTC(a.check_out);
    const bOut = toDateStringUTC(b.check_out);
    return aOut < bOut ? -1 : 1;
  });
  // A same-day departure still draws a card on that day; stack the next guest below it.
  const laneEnd = (booking) => (leftOnArrivalDay(booking)
    ? checkoutAfterCalendarNight(booking.check_in)
    : roomReleaseDate(booking));
  const lanes = {};
  const laneEnds = [];
  let maxLane = 0;
  for (const booking of sorted) {
    const checkIn = toDateStringUTC(booking.check_in);
    let placed = false;
    for (let i = 0; i < laneEnds.length; i++) {
      if (checkIn >= laneEnds[i]) {
        lanes[booking.id] = i;
        laneEnds[i] = laneEnd(booking);
        placed = true;
        break;
      }
    }
    if (!placed) {
      const lane = laneEnds.length;
      lanes[booking.id] = lane;
      laneEnds.push(laneEnd(booking));
      if (lane > maxLane) maxLane = lane;
    }
  }
  return { lanes, maxLane };
};

// Unassigned booking urgency classification
export const getUnassignedUrgency = (booking, businessDate = null) => {
  const today = businessDate || toDateStringUTC(new Date());
  const tomorrow = (() => {
    const d = new Date(`${today}T00:00:00Z`);
    d.setUTCDate(d.getUTCDate() + 1);
    return toDateStringUTC(d);
  })();
  const checkIn = toDateStringUTC(booking.check_in);

  if (!booking.check_in || !/^\d{4}-\d{2}-\d{2}$/.test(checkIn) || Number.isNaN(new Date(`${checkIn}T00:00:00Z`).getTime())) {
    return { level: 'overdue', label: 'Tarih incelenmeli', days: -1, color: 'red' };
  }

  if (checkIn < today) return { level: 'overdue', label: 'Gecikmiş', days: -1, color: 'red' };
  if (checkIn === today) return { level: 'today', label: 'Bugün!', days: 0, color: 'orange' };
  if (checkIn === tomorrow) return { level: 'tomorrow', label: 'Yarın', days: 1, color: 'amber' };
  const diffMs = new Date(checkIn) - new Date(today);
  const diffDays = Math.ceil(diffMs / (1000 * 60 * 60 * 24));
  return { level: 'future', label: `${diffDays} gün`, days: diffDays, color: 'blue' };
};

export const getUrgencyBarColors = (urgency) => {
  const map = {
    overdue:  { bg: '#fecaca', border: '#ef4444', stripe: '#dc2626', text: '#991b1b', badge: 'bg-red-600' },
    today:    { bg: '#fed7aa', border: '#f97316', stripe: '#ea580c', text: '#9a3412', badge: 'bg-amber-500' },
    tomorrow: { bg: '#fde68a', border: '#f59e0b', stripe: '#d97706', text: '#92400e', badge: 'bg-amber-500' },
    future:   { bg: '#bfdbfe', border: '#3b82f6', stripe: '#2563eb', text: '#1e40af', badge: 'bg-blue-500' },
  };
  return map[urgency?.level] || map.future;
};

export const sortByUrgency = (bookings, businessDate = null) => {
  const order = { overdue: 0, today: 1, tomorrow: 2, future: 3 };
  return [...bookings].sort((a, b) => {
    const ua = getUnassignedUrgency(a, businessDate);
    const ub = getUnassignedUrgency(b, businessDate);
    if (order[ua.level] !== order[ub.level]) return order[ua.level] - order[ub.level];
    return new Date(a.check_in) - new Date(b.check_in);
  });
};

// Generate date range
export const getDateRange = (currentDate, daysToShow) => {
  const dates = [];
  const start = new Date(currentDate);
  const startYear = start.getFullYear();
  const startMonth = start.getMonth();
  const startDay = start.getDate();
  for (let i = 0; i < daysToShow; i++) {
    const date = new Date(Date.UTC(startYear, startMonth, startDay + i));
    dates.push(date);
  }
  return dates;
};
