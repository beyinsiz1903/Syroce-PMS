import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import apiErrorText from '@/utils/apiErrorText';
import { formatCurrency } from '@/lib/currency';

const endpoint = '/fnb-cost/kitchen-stock';
const field = 'block min-h-10 w-full rounded-md border bg-background p-2';
const empty = { kind: 'waste', outlet_id: '', item_id: '', quantity: '', recipe_id: '', batches: 1, reason: '' };

export default function FnbProductionStock({ recipes, outlets }) {
  const { t } = useTranslation();
  const tr = key => t(`posContinuity.${key}`);
  const [form, setForm] = useState(empty);
  const [data, setData] = useState(null);
  const [actual, setActual] = useState(null);
  const [preview, setPreview] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [requestId, setRequestId] = useState('');
  const [completed, setCompleted] = useState(null);
  const production = form.kind === 'production';

  useEffect(() => {
    let active = true;
    axios.get(endpoint).then(response => { if (active) setData(response.data); })
      .catch(error => { if (active) setError(apiErrorText(error, t('posContinuity.loadError'))); });
    return () => { active = false; };
  }, [t]);

  const update = (name, value) => {
    setForm(current => ({ ...current, [name]: value }));
    setPreview(null); setCompleted(null); setRequestId(''); setActual(null);
  };
  const run = async action => {
    setBusy(true); setError('');
    try { await action(); }
    catch (error) { setError(apiErrorText(error, tr('failed'))); }
    finally { setBusy(false); }
  };
  const payload = { kind: form.kind, outlet_id: form.outlet_id, item_id: form.item_id,
    quantity: String(form.quantity).replace(',', '.'), reason: form.reason,
    ...(production ? { recipe_id: form.recipe_id, batches: Number(form.batches), actual_inputs: actual } : {}) };

  return <section className="space-y-4 rounded-lg border bg-card p-4">
    <h2 className="font-semibold">{tr('productionTitle')}</h2>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {completed && <p role="status">{tr('stockRecorded')} · {formatCurrency(completed.cost, completed.currency, { decimals: 4 })}</p>}
    {data && <form className="space-y-3" onSubmit={event => {
      event.preventDefault();
      run(async () => {
        const response = await axios.post(`${endpoint}/preview`, payload);
        setPreview(response.data);
        setRequestId(crypto.randomUUID());
      });
    }}>
      <fieldset disabled={busy} className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <label>{tr('operation')}<select className={field} value={form.kind} onChange={e => update('kind', e.target.value)}>
          <option value="waste">{tr('waste')}</option><option value="production">{tr('production')}</option>
        </select></label>
        <label>{tr('outlet')}<select className={field} required value={form.outlet_id} onChange={e => update('outlet_id', e.target.value)}>
          <option value="">{tr('select')}</option>
          {outlets.map(row => <option key={row.id} value={row.id}>{row.outlet_name || row.name}</option>)}
        </select></label>
        <label>{tr(production ? 'outputItem' : 'wasteItem')}<select className={field} required value={form.item_id} onChange={e => update('item_id', e.target.value)}>
          <option value="">{tr('select')}</option>
          {data.items.map(row => <option key={row.id} value={row.id}>{row.name} · {row.unit}</option>)}
        </select></label>
        {production && <>
          <label>{tr('recipe')}<select className={field} required value={form.recipe_id} onChange={e => update('recipe_id', e.target.value)}>
            <option value="">{tr('select')}</option>
            {recipes.map(row => <option key={row.id} value={row.id}>{row.menu_item_name}</option>)}
          </select></label>
          <label>{tr('batches')}<Input type="number" min={1} max={100} value={form.batches} onChange={e => update('batches', e.target.value)} required /></label>
        </>}
        <label>{tr(production ? 'usableOutput' : 'quantity')}<Input inputMode="decimal" pattern={production ? '[0-9]+' : '[0-9]+([.,][0-9]{1,4})?'}
          value={form.quantity} onChange={e => update('quantity', e.target.value)} required /></label>
        <label>{tr('reason')}<Input minLength={3} maxLength={400} value={form.reason} onChange={e => update('reason', e.target.value)} required /></label>
      </fieldset>
      {preview && <>
        <ul className="space-y-1 rounded border p-2 text-sm">
          {preview.inputs.map(row => <li key={row.item_id}>
            {row.name} · {row.expected_quantity} / {row.quantity} {row.unit} · {formatCurrency(row.cost, preview.currency, { decimals: 4 })}
          </li>)}
        </ul>
        {preview.output && <p className="text-sm">
          {tr('yield')} {preview.output.quantity} / {preview.output.planned_portions} · {tr('unitCost')} {formatCurrency(preview.output.unit_cost, preview.currency, { decimals: 4 })}
        </p>}
        <p>{tr('actualCost')} {formatCurrency(preview.cost, preview.currency, { decimals: 4 })}</p>
      </>}
      {production && (preview || actual) && <fieldset disabled={busy} className="grid gap-2 sm:grid-cols-3">
        <legend>{tr('actualInputs')}</legend>
        {Object.entries(actual || Object.fromEntries(preview.inputs.map(row => [row.item_id, String(row.quantity)]))).map(([id, value]) => (
          <label key={id}>{data.items.find(row => row.id === id)?.name}
            <Input inputMode="decimal" pattern="[0-9]+([.,][0-9]{1,4})?" value={value} required onChange={e => {
              setActual({ ...(actual || Object.fromEntries(preview.inputs.map(row => [row.item_id, String(row.quantity)]))),
                [id]: e.target.value.replace(',', '.') });
              setPreview(null); setRequestId('');
            }} />
          </label>
        ))}
      </fieldset>}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="outline" disabled={busy}>{tr('preview')}</Button>
        <Button type="button" disabled={busy || !preview} onClick={() => run(async () => {
          const { data: receipt } = await axios.post(endpoint, { ...payload, snapshot: preview.snapshot, request_id: requestId });
          setCompleted(receipt); setPreview(null); setActual(null); setForm(empty);
          setData(previous => ({ ...previous, records: [receipt, ...previous.records.filter(row => row.id !== receipt.id)].slice(0, 30) }));
        })}>{tr('record')}</Button>
      </div>
    </form>}
    {data?.records.length > 0 && <ul className="space-y-1 text-sm">
      {data.records.map(row => <li key={row.id}>{row.business_date} · {tr(row.kind)} · {row.reason} · {formatCurrency(row.cost, row.currency, { decimals: 4 })}</li>)}
    </ul>}
  </section>;
}
