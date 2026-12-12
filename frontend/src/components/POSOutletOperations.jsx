import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { formatCurrency } from '@/lib/currency';
import apiErrorText from '@/utils/apiErrorText';

const endpoint = '/pos/ext/outlet-operations';
const field = 'block min-h-10 w-full rounded-md border bg-background p-2';
const channels = { yemeksepeti: 'Yemeksepeti', getiryemek: 'GetirYemek', bisiparis: 'Bisipariş' };
const emptyOrder = { reference: '', channel: 'yemeksepeti', order_type: 'delivery', total: '', items: [] };

export default function POSOutletOperations() {
  const { t } = useTranslation();
  const tr = key => t(`posOutlets.${key}`);
  const [outlets, setOutlets] = useState([]);
  const [outlet, setOutlet] = useState('');
  const [menu, setMenu] = useState([]);
  const [mode, setMode] = useState('channel');
  const [source, setSource] = useState('');
  const [targets, setTargets] = useState({});
  const [plan, setPlan] = useState(null);
  const [orders, setOrders] = useState([]);
  const [order, setOrder] = useState(emptyOrder);
  const [line, setLine] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    axios.get('/pos/outlets').then(({ data }) => {
      if (!active) return;
      const rows = Array.isArray(data) ? data : data.outlets || [];
      setOutlets(rows.filter(row => !['inactive', 'deleted'].includes(row.status)));
    }).catch(() => { if (active) setError(t('posOutlets.loadError')); });
    return () => { active = false; };
  }, [t]);

  const fetchOrders = id => axios.get(`${endpoint}/channels/orders`, { params: { outlet_id: id } });
  useEffect(() => {
    if (!outlet) return;
    let active = true;
    axios.get('/pos/menu-items', { params: { outlet_id: outlet } }).then(({ data }) => {
      if (!active) return;
      setMenu((data.menu_items || []).filter(row => row.available !== false && row.is_active !== false
        && !['inactive', 'deleted', 'archived'].includes(row.status)));
    }).catch(() => { if (active) setError(t('posOutlets.loadError')); });
    fetchOrders(outlet).then(({ data }) => {
      if (active) setOrders(data.orders || []);
    }).catch(() => { if (active) setError(t('posOutlets.loadError')); });
    return () => { active = false; };
  }, [outlet, t]);

  const run = async action => {
    setBusy(true); setError(''); setMessage('');
    try { await action(); }
    catch (failure) { setError(apiErrorText(failure, tr('failed'))); }
    finally { setBusy(false); }
  };
  const outletName = row => row.outlet_name || row.name;
  const itemName = row => row?.item_name || row?.name;
  const publish = { source_item_id: source, destinations: Object.entries(targets).map(([outlet_id, price]) => ({
    outlet_id, ...(price.trim() && { price: price.replace(',', '.') }),
  })) };
  const orderField = (key, value) => setOrder(previous => ({ ...previous, [key]: value }));

  return <section className="space-y-4 rounded-lg border bg-card p-4" aria-label={tr('title')}>
    <div className="flex flex-wrap gap-2">
      {['channel', 'menu'].map(tab => <Button key={tab} aria-pressed={mode === tab} variant={mode === tab ? 'default' : 'outline'}
        disabled={busy} onClick={() => { setMode(tab); setError(''); setMessage(''); }}>{tr(tab)}</Button>)}
    </div>
    <label className="block max-w-sm">{tr('outlet')}
      <select className={field} value={outlet} disabled={busy} onChange={event => {
        setOutlet(event.target.value); setMenu([]); setOrders([]); setSource('');
        setTargets({}); setPlan(null); setOrder(emptyOrder); setLine(''); setMessage(''); setError('');
      }}>
        <option value="">{tr('select')}</option>
        {outlets.map(row => <option key={row.id} value={row.id}>{outletName(row)}</option>)}
      </select>
    </label>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {message && <p role="status" className="text-sm">{message}</p>}
    {outlet && mode === 'channel' && <form className="space-y-4" onSubmit={event => {
      event.preventDefault();
      run(async () => {
        const { data } = await axios.post(`${endpoint}/channels/orders`, { ...order, outlet_id: outlet,
          total: order.total.replace(',', '.'), items: order.items.map(row => ({ ...row, quantity: Number(row.quantity) })) });
        setOrder(emptyOrder); setLine('');
        setMessage(tr(data.idempotent ? 'alreadyReceived' : 'received'));
        const result = await fetchOrders(outlet);
        setOrders(result.data.orders);
      });
    }}>
      <p className="text-sm text-muted-foreground">{tr('manualPrompt')}</p>
      <fieldset disabled={busy} className="grid gap-2 sm:grid-cols-2">
        <label>{tr('channel')}<select className={field} value={order.channel} onChange={e => orderField('channel', e.target.value)}>
          {Object.entries(channels).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
          <option value="other">{tr('other')}</option>
        </select></label>
        <label>{tr('reference')}<Input value={order.reference} minLength={2} maxLength={80} required onChange={e => orderField('reference', e.target.value)} /></label>
        <label>{tr('orderType')}<select className={field} value={order.order_type} onChange={e => orderField('order_type', e.target.value)}>
          <option value="delivery">{tr('delivery')}</option><option value="takeaway">{tr('takeaway')}</option>
        </select></label>
        <label>{tr('total')}<Input inputMode="decimal" pattern="[0-9]+([.,][0-9]{1,2})?" value={order.total}
          onChange={e => orderField('total', e.target.value)} required /></label>
      </fieldset>
      <div className="flex flex-wrap items-end gap-2">
        <label>{tr('item')}<select className={field} value={line} onChange={e => setLine(e.target.value)} disabled={busy}>
          <option value="">{tr('select')}</option>
          {menu.map(row => <option key={row.id} value={row.id}>{itemName(row)}</option>)}
        </select></label>
        <Button type="button" variant="outline" disabled={!line || busy || order.items.some(row => row.item_id === line)}
          onClick={() => { orderField('items', [...order.items, { item_id: line, quantity: 1 }]); setLine(''); }}>{tr('addLine')}</Button>
      </div>
      {order.items.map(row => <div key={row.item_id} className="flex flex-wrap items-end gap-2">
        <label>{itemName(menu.find(item => item.id === row.item_id))}
          <Input type="number" min={1} max={100} required value={row.quantity} disabled={busy}
            onChange={e => orderField('items', order.items.map(item => item.item_id === row.item_id ? { ...item, quantity: e.target.value } : item))} />
        </label>
        <Button variant="outline" type="button" disabled={busy}
          onClick={() => orderField('items', order.items.filter(item => item.item_id !== row.item_id))}>{tr('remove')}</Button>
      </div>)}
      <Button type="submit" disabled={busy || !order.items.length}>{tr('sendKitchen')}</Button>
      {!!orders.length && <ul className="space-y-1 text-sm">{orders.map(row => <li key={row.order_number}>
        {channels[row.channel_reference.channel] || tr('other')} · {row.channel_reference.reference} · {row.order_number} · {formatCurrency(row.grand_total, row.currency)}
      </li>)}</ul>}
    </form>}
    {outlet && mode === 'menu' && <form className="space-y-3" onSubmit={event => {
      event.preventDefault();
      run(async () => {
        const result = await axios.post(`${endpoint}/menu/preview`, publish);
        setPlan(result.data);
      });
    }}>
      <label className="block max-w-sm">{tr('item')}
        <select className={field} required disabled={busy} value={source} onChange={e => { setSource(e.target.value); setPlan(null); }}>
          <option value="">{tr('select')}</option>
          {menu.filter(row => row.category !== 'retail').map(row => <option key={row.id} value={row.id}>{itemName(row)}</option>)}
        </select>
      </label>
      <fieldset disabled={busy} className="space-y-2">
        <legend>{tr('targets')}</legend>
        {outlets.filter(row => row.id !== outlet).map(row => <div key={row.id} className="flex flex-wrap items-center gap-3">
          <label><input type="checkbox" checked={Object.hasOwn(targets, row.id)} onChange={event => {
            const next = { ...targets };
            if (event.target.checked) next[row.id] = ''; else delete next[row.id];
            setTargets(next); setPlan(null);
          }} /> {outletName(row)}</label>
          {Object.hasOwn(targets, row.id) && <Input aria-label={`${outletName(row)} · ${tr('overridePrice')}`}
            inputMode="decimal" pattern="[0-9]+([.,][0-9]{1,2})?" className="max-w-32" placeholder={tr('overridePrice')} value={targets[row.id]}
            onChange={e => { setTargets({ ...targets, [row.id]: e.target.value }); setPlan(null); }} />}
        </div>)}
      </fieldset>
      <Button type="submit" variant="outline" disabled={busy || !source || !publish.destinations.length}>{tr('preview')}</Button>
      {plan && <>
        <ul className="space-y-1 rounded-md border p-2 text-sm">{plan.rows.map(row => (
          <li key={row.outlet_id}>{row.outlet} · {tr(row.action)} · {row.price}</li>
        ))}</ul>
        <Button type="button" disabled={busy || !plan.rows.some(row => ['create', 'update'].includes(row.action))}
          onClick={() => run(async () => {
            const { data } = await axios.post(`${endpoint}/menu/publish`, { ...publish, snapshot: plan.snapshot });
            setMessage(t('posOutlets.published', { count: data.published }));
            setPlan(null);
          })}>{tr('publish')}</Button>
      </>}
    </form>}
  </section>;
}
