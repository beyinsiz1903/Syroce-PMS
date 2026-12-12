import { useState } from 'react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';

export default function GolfCatalogForms({ courses, players, refresh }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [scorecardCourse, setScorecardCourse] = useState('');
  const selectedCourse = courses.find(row => row.id === scorecardCourse);

  async function saveScorecard(event) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const parse = key => data.get(key).split(',').map(value => Number(value.trim()));
    setBusy(true);
    try {
      await axios.put(`/golf/courses/${encodeURIComponent(scorecardCourse)}/scorecard`, {
        pars: parse('pars'), stroke_indexes: parse('indexes'),
      });
      setMessage('Delik kartı kaydedildi');
      await refresh();
    } catch (error) {
      setMessage(typeof error.response?.data?.detail === 'string' ? error.response.data.detail : 'Delik kartı kaydedilemedi');
    } finally { setBusy(false); }
  }

  async function save(event, kind) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const name = data.get('name').trim();
    if (!name || busy) return;
    const payload = kind === 'players' ? { name, member_tier: data.get('tier') } : {
      name, green_fee: Number(data.get('standard')), member_green_fee: data.get('member') === '' ? null : Number(data.get('member')),
      cart_fee: Number(data.get('cart')), slot_capacity: Number(data.get('capacity')), currency: data.get('currency').trim().toUpperCase(),
    };
    setBusy(true);
    setMessage('');
    try {
      await axios.post('/golf/' + kind, payload);
      await refresh();
      setMessage(name + ' kataloğa eklendi');
      form.reset();
    } catch (error) {
      setMessage(String(error.response?.data?.detail || 'Katalog kaydedilemedi'));
    } finally { setBusy(false); }
  }

  return <div className="space-y-3 text-sm">
    <p>{courses.length} saha · {players.length} kayıtlı oyuncu</p>
    <details><summary className="cursor-pointer">Saha ekle</summary>
      <form onSubmit={e => save(e, 'courses')} className="mt-2 grid gap-2">
        <label>Saha adı<Input name="name" required maxLength="120" /></label>
        <label>Dış oyuncu saha ücreti<Input type="number" min="0" step="0.01" name="standard" required /></label>
        <label>Üye saha ücreti<Input type="number" min="0" step="0.01" name="member" placeholder="Boşsa dış oyuncu tarifesi" /></label>
        <label>Golf arabası kiralama ücreti<Input type="number" min="0" step="0.01" name="cart" defaultValue="0" required /></label>
        <label>Para birimi<Input name="currency" pattern="[A-Za-z]{3}" defaultValue="TRY" required /></label>
        <label>Başlangıç saati başına oyuncu kapasitesi<Input type="number" min="1" max="8" defaultValue="4" name="capacity" required /></label>
        <Button disabled={busy}>Sahayı kaydet</Button>
      </form>
    </details>
    {!!courses.length && <details><summary className="cursor-pointer">Stableford saha kartı</summary>
      <label className="block">Saha<select className="block w-full rounded border bg-background p-2" value={scorecardCourse}
        onChange={e => setScorecardCourse(e.target.value)}>
        <option value="">Saha seçin</option>
        {courses.map(row => <option value={row.id} key={row.id}>{row.name}</option>)}
      </select></label>
      {selectedCourse && <form key={scorecardCourse} onSubmit={saveScorecard} className="mt-2 grid gap-2">
        <p>{selectedCourse.holes} delik · Toplam par {selectedCourse.par}</p>
        <label>Delik parları<Input name="pars" required placeholder="4, 4, 3, 5…" defaultValue={selectedCourse.scorecard?.pars?.join(', ')} /></label>
        <label>Delik vuruş sıraları<Input name="indexes" required placeholder="7, 1, 2, 4…" defaultValue={selectedCourse.scorecard?.stroke_indexes?.join(', ')} /></label>
        <Button disabled={busy}>Delik kartını kaydet</Button>
      </form>}
    </details>}
    <details><summary className="cursor-pointer">Oyuncu ekle</summary>
      <form onSubmit={e => save(e, 'players')} className="mt-2 grid gap-2">
        <label>Oyuncu adı<Input name="name" required maxLength="120" /></label>
        <label>Oyuncu türü<select name="tier" className="block w-full rounded-md border bg-background p-2">
          <option value="guest">Dış oyuncu</option><option value="member">Üye</option>
        </select></label>
        <Button disabled={busy}>Oyuncuyu kaydet</Button>
      </form>
    </details>
    {message && <p role="status">{message}</p>}
  </div>;
}
