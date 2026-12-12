import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { formatCurrency } from '@/lib/currency';
import { spaDateTimeInput } from '@/lib/spaTime';
import GolfBookingActions from './GolfBookingActions';
import GolfTournamentResults from './GolfTournamentResults';
import { greenFee } from './golfRates';
import { golfDateLabel, golfStatusLabel } from './golfDisplay';

const selectStyle = 'block h-9 w-full rounded-md border bg-background px-2 text-sm';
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
    submit('tournaments', { name: data.get('name').trim(), day: data.get('day'), course_ids: courseIds,
      ...(data.get('scoring') && data.get('scoring') !== 'gross' ? { scoring_mode: data.get('scoring') } : {}),
    }, row => {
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
      setRevision(value => value + 1); setPlayerId(''); setTee(''); setMessage('Oyuncu turnuvaya kaydedildi');
    });
  }

  return <Card><CardHeader><CardTitle>Golf turnuvaları</CardTitle></CardHeader><CardContent className="space-y-4">
    <details><summary className="cursor-pointer text-sm font-medium">Yeni Turnuva</summary>
      <form onSubmit={create} className="mt-3 grid gap-3">
        <label>Turnuva adı<Input name="name" required maxLength="120" /></label>
        <label>Turnuva Tarihi<Input name="day" type="date" required /></label>
        <label>Skor türü<select name="scoring" className={selectStyle}>
          <option value="gross">Brüt vuruş</option><option value="net">Net vuruş</option><option value="stableford">Stableford</option>
        </select></label>
        <fieldset><legend>Turnuva sahaları</legend>{courses.filter(c => c.active !== false).map(c =>
          <label key={c.id} className="mr-4"><input name="course" type="checkbox" value={c.id} /> {c.name}</label>)}</fieldset>
        <Button disabled={busy}>Turnuvayı kaydet</Button>
      </form>
    </details>
    {events.length > 0 && <label className="block">Turnuva<select className={selectStyle} value={eventId} onChange={e => {
      setEventId(e.target.value); setCourseId(''); setTee(''); setMessage('');
    }}>{events.map(item => <option key={item.id} value={item.id}>{item.name} · {golfDateLabel(item.day)}</option>)}</select></label>}
    {event && <form onSubmit={register} className="grid gap-3 md:grid-cols-3 [&>label]:min-w-0">
      <label>Turnuva Sahası<select className={selectStyle} value={course?.id || ''} onChange={e => { setCourseId(e.target.value); setTee(''); }}>
        {eligible.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
      <label>Başlangıç Saati<select required className={selectStyle} value={tee} onChange={e => setTee(e.target.value)}>
        <option value="">Saat seçin</option>{slots.map(s => <option key={s.tee_time} value={s.tee_time} disabled={s.booked >= s.capacity}>
          {spaDateTimeInput(s.tee_time, timezone).slice(11)} · {s.booked >= s.capacity ? 'Dolu' : `${s.capacity - s.booked} kişilik yer`}</option>)}</select></label>
      <label>Oyuncu<select required className={selectStyle} value={playerId} onChange={e => setPlayerId(e.target.value)}>
        <option value="">Oyuncu seçin</option>{players.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
      {sheet?.key === sheetKey && !slots.some(slot => slot.booked < slot.capacity) && (
        <p className="text-sm text-muted-foreground md:col-span-3">Bu saha ve tarihte müsait başlangıç saati yok.</p>
      )}
      {course && player && <p className="self-center text-sm md:col-span-2">{player.member_tier === 'member' ? 'Üye tarifesi' : 'Dış oyuncu tarifesi'} · {formatCurrency(fee, course.currency, { decimals: 2 })}</p>}
      <Button disabled={busy || !timezone || !tee || !player}>Oyuncuyu Turnuvaya Kaydet</Button>
    </form>}
    {message && <p role="status">{message}</p>}
    {event && roster?.id === eventId && (
      <section className="space-y-2" aria-label="Turnuva çizelgesi">
        <h3 className="font-semibold">Turnuva Çizelgesi</h3>
        {roster.rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">Henüz oyuncu kaydı yok.</p>
        ) : (
          <ul className="space-y-2">
            {roster.rows.map(row => (
              <li key={row.id} className="grid min-w-0 items-start gap-3 rounded-md border p-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_auto]">
                <div className="min-w-0 break-words">
                  <p className="text-xs text-muted-foreground">Oyuncu</p>
                  <p className="text-sm font-medium">{row.lead_player}</p>
                </div>
                <dl className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto_auto] gap-3 text-sm">
                  <div className="min-w-0 break-words"><dt className="text-xs text-muted-foreground">Saha</dt><dd>{row.course_name}</dd></div>
                  <div><dt className="text-xs text-muted-foreground">Saat</dt><dd className="tabular-nums">{spaDateTimeInput(row.tee_time, timezone).slice(11) || '—'}</dd></div>
                  <div><dt className="text-xs text-muted-foreground">Ücret</dt><dd className="tabular-nums">{formatCurrency(row.price, row.currency, { decimals: 2 })}</dd></div>
                </dl>
                <div className="flex flex-col items-start gap-2">
                  <Badge variant="secondary">{golfStatusLabel(row.status)}</Badge>
                  <GolfBookingActions booking={row} onChanged={({ status }) => {
                    setRoster(current => current?.id === eventId
                      ? { ...current, rows: current.rows.map(booking => booking.id === row.id ? { ...booking, status } : booking) }
                      : current);
                    setRevision(value => value + 1);
                  }} />
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    )}
    {event && <GolfTournamentResults key={eventId} eventId={eventId}
      bookings={roster?.id === eventId ? roster.rows : []} players={players} revision={revision} />}
  </CardContent></Card>;
}
