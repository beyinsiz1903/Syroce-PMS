import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useRef, useState } from 'react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { formatCurrency } from '@/lib/currency';

export function missingTaxSources(message) {
  const prefix = 'Unknown source tax must be resolved, not assumed zero: ';
  if (!message?.startsWith(prefix)) return [];
  try {
    const parsed = JSON.parse(message.slice(prefix.length));
    return (Array.isArray(parsed) ? parsed : [parsed]).filter(source => source && typeof source.id === 'string');
  } catch { return []; }
}

export function missingDepartmentSource(message) {
  return missingTaxSources(message).find(source => ['parking', 'transfer', 'concierge', 'spa_package', 'golf'].includes(source.charge_category)) || null;
}

export default function DepartmentTaxReview({ runId, source, onApplied }) {
  const golf = source.charge_category === 'golf';
  const isPackage = golf || source.charge_category === 'spa_package';
  const [rate, setRate] = useState('');
  const [reference, setReference] = useState('');
  const [review, setReview] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const endpoint = `/gl/integrations/operational/night-audit/${encodeURIComponent(runId)}/tax-review`;
  const showMoney = (value) => formatCurrency(value, source.currency, { decimals: 2 });
  const perform = async (apply) => {
    if (inFlight.current) return;
    if (!apply && ((!isPackage && (!/^\d+(\.\d{1,2})?$/.test(rate.replace(',', '.')) || Number(rate.replace(',', '.')) > 100)) || reference.trim().length < 10)) {
      setError(isPackage ? 'İnceleme dayanağını belirtin.' : 'KDV oranını ve vergi kararının dayanağını belirtin.'); return;
    }
    if (apply && !review) return;
    inFlight.current = true; setBusy(true); setError('');
    try {
      if (apply) {
        const { data } = await axios.post(`${endpoint}/apply`, { ...review.payload, expected_preview_hash: review.data.preview_hash });
        if (!['applied', 'already_applied'].includes(data.status) || !data.review_id) throw new Error();
        setReview(null); await onApplied();
      } else {
        const payload = { source_id: source.id, ...(isPackage ? {} : { vat_rate: rate.replace(',', '.') }), reference: reference.trim() };
        const { data } = await axios.post(`${endpoint}/preview`, payload);
        if (data.source_id !== source.id || data.run_id !== runId || !/^[a-f0-9]{64}$/.test(data.preview_hash)) throw new Error();
        setReview({ data, payload });
      }
    } catch (failure) {
      setReview(null);
      const detail = failure?.response?.data?.detail;
      setError(displayErrorMessage(typeof detail === 'string' ? detail : 'Vergi incelemesi doğrulanamadı; yeniden önizleyin.'));
    } finally { inFlight.current = false; setBusy(false); }
  };
  return <section className="space-y-3 rounded-lg border border-amber-300 p-3" aria-label="Hizmet vergi incelemesi">
    <h3 className="font-medium">Hizmet kaydının vergi bilgisi eksik</h3>
    <p className="text-sm">{source.description} · Toplam {showMoney(source.total)}</p>
    <p className="text-sm text-muted-foreground">Toplam borç ve tahsilat değişmez. Yalnız eksik KDV ayrımı, belirttiğiniz dayanakla kaydedilir. Bu işlem fatura veya tahsilat oluşturmaz.</p>
    {isPackage ? <p className="text-sm">{golf ? 'Saha ve araç KDV’si iş günü için kayıtlı golf tarifesinden hesaplanır.' : 'Spa ve restoran payları satış gününün paket tarifesinden alınır. Eksik tarifeyi Spa ve Restoran Paketleri ekranında tanımlayabilirsiniz.'}</p> : <label className="block text-sm">Toplama dahil KDV oranı (%)<Input value={rate} disabled={busy} onChange={(event) => { setRate(event.target.value); setReview(null); }} inputMode="decimal" /></label>}
    <label className="block text-sm">Vergi kararının dayanağı<Input value={reference} maxLength={240} disabled={busy} onChange={(event) => { setReference(event.target.value); setReview(null); }} /></label>
    <Button type="button" variant="outline" disabled={busy} onClick={() => perform(false)}>Vergi ayrımını önizle</Button>
    {review && <div className="space-y-2 text-sm"><p>Hizmet bedeli: {showMoney(review.data.net)} · KDV: {showMoney(review.data.vat)} · Toplam: {showMoney(review.data.gross)}</p>
      {(review.data.patch?.package_tax || review.data.patch?.golf_tax)?.lines?.map(line => <p key={line.department}>{({ spa: 'Spa', dining: 'Restoran', green_fee: 'Saha', cart_rental: 'Araç' })[line.department]} · {showMoney(line.gross)} · %{line.vat_rate} KDV · {showMoney(line.vat)}</p>)}
      <Button type="button" disabled={busy} onClick={() => perform(true)}>Bu vergi ayrımını kaydet</Button></div>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
