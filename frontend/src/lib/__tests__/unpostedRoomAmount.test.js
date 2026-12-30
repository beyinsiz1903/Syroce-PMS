import { describe, expect, it } from 'vitest';
import { unpostedRoomAmount } from '../folioPresentation';

const booking = { status: 'checked_in', total_amount: 1000 };

describe('unposted room amount', () => {
  it('counts only the agreed nights that are not posted yet', () => {
    expect(unpostedRoomAmount({ booking })).toBe(1000);
    expect(unpostedRoomAmount({ booking, charges: [
      { charge_category: 'room', total: 400 },
      { charge_type: 'room_charge', total: 100, voided: true },
      { charge_type: 'room_upgrade', charge_category: 'room', total: 250 },
      { charge_category: 'food', total: 500 },
    ] })).toBe(600);
    expect(unpostedRoomAmount({ booking, charges: [{ charge_category: 'room', total: 1200 }] })).toBe(0);
  });

  it('does not guess for a finished stay, split accounts or an unknown booking', () => {
    expect(unpostedRoomAmount({ booking: { ...booking, status: 'checked_out' } })).toBe(0);
    expect(unpostedRoomAmount({ booking: { ...booking, status: 'cancelled' } })).toBe(0);
    expect(unpostedRoomAmount({ booking, folios: [{ id: 'a' }, { id: 'b' }] })).toBe(0);
    expect(unpostedRoomAmount({ booking: undefined })).toBe(0);
  });
});
