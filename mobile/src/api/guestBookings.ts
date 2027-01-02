import { api } from './client';

export type GuestBookingHotel = {
  id?: string;
  property_name?: string;
  hotel_name?: string;
  address?: string;
};

export type GuestBookingRoom = {
  room_number?: string;
  room_type?: string;
  floor?: number;
};

export type GuestBooking = {
  id: string;
  tenant_id?: string;
  confirmation_number?: string;
  check_in?: string;
  check_out?: string;
  status?: string;
  guests_count?: number;
  total_amount?: number;
  currency?: string | null;
  guest_name?: string;
  qr_code_data?: string;
  can_checkin?: boolean;
  can_communicate?: boolean;
  can_order_services?: boolean;
  hotel?: GuestBookingHotel;
  room?: GuestBookingRoom;
};

export type GuestBookingsResponse = {
  active_bookings: GuestBooking[];
  past_bookings: GuestBooking[];
};

export async function getGuestBookings(): Promise<GuestBookingsResponse> {
  // Let failures surface: an empty answer would tell the guest the stay is gone.
  return api.get<GuestBookingsResponse>('/api/guest/bookings');
}

export type DigitalKey = {
  key_id: string;
  room_number?: string;
  guest_id?: string;
  token?: string;
  expires_at?: string;
};

/** Door key issued by the hotel; 404 until reception has checked the guest in. */
export async function getDigitalKey(bookingId: string): Promise<DigitalKey> {
  const key = await api.get<DigitalKey>(`/api/guest/digital-key/${bookingId}`);
  return {
    key_id: key.key_id,
    room_number: key.room_number,
    guest_id: key.guest_id,
    token: key.token,
    expires_at: key.expires_at,
  };
}
