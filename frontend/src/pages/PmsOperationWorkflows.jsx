import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { toast } from 'sonner';
import { AlertTriangle, CalendarClock, CheckCircle2, Clock3, Flag, Moon as MoonIcon, Plus, RefreshCw, Repeat as RepeatIcon, Trash2, Users, X } from 'lucide-react';
import { PageHeader } from '@/components/ui/page-header';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { KpiCard } from '@/components/ui/kpi-card';
import GolfIndividualBookings from '@/components/golf/GolfIndividualBookings';
import GolfCatalogForms from '@/components/golf/GolfCatalogForms';
import GolfTournamentPanel from '@/components/golf/GolfTournamentPanel';
import { greenFee } from '@/components/golf/golfRates';
import { formatCurrency } from '@/lib/currency';
import GolfPartyPanel from '@/components/golf/GolfPartyPanel';
import GolfExtrasPanel from '@/components/golf/GolfExtrasPanel';
import useGolfQuote from '@/components/golf/useGolfQuote';
import { spaWallTimeToUtc } from '@/lib/spaTime';
import { consumeReservationWaitlistDraft } from '@/lib/reservationWaitlistDraft';

const today = () => new Date().toISOString().slice(0, 10);
const tomorrow = () => { const value = new Date(); value.setDate(value.getDate() + 1); return value.toISOString().slice(0, 10); };
const detail = (error, fallback = 'İşlem tamamlanamadı') => error?.response?.data?.detail || error?.message || fallback;
const dateLabel = (value) => value ? new Intl.DateTimeFormat('tr-TR', { dateStyle: 'medium', timeZone: 'UTC' }).format(new Date(value)) : '—';

function Panel({ children, title, action }) {
  return <Card><CardHeader className="flex-row items-center justify-between gap-3 space-y-0"><CardTitle className="text-base">{title}</CardTitle>{action}</CardHeader><CardContent>{children}</CardContent></Card>;
}

function WaitlistWorkspace() {
  const [entries, setEntries] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState(() => ({ guest_name: '', room_type: '', check_in: today(), check_out: tomorrow(), guest_email: '', guest_phone: '', adults: 1, children: 0, preferred_rate: '', priority: 'normal', notes: '', ...(consumeReservationWaitlistDraft() || {}) }));
  const load = useCallback(async () => {
    setLoading(true);
    try { const response = await axios.get('/waitlist'); setEntries(response.data?.waitlist || []); }
    catch (error) { toast.error(displayErrorMessage(detail(error, 'Bekleme listesi yüklenemedi'))); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const add = async (event) => {
    event.preventDefault(); setSaving(true);
    try {
      await axios.post('/waitlist', { ...form, adults: Number(form.adults), children: Number(form.children), preferred_rate: form.preferred_rate === '' ? null : Number(form.preferred_rate) });
      toast.success('Misafir bekleme listesine eklendi'); setForm((current) => ({ ...current, guest_name: '', guest_email: '', guest_phone: '', notes: '' })); load();
    } catch (error) { toast.error(displayErrorMessage(detail(error))); } finally { setSaving(false); }
  };
  const promote = async (entry) => {
    if (!window.confirm(`${entry.guest_name} için uygun oda aranıp rezervasyon oluşturulsun mu?`)) return;
    try { const response = await axios.post(`/waitlist/${entry.id}/promote`, {}); toast.success(`Rezervasyon oluşturuldu: ${response.data?.booking_id || ''}`); load(); }
    catch (error) { toast.error(displayErrorMessage(detail(error))); }
  };
  const remove = async (entry) => {
    if (!window.confirm(`${entry.guest_name} kaydı kaldırılsın mı?`)) return;
    try { await axios.delete(`/waitlist/${entry.id}`); toast.success('Kayıt kaldırıldı'); load(); }
    catch (error) { toast.error(displayErrorMessage(detail(error))); }
  };
  return <div className="space-y-5" data-testid="reservation-waitlist-workspace">
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3"><KpiCard icon={Users} label="Aktif kayıt" value={entries.length} intent="info" /><KpiCard icon={AlertTriangle} label="VIP öncelik" value={entries.filter((entry) => entry.priority === 'vip').length} intent="warning" /><KpiCard icon={CalendarClock} label="Bugün giriş" value={entries.filter((entry) => entry.check_in === today()).length} intent="default" /></div>
    <Panel title="Bekleme listesine ekle"><form onSubmit={add} className="grid gap-3 md:grid-cols-2 lg:grid-cols-4"><div><Label>Misafir adı</Label><Input required value={form.guest_name} onChange={(event) => setForm({ ...form, guest_name: event.target.value })} /></div><div><Label>Oda tipi</Label><Input required value={form.room_type} onChange={(event) => setForm({ ...form, room_type: event.target.value })} /></div><div><Label>Giriş</Label><Input required type="date" value={form.check_in} onChange={(event) => setForm({ ...form, check_in: event.target.value })} /></div><div><Label>Çıkış</Label><Input required type="date" value={form.check_out} onChange={(event) => setForm({ ...form, check_out: event.target.value })} /></div><div><Label>E-posta</Label><Input type="email" value={form.guest_email} onChange={(event) => setForm({ ...form, guest_email: event.target.value })} /></div><div><Label>Telefon</Label><Input value={form.guest_phone} onChange={(event) => setForm({ ...form, guest_phone: event.target.value })} /></div><div><Label>Öncelik</Label><select className="h-9 w-full rounded-md border bg-background px-3 text-sm" value={form.priority} onChange={(event) => setForm({ ...form, priority: event.target.value })}><option value="low">Düşük</option><option value="normal">Normal</option><option value="high">Yüksek</option><option value="vip">VIP</option></select></div><div><Label>Tercih edilen toplam fiyat</Label><Input type="number" min="0" value={form.preferred_rate} onChange={(event) => setForm({ ...form, preferred_rate: event.target.value })} /></div><div className="md:col-span-2 lg:col-span-3"><Label>Not</Label><Textarea value={form.notes} onChange={(event) => setForm({ ...form, notes: event.target.value })} /></div><div className="flex items-end"><Button type="submit" disabled={saving} className="w-full"><Plus className="mr-1.5 h-4 w-4" />{saving ? 'Ekleniyor...' : 'Listeye ekle'}</Button></div></form></Panel>
    <Panel title="Aktif bekleme listesi" action={<Button size="sm" variant="outline" onClick={load}><RefreshCw className="mr-1.5 h-4 w-4" />Yenile</Button>}>{loading ? <p className="text-sm text-muted-foreground">Yükleniyor...</p> : entries.length === 0 ? <p className="text-sm text-muted-foreground">Aktif bekleme kaydı yok.</p> : <div className="divide-y">{entries.map((entry) => <div key={entry.id} className="flex flex-col gap-3 py-3 md:flex-row md:items-center md:justify-between"><div><div className="font-medium">{entry.guest_name} <span className="ml-1 text-xs text-muted-foreground">{entry.room_type}</span></div><div className="text-sm text-muted-foreground">{dateLabel(entry.check_in)} – {dateLabel(entry.check_out)} · {entry.adults || 1} yetişkin</div>{entry.notes && <div className="mt-1 text-xs text-muted-foreground">{entry.notes}</div>}</div><div className="flex items-center gap-2"><span className="rounded-full border px-2 py-1 text-xs">{entry.priority === 'vip' ? 'VIP' : entry.priority}</span><Button size="sm" onClick={() => promote(entry)}><CheckCircle2 className="mr-1.5 h-4 w-4" />Rezervasyona dönüştür</Button><Button size="icon" variant="outline" aria-label="Kaydı kaldır" onClick={() => remove(entry)}><X className="h-4 w-4" /></Button></div></div>)}</div>}</Panel>
  </div>;
}

function LongStayWorkspace() {
  const [configs, setConfigs] = useState([]); const [due, setDue] = useState([]); const [loadFailed, setLoadFailed] = useState(''); const [loading, setLoading] = useState(true); const [form, setForm] = useState({ booking_id: '', billing_cycle: 'monthly', start_date: today(), notes: '' });
  const load = useCallback(async () => { setLoading(true); setLoadFailed(''); try { const [all, overdue] = await Promise.all([axios.get('/long-stay'), axios.get('/long-stay/due')]); setConfigs(all.data || []); setDue(overdue.data || []); } catch (error) { setLoadFailed(error?.response?.status === 403 ? 'Uzun konaklama kayıtlarını görme yetkiniz yok.' : 'Uzun konaklama kayıtları yüklenemedi.'); toast.error(displayErrorMessage(detail(error, 'Dönemsel faturalama kayıtları yüklenemedi'))); } finally { setLoading(false); } }, []);
  useEffect(() => { load(); }, [load]);
  const configure = async (event) => { event.preventDefault(); try { await axios.post('/long-stay/configure', form); toast.success('Dönemsel faturalama etkinleştirildi'); setForm({ booking_id: '', billing_cycle: 'monthly', start_date: today(), notes: '' }); load(); } catch (error) { toast.error(displayErrorMessage(detail(error))); } };
  const closeCycle = async (config) => { if (!window.confirm('Açık folyo yalnızca bakiyesi kapalıysa kapatılır ve yeni dönem folyosu açılır. Devam edilsin mi?')) return; try { await axios.post(`/long-stay/${config.id}/close-cycle`); toast.success('Dönem kapatıldı ve yeni folyo açıldı'); load(); } catch (error) { toast.error(displayErrorMessage(detail(error))); } };
  const deactivate = async (config) => { if (!window.confirm('Dönemsel faturalama devre dışı bırakılsın mı?')) return; try { await axios.delete(`/long-stay/${config.id}`); toast.success('Dönemsel faturalama kapatıldı'); load(); } catch (error) { toast.error(displayErrorMessage(detail(error))); } };
  return <div className="space-y-5" data-testid="long-stay-workspace">{loadFailed && <div role="alert" className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{loadFailed}</div>}<div className="grid grid-cols-2 gap-3"><KpiCard icon={RepeatIcon} label="Aktif dönem" value={configs.length} intent="info" /><KpiCard icon={AlertTriangle} label="Vadesi gelen" value={due.length} intent={due.length ? 'warning' : 'success'} /></div><Panel title="Uzun konaklama tanımla"><form onSubmit={configure} className="grid gap-3 md:grid-cols-4"><div><Label>Rezervasyon kimliği</Label><Input required value={form.booking_id} onChange={(event) => setForm({ ...form, booking_id: event.target.value })} /></div><div><Label>Dönem</Label><select className="h-9 w-full rounded-md border bg-background px-3 text-sm" value={form.billing_cycle} onChange={(event) => setForm({ ...form, billing_cycle: event.target.value })}><option value="weekly">Haftalık</option><option value="biweekly">İki haftada bir</option><option value="monthly">Aylık</option></select></div><div><Label>Başlangıç</Label><Input type="date" value={form.start_date} onChange={(event) => setForm({ ...form, start_date: event.target.value })} /></div><div className="flex items-end"><Button className="w-full" type="submit"><Plus className="mr-1.5 h-4 w-4" />Etkinleştir</Button></div><div className="md:col-span-4"><Label>Not</Label><Textarea value={form.notes} onChange={(event) => setForm({ ...form, notes: event.target.value })} /></div></form></Panel><Panel title="Dönem kontrolü" action={<Button size="sm" variant="outline" onClick={load}><RefreshCw className="mr-1.5 h-4 w-4" />Yenile</Button>}>{loading ? <p className="text-sm text-muted-foreground">Yükleniyor...</p> : configs.length === 0 ? <p className="text-sm text-muted-foreground">{loadFailed || 'Aktif uzun konaklama yok.'}</p> : <div className="divide-y">{configs.map((config) => <div key={config.id} className="flex flex-col gap-3 py-3 md:flex-row md:items-center md:justify-between"><div><div className="font-medium">Rezervasyon {config.booking_id}</div><div className="text-sm text-muted-foreground">{config.billing_cycle} · sonraki dönem: {dateLabel(config.next_billing_date)} · {config.cycles_closed} dönem kapatıldı</div>{config.notes && <p className="text-xs text-muted-foreground">{config.notes}</p>}</div><div className="flex gap-2"><Button size="sm" disabled={!due.some((item) => item.id === config.id)} onClick={() => closeCycle(config)}><CheckCircle2 className="mr-1.5 h-4 w-4" />Dönemi kapat</Button><Button size="icon" variant="outline" aria-label="Dönemsel faturalamayı kapat" onClick={() => deactivate(config)}><Trash2 className="h-4 w-4" /></Button></div></div>)}</div>}</Panel></div>;
}

const TURNDOWN_STATUS = {
  pending: 'Bekliyor',
  assigned: 'Atandı',
  in_progress: 'İşlemde',
  completed: 'Tamamlandı',
  cancelled: 'İptal edildi',
};

function TurndownWorkspace() {
  const { t } = useTranslation();
  const [decision, setDecision] = useState(null);
  const [decisionReason, setDecisionReason] = useState('');
  const [decisionBusy, setDecisionBusy] = useState(false);
  const [decisionError, setDecisionError] = useState('');
  const [serviceDate, setServiceDate] = useState('');
  const [vipOnly, setVipOnly] = useState(false);
  const [tasks, setTasks] = useState([]);
  const [loading, setLoading] = useState(true);
  const [businessDateError, setBusinessDateError] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [scheduling, setScheduling] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    axios.get('/night-audit/business-date', { signal: controller.signal })
      .then(({ data }) => {
        if (controller.signal.aborted) return;
        const date = String(data?.business_date || '').slice(0, 10);
        if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) throw new Error('Invalid PMS business date');
        setServiceDate(current => current || date);
      })
      .catch(() => {
        if (!controller.signal.aborted) setBusinessDateError(true);
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!serviceDate) return;
    const controller = new AbortController();
    setLoading(true);
    setLoadError('');
    axios.get('/turndown/tasks', { params: { service_date: serviceDate }, signal: controller.signal })
      .then(({ data }) => {
        if (!controller.signal.aborted) setTasks(data?.items || []);
      })
      .catch(error => {
        if (!controller.signal.aborted) setLoadError(displayErrorMessage(detail(error, 'Akşam hazırlığı görevleri yüklenemedi.')));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [serviceDate, refresh]);

  const schedule = async (event) => {
    event.preventDefault();
    setScheduling(true);
    try {
      const { data } = await axios.post('/turndown/schedule', { service_date: serviceDate, vip_only: vipOnly });
      toast.success(data.rooms_considered
        ? t('turndownStay.scheduleResult', { created: data.created, existing: data.skipped_existing,
          moved: data.relocated || 0, declined: data.declined || 0 })
        : 'Seçili tarih ve filtre için uygun konaklayan oda bulunamadı.');
      if (data.unresolved) toast.warning(t('turndownStay.unresolved', { count: data.unresolved }));
      setRefresh(version => version + 1);
    } catch (error) {
      toast.error(displayErrorMessage(detail(error, 'Akşam hazırlığı görevleri oluşturulamadı.')));
    } finally {
      setScheduling(false);
    }
  };

  const openDecision = (task, action) => {
    setDecision({ task, action });
    setDecisionReason('');
    setDecisionError('');
  };

  const applyDecision = async event => {
    event.preventDefault();
    if (decisionBusy || (decision.action === 'decline' && decisionReason.trim().length < 5)) return;
    setDecisionBusy(true);
    setDecisionError('');
    try {
      await axios.post(`/turndown/tasks/${encodeURIComponent(decision.task.id)}/${decision.action}`,
        decision.action === 'decline' ? { reason: decisionReason.trim() } : {});
      toast.success(t(decision.action === 'decline' ? 'turndownStay.refusedOnReservation' : 'turndownStay.moved'));
      setDecision(null);
      setRefresh(version => version + 1);
    } catch (error) {
      setDecisionError(displayErrorMessage(detail(error, t('turndownStay.saveError'))));
    } finally {
      setDecisionBusy(false);
    }
  };

  const showCounts = Boolean(serviceDate && !loading && !loadError);
  return (
    <div className="space-y-5" data-testid="turndown-workspace">
      <div className="grid grid-cols-2 gap-3">
        <KpiCard icon={MoonIcon} label="Planlanan görev" value={showCounts ? tasks.filter(task => task.status !== 'cancelled').length : '—'} intent="info" />
        <KpiCard icon={Flag} label="VIP görev" value={showCounts ? tasks.filter(task => task.vip && task.status !== 'cancelled').length : '—'} intent="warning" />
      </div>
      <Panel title="Akşam servisini planla">
        <form onSubmit={schedule} className="flex flex-wrap items-end gap-3">
          <div>
            <Label htmlFor="turndown-date">Hizmet tarihi</Label>
            <Input id="turndown-date" required type="date" value={serviceDate} disabled={scheduling} onChange={event => setServiceDate(event.target.value)} />
          </div>
          <label className="flex h-9 items-center gap-2 text-sm">
            <input type="checkbox" checked={vipOnly} disabled={scheduling} onChange={event => setVipOnly(event.target.checked)} />
            Yalnızca VIP odalar
          </label>
          <Button type="submit" disabled={!serviceDate || scheduling}>
            <CalendarClock className="mr-1.5 h-4 w-4" />
            {scheduling ? 'Planlanıyor…' : 'Görevleri oluştur'}
          </Button>
        </form>
        {businessDateError && !serviceDate && (
          <p role="alert" className="mt-2 text-sm text-destructive">PMS iş günü alınamadı. Hizmet tarihini seçin.</p>
        )}
        <p className="mt-3 text-sm text-muted-foreground">
          Kat Hizmetleri konaklayan odaları toplu planlayabilir. Resepsiyon, misafir giriş yaptıktan sonra rezervasyon kartından tek oda için görev açabilir. Her konaklama için günde bir görev oluşturulur.
        </p>
      </Panel>
      <Panel title={serviceDate ? `${dateLabel(serviceDate)} görevleri` : 'Akşam hazırlığı görevleri'} action={
        <Button size="sm" variant="outline" disabled={!serviceDate || loading} onClick={() => setRefresh(version => version + 1)}>
          <RefreshCw className="mr-1.5 h-4 w-4" />Yenile
        </Button>
      }>
        {loadError && <p role="alert" className="text-sm text-destructive">{loadError}</p>}
        {serviceDate && loading && <p className="text-sm text-muted-foreground">Yükleniyor…</p>}
        {!serviceDate && <p className="text-sm text-muted-foreground">Görevleri görmek için tarih seçin.</p>}
        {showCounts && tasks.length === 0 && <p className="text-sm text-muted-foreground">Bu tarih için akşam hazırlığı görevi yok.</p>}
        {showCounts && tasks.length > 0 && (
          <div className="grid gap-2 md:grid-cols-2">
            {tasks.map(task => (
              <div key={task.id} className="rounded-lg border p-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium">{task.room_number ? `Oda ${task.room_number}` : 'Oda numarası bulunamadı'}</span>
                  <span className="rounded-full border px-2 py-1 text-xs">{task.turndown_declined_at ? t('turndownStay.refused') : TURNDOWN_STATUS[task.status] || 'Durum belirtilmedi'}</span>
                </div>
                <div className="mt-1 text-xs text-muted-foreground">
                  {task.vip ? 'VIP · yüksek öncelik' : 'Normal öncelik'} · {task.checklist?.length || 0} kontrol adımı
                </div>
                {task.turndown_decline_reason && <p className="mt-2 break-words text-sm">{task.turndown_decline_reason}</p>}
                {task.room_changed && <p className="mt-2 text-sm text-amber-700">
                  {t('turndownStay.changedRoom', { room: task.current_room_number || '—' })}
                </p>}
                {['pending', 'new', 'assigned', 'in_progress'].includes(task.status) && !task.handoff && (
                  <div className="mt-2 flex flex-wrap gap-2">
                    {task.room_changed && <Button size="sm" variant="outline"
                      onClick={() => openDecision(task, 'move-to-current-room')}>{t('turndownStay.move')}</Button>}
                    <Button size="sm" variant="outline" onClick={() => openDecision(task, 'decline')}>
                      {t('turndownStay.decline')}
                    </Button>
                  </div>
                )}

              </div>
            ))}
          </div>
        )}
      </Panel>
      <Dialog open={Boolean(decision)} onOpenChange={open => { if (!open && !decisionBusy) setDecision(null); }}>
        <DialogContent>
          {decision && (
            <form className="space-y-3" onSubmit={applyDecision}>
              <DialogHeader>
                <DialogTitle>{t(decision.action === 'decline' ? 'turndownStay.decline' : 'turndownStay.move')}</DialogTitle>
                <DialogDescription>
                  {t(decision.action === 'decline' ? 'turndownStay.declineDescription' : 'turndownStay.moveDescription')}
                </DialogDescription>
              </DialogHeader>
              {decision.action === 'decline' && (
                <div>
                  <Label htmlFor="turndown-decline-reason">{t('turndownStay.reason')}</Label>
                  <Input id="turndown-decline-reason" minLength={5} maxLength={500} required disabled={decisionBusy}
                    value={decisionReason} onChange={event => setDecisionReason(event.target.value)} />
                </div>
              )}
              {decisionError && <p role="alert" className="text-sm text-destructive">{decisionError}</p>}
              <DialogFooter>
                <Button type="button" variant="outline" disabled={decisionBusy} onClick={() => setDecision(null)}>
                  {t('turndownStay.cancel')}
                </Button>
                <Button type="submit" disabled={decisionBusy || (decision.action === 'decline' && decisionReason.trim().length < 5)}>
                  {t('turndownStay.confirm')}
                </Button>
              </DialogFooter>
            </form>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}

function GolfWorkspace() {
  const [latestBooking, setLatestBooking] = useState(null);
  const [timezone, setTimezone] = useState(null);
  const [courses, setCourses] = useState([]); const [players, setPlayers] = useState([]); const [guestQuery, setGuestQuery] = useState(''); const [guests, setGuests] = useState([]); const [reservations, setReservations] = useState([]); const [form, setForm] = useState({ course_id: '', player_id: '', reservation_id: '', tee_time: '', party_size: 1, cart_count: 0, charge_to_room: false, notes: '' });
  const load = useCallback(async () => { try { const [courseResponse, playerResponse, timezoneResponse] = await Promise.all([axios.get('/golf/courses'), axios.get('/golf/players'), axios.get('/activities/timezone')]); setTimezone(timezoneResponse.data.timezone); const nextCourses = courseResponse.data?.courses || []; setCourses(nextCourses); setPlayers(playerResponse.data?.players || []); setForm((current) => ({ ...current, course_id: current.course_id || nextCourses[0]?.id || '' })); } catch (error) { toast.error(displayErrorMessage(detail(error, 'Saha ve oyuncu listeleri yüklenemedi'))); } }, []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (guestQuery.trim().length < 2) { setGuests([]); return; } const id = setTimeout(() => axios.get('/pms/guests/search', { params: { q: guestQuery, limit: 10 } }).then((r) => setGuests(r.data || [])).catch(() => setGuests([])), 250); return () => clearTimeout(id); }, [guestQuery]);
  const pickGuest = async (guest) => { setGuestQuery(guest.name); setGuests([]); const response = await axios.get('/pms/bookings', { params: { search: guest.name, limit: 50 } }); setReservations((response.data?.bookings || []).filter((booking) => booking.guest_id === guest.id && !['checked_out', 'cancelled', 'no_show'].includes(booking.status))); };
  const course = courses.find(item => item.id === form.course_id);
  const lead = players.find(item => item.id === form.player_id);
  const localQuote = Math.round((greenFee(course, lead) + (Number(form.party_size) - 1) * greenFee(course) +
    Number(form.cart_count) * Number(course?.cart_fee || 0)) * 100) / 100;
  const teeUtc = form.tee_time && timezone ? spaWallTimeToUtc(form.tee_time, timezone) : '';
  const serverQuote = useGolfQuote({ courseId: form.course_id, teeTime: teeUtc, partySize: Number(form.party_size), cartCount: Number(form.cart_count), playerIds: [form.player_id], fallback: localQuote });
  const quote = serverQuote.price;
  const create = async (event) => { event.preventDefault(); const player = players.find((item) => item.id === form.player_id); if (!player || !form.course_id || !form.tee_time) return; try { const { data } = await axios.post('/golf/bookings', { course_id: form.course_id, tee_time: spaWallTimeToUtc(form.tee_time, timezone), expected_price: quote, lead_player: player.name, player_ids: [player.id], guest_id: player.guest_id || null, reservation_id: form.reservation_id || null, party_size: Number(form.party_size), cart_count: Number(form.cart_count), charge_to_room: form.charge_to_room, notes: form.notes || null }); setLatestBooking(data); toast.success('Golf rezervasyonu oluşturuldu'); setForm((current) => ({ ...current, player_id: '', reservation_id: '', tee_time: '', cart_count: 0, charge_to_room: false, notes: '' })); } catch (error) { toast.error(displayErrorMessage(detail(error))); } };
  return <div className="space-y-5" data-testid="golf-workspace"><div className="grid gap-5 lg:grid-cols-2"><Panel title="Sahalar ve Oyuncular" action={<Button size="sm" variant="outline" onClick={load}><RefreshCw className="mr-1.5 h-4 w-4" />Yenile</Button>}><GolfCatalogForms courses={courses} players={players} refresh={load} /></Panel><Panel title="Otel Misafiri ve Konaklama"><Label>Misafir ara</Label><Input value={guestQuery} onChange={(event) => setGuestQuery(event.target.value)} placeholder="Ad, telefon veya e-posta yazın" />{guests.length > 0 && <div className="mt-2 divide-y rounded-md border">{guests.map((guest) => <button type="button" className="block w-full px-3 py-2 text-left text-sm hover:bg-muted" key={guest.id} onClick={() => pickGuest(guest)}>{guest.name}</button>)}</div>}<p className="mt-3 text-xs text-muted-foreground">Seçilen misafirin açık rezervasyonları aşağıdaki formda görünür.</p></Panel></div><Panel title="Yeni Golf Rezervasyonu"><form onSubmit={create} className="grid gap-3 md:grid-cols-3"><div><Label>Saha</Label><select required className="h-9 w-full rounded-md border bg-background px-3 text-sm" value={form.course_id} onChange={(event) => setForm({ ...form, course_id: event.target.value })}>{courses.map((course) => <option key={course.id} value={course.id}>{course.name}</option>)}</select></div><div><Label>Oyuncu</Label><select required className="h-9 w-full rounded-md border bg-background px-3 text-sm" value={form.player_id} onChange={(event) => setForm({ ...form, player_id: event.target.value })}><option value="">Oyuncu seçin</option>{players.map((player) => <option key={player.id} value={player.id}>{player.name}</option>)}</select></div><div><Label>Otel rezervasyonu</Label><select className="h-9 w-full rounded-md border bg-background px-3 text-sm" value={form.reservation_id} onChange={(event) => setForm({ ...form, reservation_id: event.target.value })}><option value="">Oda hesabına yansıtılmayacak</option>{reservations.map((booking) => <option key={booking.id} value={booking.id}>{booking.booking_number || booking.id} · {booking.room_number || 'Oda atanmadı'}</option>)}</select></div><div><Label>Başlangıç saati (tesis saati)</Label><Input required type="datetime-local" value={form.tee_time} onChange={(event) => setForm({ ...form, tee_time: event.target.value })} /></div><div><Label>Oyuncu sayısı</Label><Input type="number" min="1" max="8" value={form.party_size} onChange={(event) => setForm({ ...form, party_size: event.target.value })} /></div><div><Label htmlFor="golf-cart-count">Kiralık golf arabası</Label><Input id="golf-cart-count" type="number" min="0" max="4" value={form.cart_count} onChange={(event) => setForm({ ...form, cart_count: event.target.value })} /></div><label className="flex h-9 items-center gap-2 self-end text-sm"><input type="checkbox" checked={form.charge_to_room} disabled={!form.reservation_id} onChange={(event) => setForm({ ...form, charge_to_room: event.target.checked })} />Oda hesabına yansıt</label><div className="md:col-span-2"><Label>Not</Label><Textarea value={form.notes} onChange={(event) => setForm({ ...form, notes: event.target.value })} /></div>{course && lead && <p>Tahmini toplam {formatCurrency(quote, course.currency, { decimals: 2 })}{serverQuote.rule ? ` (${serverQuote.rule.name} fiyatı)` : ''}</p>}<div className="flex items-end"><Button type="submit" className="w-full"><Plus className="mr-1.5 h-4 w-4" />Rezervasyon oluştur</Button></div></form></Panel>
    <GolfIndividualBookings courses={courses} timezone={timezone} latestBooking={latestBooking} />
    <GolfTournamentPanel courses={courses} players={players} timezone={timezone} /><GolfPartyPanel courses={courses} players={players} timezone={timezone} /><GolfExtrasPanel courses={courses} timezone={timezone} /></div>;
}
const CONFIG = {
  waitlist: { title: 'Rezervasyon bekleme listesi', subtitle: 'Uygun oda bulunamadığında talebi kaydedin ve oda açıldığında güvenli biçimde rezervasyona dönüştürün.', icon: Users, component: WaitlistWorkspace },
  longStay: { title: 'Uzun konaklama dönemleri', subtitle: 'Uzun konaklamaların dönemsel folyo kapanışlarını ve yeni dönemlerini yönetin.', icon: CalendarClock, component: LongStayWorkspace },
  turndown: { title: 'Akşam oda hazırlığı', subtitle: 'Konaklayan misafirler için akşam hazırlığını Kat Hizmetlerine planlayın.', icon: Clock3, component: TurndownWorkspace },
  golf: { title: 'Golf Yönetimi', subtitle: 'Sahaları, başlangıç saatlerini, turnuva kayıtlarını ve oyuncu folyolarını yönetin.', icon: Flag, component: GolfWorkspace },
};

export default function PmsOperationWorkflows({ workspace = 'waitlist' }) {
  const config = CONFIG[workspace] || CONFIG.waitlist;
  const Workspace = config.component;
  return <div className="mx-auto max-w-6xl space-y-5 p-4 md:p-6"><PageHeader icon={config.icon} title={config.title} subtitle={config.subtitle} /><Workspace /></div>;
}
