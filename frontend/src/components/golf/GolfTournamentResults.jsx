import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';

const column = 'px-3 py-2';

export default function GolfTournamentResults({ eventId, bookings, players, revision }) {
  const [result, setResult] = useState(null);
  const [refresh, setRefresh] = useState(0);
  const [editor, setEditor] = useState(null);
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const key = JSON.stringify([eventId, revision, refresh]);
  const current = result?.key === key ? result : null;
  const standings = current?.standings || [];
  const mode = current?.mode || 'gross';
  const scorecards = current?.scorecards || {};
  const rows = standings.flatMap(group => group.rows);
  const editable = bookings.filter(booking => ['checked_in', 'completed'].includes(booking.status))
    .flatMap(booking => (booking.player_ids || []).map((id, index) => {
      const player = players.find(item => item.id === id);
      const score = rows.find(row => row.booking_id === booking.id && row.player_id === id);
      return { id, booking, score, name: player?.name || score?.player_name || (index === 0 ? booking.lead_player : id) };
    }));

  useEffect(() => {
    let active = true;
    axios.get(`/golf/tournaments/${encodeURIComponent(eventId)}/standings`).then(({ data }) => {
      if (active) setResult({ key, standings: data.standings || [], mode: data.scoring_mode, scorecards: data.scorecards });
    }).catch(() => {
      if (active) setResult({ key, error: true });
    });
    return () => { active = false; };
  }, [eventId, key]);

  async function save(e) {
    e.preventDefault();
    if (pending.current || !editor) return;
    pending.current = true;
    setBusy(true);
    setMessage(null);
    try {
      await axios.put(`/golf/tournaments/${encodeURIComponent(eventId)}/scores`, {
        booking_id: editor.bookingId, player_id: editor.playerId,
        ...(mode === 'stableford'
          ? { hole_scores: editor.holeScores.map(value => /^p$/i.test(value) ? null : Number(value)) }
          : { strokes: Number(editor.strokes) }),
        ...(mode !== 'gross' ? { playing_handicap: Number(editor.handicap) } : {}),
      });
      setEditor(null);
      setRefresh(value => value + 1);
      setMessage({ text: 'Skor kaydedildi.' });
    } catch (error) {
      const detail = error.response?.data?.detail;
      setMessage({ error: true, text: typeof detail === 'string' ? detail : 'Skor kaydedilemedi.' });
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return <section className="space-y-3 border-t pt-4" aria-label="Turnuva Sonuçları">
    <h3 className="font-semibold">Turnuva Sonuçları</h3>
    {message && <p role={message.error ? 'alert' : 'status'} className={message.error ? 'text-sm text-destructive' : 'text-sm'}>{message.text}</p>}
    {!current && <p role="status" className="text-sm text-muted-foreground">Skorlar yükleniyor…</p>}
    {current?.error && <div className="flex flex-wrap items-center gap-2">
      <p role="alert" className="text-sm text-destructive">Skorlar yüklenemedi.</p>
      <Button size="sm" variant="outline" onClick={() => setRefresh(value => value + 1)}>Skorları yenile</Button>
    </div>}
    {current?.standings?.length === 0 && <p className="text-sm text-muted-foreground">Henüz skor kaydı yok.</p>}
    {standings.length > 0 && <p className="text-sm text-muted-foreground">
      {mode === 'stableford' ? 'En yüksek Stableford puanı önde yer alır. ' : mode === 'net' ? 'Net par farkı en düşük oyuncu önde yer alır. ' : 'Aynı delik sayısında par farkı en düşük oyuncu önde yer alır. '}
      Eşit sonuçlar aynı sırayı paylaşır.
    </p>}
    {standings.map(group => <div key={group.holes} className="overflow-x-auto rounded-md border">
      <table className="w-full text-left text-sm">
        <caption className="px-3 py-2 text-left font-medium">{group.holes} Delik Sıralaması</caption>
        <thead className="bg-muted/50"><tr>
          {['Sıra', 'Oyuncu', 'Saha', 'Toplam Vuruş', mode === 'stableford' ? 'Stableford Puanı' : mode === 'net' ? 'Net Vuruş' : 'Par Farkı'].map(label => <th scope="col" key={label} className={column}>{label}</th>)}
        </tr></thead>
        <tbody>{group.rows.map(row => <tr key={row.player_id} className="border-t">
          <td className={column}>{row.rank}</td>
          <td className={column}>{row.player_name}</td>
          <td className={column}>{row.course_name}</td>
          <td className={column}>{row.strokes ?? '—'}</td>
          <td className={column}>{mode === 'stableford' ? row.points : mode === 'net' ? row.net_strokes : `${row.to_par > 0 ? '+' : ''}${row.to_par}`}</td>
        </tr>)}</tbody>
      </table>
    </div>)}
    {current?.standings && editable.length > 0 && <ul className="divide-y rounded-md border">
      {editable.map(({ id, booking, score, name }) => <li className="flex flex-wrap items-center justify-between gap-2 px-3 py-2" key={JSON.stringify([booking.id, id])}>
        <span className="break-all text-sm">{name} · {booking.course_name}</span>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => {
          setMessage(null);
          const card = scorecards[booking.course_id];
          setEditor({ bookingId: booking.id, playerId: id, name, strokes: score?.strokes ?? '',
            handicap: score?.playing_handicap ?? '', pars: card?.pars || [],
            holeScores: score?.hole_scores?.map(value => value ?? 'P') || card?.pars.map(() => '') || [],
          });
        }}>{score ? 'Skoru düzenle' : 'Skor gir'}</Button>
      </li>)}
    </ul>}
    {editor && <form onSubmit={save} className="flex flex-wrap items-end gap-3 rounded-md border p-3">
      {mode !== 'stableford' && <label className="space-y-1 text-sm"><span>{editor.name} · Toplam vuruş</span>
        <Input required type="number" min="1" max="999" step="1" value={editor.strokes} disabled={busy}
          onChange={e => setEditor(current => ({ ...current, strokes: e.target.value }))} />
      </label>}
      {mode !== 'gross' && <label className="space-y-1 text-sm"><span>Oyun handikapı</span>
        <Input required type="number" min="-18" max="108" step="1" value={editor.handicap} disabled={busy}
          onChange={e => setEditor(current => ({ ...current, handicap: e.target.value }))} />
      </label>}
      {mode === 'stableford' && <fieldset className="basis-full space-y-2">
        <legend className="text-sm">Delik vuruşları</legend>
        <p className="text-xs text-muted-foreground">Pas geçilen delik için P girin. Puan hesabında oyun handikapı kullanılır.</p>
        <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">{editor.holeScores.map((value, index) => <label key={index} className="text-sm">
          {index + 1}. delik · Par {editor.pars[index]}
          <Input required pattern="([1-9]|[12][0-9]|30|[pP])" value={value} disabled={busy}
            onChange={e => setEditor(current => ({ ...current, holeScores: current.holeScores.map((score, i) => i === index ? e.target.value : score) }))} />
        </label>)}</div>
      </fieldset>}
      <Button disabled={busy || (mode === 'stableford' && !editor.holeScores.length)}>Skoru kaydet</Button>
      <Button type="button" variant="ghost" disabled={busy} onClick={() => { setEditor(null); setMessage(null); }}>Vazgeç</Button>
    </form>}
  </section>;
}
