import { useCallback, useEffect, useState } from 'react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { formatCurrency } from '@/lib/currency';
import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';

const newId = () => (globalThis.crypto?.randomUUID ? globalThis.crypto.randomUUID() : `${Date.now()}-${Math.random()}`);
const detail = (error, fallback) => {
  const value = error?.response?.data?.detail;
  return displayErrorMessage(typeof value === 'string' ? value : fallback);
};
const selectClass = 'h-9 w-full rounded-md border bg-background px-3 text-sm';

function Notice({ text }) {
  return text ? <p role="status" className="text-sm">{text}</p> : null;
}

export function GiftVoucherPanel() {
  const [rows, setRows] = useState([]);
  const [code, setCode] = useState('');
  const [note, setNote] = useState('');
  const [form, setForm] = useState({ amount: '', purchaser_name: '', recipient_name: '', valid_until: '', payment_method: 'cash' });
  const [redeem, setRedeem] = useState({ code: '', appointment_id: '', amount: '' });
  const load = useCallback(async (search = '') => {
    try {
      const { data } = await axios.get('/spa/gift-vouchers', { params: search ? { code: search } : {} });
      setRows(data.vouchers || []);
    } catch (e) { setNote(detail(e, 'Hediye çekleri alınamadı')); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const sell = async (event) => {
    event.preventDefault();
    try {
      const { data } = await axios.post('/spa/gift-vouchers', {
        amount: form.amount, purchaser_name: form.purchaser_name, recipient_name: form.recipient_name || null,
        valid_until: form.valid_until || null, payment_method: form.payment_method, request_id: newId(),
      });
      setNote(`Hediye çeki kodu: ${data.code}`);
      setForm({ ...form, amount: '', purchaser_name: '', recipient_name: '' });
      load();
    } catch (e) { setNote(detail(e, 'Hediye çeki satılamadı')); }
  };
  const use = async (event) => {
    event.preventDefault();
    try {
      const { data } = await axios.post('/spa/gift-vouchers/redeem', { ...redeem, request_id: newId() });
      setNote(`Kullanıldı. Kalan bakiye: ${data.balance}`);
      setRedeem({ code: '', appointment_id: '', amount: '' });
      load();
    } catch (e) { setNote(detail(e, 'Hediye çeki kullanılamadı')); }
  };
  return <div className="space-y-4" data-testid="spa-gift-vouchers">
    <form onSubmit={sell} className="grid gap-2 md:grid-cols-6">
      <div><Label>Tutar (TL)</Label><Input required type="number" min="1" step="0.01" value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value })} /></div>
      <div><Label>Alan kişi</Label><Input required value={form.purchaser_name} onChange={(e) => setForm({ ...form, purchaser_name: e.target.value })} /></div>
      <div><Label>Hediye edilen</Label><Input value={form.recipient_name} onChange={(e) => setForm({ ...form, recipient_name: e.target.value })} /></div>
      <div><Label>Son geçerlilik</Label><Input type="date" value={form.valid_until} onChange={(e) => setForm({ ...form, valid_until: e.target.value })} /></div>
      <div><Label>Ödeme</Label><select className={selectClass} value={form.payment_method} onChange={(e) => setForm({ ...form, payment_method: e.target.value })}>
        <option value="cash">Nakit</option><option value="card">Kart</option><option value="bank_transfer">Havale</option></select></div>
      <div className="flex items-end"><Button type="submit" className="w-full">Çek sat</Button></div>
    </form>
    <p className="text-xs text-muted-foreground">Satış tutarı açık kasa vardiyasına ön ödeme olarak yazılır. Gelir ve KDV, çekle ödenen SPA hizmeti tamamlanınca oluşur.</p>
    <form onSubmit={use} className="grid gap-2 md:grid-cols-4">
      <div><Label>Çek kodu</Label><Input required value={redeem.code} onChange={(e) => setRedeem({ ...redeem, code: e.target.value })} /></div>
      <div><Label>Randevu numarası</Label><Input required value={redeem.appointment_id} onChange={(e) => setRedeem({ ...redeem, appointment_id: e.target.value })} /></div>
      <div><Label>Kullanılacak tutar</Label><Input required type="number" min="0.01" step="0.01" value={redeem.amount} onChange={(e) => setRedeem({ ...redeem, amount: e.target.value })} /></div>
      <div className="flex items-end"><Button type="submit" variant="outline" className="w-full">Randevuda kullan</Button></div>
    </form>
    <Notice text={note} />
    <div className="flex gap-2"><Input placeholder="Kodla ara" value={code} onChange={(e) => setCode(e.target.value)} /><Button variant="outline" onClick={() => load(code)}>Ara</Button></div>
    <table className="w-full text-sm"><thead><tr className="text-left"><th>Kod</th><th>Alan</th><th>Bakiye</th><th>Son gün</th><th>Durum</th></tr></thead>
      <tbody>{rows.map((row) => <tr key={row.id} className="border-t"><td>{row.code}</td><td>{row.purchaser_name}</td>
        <td>{formatCurrency(Number(row.balance), row.currency, { decimals: 2 })}</td><td>{row.valid_until}</td>
        <td>{{ active: 'Geçerli', used: 'Kullanıldı', expired: 'Süresi doldu', cancelled: 'İptal' }[row.state] || row.state}</td></tr>)}</tbody></table>
  </div>;
}

export function SpaRetailPanel() {
  const [products, setProducts] = useState([]);
  const [note, setNote] = useState('');
  const [form, setForm] = useState({ name: '', sku: '', price: '', vat_rate: '20', currency: 'TRY' });
  const [cart, setCart] = useState({});
  const [sale, setSale] = useState({ reservation_id: '', folio_id: '', guest_name: '' });
  const load = useCallback(async () => {
    try { setProducts((await axios.get('/spa/retail/products')).data?.products || []); }
    catch (e) { setNote(detail(e, 'Ürünler alınamadı')); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const create = async (event) => {
    event.preventDefault();
    try { await axios.post('/spa/retail/products', { ...form, sku: form.sku || null }); setForm({ ...form, name: '', sku: '', price: '' }); load(); }
    catch (e) { setNote(detail(e, 'Ürün eklenemedi')); }
  };
  const restock = async (product) => {
    const amount = Number(window.prompt(`${product.name} için eklenecek adet`, '10'));
    if (!amount) return;
    try { await axios.post(`/spa/retail/products/${product.id}/stock`, { delta: amount, reason: 'Stok girişi' }); load(); }
    catch (e) { setNote(detail(e, 'Stok güncellenemedi')); }
  };
  const sell = async () => {
    const lines = Object.entries(cart).filter(([, qty]) => qty > 0).map(([product_id, quantity]) => ({ product_id, quantity }));
    if (!lines.length) return;
    try {
      const { data } = await axios.post('/spa/retail/sales', {
        lines, reservation_id: sale.reservation_id || null, folio_id: sale.folio_id || null,
        guest_name: sale.guest_name || null, request_id: newId(),
      });
      setNote(`Satış kaydedildi: ${formatCurrency(data.gross, data.currency, { decimals: 2 })} (${data.posted_to === 'folio' ? 'oda hesabına' : 'dış misafir'})`);
      setCart({});
      load();
    } catch (e) { setNote(detail(e, 'Satış kaydedilemedi')); }
  };
  return <div className="space-y-4" data-testid="spa-retail">
    <form onSubmit={create} className="grid gap-2 md:grid-cols-6">
      <div className="md:col-span-2"><Label>Ürün</Label><Input required value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></div>
      <div><Label>Stok kodu</Label><Input value={form.sku} onChange={(e) => setForm({ ...form, sku: e.target.value })} /></div>
      <div><Label>KDV dahil fiyat</Label><Input required type="number" min="0" step="0.01" value={form.price} onChange={(e) => setForm({ ...form, price: e.target.value })} /></div>
      <div><Label>KDV %</Label><Input required type="number" min="0" max="100" step="0.01" value={form.vat_rate} onChange={(e) => setForm({ ...form, vat_rate: e.target.value })} /></div>
      <div className="flex items-end"><Button type="submit" className="w-full">Ürün ekle</Button></div>
    </form>
    <table className="w-full text-sm"><thead><tr className="text-left"><th>Ürün</th><th>Fiyat</th><th>Stok</th><th>Adet</th><th /></tr></thead>
      <tbody>{products.map((p) => <tr key={p.id} className="border-t"><td>{p.name}</td><td>{formatCurrency(Number(p.price), p.currency, { decimals: 2 })}</td>
        <td>{p.stock}</td><td><Input className="h-8 w-20" type="number" min="0" max={p.stock} value={cart[p.id] || ''} onChange={(e) => setCart({ ...cart, [p.id]: Number(e.target.value) })} /></td>
        <td><Button size="sm" variant="ghost" onClick={() => restock(p)}>Stok ekle</Button></td></tr>)}</tbody></table>
    <div className="grid gap-2 md:grid-cols-4">
      <div><Label>Otel rezervasyonu (isteğe bağlı)</Label><Input value={sale.reservation_id} onChange={(e) => setSale({ ...sale, reservation_id: e.target.value })} /></div>
      <div><Label>Folyo</Label><Input value={sale.folio_id} onChange={(e) => setSale({ ...sale, folio_id: e.target.value })} /></div>
      <div><Label>Dış misafir adı</Label><Input value={sale.guest_name} onChange={(e) => setSale({ ...sale, guest_name: e.target.value })} /></div>
      <div className="flex items-end"><Button className="w-full" onClick={sell}>Satışı kaydet</Button></div>
    </div>
    <Notice text={note} />
  </div>;
}

const RISKS = [['pregnant', 'Hamilelik'], ['heart_condition', 'Kalp rahatsızlığı'], ['high_blood_pressure', 'Yüksek tansiyon'],
  ['diabetes', 'Diyabet'], ['recent_surgery', 'Yakın zamanda ameliyat'], ['skin_condition', 'Cilt rahatsızlığı'],
  ['epilepsy', 'Epilepsi'], ['varicose_veins', 'Varış']];

export function HealthFormPanel() {
  const [settings, setSettings] = useState(null);
  const [note, setNote] = useState('');
  const [form, setForm] = useState({ appointment_id: '', guest_name: '', signed_name: '', consent_accepted: false, answers: {} });
  const [forms, setForms] = useState([]);
  useEffect(() => { axios.get('/spa/health-forms/settings').then((r) => setSettings(r.data)).catch(() => setSettings(null)); }, []);
  const saveSettings = async (next) => {
    try { setSettings((await axios.put('/spa/health-forms/settings', next)).data); }
    catch (e) { setNote(detail(e, 'Ayar kaydedilemedi')); }
  };
  const submit = async (event) => {
    event.preventDefault();
    try {
      const { data } = await axios.post('/spa/health-forms', {
        appointment_id: form.appointment_id, guest_name: form.guest_name, signed_name: form.signed_name,
        consent_accepted: form.consent_accepted, consent_version: settings.consent_version, answers: form.answers,
      });
      setNote(data.has_warnings ? 'Form kaydedildi. Uyarı var; terapist hizmet öncesi okumalı.' : 'Form kaydedildi.');
      setForm({ appointment_id: '', guest_name: '', signed_name: '', consent_accepted: false, answers: {} });
    } catch (e) { setNote(detail(e, 'Form kaydedilemedi')); }
  };
  const view = async () => {
    try { setForms((await axios.get('/spa/health-forms', { params: { appointment_id: form.appointment_id } })).data?.forms || []); }
    catch (e) { setNote(detail(e, 'Form okunamadı')); }
  };
  const answer = (key, value) => setForm({ ...form, answers: { ...form.answers, [key]: value } });
  if (!settings) return <p className="text-sm">Sağlık formu ayarları yükleniyor.</p>;
  return <div className="space-y-4" data-testid="spa-health-forms">
    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={settings.require_health_form}
      onChange={(e) => saveSettings({ ...settings, require_health_form: e.target.checked })} />Hizmete başlamadan önce form zorunlu</label>
    <form onSubmit={submit} className="space-y-3">
      <div className="grid gap-2 md:grid-cols-3">
        <div><Label>Randevu numarası</Label><Input required value={form.appointment_id} onChange={(e) => setForm({ ...form, appointment_id: e.target.value })} /></div>
        <div><Label>Misafir</Label><Input required value={form.guest_name} onChange={(e) => setForm({ ...form, guest_name: e.target.value })} /></div>
        <div><Label>İmza (ad soyad)</Label><Input required value={form.signed_name} onChange={(e) => setForm({ ...form, signed_name: e.target.value })} /></div>
      </div>
      <div className="grid gap-1 md:grid-cols-4">{RISKS.map(([key, label]) => <label key={key} className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={!!form.answers[key]} onChange={(e) => answer(key, e.target.checked)} />{label}</label>)}</div>
      <div className="grid gap-2 md:grid-cols-3">
        <div><Label>Alerjiler</Label><Input value={form.answers.allergies || ''} onChange={(e) => answer('allergies', e.target.value)} /></div>
        <div><Label>Kullandığı ilaçlar</Label><Input value={form.answers.medications || ''} onChange={(e) => answer('medications', e.target.value)} /></div>
        <div><Label>Diğer</Label><Input value={form.answers.other || ''} onChange={(e) => answer('other', e.target.value)} /></div>
      </div>
      <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={form.consent_accepted}
        onChange={(e) => setForm({ ...form, consent_accepted: e.target.checked })} /><span>{settings.consent_text}</span></label>
      <div className="flex gap-2"><Button type="submit">Formu kaydet</Button><Button type="button" variant="outline" onClick={view} disabled={!form.appointment_id}>Randevunun formunu göster</Button></div>
    </form>
    <Notice text={note} />
    {forms.map((row) => <div key={row.id} className="rounded border p-2 text-sm">
      <p>{row.guest_name} · {new Date(row.created_at).toLocaleString('tr-TR')}</p>
      <p>{RISKS.filter(([key]) => row.answers[key]).map(([, label]) => label).join(', ') || 'İşaretli durum yok'}</p>
      {['allergies', 'medications', 'other'].map((key) => row.answers[key] ? <p key={key}>{row.answers[key]}</p> : null)}
    </div>)}
  </div>;
}

export function ActivityRequestsPanel({ kind }) {
  const [rows, setRows] = useState([]);
  const [note, setNote] = useState('');
  const [links, setLinks] = useState({});
  const load = useCallback(async () => {
    try { setRows((await axios.get('/activity-requests', { params: { kind } })).data?.requests || []); }
    catch (e) { setNote(detail(e, 'Talepler alınamadı')); }
  }, [kind]);
  useEffect(() => { load(); }, [load]);
  const resolve = async (row, status) => {
    try {
      await axios.post(`/activity-requests/${row.id}/resolve`, { status, linked_id: status === 'confirmed' ? links[row.id] || null : null });
      load();
    } catch (e) { setNote(detail(e, 'Talep güncellenemedi')); }
  };
  return <div className="space-y-2" data-testid={`activity-requests-${kind}`}>
    <p className="text-xs text-muted-foreground">Misafir oda QR sayfasından saat ister. Önce randevuyu {kind === 'spa' ? 'Randevular sekmesinde' : 'tee çizelgesinde'} oluşturun, numarasını yazıp onaylayın.</p>
    {rows.length === 0 && <p className="text-sm">Yanıt bekleyen talep yok.</p>}
    {rows.map((row) => <div key={row.id} className="grid items-center gap-2 rounded border p-2 text-sm md:grid-cols-6">
      <span className="md:col-span-2">{row.item_name} · Oda {row.room_number || '-'} · {row.guest_name || 'Misafir'}</span>
      <span>{new Date(row.preferred_start).toLocaleString('tr-TR')}{row.party_size > 1 ? ` · ${row.party_size} kişi` : ''}</span>
      <Input placeholder={kind === 'spa' ? 'Randevu numarası' : 'Tee rezervasyon numarası'} value={links[row.id] || ''} onChange={(e) => setLinks({ ...links, [row.id]: e.target.value })} />
      <Button size="sm" onClick={() => resolve(row, 'confirmed')} disabled={!links[row.id]}>Onayla</Button>
      <Button size="sm" variant="outline" onClick={() => resolve(row, 'declined')}>Uygun değil</Button>
      {row.notes && <span className="md:col-span-6 text-muted-foreground">{row.notes}</span>}
    </div>)}
    <Notice text={note} />
  </div>;
}
