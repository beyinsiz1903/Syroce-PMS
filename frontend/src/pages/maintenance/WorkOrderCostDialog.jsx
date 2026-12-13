import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { formatCurrency } from '@/lib/currency';

const EMPTY = { partId: '', quantity: '1', minutes: '', rate: '', reason: '' };

export default function WorkOrderCostDialog({ order, onClose, onSaved }) {
  const { t } = useTranslation(undefined, { keyPrefix: 'workOrderCosts' });
  const path = `/maintenance/work-orders/${encodeURIComponent(order.id)}/costs`;
  const storageKey = `syroce:maintenance-cost:${order.tenant_id || ''}:${order.id}`;
  const [pending, setPending] = useState(() => {
    try { return JSON.parse(sessionStorage.getItem(storageKey)); } catch { return null; }
  });
  const [data, setData] = useState(null);
  const [form, setForm] = useState(EMPTY);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const refresh = useCallback(async signal => {
    setLoading(true);
    setLoadError(false);
    try {
      const response = await axios.get(path, { signal });
      if (!signal?.aborted) setData(response.data);
    } catch {
      if (!signal?.aborted) setLoadError(true);
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [path]);
  useEffect(() => {
    const controller = new AbortController();
    refresh(controller.signal);
    return () => controller.abort();
  }, [refresh]);

  const part = data?.parts?.find(row => row.id === form.partId);
  const currency = part?.currency || data?.base_currency;
  const validLabor = (!form.minutes && !form.rate) || (Number.isInteger(Number(form.minutes)) && Number(form.minutes) > 0 && Number(form.rate) > 0);
  const canSubmit = !saving && (pending || (data?.can_record && !loading && !loadError && validLabor &&
    (part || Number(form.minutes) > 0) && (!part || (Number.isInteger(Number(form.quantity)) &&
    Number(form.quantity) >= 1 && Number(form.quantity) <= part.stock)) && form.reason.trim().length >= 5));
  const change = (key, value) => setForm(previous => ({ ...previous, [key]: value }));
  const money = (minor, code) => formatCurrency(Number(minor || 0) / 100, code, { decimals: 2, compactDecimals: false });

  const submit = async event => {
    event.preventDefault();
    if (!canSubmit) return;
    setError('');
    setSaving(true);
    try {
      const body = pending || {
        request_id: globalThis.crypto.randomUUID(), currency, reason: form.reason.trim(),
        labor_minutes: Number(form.minutes || 0), hourly_rate: form.rate || '0',
        parts: part ? [{ part_id: part.id, quantity: Number(form.quantity), expected_unit_price: String(part.unit_price) }] : [],
      };
      sessionStorage.setItem(storageKey, JSON.stringify(body));
      setPending(body);
      await axios.post(path, body);
      sessionStorage.removeItem(storageKey);
      setPending(null);
      setForm(EMPTY);
      await refresh();
      onSaved();
    } catch (failure) {
      if ([403, 404, 409, 422].includes(failure.response?.status)) {
        sessionStorage.removeItem(storageKey);
        setPending(null);
        await refresh();
      }
      const key = failure.response?.data?.detail?.code;
      setError(t(key ? `errors.${key}` : 'save_error', { defaultValue: t('save_error') }));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open onOpenChange={open => { if (!open && !saving) onClose(); }}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t('title')}</DialogTitle>
          <DialogDescription>{t('description')}</DialogDescription>
        </DialogHeader>
        {loading && <p role="status" className="text-sm">{t('loading')}</p>}
        {loadError && <div role="alert" className="flex items-center justify-between gap-2 text-sm">
          {t('load_error')} <Button variant="outline" onClick={() => refresh()}>{t('refresh')}</Button>
        </div>}
        {data && (
          <div className="space-y-2 text-sm">
            {Object.entries(data.total_minor_by_currency || {}).map(([code, total]) => (
              <p key={code} className="font-medium">{t('total', { amount: money(total, code) })}</p>
            ))}
            {data.entries?.length > 0 && (
              <ul className="max-h-40 space-y-2 overflow-y-auto rounded-md border p-3">
                {data.entries.map(entry => (
                  <li key={entry.id} className="break-words">
                    <div className="flex flex-wrap justify-between gap-2">
                      <span>{entry.business_date} · {entry.reason}</span>
                      <strong>{money(entry.total_minor, entry.currency)}</strong>
                    </div>
                    <div className="text-xs text-muted-foreground">
                      {entry.parts.map(line => `${line.name} × ${line.quantity}`).join(', ')}
                      {entry.labor_minutes > 0 && <span>{entry.parts.length > 0 && ' · '}{t('labor_minutes', { count: entry.labor_minutes })}</span>}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        {(data?.can_record || pending) && (
          <form className="space-y-3" onSubmit={submit}>
            {pending ? <p role="status" className="text-sm">{t('retry_waiting')}</p> : <>
              <div>
                <Label htmlFor="maintenance-cost-part">{t('part')}</Label>
                <select id="maintenance-cost-part" className="h-10 w-full rounded-md border bg-background px-2"
                  value={form.partId} onChange={event => change('partId', event.target.value)}>
                  <option value="">{t('without_part')}</option>
                  {data.parts?.map(row => (
                    <option key={row.id} value={row.id}>{row.name} · {row.stock} {row.unit}</option>
                  ))}
                </select>
              </div>
              {part && <div>
                <Label htmlFor="maintenance-cost-quantity">{t('quantity')}</Label>
                <Input id="maintenance-cost-quantity" type="number" min="1" max={Math.min(part.stock, 10000)}
                  value={form.quantity} onChange={event => change('quantity', event.target.value)} />
                <p className="text-xs text-muted-foreground">{t('unit_cost', { amount: formatCurrency(part.unit_price, currency) })}</p>
              </div>}
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <Label htmlFor="maintenance-cost-minutes">{t('minutes')}</Label>
                  <Input id="maintenance-cost-minutes" type="number" min="1" max="14400" placeholder="0"
                    value={form.minutes} onChange={event => change('minutes', event.target.value)} />
                </div>
                <div>
                  <Label htmlFor="maintenance-cost-rate">{t('rate', { currency })}</Label>
                  <Input id="maintenance-cost-rate" type="number" min="0.01" max="1000000" step="0.01" placeholder="0"
                    value={form.rate} onChange={event => change('rate', event.target.value)} />
                </div>
              </div>
              <div>
                <Label htmlFor="maintenance-cost-reason">{t('reason')}</Label>
                <Input id="maintenance-cost-reason" minLength={5} maxLength={500} required
                  value={form.reason} onChange={event => change('reason', event.target.value)} />
              </div>
            </>}
            <DialogFooter>
              <Button type="button" variant="outline" disabled={saving} onClick={onClose}>{t('close')}</Button>
              <Button type="submit" disabled={!canSubmit}>{t(pending ? 'retry' : 'save')}</Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
