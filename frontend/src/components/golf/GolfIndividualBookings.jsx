import { useEffect, useState } from 'react';
import axios from 'axios';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { spaDateTimeInput } from '@/lib/spaTime';
import { golfStatusLabel } from './golfDisplay';
import GolfBookingActions from './GolfBookingActions';

const statuses = ['confirmed', 'checked_in', 'completed', 'cancelled', 'no_show'];
const selectStyle = 'h-9 w-full rounded-md border bg-background px-3 text-sm';

export default function GolfIndividualBookings({ courses, timezone, latestBooking }) {
  const [day, setDay] = useState(null);
  const [course, setCourse] = useState('');
  const [status, setStatus] = useState('');
  const [revision, setRevision] = useState(0);
  const [result, setResult] = useState(null);
  const date = day ?? (timezone ? spaDateTimeInput(new Date(), timezone).slice(0, 10) : '');
  const key = JSON.stringify([date, course, status, revision]);
  const current = result?.key === key ? result : null;
  const refresh = () => setRevision(value => value + 1);

  useEffect(() => {
    if (!latestBooking || !timezone) return;
    setDay(spaDateTimeInput(latestBooking.tee_time, timezone).slice(0, 10));
    setCourse('');
    setStatus('');
    setRevision(value => value + 1);
  }, [latestBooking, timezone]);

  useEffect(() => {
    if (!date || !timezone) return;
    let active = true;
    axios.get('/golf/bookings', {
      params: { individual: true, date_from: date, date_to: date, course_id: course || undefined, status: status || undefined },
    }).then(({ data }) => {
      if (active) setResult({ key, rows: data.bookings || [] });
    }).catch(() => {
      if (active) setResult({ key, error: 'Golf rezervasyonları yüklenemedi. Yeniden deneyin.' });
    });
    return () => { active = false; };
  }, [date, timezone, course, status, key]);

  return <Card>
    <CardHeader className="flex-row flex-wrap items-center justify-between gap-3 space-y-0">
      <CardTitle>Tekil Golf Rezervasyonları</CardTitle>
      <Button size="sm" variant="outline" onClick={refresh}>Rezervasyonları yenile</Button>
    </CardHeader>
    <CardContent className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-3">
        <label className="space-y-1 text-sm"><span>Rezervasyon tarihi</span>
          <Input type="date" value={date} onChange={e => setDay(e.target.value)} />
        </label>
        <label className="space-y-1 text-sm"><span>Rezervasyon sahası</span>
          <select className={selectStyle} value={course} onChange={e => setCourse(e.target.value)}>
            <option value="">Tüm sahalar</option>
            {courses.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>
        <label className="space-y-1 text-sm"><span>Rezervasyon durumu</span>
          <select className={selectStyle} value={status} onChange={e => setStatus(e.target.value)}>
            <option value="">Tüm durumlar</option>
            {statuses.map(item => <option key={item} value={item}>{golfStatusLabel(item)}</option>)}
          </select>
        </label>
      </div>
      {!date && <p className="text-sm text-muted-foreground">{timezone ? 'Rezervasyonları görmek için bir tarih seçin.' : 'Tesis saati bekleniyor…'}</p>}
      {date && !current && <p role="status" className="text-sm text-muted-foreground">Rezervasyonlar yükleniyor…</p>}
      {current?.error && <p role="alert" className="text-sm text-destructive">{current.error}</p>}
      {current?.rows?.length === 0 && <p className="text-sm text-muted-foreground">Bu filtrelerle eşleşen rezervasyon yok.</p>}
      {current?.rows?.length > 0 && <ul className="divide-y rounded-md border">
        {current.rows.map(booking => <li key={booking.id} className="grid items-center gap-3 p-3 md:grid-cols-[minmax(0,1fr)_auto_minmax(9rem,auto)]">
          <div className="min-w-0 break-words">
            <p className="font-medium">{booking.lead_player}</p>
            <p className="text-sm text-muted-foreground">
              {spaDateTimeInput(booking.tee_time, timezone).slice(11) || '—'} · {booking.course_name} · {booking.party_size} oyuncu
            </p>
          </div>
          <Badge variant="secondary" className="justify-self-start">{golfStatusLabel(booking.status)}</Badge>
          <GolfBookingActions booking={booking} onChanged={refresh} />
        </li>)}
      </ul>}
    </CardContent>
  </Card>;
}
