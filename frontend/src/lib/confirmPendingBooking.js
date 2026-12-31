import axios from 'axios';
import { confirmDialog } from '@/lib/dialogs';

/**
 * Ask the user, then confirm a pending booking through the ordinary
 * reservation update, so permissions, history and channel sync stay the same.
 * Resolves to false when the user cancels; server errors are thrown.
 */
export async function confirmPendingBooking(bookingId, guestName) {
  const accepted = await confirmDialog({
    title: 'Rezervasyonu onayla',
    message: `${guestName ? `${guestName} adına yapılan` : 'Bu'} rezervasyon onaylı duruma geçer. Otelinizde rezervasyon onay mesajı açıksa misafire gönderilir.`,
    confirmText: 'Onayla',
  });
  if (!accepted) return false;
  const idempotencyKey = globalThis.crypto?.randomUUID?.() || `confirm-${bookingId}-${Date.now()}-${Math.random()}`;
  await axios.put(`/pms/bookings/${bookingId}`, { status: 'confirmed' }, { headers: { 'Idempotency-Key': idempotencyKey } });
  return true;
}
