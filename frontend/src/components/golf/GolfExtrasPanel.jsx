import { useCallback, useEffect, useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { formatCurrency } from '@/lib/currency';
import { spaDateTimeInput } from '@/lib/spaTime';
import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { ActivityRequestsPanel } from '@/components/spa/SpaExtrasPanels';

const selectClass = 'h-9 w-full rounded-md border bg-background px-3 text-sm';
const KINDS = { caddie: 'Caddie', club_set: 'Sopa seti', shoes: 'Ayakkabı', trolley: 'El arabası', buggy: 'Golf arabası', other: 'Diğer' };
const DAYS = ['Pzt', 'Sal', 'Çar', 'Per', 'Cum', 'Cmt', 'Paz'];
const newId = () => (globalThis.crypto?.randomUUID ? globalThis.crypto.randomUUID() : `${Date.now()}-${Math.random()}`);
const fail = (error, fallback) => {
  const value = error?.response?.data?.detail;
  toast.error(displayErrorMessage(typeof value === 'string' ? value : fallback));
};

function Tab({ active, onClick, children }) {
  return <Button type="button" size="sm" variant={active ? 'default' : 'outline'} onClick={onClick}>{children}</Button>;
}

function RentalCatalog({ items, caddies, reload }) {
  const [item, setItem] = useState({ name: '', kind: 'club_set', price: '', vat_rate: '20', currency: 'TRY', stock: '' });
  const [caddie, setCaddie] = useState('');
  const addItem = async (event) => {
    event.preventDefault();
    try {
      await axios.post('/golf/rental-items', { ...item, stock: item.stock === '' ? null : Number(item.stock) });
      setItem({ ...item, name: '', price: '', stock: '' });
      reload();
    } catch (e) { fail(e, 'Kalem eklenemedi'); }
  };
  const addCaddie = async (event) => {
    event.preventDefault();
    try { await axios.post('/golf/caddies', { name: caddie }); setCaddie(''); reload(); }
    catch (e) { fail(e, 'Caddie eklenemedi'); }
  };
  return <div className="space-y-4">
    <form onSubmit={addItem} className="grid gap-2 md:grid-cols-6">
      <div className="md:col-span-2"><Label>Kalem</Label><Input required value={item.name} onChange={(e) => setItem({ ...item, name: e.target.value })} /></div>
      <div><Label>Tür</Label><select className={selectClass} value={item.kind} onChange={(e) => setItem({ ...item, kind: e.target.value })}>
        {Object.entries(KINDS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></div>
      <div><Label>KDV dahil fiyat</Label><Input required type="number" min="0" step="0.01" value={item.price} onChange={(e) => setItem({ ...item, price: e.target.value })} /></div>
      <div><Label>KDV %</Label><Input required type="number" min="0" max="100" step="0.01" value={item.vat_rate} onChange={(e) => setItem({ ...item, vat_rate: e.target.value })} /></div>
      <div><Label>Adet (boşsa sınırsız)</Label><Input type="number" min="0" value={item.stock} onChange={(e) => setItem({ ...item, stock: e.target.value })} /></div>
      <div className="md:col-span-6"><Button type="submit">Kalem ekle</Button></div>
    </form>
    <ul className="text-sm">{items.map((row) => <li key={row.id}>{row.name} · {KINDS[row.kind]} · {formatCurrency(Number(row.price), row.currency, { decimals: 2 })}{row.stock != null ? ` · ${row.stock} adet` : ''}</li>)}</ul>
    <form onSubmit={addCaddie} className="flex items-end gap-2">
      <div className="flex-1"><Label>Yeni caddie</Label><Input required value={caddie} onChange={(e) => setCaddie(e.target.value)} /></div>
      <Button type="submit" variant="outline">Caddie ekle</Button>
    </form>
    <p className="text-sm">{caddies.map((row) => row.name).join(', ') || 'Kayıtlı caddie yok.'}</p>
  </div>;
}

function BookingRentals({ items, caddies, timezone }) {
  const [day, setDay] = useState('');
  const [bookings, setBookings] = useState([]);
  const [bookingId, setBookingId] = useState('');
  const [rentals, setRentals] = useState([]);
  const [line, setLine] = useState({ item_id: '', quantity: 1, caddie_id: '' });
  const booking = bookings.find((row) => row.id === bookingId);
  const chosen = items.find((row) => row.id === line.item_id);
  useEffect(() => {
    if (!day) { setBookings([]); return; }
    axios.get('/golf/bookings', { params: { date_from: day, date_to: day } })
      .then(({ data }) => setBookings((data?.bookings || []).filter((row) => ['confirmed', 'checked_in'].includes(row.status))))
      .catch((e) => fail(e, 'Rezervasyonlar alınamadı'));
  }, [day]);
  const loadRentals = useCallback(async () => {
    if (!bookingId) { setRentals([]); return; }
    try { setRentals((await axios.get(`/golf/bookings/${bookingId}/rentals`)).data?.rentals || []); }
    catch (e) { fail(e, 'Kiralamalar alınamadı'); }
  }, [bookingId]);
  useEffect(() => { loadRentals(); }, [loadRentals]);
  const add = async (event) => {
    event.preventDefault();
    try {
      await axios.post(`/golf/bookings/${bookingId}/rentals`, {
        item_id: line.item_id, quantity: chosen?.kind === 'caddie' ? 1 : Number(line.quantity),
        caddie_id: chosen?.kind === 'caddie' ? line.caddie_id : null,
        reservation_id: booking?.reservation_id || null, request_id: newId(),
      });
      setLine({ item_id: '', quantity: 1, caddie_id: '' });
      loadRentals();
    } catch (e) { fail(e, 'Kiralama eklenemedi'); }
  };
  const act = async (rental, action) => {
    try {
      await axios.post(`/golf/bookings/${bookingId}/rentals/${rental.id}/${action}`);
      toast.success(action === 'post' ? 'Hesaba yazıldı' : 'Kiralama iptal edildi');
      loadRentals();
    } catch (e) { fail(e, 'İşlem yapılamadı'); }
  };
  return <div className="space-y-3">
    <div className="grid gap-2 md:grid-cols-3">
      <div><Label>Gün</Label><Input type="date" value={day} onChange={(e) => setDay(e.target.value)} /></div>
      <div className="md:col-span-2"><Label>Tee rezervasyonu</Label><select className={selectClass} value={bookingId} onChange={(e) => setBookingId(e.target.value)}>
        <option value="">Seçin</option>
        {bookings.map((row) => <option key={row.id} value={row.id}>{spaDateTimeInput(row.tee_time, timezone).slice(11)} · {row.lead_player}</option>)}</select></div>
    </div>
    {bookingId && <form onSubmit={add} className="grid gap-2 md:grid-cols-4">
      <div><Label>Kalem</Label><select required className={selectClass} value={line.item_id} onChange={(e) => setLine({ ...line, item_id: e.target.value })}>
        <option value="">Seçin</option>{items.filter((row) => row.active !== false).map((row) => <option key={row.id} value={row.id}>{row.name}</option>)}</select></div>
      {chosen?.kind === 'caddie'
        ? <div><Label>Caddie</Label><select required className={selectClass} value={line.caddie_id} onChange={(e) => setLine({ ...line, caddie_id: e.target.value })}>
          <option value="">Seçin</option>{caddies.filter((row) => row.active !== false).map((row) => <option key={row.id} value={row.id}>{row.name}</option>)}</select></div>
        : <div><Label>Adet</Label><Input type="number" min="1" max="8" value={line.quantity} onChange={(e) => setLine({ ...line, quantity: e.target.value })} /></div>}
      <div className="flex items-end"><Button type="submit">Ekle</Button></div>
    </form>}
    {booking && !booking.reservation_id && <p className="text-xs text-muted-foreground">Bu tee rezervasyonu bir otel konaklamasına bağlı değil; kiralama dış misafir satışı olarak açılır.</p>}
    {rentals.map((row) => <div key={row.id} className="flex flex-wrap items-center gap-2 border-t pt-2 text-sm">
      <span className="flex-1">{row.item_name}{row.caddie_name ? ` (${row.caddie_name})` : ''} x{row.quantity} · {formatCurrency(Number(row.amount_gross), row.currency, { decimals: 2 })}</span>
      <span>{{ open: 'Açık', posted: 'Hesaba yazıldı', cancelled: 'İptal' }[row.status] || row.status}</span>
      {row.status === 'open' && <><Button size="sm" onClick={() => act(row, 'post')}>Hesaba yaz</Button><Button size="sm" variant="outline" onClick={() => act(row, 'cancel')}>İptal</Button></>}
    </div>)}
  </div>;
}

function PriceRules({ courses }) {
  const [rules, setRules] = useState([]);
  const [form, setForm] = useState({ course_id: '', name: '', weekdays: [5, 6], start_time: '07:00', end_time: '11:00', date_from: '', date_to: '', mode: 'percent', value: '20', priority: 0 });
  const load = useCallback(async () => {
    try { setRules((await axios.get('/golf/price-rules')).data?.rules || []); }
    catch (e) { fail(e, 'Fiyat kuralları alınamadı'); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const courseName = (id) => courses.find((row) => row.id === id)?.name || id;
  const toggleDay = (index) => setForm({ ...form, weekdays: form.weekdays.includes(index) ? form.weekdays.filter((d) => d !== index) : [...form.weekdays, index].sort() });
  const save = async (event) => {
    event.preventDefault();
    try {
      await axios.post('/golf/price-rules', { ...form, course_id: form.course_id || courses[0]?.id, date_from: form.date_from || null, date_to: form.date_to || null, priority: Number(form.priority) });
      setForm({ ...form, name: '' });
      load();
    } catch (e) { fail(e, 'Kural kaydedilemedi'); }
  };
  const remove = async (rule) => {
    try { await axios.delete(`/golf/price-rules/${rule.id}`); load(); } catch (e) { fail(e, 'Kural kapatılamadı'); }
  };
  return <div className="space-y-3">
    <p className="text-xs text-muted-foreground">Kural misafir green fee ücretine uygulanır. Üye ücreti ve turnuva fiyatı değişmez. Birden çok kural tutarsa önceliği yüksek olan geçer.</p>
    <form onSubmit={save} className="grid gap-2 md:grid-cols-4">
      <div><Label>Saha</Label><select className={selectClass} value={form.course_id || courses[0]?.id || ''} onChange={(e) => setForm({ ...form, course_id: e.target.value })}>
        {courses.map((row) => <option key={row.id} value={row.id}>{row.name}</option>)}</select></div>
      <div><Label>Kural adı</Label><Input required value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="Hafta sonu sabah" /></div>
      <div><Label>Başlangıç</Label><Input type="time" value={form.start_time} onChange={(e) => setForm({ ...form, start_time: e.target.value })} /></div>
      <div><Label>Bitiş</Label><Input type="time" value={form.end_time} onChange={(e) => setForm({ ...form, end_time: e.target.value })} /></div>
      <div className="flex flex-wrap items-center gap-2 md:col-span-4">{DAYS.map((label, index) => <label key={label} className="flex items-center gap-1 text-sm">
        <input type="checkbox" checked={form.weekdays.includes(index)} onChange={() => toggleDay(index)} />{label}</label>)}</div>
      <div><Label>Sezon başı</Label><Input type="date" value={form.date_from} onChange={(e) => setForm({ ...form, date_from: e.target.value })} /></div>
      <div><Label>Sezon sonu</Label><Input type="date" value={form.date_to} onChange={(e) => setForm({ ...form, date_to: e.target.value })} /></div>
      <div><Label>Tür</Label><select className={selectClass} value={form.mode} onChange={(e) => setForm({ ...form, mode: e.target.value })}>
        <option value="percent">Yüzde değişim</option><option value="fixed">Sabit ücret</option></select></div>
      <div><Label>{form.mode === 'percent' ? 'Yüzde (+20 veya -15)' : 'Ücret'}</Label><Input required type="number" step="0.01" value={form.value} onChange={(e) => setForm({ ...form, value: e.target.value })} /></div>
      <div><Label>Öncelik</Label><Input type="number" min="0" max="100" value={form.priority} onChange={(e) => setForm({ ...form, priority: e.target.value })} /></div>
      <div className="flex items-end"><Button type="submit">Kural ekle</Button></div>
    </form>
    {rules.filter((row) => row.active !== false).map((row) => <div key={row.id} className="flex items-center gap-2 border-t pt-2 text-sm">
      <span className="flex-1">{courseName(row.course_id)} · {row.name} · {row.weekdays.map((d) => DAYS[d]).join(' ')} {row.start_time}-{row.end_time} · {row.mode === 'percent' ? `%${row.value}` : row.value}</span>
      <Button size="sm" variant="outline" onClick={() => remove(row)}>Kapat</Button>
    </div>)}
  </div>;
}

export default function GolfExtrasPanel({ courses, timezone }) {
  const [tab, setTab] = useState('rentals');
  const [items, setItems] = useState([]);
  const [caddies, setCaddies] = useState([]);
  const load = useCallback(async () => {
    try {
      const [itemResponse, caddieResponse] = await Promise.all([axios.get('/golf/rental-items'), axios.get('/golf/caddies')]);
      setItems(itemResponse.data?.items || []);
      setCaddies(caddieResponse.data?.caddies || []);
    } catch (e) { fail(e, 'Kiralama listesi alınamadı'); }
  }, []);
  useEffect(() => { load(); }, [load]);
  return <Card data-testid="golf-extras">
    <CardHeader><CardTitle>Caddie, Kiralama, Fiyat Kuralları ve Online Talepler</CardTitle></CardHeader>
    <CardContent className="space-y-4">
      <div className="flex flex-wrap gap-2">
        <Tab active={tab === 'rentals'} onClick={() => setTab('rentals')}>Rezervasyona kiralama</Tab>
        <Tab active={tab === 'catalog'} onClick={() => setTab('catalog')}>Kiralama ve caddie listesi</Tab>
        <Tab active={tab === 'rules'} onClick={() => setTab('rules')}>Saate göre fiyat</Tab>
        <Tab active={tab === 'requests'} onClick={() => setTab('requests')}>Online talepler</Tab>
      </div>
      {tab === 'rentals' && <BookingRentals items={items} caddies={caddies} timezone={timezone} />}
      {tab === 'catalog' && <RentalCatalog items={items} caddies={caddies} reload={load} />}
      {tab === 'rules' && <PriceRules courses={courses} />}
      {tab === 'requests' && <ActivityRequestsPanel kind="golf" />}
    </CardContent>
  </Card>;
}
