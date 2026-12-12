import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import apiErrorText from '@/utils/apiErrorText';
import { Button } from '@/components/ui/button';
import { formatCurrency } from '@/lib/currency';
import SpaResidentTarget from '@/components/spa/SpaResidentTarget';

export default function PackageAllowances({ booking, stays }) {
  const { t } = useTranslation();
  const tr = key => t(`spaAllowances.${key}`);
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(false);
  const [share, setShare] = useState('');
  const [serviceId, setServiceId] = useState('');
  const [target, setTarget] = useState(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const endpoint = `/spa-dining/bookings/${booking.id}/allowance`;
  const chosen = data?.services.find(row => row.source_id === serviceId);
  const right = data?.rights.find(row => row.service === chosen?.service);
  const expected = right ? (right.unused && !right.booked ? 0 : data.unit_overage_rates[chosen.service]) : undefined;
  const fieldClass = 'min-h-10 w-full rounded border bg-background p-2';
  const load = async () => { const response = await axios.get(endpoint); setData(response.data); };
  const run = async task => {
    setPending(true);
    setError('');
    try { await task(); }
    catch (failure) { setError(apiErrorText(failure, tr('failed'))); }
    finally { setPending(false); }
  };
  return <section className="mt-3 space-y-3">
    <Button size="sm" variant="outline" disabled={pending} onClick={() => {
      const next = !open; setOpen(next); if (next) run(load);
    }}>{tr('button')}</Button>
    {open && <>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {data && <>
        <ul className="space-y-1 rounded border p-2 text-sm">
          {data.rights.map(row => <li key={row.service}>
            <strong>{row.service === 'spa' ? 'SPA' : tr('dining')}</strong> · {row.included} {tr('included')} · {row.used} {tr('used')} · {row.unused} {tr('unused')} · {row.overage} {tr('overage')}{row.booked && ` · ${tr('booked')}`}
          </li>)}
        </ul>
        {data.beneficiary_ids.length > 1 && <p className="text-sm">{tr('shared')} {data.beneficiary_ids.length - 1}</p>}
        {data.can_use && <>
          <div className="flex flex-wrap items-end gap-2">
            <label className="flex-1 text-sm">{tr('beneficiary')}
              <select className={fieldClass} value={share} onChange={e => setShare(e.target.value)}>
                <option value="">{tr('choose')}</option>
                {stays.filter(row => !data.beneficiary_ids.includes(row.id)).map(row => <option key={row.id} value={row.id}>{row.room_number} · {row.guest_name}</option>)}
              </select>
            </label>
            <Button variant="outline" disabled={pending || !share} onClick={() => run(async () => {
              await axios.post(`${endpoint}/share`, { reservation_id: share });
              setShare(''); await load();
            })}>{tr('share')}</Button>
          </div>
          {!!data.services.length && <div className="space-y-2 rounded border p-2">
            <label className="block text-sm">{tr('service')}
              <select className={fieldClass} value={serviceId} onChange={e => { setServiceId(e.target.value); setTarget(null); }}>
                <option value="">{tr('choose')}</option>
                {data.services.map(row => <option key={row.source_id} value={row.source_id}>
                  {row.service === 'spa' ? 'SPA' : tr('dining')} · {row.label} · {row.date}
                </option>)}
              </select>
            </label>
            {chosen && expected === undefined && <p className="text-sm">{tr('tariffRequired')}</p>}
            {expected > 0 && <SpaResidentTarget key={serviceId} currency={data.currency} onTargetChange={setTarget} />}
            {expected !== undefined && <Button disabled={pending || !chosen || (expected > 0 && target?.reservation_id !== chosen.reservation_id)}
              onClick={() => run(async () => {
                await axios.post(`${endpoint}/use`, { service: chosen.service, source_id: chosen.source_id,
                  reservation_id: chosen.reservation_id, expected_extra: expected, folio_id: expected > 0 ? target?.folio_id : null });
                setServiceId(''); setTarget(null); await load();
              })}>{expected > 0 ? `${tr('confirm')} · ${formatCurrency(expected, data.currency)}` : tr('apply')}</Button>}
          </div>}
        </>}
      </>}
    </>}
  </section>;
}
