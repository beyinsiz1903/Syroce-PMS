import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useRef, useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';

export default function GolfBookingActions({ booking, onChanged }) {
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const completing = booking.status === 'checked_in';
  if (!completing && booking.status !== 'confirmed') return null;

  async function changeStatus() {
    if (pending.current) return;
    if (completing && booking.charge_to_room && !confirm) {
      setConfirm(true);
      return;
    }
    pending.current = true;
    setBusy(true);
    try {
      const { data } = await axios.post(`/golf/bookings/${encodeURIComponent(booking.id)}/status`, {
        status: completing ? 'completed' : 'checked_in',
      });
      setConfirm(false);
      onChanged(data);
      toast.success(completing ? 'Golf turu tamamlandı.' : 'Golf girişi kaydedildi.');
    } catch (error) {
      const detail = error.response?.data?.detail;
      toast.error(displayErrorMessage(typeof detail === 'string' ? detail : 'Rezervasyon durumu güncellenemedi.'));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return <div className="space-y-2">
    {confirm && <p className="text-sm">Tur ücreti oda hesabına işlenecek.</p>}
    <div className="flex flex-wrap gap-2">
      <Button size="sm" variant={completing ? 'default' : 'outline'} disabled={busy} onClick={changeStatus}>
        {completing ? (confirm ? 'Onayla ve tamamla' : 'Turu tamamla') : 'Giriş yap'}
      </Button>
      {confirm && <Button size="sm" variant="ghost" disabled={busy} onClick={() => setConfirm(false)}>Vazgeç</Button>}
    </div>
  </div>;
}
