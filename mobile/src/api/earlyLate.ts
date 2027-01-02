import { api } from './client';

export type EarlyLateDirection = 'early_checkin' | 'late_checkout';

export type EarlyLateRule = {
  id?: string;
  label?: string;
  from_hour?: number;
  to_hour?: number;
  charge_type?: string;
  charge_value?: number;
};

export type EarlyLateCalcResponse = {
  applicable: boolean;
  amount: number;
  currency?: string;
  reason?: string;
  rule?: EarlyLateRule | null;
  actual_hour?: number;
  nightly_rate?: number;
  total?: number;
  nights?: number;
  label?: string;
};

export async function calculateEarlyLate(
  bookingId: string,
  direction: EarlyLateDirection,
  hour: number,
): Promise<EarlyLateCalcResponse> {
  return api.post<EarlyLateCalcResponse>(`/api/guest/early-late/${encodeURIComponent(bookingId)}`, { direction, hour });
}

/** The server prices the request again; reception approves and charges it. */
export async function submitEarlyLateRequest(
  bookingId: string,
  direction: EarlyLateDirection,
  hour: number,
): Promise<{ success: boolean; request_id?: string }> {
  return api.post(`/api/guest/early-late/${encodeURIComponent(bookingId)}`, { direction, hour, submit: true });
}
