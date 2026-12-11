import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState } from 'react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { golfDateLabel } from './golfDisplay';
import DepartmentTaxReview from '@/pages/accounting/DepartmentTaxReview';

export default function GolfTaxSettings({ course }) {
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const load = async () => {
    setError('');
    try {
      const { data } = await axios.get(`/golf/courses/${course.id}/tax-status`);
      setStatus(data);
    } catch (e) {
      setStatus(null);
      setError(displayErrorMessage(e.response?.status === 403 ? 'Golf vergi tarifesini finans yetkilisi yönetir.' : 'Golf vergi durumu alınamadı.'));
    }
  };
  const save = async event => {
    event.preventDefault();
    if (busy) return;
    const fields = new FormData(event.currentTarget);
    setBusy(true);
    try {
      await axios.post(`/golf/courses/${course.id}/tax-tariffs`, {
        ...Object.fromEntries(fields), currency: course.currency,
      });
      await load();
    } catch (e) {
      const message = e.response?.data?.detail;
      setError(typeof message === 'string' ? message : 'Tarife kaydedilemedi.');
    } finally { setBusy(false); }
  };
  return <details onToggle={event => { if (event.currentTarget.open) load(); }}>
    <summary className="cursor-pointer">Saha ve Golf Arabası KDV Tarifesi</summary>
    {error && <p role="alert">{error}</p>}
    {status && <div className="space-y-3 pt-3">
      <p>İş günü {golfDateLabel(status.business_date)} · {status.tariff
        ? `Saha %${status.tariff.green_vat_rate}, araç %${status.tariff.cart_vat_rate} · ${status.tariff.reference}`
        : 'Bu iş günü için tarife bekleniyor.'}</p>
      <form onSubmit={save} className="grid gap-2 sm:grid-cols-2">
        <label>Geçerlilik başlangıcı<Input name="valid_from" type="date" defaultValue={status.business_date} required /></label>
        <label>Saha KDV (%)<Input name="green_vat_rate" type="number" min="0" max="100" step="0.01" required /></label>
        <label>Araç kiralama KDV (%)<Input name="cart_vat_rate" type="number" min="0" max="100" step="0.01" required /></label>
        <label>Tarife dayanağı<Input name="reference" minLength={10} maxLength={240} required /></label>
        <Button type="submit" disabled={busy}>KDV Tarifesini Kaydet</Button>
      </form>
      {status.pending.map(source => <DepartmentTaxReview key={source.id} runId={`open:${status.business_date}`}
        source={source} onApplied={load} />)}
    </div>}
  </details>;
}
