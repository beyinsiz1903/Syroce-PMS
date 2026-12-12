import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { formatCurrency } from '@/lib/currency';
import apiErrorText from '@/utils/apiErrorText';

const endpoint = '/pos/ext/shifts/terminals';
const field = 'block min-h-10 w-full rounded-md border bg-background p-2';
const emptyTender = { method: 'card', currency: 'TRY', amount: '', opening_cash: '' };

export default function POSTerminalReconciliation() {
  const { t } = useTranslation();
  const tr = key => t(`posContinuity.${key}`);
  const [outlets, setOutlets] = useState([]);
  const [outlet, setOutlet] = useState('');
  const [terminals, setTerminals] = useState([]);
  const [terminal, setTerminal] = useState('');
  const [label, setLabel] = useState('');
  const [date, setDate] = useState('');
  const [preview, setPreview] = useState(null);
  const [reference, setReference] = useState('');
  const [reason, setReason] = useState('');
  const [counted, setCounted] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(null);

  useEffect(() => {
    let active = true;
    Promise.all([axios.get('/pos/outlets'), axios.get('/night-audit/business-date')]).then(([list, dateResult]) => {
      if (!active) return;
      const rows = Array.isArray(list.data) ? list.data : list.data.outlets || [];
      setOutlets(rows.filter(row => !['inactive', 'deleted'].includes(row.status)));
      setDate(dateResult.data?.business_date?.slice(0, 10) || '');
    }).catch(() => { if (active) setError(t('posContinuity.loadError')); });
    return () => { active = false; };
  }, [t]);

  useEffect(() => {
    if (!outlet) return;
    const request = new AbortController();
    axios.get(endpoint, { params: { outlet_id: outlet }, signal: request.signal }).then(response => {
      if (!request.signal.aborted) setTerminals(response.data.terminals || []);
    }).catch(() => { if (!request.signal.aborted) setError(t('posContinuity.loadError')); });
    return () => request.abort();
  }, [outlet, t]);

  const run = async action => {
    setBusy(true);
    setError('');
    try { await action(); }
    catch (failure) { setError(apiErrorText(failure, tr('failed'))); }
    finally { setBusy(false); }
  };
  const resetPreview = () => { setPreview(null); setSaved(null); };
  const reconciliation = `${endpoint}/${terminal}/reconciliation`;
  const editTender = (index, key, value) => setCounted(rows => rows.map((row, i) => i === index ? { ...row, [key]: value } : row));

  return <section aria-label={tr('terminalReconciliation')} className="space-y-4 rounded-lg border bg-card p-4">
    <h2 className="font-semibold">{tr('terminalReconciliation')}</h2>
    <div className="grid gap-3 sm:grid-cols-3">
      <label>{tr('outlet')}<select className={field} value={outlet} disabled={busy} onChange={e => {
        setOutlet(e.target.value); setTerminal(''); setTerminals([]); resetPreview();
      }}>
        <option value="">{tr('select')}</option>
        {outlets.map(row => <option key={row.id} value={row.id}>{row.outlet_name || row.name}</option>)}
      </select></label>
      <label>{tr('terminal')}<select className={field} value={terminal} disabled={busy || !terminals.length} onChange={e => {
        setTerminal(e.target.value); resetPreview();
      }}>
        <option value="">{tr('select')}</option>
        {terminals.map(row => <option key={row.id} value={row.id}>{row.label}</option>)}
      </select></label>
      <label>{tr('businessDate')}<Input type="date" value={date} disabled={busy} onChange={e => { setDate(e.target.value); resetPreview(); }} /></label>
    </div>
    {outlet && <form className="flex flex-wrap items-end gap-2" onSubmit={e => {
      e.preventDefault();
      run(async () => {
        const { data } = await axios.post(endpoint, { outlet_id: outlet, label });
        setTerminals(rows => rows.some(row => row.id === data.id) ? rows : [...rows, data]);
        setTerminal(data.id); setLabel(''); resetPreview();
      });
    }}>
      <label>{tr('terminalName')}<Input minLength={2} maxLength={80} required value={label} onChange={e => setLabel(e.target.value)} /></label>
      <Button type="submit" variant="outline" disabled={busy}>{tr('registerTerminal')}</Button>
    </form>}
    <Button variant="outline" disabled={busy || !terminal || !date} onClick={() => run(async () => {
      const { data } = await axios.get(reconciliation, { params: { business_date: date } });
      setPreview(data);
      setSaved(null);
      setCounted(data.expected.length ? data.expected.map(row => ({ ...row, amount: '', opening_cash: '' })) : [{ ...emptyTender }]);
    })}>{tr('preview')}</Button>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {preview && <form className="space-y-3" onSubmit={e => {
      e.preventDefault();
      run(async () => {
        const { data } = await axios.post(reconciliation, { business_date: date, snapshot: preview.snapshot,
          statement_reference: reference, reason,
          counted: counted.map(row => ({ ...row, amount: row.amount.replace(',', '.'),
            opening_cash: row.method === 'cash' ? row.opening_cash.replace(',', '.') || '0' : '0' })) });
        setSaved(data);
      });
    }}>
      <p className="text-sm text-muted-foreground">{tr('unassigned')} {preview.unassigned_count} · {tr('unverified')} {preview.unverified_count}</p>
      {counted.map((row, index) => {
        const original = preview.expected[index];
        return <fieldset key={index} className="grid gap-2 rounded-md border p-2 sm:grid-cols-4">
          <label>{tr('paymentMethod')}<select className={field} value={row.method} disabled={!!original}
            onChange={e => editTender(index, 'method', e.target.value)}>
            <option value="cash">{tr('cash')}</option><option value="card">{tr('card')}</option>
          </select></label>
          <label>{tr('currency')}<Input value={row.currency} disabled={!!original} maxLength={3} pattern="[A-Z]{3}"
            onChange={e => editTender(index, 'currency', e.target.value.toUpperCase())} required /></label>
          <label>{tr('reported')}<Input inputMode="decimal" pattern="-?[0-9]+([.,][0-9]{1,2})?" value={row.amount}
            onChange={e => editTender(index, 'amount', e.target.value)} required /></label>
          {row.method === 'cash' && <label>{tr('openingCash')}<Input inputMode="decimal" pattern="[0-9]+([.,][0-9]{1,2})?"
            value={row.opening_cash} onChange={e => editTender(index, 'opening_cash', e.target.value)} /></label>}
          <p className="self-end text-sm">{tr('expected')} {formatCurrency((original?.amount || 0) +
            (row.method === 'cash' ? Number(row.opening_cash.replace(',', '.')) || 0 : 0), row.currency.length === 3 ? row.currency : 'TRY')}</p>
        </fieldset>;
      })}
      <Button type="button" variant="outline" disabled={counted.length >= 40 || busy}
        onClick={() => setCounted(rows => [...rows, { ...emptyTender }])}>{tr('addTender')}</Button>
      <div className="grid gap-2 sm:grid-cols-2">
        <label>{tr('statement')}<Input minLength={2} maxLength={120} value={reference} onChange={e => setReference(e.target.value)} required /></label>
        <label>{tr('reason')}<Input maxLength={400} value={reason} onChange={e => setReason(e.target.value)} /></label>
      </div>
      <Button type="submit" disabled={busy || !!preview.unverified_count}>{tr('record')}</Button>
      {(saved || preview.records?.[0]) && <div role="status" className="rounded-md border p-3 text-sm">
        <strong>{tr('recorded')}</strong>
        <ul>{(saved || preview.records[0]).lines.map(line => <li key={`${line.method}:${line.currency}`}>
          {tr(line.method)} · {tr('difference')} {formatCurrency(line.difference, line.currency)}
        </li>)}</ul>
      </div>}
    </form>}
  </section>;
}
