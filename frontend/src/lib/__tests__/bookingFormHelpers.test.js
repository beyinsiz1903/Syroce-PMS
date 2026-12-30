import { describe, expect, it } from 'vitest';
import { applyRoomPrice, isManualPrice, roomPriceTotal } from '../bookingAutoPrice';
import { foldGuestText, matchLocalGuests, mergeGuestResults } from '../guestSearch';
import { emptyKbsIdentity, kbsIdentityInvalid, kbsIdentityPayload } from '../kbsIdentity';

const guests = [
  { id: 'g1', name: 'ŞİRİN Işık', email: 'sirin@example.test', phone: '+90 532 000 11 22' },
  { id: 'g2', name: 'Ali Veli', email: 'ali@example.test', phone: '0533 111 22 33' },
];

describe('guest search helpers', () => {
  it('matches names without Turkish letters, e-mail and phone digits', () => {
    expect(foldGuestText('ŞİRİN Işık')).toBe('sirin isik');
    expect(matchLocalGuests(guests, 'isik sirin').map(g => g.id)).toEqual(['g1']);
    expect(matchLocalGuests(guests, 'ali@example').map(g => g.id)).toEqual(['g2']);
    expect(matchLocalGuests(guests, '532 000').map(g => g.id)).toEqual(['g1']);
    expect(matchLocalGuests(guests, 'a')).toEqual([]);
    expect(matchLocalGuests(null, 'ali')).toEqual([]);
  });

  it('keeps server rows first and never lists a guest twice', () => {
    expect(mergeGuestResults([{ id: 'g2', name: 'Sunucu' }], guests).map(g => g.name)).toEqual(['Sunucu', 'ŞİRİN Işık']);
    expect(mergeGuestResults(undefined, guests)).toHaveLength(2);
  });
});

describe('room price prefill', () => {
  const room = { id: 'r1', base_price: 1000 };
  const line = { room_id: 'r1', total_amount: 0, base_rate: 0 };

  it('fills, follows date changes and settles without another change', () => {
    const two = applyRoomPrice(line, { room, nights: 2, currency: 'TRY', tenantCurrency: 'TRY' });
    expect(two).toMatchObject({ base_rate: 1000, total_amount: 2000, price_source: 'room' });
    expect(applyRoomPrice(two, { room, nights: 2, currency: 'TRY', tenantCurrency: 'TRY' })).toBe(two);
    expect(applyRoomPrice(two, { room, nights: 3, currency: 'TRY', tenantCurrency: 'TRY' }).total_amount).toBe(3000);
  });

  it('never overwrites a typed amount', () => {
    const typed = { ...line, total_amount: 750, price_source: 'manual' };
    expect(isManualPrice(typed)).toBe(true);
    expect(applyRoomPrice(typed, { room, nights: 2 })).toBe(typed);
    const cleared = { ...line, price_source: 'manual' };
    expect(applyRoomPrice(cleared, { room, nights: 2 })).toBe(cleared);
  });

  it('keeps an entered nightly rate and lets the total follow the dates', () => {
    const nightly = { ...line, base_rate: 1200, price_source: 'nightly' };
    const two = applyRoomPrice(nightly, { room, nights: 2 });
    expect(two).toMatchObject({ base_rate: 1200, total_amount: 2400, price_source: 'nightly' });
    expect(applyRoomPrice(two, { room, nights: 2 })).toBe(two);
    expect(applyRoomPrice(two, { room, nights: 1 }).total_amount).toBe(1200);
  });

  it('drops the suggestion when the currency differs or the room has no price', () => {
    const filled = applyRoomPrice(line, { room, nights: 1, currency: 'TRY', tenantCurrency: 'TRY' });
    expect(applyRoomPrice(filled, { room, nights: 1, currency: 'EUR', tenantCurrency: 'TRY' }))
      .toMatchObject({ base_rate: 0, total_amount: 0, price_source: null });
    expect(applyRoomPrice(line, { room: { id: 'r1' }, nights: 1 })).toBe(line);
  });

  it('leaves the total to per-person pricing', () => {
    expect(applyRoomPrice({ ...line, total_amount: 0 }, { room, nights: 2, perPerson: true }))
      .toMatchObject({ base_rate: 1000, total_amount: 0 });
  });

  it('returns no suggestion without a price or a stay', () => {
    expect(roomPriceTotal(room, 2)).toBe(2000);
    expect(roomPriceTotal(room, 0)).toBeNull();
    expect(roomPriceTotal({}, 2)).toBeNull();
  });
});

describe('identity on a reservation', () => {
  it('sends nothing when the operator entered nothing', () => {
    expect(kbsIdentityPayload(emptyKbsIdentity())).toEqual({});
    expect(kbsIdentityInvalid(emptyKbsIdentity())).toEqual([]);
  });

  it('checks only what was typed', () => {
    expect(kbsIdentityInvalid({ ...emptyKbsIdentity(), id_number: '123' })).toEqual(['id_number_invalid']);
    expect(kbsIdentityInvalid({ ...emptyKbsIdentity(), birth_date: '2999-01-01' })).toEqual(['birth_date_invalid']);
    expect(kbsIdentityPayload({ ...emptyKbsIdentity(), gender: 'F' }))
      .toEqual({ nationality: 'TR', id_type: 'tc_kimlik', gender: 'F' });
  });
});
