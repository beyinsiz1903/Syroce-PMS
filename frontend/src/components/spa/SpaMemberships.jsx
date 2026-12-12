import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import apiErrorText from '@/utils/apiErrorText';
import { Input } from '@/components/ui/input';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { formatCurrency } from '@/lib/currency';

const path = '/spa/memberships';
const nextDate = value => {
  const day = new Date(`${value}T00:00:00Z`);
  day.setUTCDate(day.getUTCDate() + 1);
  return day.toISOString().slice(0, 10);
};
const empty = { guest_id: '', activity: 'fitness', start_date: '', end_date: '', price: '', visit_limit: '', renewed_from: null };

export default function SpaMemberships({ currency, user }) {
  const { t } = useTranslation();
  const tr = (key, opt) => t(`spaMemberships.${key}`, opt);
  const [data, setData] = useState(null);
  const [form, setForm] = useState(empty);
  const [query, setQuery] = useState('');
  const [guests, setGuests] = useState([]);
  const [history, setHistory] = useState(null);
  const [freeze, setFreeze] = useState(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const visit = useRef(null);
  const search = useRef(null);
  const canManage = ['admin', 'super_admin', 'supervisor'].includes(user?.role);
  const load = async () => {
    const result = await axios.get(path);
    if (!Array.isArray(result.data?.memberships) || !result.data?.business_date) {
      throw new Error('Membership response is incomplete');
    }
    setData(result.data);
  };

  useEffect(() => {
    load().catch(() => setError(t('spaMemberships.loadError')));
  }, [t]);

  const run = async task => {
    if (pending) return;
    setPending(true); setError(''); setMessage('');
    try { await task(); }
    catch (failure) { setError(apiErrorText(failure, tr('failed'))); }
    finally { setPending(false); }
  };

  const update = (field, value) => setForm(prev => ({ ...prev, [field]: value }));
  const renew = row => {
    setQuery(row.guest_name);
    setGuests([{ id: row.guest_id, name: row.guest_name }]);
    setForm({ ...empty, guest_id: row.guest_id, activity: row.activity,
      start_date: nextDate(row.effective_end_date), price: rowCurrency(row) === currency ? row.price : '', visit_limit: row.visit_limit || '',
      renewed_from: row.id });
    search.current?.focus();
  };
  const rowCurrency = row => row.currency || currency;
  return <Card>
    <CardHeader><CardTitle>{tr('title')}</CardTitle></CardHeader>
    <CardContent className="space-y-4">
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {message && <p role="status" className="text-sm">{message}</p>}
      {canManage && <div className="space-y-3">
        <div className="flex flex-wrap items-end gap-2">
          <label className="min-w-48 text-sm">{tr('search')}
            <Input ref={search} value={query} disabled={pending} onChange={e => { setQuery(e.target.value); setGuests([]); setForm(empty); }} />
          </label>
          <Button variant="outline" disabled={pending || query.trim().length < 2} onClick={() => run(async () => {
            setForm(empty);
            const { data } = await axios.get(`${path}/guests`, { params: { q: query } });
            setGuests(data.guests);
            if (!data.guests.length) setMessage(tr('noGuests'));
          })}>{tr('find')}</Button>
        </div>
        {!!guests.length && <form className="grid gap-2 rounded-md border p-3 sm:grid-cols-2 lg:grid-cols-3"
          onSubmit={event => { event.preventDefault(); run(async () => {
            await axios.post(path, { ...form, currency, price: Number(form.price), visit_limit: form.visit_limit ? Number(form.visit_limit) : null });
            setForm(empty); setGuests([]); await load(); setMessage(tr(form.renewed_from ? 'renewed' : 'created'));
          }); }}>
          <label className="text-sm">{tr('guest')}
            <select className="block w-full rounded border bg-background p-2" required disabled={!!form.renewed_from} value={form.guest_id} onChange={e => update('guest_id', e.target.value)}>
              <option value="">{tr('guest')}</option>
              {guests.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
            </select>
          </label>
          <label className="text-sm">{tr('activity')}
            <select className="block w-full rounded border bg-background p-2" value={form.activity} disabled={!!form.renewed_from} onChange={e => update('activity', e.target.value)}>
              <option value="fitness">{tr('fitness')}</option><option value="spa">SPA</option>
            </select>
          </label>
          <label className="text-sm">{tr('start')}
            <Input type="date" required value={form.start_date} onChange={e => update('start_date', e.target.value)} />
          </label>
          <label className="text-sm">{tr('end')}
            <Input type="date" required min={form.start_date} value={form.end_date} onChange={e => update('end_date', e.target.value)} />
          </label>
          <label className="text-sm">{tr('price', { currency })}
            <Input type="number" required min="0" step="0.01" value={form.price} onChange={e => update('price', e.target.value)} />
          </label>
          <label className="text-sm">{tr('limit')}
            <Input type="number" min="1" max="1000" value={form.visit_limit} onChange={e => update('visit_limit', e.target.value)} />
          </label>
          <Button type="submit" disabled={pending}>{tr(form.renewed_from ? 'renew' : 'create')}</Button>
        </form>}
      </div>}
      {data?.memberships.length === 0 && <p className="text-sm text-muted-foreground">{tr('empty')}</p>}
      {data?.memberships.map(row => <div className="space-y-2 rounded-md border p-3" key={row.id}>
        <div className="flex flex-wrap justify-between gap-2">
          <strong>{row.guest_name}</strong>
          <span>{row.activity === 'fitness' ? tr('fitness') : row.activity === 'spa' ? 'SPA' : row.membership_type} · {tr(row.operational_status)}</span>
        </div>
        <p className="text-sm">{row.start_date} – {row.effective_end_date || row.end_date} · {formatCurrency(row.price, rowCurrency(row))} · {
          row.operational_status !== 'unlinked' && (row.remaining_visits === null ? tr('unlimited') : tr('remaining', { count: row.remaining_visits }))
        }</p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" disabled={pending || row.operational_status !== 'active' || row.remaining_visits === 0 || (visit.current && visit.current.id !== row.id)}
            onClick={() => run(async () => {
              visit.current ||= { id: row.id, key: crypto.randomUUID() };
              try {
                await axios.post(`${path}/${row.id}/visit`, { request_id: visit.current.key });
              } catch (e) {
                if (e.response?.status >= 400 && e.response.status < 500) visit.current = null;
                throw e;
              }
              visit.current = null;
              if (history?.id === row.id) setHistory(null);
              await load(); setMessage(tr('visitRecorded'));
            })}>{tr('visit')}</Button>
          {!!row.guest_id && <Button size="sm" variant="outline" disabled={pending} onClick={() => {
            if (history?.id === row.id) setHistory(null);
            else run(async () => {
              const { data } = await axios.get(`${path}/${row.id}/visits`);
              setHistory({ id: row.id, visits: data.visits });
            });
          }}>{tr('history')}</Button>}
          {canManage && row.effective_end_date && row.operational_status !== 'cancelled' &&
            !data.memberships.some(term => term.renewed_from === row.id && term.operational_status !== 'cancelled') &&
            <Button size="sm" variant="outline" disabled={pending} onClick={() => renew(row)}>{tr('renew')}</Button>}
          {canManage && ['active', 'scheduled', 'frozen'].includes(row.operational_status) && <Button size="sm" variant="outline" disabled={pending}
            onClick={() => setFreeze({ id: row.id, from_date: '', to_date: '', reason: '' })}>{tr('freeze')}</Button>}
        </div>
        {history?.id === row.id && (history.visits.length
          ? <ul className="space-y-1 text-sm">{history.visits.map(item =>
            <li key={item.recorded_at}>{item.business_date}</li>)}</ul>
          : <p className="text-sm text-muted-foreground">{tr('noVisits')}</p>)}
        {freeze?.id === row.id && <form className="flex flex-wrap items-end gap-2" onSubmit={e => {
          e.preventDefault(); run(async () => {
            const { id, ...params } = freeze;
            await axios.post(`${path}/${id}/freeze`, params);
            setFreeze(null); await load(); setMessage(tr('frozenSaved'));
          });
        }}>
          <label className="text-sm">{tr('start')}<Input type="date" required min={data.business_date} value={freeze.from_date} onChange={e => setFreeze({ ...freeze, from_date: e.target.value })} /></label>
          <label className="text-sm">{tr('end')}<Input type="date" required min={freeze.from_date} value={freeze.to_date} onChange={e => setFreeze({ ...freeze, to_date: e.target.value })} /></label>
          <label className="text-sm">{tr('reason')}<Input required minLength={3} maxLength={300} value={freeze.reason} onChange={e => setFreeze({ ...freeze, reason: e.target.value })} /></label>
          <Button size="sm" type="submit" disabled={pending}>{tr('save')}</Button>
        </form>}
      </div>)}
    </CardContent>
  </Card>;
}
