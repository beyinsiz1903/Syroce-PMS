import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { formatCurrency } from '@/lib/currency';
import { spaDateTimeInput } from '@/lib/spaTime';
import { greenFee } from './golfRates';

const selectStyle = 'block h-9 w-full rounded-md border bg-background px-2 text-sm';
const statusNames = { confirmed: 'Onaylandı', checked_in: 'Giriş yapıldı', completed: 'Tamamlandı', cancelled: 'İptal', no_show: 'Gelmedi' };
const detail = error => String(error.response?.data?.detail || 'Turnuva bilgileri alınamadı');

export default function GolfTournamentPanel({ courses, players, timezone }) {
  const [events, setEvents] = useState([]);
  const [eventId, setEventId] = useState('');
  const [courseId, setCourseId] = useState('');
  const [playerId, setPlayerId] = useState('');
  const [tee, setTee] = useState('');
  const [sheet, setSheet] = useState(null);
  const [roster, setRoster] = useState(null);
  const [revision, setRevision] = useState(0);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const pending = useRef({});
  const event = events.find(item => item.id === eventId);
  const eligible = courses.filter(item => item.active !== false && event?.course_ids.includes(item.id));
  const course = eligible.find(item => item.id === courseId) || eligible[0];
  const player = players.find(item => item.id === playerId);
  const sheetKey = JSON.stringify([event?.day, course?.id, revision]);
  const slots = sheet?.key === sheetKey ? sheet.slots : [];
  const fee = greenFee(course, player);

  useEffect(() => {
    let active = true;
    axios.get('/golf/tournaments').then(({ data }) => {
      if (!active) return;
      const rows = data.tournaments || [];
      setEvents(rows);
      setEventId(id => id || rows[0]?.id || '');
    }).catch(error => { if (active) setMessage(detail(error)); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!event || !course) return;
    let active = true;
    axios.get('/golf/tee-sheet', { params: { course_id: course.id, date: event.day } })
      .then(({ data }) => { if (active) setSheet({ key: sheetKey, slots: data.slots }); })
      .catch(error => { if (active) setMessage(detail(error)); });
    return () => { active = false; };
  }, [course, event, sheetKey]);

  useEffect(() => {
    if (!eventId) return;
    let active = true;
    axios.get('/golf/bookings', { params: { tournament_id: eventId } })
      .then(({ data }) => { if (active) setRoster({ id: eventId, rows: data.bookings }); })
      .catch(error => { if (active) setMessage(detail(error)); });
    return () => { active = false; };
  }, [eventId, revision]);

  async function submit(path, payload, onSuccess) {
    if (busy) return;
    const signature = JSON.stringify(payload);
    if (pending.current[path]?.signature !== signature) {
      pending.current[path] = { signature, id: crypto.randomUUID() };
    }
    setBusy(true);
    setMessage('');
    try {
      const { data } = await axios.post('/golf/' + path, { ...payload, request_id: pending.current[path].id });
      delete pending.current[path];
      onSuccess(data);
    } catch (error) {
      setMessage(detail(error));
      setRevision(value => value + 1);
    } finally { setBusy(false); }
  }

  function create(e) {
    e.preventDefault();
    const form = e.currentTarget;
    const data = new FormData(form);
    const courseIds = data.getAll('course');
    if (!courseIds.length) { setMessage('En az bir saha seçin'); return; }
    submit('tournaments', { name: data.get('name').trim(), day: data.get('day'), course_ids: courseIds }, row => {
      setEvents(current => [row, ...current.filter(item => item.id !== row.id)]);
      setEventId(row.id); setTee(''); setPlayerId(''); setCourseId('');
      form.reset(); setMessage('Turnuva kaydedildi');
    });
  }

  function register(e) {
    e.preventDefault();
    if (!player || !slots.some(slot => slot.tee_time === tee && slot.booked < slot.capacity)) return;
    submit('bookings', { tournament_id: event.id, course_id: course.id, tee_time: tee, lead_player: player.name,
      player_ids: [player.id], guest_id: player.guest_id || null, expected_price: fee }, () => {
      setRevision(value => value + 1); setPlayerId(''); setTee(''); setMessage('Oyuncu turnuva çizelgesine kaydedildi');
    });
  }

  return <Card><CardHeader><CardTitle>Golf turnuvaları</CardTitle></CardHeader><CardContent className="space-y-4">
    <details><summary className="cursor-pointer">Turnuva oluştur</summary>
      <form onSubmit={create} className="mt-3 grid gap-3">
        <label>Turnuva adı<Input name="name" required maxLength="120" /></label>
        <label>Turnuva günü<Input name="day" type="date" required /></label>
        <fieldset><legend>Turnuva sahaları</legend>{courses.filter(c => c.active !== false).map(c =>
          <label key={c.id} className="mr-4"><input name="course" type="checkbox" value={c.id} /> {c.name}</label>)}</fieldset>
        <Button disabled={busy}>Turnuvayı kaydet</Button>
      </form>
    </details>
    {events.length > 0 && <label className="block">Turnuva<select className={selectStyle} value={eventId} onChange={e => {
      setEventId(e.target.value); setCourseId(''); setTee(''); setMessage('');
    }}>{events.map(item => <option key={item.id} value={item.id}>{item.name} · {item.day}</option>)}</select></label>}
    {event && <form onSubmit={register} className="grid gap-3 md:grid-cols-3">
      <label>Oyuncunun sahası<select className={selectStyle} value={course?.id || ''} onChange={e => { setCourseId(e.target.value); setTee(''); }}>
        {eligible.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
      <label>Turnuva tee saati<select required className={selectStyle} value={tee} onChange={e => setTee(e.target.value)}>
        <option value="">Saat seçin</option>{slots.map(s => <option key={s.tee_time} value={s.tee_time} disabled={s.booked >= s.capacity}>
          {spaDateTimeInput(s.tee_time, timezone).slice(11)} · {Math.max(0, s.capacity - s.booked)} yer</option>)}</select></label>
      <label>Turnuva oyuncusu<select required className={selectStyle} value={playerId} onChange={e => setPlayerId(e.target.value)}>
        <option value="">Oyuncu seçin</option>{players.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
      {course && player && <p>{player.member_tier === 'member' ? 'Üye' : 'Dış oyuncu'} · {formatCurrency(fee, course.currency, { decimals: 2 })}</p>}
      <Button disabled={busy || !timezone || !tee || !player}>Oyuncuyu tee saatine kaydet</Button>
    </form>}
    {message && <p role="status">{message}</p>}
    {event && roster?.id === eventId && <div><h3 className="font-semibold">Turnuva çizelgesi</h3>
      {roster.rows.length === 0 && <p>Henüz oyuncu kaydı yok.</p>}
      <ul>{roster.rows.map(row => <li key={row.id}>{row.lead_player} · {row.course_name} · {spaDateTimeInput(row.tee_time, timezone).slice(11)} · {formatCurrency(row.price, row.currency, { decimals: 2 })} · {statusNames[row.status] || row.status}</li>)}</ul>
    </div>}
  </CardContent></Card>;
}
