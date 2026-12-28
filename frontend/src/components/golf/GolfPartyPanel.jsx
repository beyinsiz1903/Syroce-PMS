import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import axios from 'axios';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { golfStatusLabel } from './golfDisplay';
import { greenFee } from './golfRates';
import useGolfQuote from './useGolfQuote';
import GolfTaxSettings from './GolfTaxSettings';
import { formatCurrency } from '@/lib/currency';
import { spaDateTimeInput } from '@/lib/spaTime';

const selectStyle = 'block h-9 w-full rounded-md border bg-background px-2 text-sm';
const emptyPlayer = () => ({ player_id: '', folio_id: '', cart_count: 0 });
const message = (error) => error?.response?.data?.detail || error?.message || 'İşlem tamamlanamadı';

function accountLabel(account) {
  return [account.room_number && `Oda ${account.room_number}`, account.booking_number,
    `Folyo ${account.folio_number || account.folio_id}`].filter(Boolean).join(' · ');
}

export default function GolfPartyPanel({ courses, players, timezone }) {
  const navigate = useNavigate();
  const [courseId, setCourseId] = useState('');
  const [day, setDay] = useState('');
  const [tee, setTee] = useState('');
  const [group, setGroup] = useState(() => Array.from({ length: 4 }, emptyPlayer));
  const [data, setData] = useState({ slots: [], accounts: [], bookings: [] });
  const [saving, setSaving] = useState(false);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [revision, setRevision] = useState(0);
  const dayField = useRef(null);
  const request = useRef(null);
  const busy = useRef(false);
  const course = courses.find(row => row.id === courseId);
  const refresh = useCallback(() => setRevision(n => n + 1), []);

  useEffect(() => {
    if (!courseId && courses.length) setCourseId(courses[0].id);
  }, [courseId, courses]);

  useEffect(() => {
    if (timezone) setDay(spaDateTimeInput(new Date(), timezone).slice(0, 10));
  }, [timezone]);

  useEffect(() => {
    if (!courseId || !day) return;
    let active = true;
    setLoading(true);
    setLoadError('');
    Promise.all([
      axios.get('/golf/tee-sheet', { params: { course_id: courseId, date: day } }),
      axios.get('/golf/room-accounts'),
      axios.get('/golf/bookings', { params: { course_id: courseId, date_from: day, date_to: day } }),
    ]).then(([sheet, accounts, bookings]) => {
      if (active) setData({ slots: sheet.data.slots, accounts: accounts.data.accounts,
        bookings: bookings.data.bookings.filter(row => row.payer_accounts?.length) });
    }).catch(error => { if (active) setLoadError(message(error)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [courseId, day, revision]);

  function selectDay(value) {
    if (value !== day) {
      setTee('');
      setDay(value);
    }
  }

  function readDay(event) {
    selectDay(event.currentTarget.value);
  }

  function updatePlayer(index, values) {
    setGroup(current => current.map((item, n) => n === index ? { ...item, ...values } : item));
  }

  async function reserve(event) {
    event.preventDefault();
    if (busy.current || !course) return;
    const displayedDay = dayField.current.value;
    if (!displayedDay || displayedDay !== day || spaDateTimeInput(tee, timezone).slice(0, 10) !== displayedDay) {
      setTee('');
      selectDay(displayedDay);
      toast.error('Seçilen günün çizelgesinden başlangıç saatini yeniden seçin.');
      return;
    }
    const payers = group.map(row => ({
      ...row, cart_count: Number(row.cart_count),
      reservation_id: data.accounts.find(account => account.folio_id === row.folio_id)?.reservation_id,
    }));
    if (new Set(payers.map(row => row.player_id)).size !== group.length ||
        new Set(payers.map(row => row.folio_id)).size !== group.length) {
      toast.error('Her oyuncu için ayrı bir folyo seçin. Aynı oyuncuyu iki kez eklemeyin.');
      return;
    }
    if (carts > 4) {
      toast.error('Bir grup rezervasyonuna en fazla 4 golf arabası eklenebilir.');
      return;
    }
    const payload = { course_id: courseId, tee_time: tee, party_size: group.length,
      lead_player: players.find(row => row.id === group[0].player_id)?.name,
      expected_price: quote,
      charge_to_room: true, cart_count: payers.reduce((n, row) => n + row.cart_count, 0), payer_accounts: payers };
    const signature = JSON.stringify(payload);
    if (request.current?.signature !== signature) request.current = { signature, id: crypto.randomUUID() };
    busy.current = true;
    setSaving(true);
    try {
      await axios.post('/golf/bookings', { ...payload, request_id: request.current.id });
      toast.success('Grup rezervasyonu kaydedildi.');
      setTee(''); setGroup(Array.from({ length: group.length }, emptyPlayer));
      request.current = null;
      refresh();
    } catch (error) { toast.error(message(error)); }
    finally { busy.current = false; setSaving(false); }
  }

  async function transition(booking, status) {
    if (busy.current) return;
    busy.current = true; setSaving(true);
    try {
      await axios.post(`/golf/bookings/${booking.id}/status`, { status });
      toast.success(status === 'completed' ? 'Tur tamamlandı ve oyuncu folyoları işlendi' : 'Oyuncuların girişi kaydedildi');
      refresh();
    } catch (error) { toast.error(message(error)); }
    finally { busy.current = false; setSaving(false); }
  }

  const carts = group.reduce((n, row) => n + Number(row.cart_count), 0);
  const greenTotal = group.reduce((sum, row) => sum + greenFee(course, players.find(p => p.id === row.player_id)), 0);
  const availableSlots = data.slots.filter(slot => slot.capacity - slot.booked >= group.length);
  const localQuote = Math.round((greenTotal + carts * Number(course?.cart_fee || 0)) * 100) / 100;
  const quote = useGolfQuote({ courseId, teeTime: tee, partySize: group.length, cartCount: carts,
    playerIds: group.map(row => row.player_id), fallback: localQuote }).price;
  return <Card>
    <CardHeader><CardTitle>Grup Rezervasyonu ve Oyuncu Folyoları</CardTitle></CardHeader>
    <CardContent className="space-y-5">
      <div className="grid gap-3 md:grid-cols-3 [&>label]:min-w-0">
        <label>Saha<select className={selectStyle} value={courseId} onChange={e => { setTee(''); setCourseId(e.target.value); }}>
          {courses.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label>
        <label>Oyun Tarihi<Input ref={dayField} type="date" value={day} onInput={readDay} onChange={readDay} onBlur={readDay} /></label>
        <Button type="button" variant="outline" className="self-end" onClick={() => { selectDay(dayField.current.value); refresh(); }}>Çizelgeyi yenile</Button>
      </div>
      {course && <GolfTaxSettings key={course.id} course={course} />}
      {loadError && <p role="alert">{loadError}</p>}
      <form onSubmit={reserve} className="space-y-3">
        <fieldset disabled={saving || loading || Boolean(loadError)} className="space-y-3">
          <div className="grid gap-3 md:grid-cols-2">
            <label>Gruptaki oyuncu sayısı<select className={selectStyle} value={group.length} onChange={e => {
              const size = Number(e.target.value);
              setGroup(rows => Array.from({ length: size }, (_, i) => rows[i] || emptyPlayer()));
              setTee('');
            }}>{[2,3,4,5,6,7,8].map(n => <option key={n} value={n}>{n}</option>)}</select></label>
            <label>Başlangıç Saati (Tesis Saati)<select required className={selectStyle} value={tee} onChange={e => setTee(e.target.value)}>
              <option value="">Saat seçin</option>
              {availableSlots.map(slot =>
                <option key={slot.tee_time} value={slot.tee_time}>{spaDateTimeInput(slot.tee_time, timezone).slice(11)} · {slot.capacity - slot.booked} kişilik yer</option>)}
            </select></label>
          </div>
          {course && day && !loading && availableSlots.length === 0 && (
            <p className="text-sm text-muted-foreground">Grubun tamamı için bu tarihte müsait başlangıç saati yok.</p>
          )}
          {group.map((row, i) => {
            const player = players.find(p => p.id === row.player_id);
            const accounts = data.accounts.filter(a => a.currency === course?.currency && (!player?.guest_id || a.guest_id === player.guest_id));
            return <div key={i} className="grid gap-3 rounded-md border p-3 md:grid-cols-[1fr_2fr_1fr]">
              <label>Oyuncu {i + 1}<select required className={selectStyle} value={row.player_id} onChange={e => updatePlayer(i, { player_id: e.target.value, folio_id: '' })}>
                <option value="">Oyuncu seçin</option>{players.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
              <label>Oyuncu {i + 1} folyosu<select required className={selectStyle} value={row.folio_id} onChange={e => updatePlayer(i, { folio_id: e.target.value })}>
                <option value="">Oda ve folyo seçin</option>{accounts.map(a => <option key={a.folio_id} value={a.folio_id}>{accountLabel(a)}</option>)}</select></label>
              <label>Oyuncu {i + 1} golf arabası sayısı<Input type="number" min="0" max="4" value={row.cart_count} onChange={e => updatePlayer(i, { cart_count: e.target.value })}/></label>
            </div>;
          })}
          {course && group.every(row => row.player_id) && (
            <p className="text-sm font-medium">Tahmini toplam {formatCurrency(quote, course.currency, { decimals: 2 })}</p>
          )}
          {carts > 4 && <p role="status" className="text-sm text-destructive">Bir grup rezervasyonuna en fazla 4 golf arabası eklenebilir.</p>}
          <Button type="submit" disabled={!course || !tee || carts > 4}>Grup Rezervasyonunu Kaydet</Button>
        </fieldset>
      </form>
      {!loadError && data.bookings.map(booking => <article key={booking.id} className="space-y-2 rounded-md border p-3">
        <h3 className="font-semibold">{spaDateTimeInput(booking.tee_time, timezone).slice(11)} · {booking.lead_player} · {booking.party_size} oyuncu</h3>
        <p className="text-sm text-muted-foreground">{golfStatusLabel(booking.status)}</p>
        {booking.payer_accounts.map(payer => <div key={payer.player_id} className="flex flex-wrap items-center justify-between gap-2">
          <span>{payer.player_name} · {payer.room_number && `Oda ${payer.room_number} · `}Folyo {payer.folio_number || payer.folio_id} · {formatCurrency(payer.amount, booking.currency, { decimals: 2 })}</span>
          {['confirmed','checked_in','completed'].includes(booking.status) && <Button type="button" variant="outline" size="sm" onClick={() =>
            navigate('/pos/terminal', { state: { golfPayer: { id: payer.reservation_id, folio_id: payer.folio_id, guest_name: payer.player_name,
              room_number: payer.room_number, folio_number: payer.folio_number } } })}>{payer.player_name} için mağaza satışı</Button>}
        </div>)}
        {booking.status === 'confirmed' && <Button disabled={saving} onClick={() => transition(booking, 'checked_in')}>Grubun girişini yap</Button>}
        {booking.status === 'checked_in' && <Button disabled={saving} onClick={() => transition(booking, 'completed')}>Turu tamamla ve ayrı folyolara işle</Button>}
        {booking.status === 'completed' && <p>Tur tamamlandı · Folyo aktarımı işlendi</p>}
      </article>)}
    </CardContent></Card>;
}
