import { useCallback, useEffect, useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { CalendarDays } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { PageHeader } from '@/components/ui/page-header';
import { StatusBadge } from '@/components/ui/status-badge';
import { confirmDialog } from '@/lib/dialogs';
import { errorMessage } from '@/utils/errorMessage';

const LEAVE_TYPES = { annual: 'Yıllık izin', sick: 'Hastalık', maternity: 'Doğum', paternity: 'Babalık', bereavement: 'Vefat', excused: 'Mazeret', unpaid: 'Ücretsiz' };
const STATUS = {
  pending: ['warning', 'Onay bekliyor'], dept_approved: ['info', 'Departman onayladı'], approved: ['success', 'Onaylandı'],
  hr_approved: ['success', 'Onaylandı'], rejected: ['danger', 'Reddedildi'], cancelled: ['neutral', 'Geri çekildi'],
};
const day = value => (value ? new Date(`${String(value).slice(0, 10)}T12:00:00`).toLocaleDateString('tr-TR', { day: 'numeric', month: 'long', year: 'numeric' }) : '');
const money = (amount, currency) => new Intl.NumberFormat('tr-TR', { style: 'currency', currency: currency || 'TRY' }).format(amount);
const thisMonth = () => { const now = new Date(); return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`; };
const emptyLeave = { leave_type: 'annual', start_date: '', end_date: '', reason: '' };
const emptyAdvance = () => ({ amount: '', reason: '', request_month: thisMonth() });

function Status({ value }) {
  const [intent, label] = STATUS[value] || ['neutral', value];
  return <StatusBadge intent={intent}>{label}</StatusBadge>;
}

export default function MyHrPage() {
  const [data, setData] = useState(null);
  const [failure, setFailure] = useState('');
  const [leave, setLeave] = useState(emptyLeave);
  const [advance, setAdvance] = useState(emptyAdvance);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try { setData((await axios.get('/my-hr')).data); setFailure(''); }
    catch (err) { setFailure(errorMessage(err.response?.data?.detail || 'Bilgileriniz yüklenemedi')); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const send = async (path, body, done) => {
    setSaving(true);
    try { await axios.post(path, body); toast.success(done); await load(); return true; }
    catch (err) { toast.error(errorMessage(err.response?.data?.detail || 'İşlem tamamlanamadı')); return false; }
    finally { setSaving(false); }
  };
  const askLeave = async (event) => {
    event.preventDefault();
    if (leave.end_date < leave.start_date) { toast.error('Bitiş tarihi başlangıçtan önce olamaz'); return; }
    if (await send('/my-hr/leave', { ...leave, reason: leave.reason || null }, 'İzin talebiniz gönderildi')) setLeave(emptyLeave);
  };
  const askAdvance = async (event) => {
    event.preventDefault();
    const amount = Number(advance.amount.replace(/\./g, '').replace(',', '.'));
    if (!(amount > 0)) { toast.error('Geçerli bir tutar yazın'); return; }
    if (await send('/my-hr/advance', { ...advance, amount }, 'Avans talebiniz gönderildi')) setAdvance(emptyAdvance());
  };
  const withdraw = async (item) => {
    if (await confirmDialog({ title: 'İzin talebini geri çek', message: `${day(item.start_date)} tarihli izin talebi geri çekilsin mi?` })) {
      await send(`/my-hr/leave/${item.id}/cancel`, {}, 'İzin talebi geri çekildi');
    }
  };

  if (failure && !data) return <div role="alert" className="mx-auto max-w-5xl space-y-3 p-6 text-sm"><p>{failure}</p><Button size="sm" variant="outline" onClick={load}>Yeniden dene</Button></div>;
  if (!data) return <p className="p-6 text-sm text-muted-foreground">Yükleniyor…</p>;
  const { balance } = data;
  return (
    <div className="mx-auto max-w-5xl space-y-4 p-4 md:p-6">
      <PageHeader icon={CalendarDays} title="İzin ve Avansım" subtitle="İzin ve avans isteyin, yanıtını buradan izleyin." />
      <div className="grid grid-cols-3 gap-3">
        {[['Kalan yıllık izin', balance.remaining], ['Kullanılan', balance.used], ['Toplam hak', balance.total]].map(([label, value]) => (
          <div key={label} className="rounded-lg border bg-card p-3"><p className="text-xs text-muted-foreground">{label}</p><p className="text-xl font-semibold tabular-nums">{value} gün</p></div>
        ))}
      </div>
      {balance.entitlement_source === 'default_missing_hire_date' && <p className="text-sm text-muted-foreground">İşe giriş tarihiniz kayıtlı değil; izin hakkınız yasal asgariye göre gösteriliyor. Düzeltmek için insan kaynaklarına başvurun.</p>}
      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader><CardTitle className="text-base">İzin iste</CardTitle></CardHeader>
          <CardContent>
            <form onSubmit={askLeave} className="space-y-3">
              <div><Label htmlFor="my-leave-type">İzin türü</Label>
                <select id="my-leave-type" value={leave.leave_type} onChange={e => setLeave({ ...leave, leave_type: e.target.value })} className="mt-1 h-10 w-full rounded-md border bg-background px-3 text-sm">
                  {Object.entries(LEAVE_TYPES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select></div>
              <div className="grid grid-cols-2 gap-3">
                <div><Label htmlFor="my-leave-start">Başlangıç</Label><Input id="my-leave-start" type="date" required value={leave.start_date} onChange={e => setLeave({ ...leave, start_date: e.target.value })} className="mt-1" /></div>
                <div><Label htmlFor="my-leave-end">Bitiş</Label><Input id="my-leave-end" type="date" required min={leave.start_date || undefined} value={leave.end_date} onChange={e => setLeave({ ...leave, end_date: e.target.value })} className="mt-1" /></div>
              </div>
              <div><Label htmlFor="my-leave-reason">Açıklama (isteğe bağlı)</Label><Input id="my-leave-reason" maxLength={500} value={leave.reason} onChange={e => setLeave({ ...leave, reason: e.target.value })} className="mt-1" /></div>
              <Button type="submit" disabled={saving}>İzin iste</Button>
            </form>
          </CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle className="text-base">Avans iste</CardTitle></CardHeader>
          <CardContent>
            <form onSubmit={askAdvance} className="space-y-3">
              <div className="grid grid-cols-2 gap-3">
                <div><Label htmlFor="my-advance-amount">Tutar ({data.currency})</Label><Input id="my-advance-amount" inputMode="decimal" required value={advance.amount} onChange={e => setAdvance({ ...advance, amount: e.target.value })} className="mt-1" /></div>
                <div><Label htmlFor="my-advance-month">Kesileceği ay</Label><Input id="my-advance-month" type="month" required value={advance.request_month} onChange={e => setAdvance({ ...advance, request_month: e.target.value })} className="mt-1" /></div>
              </div>
              <div><Label htmlFor="my-advance-reason">Neden</Label><Input id="my-advance-reason" required minLength={3} maxLength={500} value={advance.reason} onChange={e => setAdvance({ ...advance, reason: e.target.value })} className="mt-1" /></div>
              <Button type="submit" disabled={saving}>Avans iste</Button>
            </form>
          </CardContent>
        </Card>
      </div>
      <Card>
        <CardHeader><CardTitle className="text-base">Taleplerim</CardTitle></CardHeader>
        <CardContent>
          {!data.leaves.length && !data.advances.length && <p className="text-sm text-muted-foreground">Henüz talebiniz yok.</p>}
          <ul className="divide-y">
            {data.leaves.map(item => (
              <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm">
                <div><p className="font-medium">{LEAVE_TYPES[item.leave_type] || item.leave_type}</p><p className="text-muted-foreground">{day(item.start_date)} – {day(item.end_date)} · {item.total_days} gün</p>{item.decision_note && <p className="text-muted-foreground">Not: {item.decision_note}</p>}</div>
                <div className="flex items-center gap-2"><Status value={item.status} />{item.status === 'pending' && <Button size="sm" variant="outline" disabled={saving} onClick={() => withdraw(item)}>Geri çek</Button>}</div>
              </li>
            ))}
            {data.advances.map(item => (
              <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm">
                <div><p className="font-medium">Avans · {money(item.amount, item.currency)}</p><p className="text-muted-foreground">{item.reason}</p>{item.decision_note && <p className="text-muted-foreground">Not: {item.decision_note}</p>}</div>
                <Status value={item.status} />
              </li>
            ))}
          </ul>
        </CardContent>
      </Card>
      {data.shifts.length > 0 && (
        <Card>
          <CardHeader><CardTitle className="text-base">Yaklaşan vardiyalarım</CardTitle></CardHeader>
          <CardContent><ul className="divide-y">{data.shifts.map(item => <li key={item.id} className="flex justify-between py-2 text-sm"><span>{day(item.shift_date)}</span><span className="tabular-nums">{item.status === 'on_leave' ? 'İzinli' : `${item.start_time} – ${item.end_time}`}</span></li>)}</ul></CardContent>
        </Card>
      )}
    </div>
  );
}
