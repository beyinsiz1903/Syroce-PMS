import { useState } from 'react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { formatCurrency } from '@/lib/currency';
import ScheduleInput from '@/components/ScheduleInput';

export default function PackageTariffForm({ pkg, day, onSaved }) {
  const [validFrom, setValidFrom] = useState(day || '');
  const [spaGross, setSpaGross] = useState('');
  const [spaRate, setSpaRate] = useState('');
  const [diningRate, setDiningRate] = useState('');
  const [reference, setReference] = useState('');
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState('');
  const diningGross = pkg.price - Number(spaGross);
  const submit = async event => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setFeedback('');
    try {
      await axios.post(`/spa-dining/packages/${encodeURIComponent(pkg.id)}/tax-tariffs`, {
        currency: pkg.currency, valid_from: validFrom, spa_gross: spaGross,
        spa_vat_rate: spaRate, dining_vat_rate: diningRate, reference: reference.trim(),
      });
      setFeedback('Tarife kaydedildi.');
      await onSaved();
    } catch (error) {
      const detail = error.response?.data?.detail;
      setFeedback(typeof detail === 'string' ? detail : 'Tarife kaydedilemedi. Alanları kontrol edin.');
    } finally {
      setBusy(false);
    }
  };
  return <details className="relative mt-3">
    <summary className="cursor-pointer text-sm">Paket KDV tarifesi</summary>
    {pkg.tax_tariff && <p className="my-2 text-sm">Geçerli tarife · {pkg.tax_tariff.valid_from} · {pkg.tax_tariff.reference}</p>}
    <form className="mt-2 space-y-2" onSubmit={submit}>
      <label className="block">Geçerlilik başlangıcı<ScheduleInput type="date" required value={validFrom} onValueChange={setValidFrom} /></label>
      <label className="block">Spa brüt bedeli ({pkg.currency})<Input type="number" min="0.01" max={pkg.price - 0.01} step="0.01" required value={spaGross} onChange={e => setSpaGross(e.target.value)} /></label>
      {spaGross && diningGross > 0 && <p>Restoran brüt bedeli {formatCurrency(diningGross, pkg.currency)}</p>}
      <label className="block">Spa KDV oranı (%)<Input type="number" min="0" max="100" step="0.01" required value={spaRate} onChange={e => setSpaRate(e.target.value)} /></label>
      <label className="block">Restoran KDV oranı (%)<Input type="number" min="0" max="100" step="0.01" required value={diningRate} onChange={e => setDiningRate(e.target.value)} /></label>
      <label className="block">Tarifenin dayanağı<Input required minLength={10} maxLength={240} value={reference} onChange={e => setReference(e.target.value)} /></label>
      <Button type="submit" disabled={busy}>Tarihli tarifeyi kaydet</Button>
      {feedback && <p role="status">{feedback}</p>}
    </form>
  </details>;
}
