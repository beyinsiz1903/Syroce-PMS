import { interfaceLabel } from '@/utils/interfaceLabel';
import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { PageHeader } from '@/components/ui/page-header';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import { toast } from 'sonner';

import {
  Card, CardContent, CardHeader, CardTitle, CardDescription,
} from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Badge } from '@/components/ui/badge';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { runIdle } from '@/lib/idle';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { confirmDialog } from '@/lib/dialogs';
import {
  Sparkles, Plus, Calendar, Users, DoorOpen, RefreshCw, Trash2,
  CheckCircle2, XCircle, PlayCircle, Receipt, History, Lock,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import SpaMemberships from '@/components/spa/SpaMemberships';
import { useEntitlements } from '@/context/EntitlementContext';
import { ModuleLoadError } from '@/components/shared/ModuleAvailabilityState';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { formatSpaTime, spaDateTimeInput, spaTimeZone, spaWallTimeToUtc } from '@/lib/spaTime';
import { SPA_CATEGORIES, SPA_ROOM_TYPES, spaCategoryLabel, spaRoomTypeLabel } from '@/lib/spaLabels';
import AppointmentSettlements from '@/components/spa/AppointmentSettlements';
import { SpaAvailability, SpaGuestHistory } from '@/components/spa/SpaOperationsPanels';
import SpaResidentTarget from '@/components/spa/SpaResidentTarget';
import { ActivityRequestsPanel, GiftVoucherPanel, HealthFormPanel, SpaRetailPanel } from '@/components/spa/SpaExtrasPanels';

// Revenue per currency as the server keeps it (never added across currencies).
export const revenueText = (summary, format) => {
  const byCurrency = summary?.revenue_by_currency || {};
  const codes = Object.keys(byCurrency);
  if (!codes.length) return format(summary?.revenue || 0);
  return codes.map((code) => format(byCurrency[code], code)).join(' · ');
};

export const SpaRevenueSummary = ({ summary, money }) => (
  <Stat label="Kaydedilen SPA geliri" value={revenueText(summary, money)} cls="text-indigo-600">
    <p className="text-xs text-muted-foreground">Oda hesabına ve dış misafir satışına işlenen hizmet bedeli. Tahsilat ve ikramlar ayrı izlenir.</p>
    {Object.keys(summary.complimentary_value_by_currency || {}).length > 0 && (
      <p className="text-xs text-gray-500 mt-1">İkram edilen hizmet değeri: {revenueText({ revenue_by_currency: summary.complimentary_value_by_currency }, money)}</p>
    )}
    {summary.revenue_complete === false && (
      <p role="status" className="text-xs text-amber-700 mt-1">{summary.unposted_appointments} tamamlanan randevunun satış kaydı yok. Hizmet değeri gelire eklenmedi: {revenueText({ revenue_by_currency: summary.unposted_value_by_currency }, money)}</p>
    )}
  </Stat>
);

const STATUS = {
  scheduled: { label: 'Planlandı', cls: 'bg-sky-100 text-sky-800' },
  in_progress: { label: 'Devam Ediyor', cls: 'bg-amber-100 text-amber-800' },
  completed: { label: 'Tamamlandı', cls: 'bg-emerald-100 text-emerald-800' },
  no_show: { label: 'Gelmedi', cls: 'bg-gray-100 text-gray-700' },
  cancelled: { label: 'İptal', cls: 'bg-red-100 text-red-800' },
};

// The server also checks historical financial references inside a transaction.
export const canDeleteSpaAppointment = (appointment) =>
  ['scheduled', 'cancelled', 'no_show'].includes(appointment.status) && !appointment.folio_charge_id && !appointment.external_charge_id && !appointment.finance_pending && !appointment.settlement_count;

const SpaWellness = ({ user, tenant, onLogout }) => {
  const { t } = useTranslation();
  const tenantCurrency = tenant?.currency || cachedTenantCurrency();
  const money = (amount, currency = tenantCurrency) => formatCurrency(amount, currency);
  const { getLimit, hasFeature, hasModule, loading: entLoading, isSuperAdmin } = useEntitlements();
  const canSettle = isSuperAdmin || ['super_admin', 'admin', 'supervisor', 'front_desk', 'night_auditor', 'finance'].includes(user?.role);
  const canReschedule = isSuperAdmin || ['super_admin', 'admin', 'supervisor', 'front_desk', 'night_auditor', 'spa_staff', 'staff'].includes(user?.role);

  const [services, setServices] = useState([]);
  const [therapists, setTherapists] = useState([]);
  const [rooms, setRooms] = useState([]);
  const [appointments, setAppointments] = useState([]);
  const [activeTab, setActiveTab] = useState('appointments');
  const [summary, setSummary] = useState(null);
  const [clockPending, setClockPending] = useState(true);
  // Kept across reloads: a status change must not blank every appointment time.
  const [timeZone, setTimeZone] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadedOnce, setLoadedOnce] = useState(false);
  const loadVersion = useRef(0);
  const [loadError, setLoadError] = useState(null);
  const [showBook, setShowBook] = useState(false);
  const [scheduleEdit, setScheduleEdit] = useState(null);
  const [scheduleSaving, setScheduleSaving] = useState(false);
  const [scheduleError, setScheduleError] = useState('');
  const [settlementAppointment, setSettlementAppointment] = useState(null);
  const statusLock = useRef(false);
  const [statusBusy, setStatusBusy] = useState(false);
  const [showServiceForm, setShowServiceForm] = useState(false);
  const [showTherapistForm, setShowTherapistForm] = useState(false);
  const [showRoomForm, setShowRoomForm] = useState(false);
  const [filter, setFilter] = useState({ date: '', therapist_id: '' });

  const [bookForm, setBookForm] = useState({
    service_id: '', therapist_id: '', room_id: '',
    starts_at: '',
    guest_name: '', guest_phone: '', reservation_id: '', folio_id: '', charge_to_room: false,
  });
  const [serviceForm, setServiceForm] = useState({
    name: '', category: 'massage', duration_minutes: 60, price: 0, currency: tenantCurrency, tax_percent: '',
  });
  const [therapistForm, setTherapistForm] = useState({
    name: '', specialties: [], work_start: '09:00', work_end: '21:00',
  });
  const [roomForm, setRoomForm] = useState({
    name: '', room_type: 'standard', capacity: 1,
  });

  const load = async () => {
    const version = ++loadVersion.current;
    setLoading(true);
    setLoadError(null);
    setSummary(null);
    setClockPending(true);
    try {
      // Birincil veriler (4 endpoint): randevu listesi ve katalog (hizmet,
      // terapist, oda) — sayfa render'ı için kritik. Günlük özet (KPI rozeti)
      // ikincil; idle'da yüklensin → birincil render hızlanır.
      // NOT: `t`'yi destructure etme — useTranslation()'dan gelen `t`'yi
      // shadow eder. Promise sonuçlarını ayrı isimle aç.
      const [sRes, thRes, rRes, aRes] = await Promise.allSettled([
        axios.get('/spa/services'),
        axios.get('/spa/therapists'),
        axios.get('/spa/rooms'),
        axios.get('/spa/appointments', { params: filter }),
      ]);
      if (version !== loadVersion.current) return;
      const failed = [];
      if (sRes.status === 'fulfilled') setServices(sRes.value.data.services || []);
      else { setServices([]); failed.push('Hizmetler'); }
      if (thRes.status === 'fulfilled') setTherapists(thRes.value.data.therapists || []);
      else { setTherapists([]); failed.push('Terapistler'); }
      if (rRes.status === 'fulfilled') setRooms(rRes.value.data.rooms || []);
      else { setRooms([]); failed.push('Odalar'); }
      if (aRes.status === 'fulfilled') setAppointments(aRes.value.data.appointments || []);
      else { setAppointments([]); failed.push('Randevular'); }
      if (failed.length) toast.error(`Yüklenemedi: ${failed.join(', ')}`);
      if (failed.length === 4) {
        const firstFailure = [sRes, thRes, rRes, aRes].find((result) => result.status === 'rejected');
        setLoadError(firstFailure?.reason || new Error('Spa verileri yüklenemedi'));
      }

      // Günlük özet — idle'da arka plandan yükle.
      runIdle(async () => {
        if (version !== loadVersion.current) return;
        try {
          // The server resolves both the configured hotel timezone and its day.
          const sum = filter.date
            ? await axios.get('/spa/daily-summary', { params: { date: filter.date } })
            : await axios.get('/spa/daily-summary');
          if (version === loadVersion.current) {
            setSummary(sum.data);
            setTimeZone(spaTimeZone(sum.data?.timezone));
          }
        } catch { if (version === loadVersion.current) setSummary(null); }
        finally { if (version === loadVersion.current) setClockPending(false); }
      });
    } finally {
      if (version === loadVersion.current) {
        setLoadedOnce(true);
        setLoading(false);
      }
    }
  };
  useEffect(() => {
    load();
    return () => { loadVersion.current += 1; };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- load follows the explicitly selected filter; do not reload on unrelated form edits.
  }, [filter]);

  const therapistById = useMemo(() => Object.fromEntries(therapists.map((t) => [t.id, t])), [therapists]);
  const roomById = useMemo(() => Object.fromEntries(rooms.map((r) => [r.id, r])), [rooms]);
  const bookingTaxMissing = Boolean(bookForm.service_id) && services.find(s => s.id === bookForm.service_id)?.tax_rate == null;
  const residentTargetChanged = useCallback(target => setBookForm(previous => ({ ...previous,
    reservation_id: target?.reservation_id || '', folio_id: target?.folio_id || '',
    ...(target ? { guest_name: target.guest_name } : {}),
  })), []);
  const residentTargetMissing = bookForm.charge_to_room && (!bookForm.reservation_id || !bookForm.folio_id);
  const scheduleChanged = scheduleEdit && (
    scheduleEdit.startsAt !== scheduleEdit.originalStart || scheduleEdit.therapistId !== (scheduleEdit.appointment.therapist_id || '')
  );

  const book = async (e) => {
    e.preventDefault();
    if (residentTargetMissing) { toast.error('Konaklayan misafiri ve açık hesabını seçin.'); return; }
    try {
      const startsAt = spaWallTimeToUtc(bookForm.starts_at, timeZone);
      await axios.post('/spa/appointments', { ...bookForm, starts_at: startsAt,
        reservation_id: bookForm.charge_to_room ? bookForm.reservation_id : null,
        folio_id: bookForm.charge_to_room ? bookForm.folio_id : null });
      toast.success('Randevu oluşturuldu');
      setShowBook(false);
      setBookForm({ ...bookForm, guest_name: '', guest_phone: '', reservation_id: '', folio_id: '', charge_to_room: false });
      await load();
    } catch (err) {
      toast.error(displayErrorMessage(err.response?.data?.detail || err.message || 'Oluşturulamadı'));
    }
  };

  const openScheduleEdit = (appointment) => {
    const wallTime = spaDateTimeInput(appointment.starts_at, timeZone);
    setScheduleError('');
    setScheduleEdit({ appointment, originalStart: wallTime, startsAt: wallTime, therapistId: appointment.therapist_id || '' });
  };

  const saveSchedule = async (event) => {
    event.preventDefault();
    if (!scheduleChanged || scheduleSaving) return;
    setScheduleSaving(true);
    setScheduleError('');
    try {
      const { appointment, startsAt, originalStart, therapistId } = scheduleEdit;
      const patch = {};
      if (startsAt !== originalStart) patch.starts_at = spaWallTimeToUtc(startsAt, timeZone);
      if (therapistId !== (appointment.therapist_id || '')) patch.therapist_id = therapistId;
      await axios.patch(`/spa/appointments/${encodeURIComponent(appointment.id)}/schedule`, patch);
      setScheduleEdit(null);
      toast.success('Randevu yeniden planlandı.');
      const nextFilter = {
        date: filter.date ? startsAt.slice(0, 10) : '',
        therapist_id: filter.therapist_id ? therapistId : '',
      };
      if (nextFilter.date !== filter.date || nextFilter.therapist_id !== filter.therapist_id) setFilter(nextFilter);
      else await load();
    } catch (error) {
      const detail = error.response?.data?.detail;
      setScheduleError(typeof detail === 'string' ? detail : error.response ? 'Randevu yeniden planlanamadı.' : error.message);
    } finally {
      setScheduleSaving(false);
    }
  };

  const updateStatus = async (id, status) => {
    if (statusLock.current) return;
    statusLock.current = true;
    setStatusBusy(true);
    try {
      if (status === 'completed' && !await confirmDialog({
        title: 'SPA hizmetini tamamla',
        message: 'Hizmet gerçekten tamamlandı mı? Bu işlem oda hesabına ücret veya dış misafir satış kaydı oluşturur. Para tahsil etmez.',
        confirmText: 'Hizmeti tamamla',
      })) return;
      await axios.post(`/spa/appointments/${id}/status`, { status });
      toast.success('Durum güncellendi');
      await load();
    } catch (e) { toast.error(displayErrorMessage(e.response?.data?.detail || 'Hata')); }
    finally { statusLock.current = false; setStatusBusy(false); }
  };

  const remove = async (id) => {
    if (!await confirmDialog({ message: 'Randevu silinsin mi?', variant: 'danger' })) return;
    try { await axios.delete(`/spa/appointments/${id}`); await load(); }
    catch (e) { toast.error('Silinemedi'); }
  };

  const addService = async (e) => {
    e.preventDefault();
    try {
      const { tax_percent, ...values } = serviceForm;
      await axios.post('/spa/services', { ...values, tax_rate: Number(tax_percent) / 100 });
      setShowServiceForm(false); await load();
    }
    catch (err) { toast.error(displayErrorMessage(err.response?.data?.detail || 'Eklenemedi')); }
  };
  const addTherapist = async (e) => {
    e.preventDefault();
    try { await axios.post('/spa/therapists', therapistForm); setShowTherapistForm(false); await load(); }
    catch (err) { toast.error(displayErrorMessage(err.response?.data?.detail || 'Eklenemedi')); }
  };
  const addRoom = async (e) => {
    e.preventDefault();
    try { await axios.post('/spa/rooms', roomForm); setShowRoomForm(false); await load(); }
    catch (err) { toast.error(displayErrorMessage(err.response?.data?.detail || 'Eklenemedi')); }
  };

  if (loading && !loadedOnce) {
    return (
      <>
        <div className="p-8 text-center text-gray-500">
          <RefreshCw className="w-6 h-6 animate-spin inline" /> {t('cm.pages_SpaWellness.yukleniyor')}
        </div>
      </>
    );
  }

  if (loadError) {
    return <ModuleLoadError moduleName="Spa & Wellness" error={loadError} onRetry={load} />;
  }

  const maxTherapists = getLimit('spa', 'therapists');
  const maxRooms = getLimit('spa', 'rooms');

  // Fail-closed sentinel — must have all three conditions:
  //  1. hasModule: spa module is explicitly enabled (loading/error/disabled → false)
  //  2. getLimit > 0: a real positive limit was returned (0 means loading/invalid/
  //     module-not-configured — registry has no unlimited sentinel for spa)
  //  3. usage < limit: actual headroom remains
  // SuperAdmin bypasses quota limits but not feature availability.
  const spaModuleEnabled = isSuperAdmin || hasModule('spa');
  const canAddTherapist =
    !entLoading &&
    spaModuleEnabled &&
    (isSuperAdmin || (maxTherapists > 0 && therapists.length < maxTherapists));
  const canAddRoom =
    !entLoading &&
    spaModuleEnabled &&
    (isSuperAdmin || (maxRooms > 0 && rooms.length < maxRooms));

  const hasCrossDepartmentPackages = hasFeature('spa', 'cross_department_packages');
  const hasAdvancedAvailability = hasFeature('spa', 'advanced_availability');
  const hasGuestHistory = hasFeature('spa', 'guest_history');

  return (
    <>
    <div className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
      <PageHeader
        icon={Sparkles}
        title={interfaceLabel("dashboard.spaWellness", "Spa & Wellness")}
        subtitle={t('cm.pages_SpaWellness.hizmet_katalogu_terapist_oda_yonetimi_ca')}
        className="mb-0"
        actions={<>
          <Button variant="outline" onClick={load}>
            <RefreshCw className="w-4 h-4 mr-1" /> {t('cm.pages_SpaWellness.yenile')}
          </Button>
          <Button disabled={!timeZone} onClick={() => {
            setBookForm({ ...bookForm, starts_at: spaDateTimeInput(new Date(), timeZone) });
            setShowBook(true);
          }}>
            <Plus className="w-4 h-4 mr-1" /> Randevu
          </Button>
        </>}
      />

      {!timeZone && <p role="status" className="text-sm text-amber-700">
        {clockPending ? 'Tesis saat dilimi doğrulanıyor…' : 'Tesis saat dilimi doğrulanamadı. Randevu oluşturmadan önce Yenile düğmesine basın.'}
      </p>}

      {summary && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4" data-testid="spa-summary-grid">
          <Stat label={filter.date ? 'Seçilen gün toplamı' : 'Bugünkü randevular'} value={summary.total} />
          <Stat label="Tamamlanan" value={summary.by_status?.completed || 0} cls="text-emerald-600" />
          <Stat label="Planlanan" value={summary.by_status?.scheduled || 0} cls="text-sky-600" />
          <SpaRevenueSummary summary={summary} money={money} />
        </div>
      )}

      <Tabs value={activeTab} onValueChange={setActiveTab}>
        <TabsList className="h-auto flex-wrap justify-start">
          <TabsTrigger value="appointments">Randevular</TabsTrigger>
          <TabsTrigger value="memberships">{t('spaMemberships.tab')}</TabsTrigger>
          <TabsTrigger value="services">Hizmetler ({services.length})</TabsTrigger>
          <TabsTrigger value="therapists">Terapistler ({therapists.length})</TabsTrigger>
          <TabsTrigger value="rooms">Odalar ({rooms.length})</TabsTrigger>
          {hasGuestHistory && <TabsTrigger value="guest_history" data-testid="tab-guest-history">Misafir Geçmişi</TabsTrigger>}
          {hasAdvancedAvailability && <TabsTrigger value="availability" data-testid="tab-availability">Gelişmiş Müsaitlik</TabsTrigger>}
          {hasCrossDepartmentPackages && <TabsTrigger value="packages" data-testid="tab-packages">Çapraz Paketler</TabsTrigger>}
          <TabsTrigger value="gift_vouchers" data-testid="tab-gift-vouchers">Hediye Çeki</TabsTrigger>
          <TabsTrigger value="retail" data-testid="tab-retail">Mağaza</TabsTrigger>
          <TabsTrigger value="health_forms" data-testid="tab-health-forms">Sağlık Formu</TabsTrigger>
          <TabsTrigger value="online_requests" data-testid="tab-online-requests">Online Talepler</TabsTrigger>
        </TabsList>

        <TabsContent value="appointments" className="space-y-3" aria-busy={loading}>
          <div className="flex flex-wrap items-end gap-x-3 gap-y-2">
            <div className="w-full space-y-1.5 sm:w-44">
              <Label htmlFor="spa-appointment-date">Randevu tarihi</Label>
              <Input id="spa-appointment-date" type="date" value={filter.date}
                     onChange={(e) => setFilter({ ...filter, date: e.target.value })} />
            </div>
            <div className="w-full space-y-1.5 sm:w-48">
              <Label htmlFor="spa-appointment-therapist">Terapist</Label>
              <select id="spa-appointment-therapist" className="h-9 w-full rounded-md border bg-background px-2 text-sm"
                      value={filter.therapist_id}
                      onChange={(e) => setFilter({ ...filter, therapist_id: e.target.value })}>
                <option value="">{t('cm.pages_SpaWellness.tum_terapistler')}</option>
                {therapists.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
            </div>
            {!filter.date && <p className="pb-1 text-xs text-muted-foreground">Özet bugünü gösterir. Listeyi bir güne daraltmak için tarih seçin.</p>}
            {filter.therapist_id && <p className="pb-1 text-xs text-muted-foreground">Özet tüm terapistleri kapsar.</p>}
          </div>
          <Card>
            <CardContent className="min-w-0 overflow-x-auto p-0">
              <table className="w-full min-w-[720px] text-sm">
                <thead className="bg-slate-50 border-b text-left">
                  <tr>
                    <th className="p-2">{t('cm.pages_SpaWellness.saat')}</th><th className="p-2">{t('cm.pages_SpaWellness.misafir')}</th>
                    <th className="p-2">Hizmet</th><th className="p-2">Terapist</th>
                    <th className="p-2">{t('cm.pages_SpaWellness.oda')}</th><th className="p-2">{t('cm.pages_SpaWellness.tutar')}</th>
                    <th className="p-2">{t('cm.pages_SpaWellness.durum')}</th><th className="p-2 text-right">{t('cm.pages_SpaWellness.islem')}</th>
                  </tr>
                </thead>
                <tbody>
                  {appointments.length === 0 && (
                    <tr><td colSpan={8} className="p-6 text-center text-gray-500">
                      Randevu yok.</td></tr>
                  )}
                  {appointments.map((a) => {
                    const st = STATUS[a.status] || STATUS.scheduled;
                    return (
                      <tr key={a.id} className="border-b hover:bg-slate-50">
                        <td className="p-2 font-mono text-xs">{formatSpaTime(a.starts_at, timeZone)}</td>
                        <td className="p-2">
                          <div>{a.guest_name}</div>
                          {a.guest_phone && <div className="text-xs text-gray-500">{a.guest_phone}</div>}
                        </td>
                        <td className="p-2">{a.service_name}</td>
                        <td className="p-2">{therapistById[a.therapist_id]?.name || '—'}</td>
                        <td className="p-2">{roomById[a.room_id]?.name || '—'}</td>
                        <td className="p-2">
                          {money(a.price, a.currency)}
                          {a.charge_to_room && <div className="mt-1"><Badge variant="outline">Oda hesabı</Badge></div>}
                        </td>
                        <td className="p-2"><Badge className={`${st.cls} border-0`}>{st.label}</Badge></td>
                        <td className="p-2 text-right">
                          <div className="flex flex-wrap justify-end gap-1">
                            {canSettle && a.status === 'completed' && a.external_charge_id && !a.charge_to_room && <Button size="sm" variant="outline" onClick={() => setSettlementAppointment(a)}>Ödeme / makbuz</Button>}
                            {canReschedule && a.status === 'scheduled' && (
                              <Button size="sm" variant="outline" disabled={!timeZone || statusBusy}
                                      aria-label={`${a.guest_name} — Randevuyu yeniden planla`} onClick={() => openScheduleEdit(a)}>
                                <Calendar className="mr-1 h-4 w-4" />Yeniden planla
                              </Button>
                            )}
                            {a.status === 'scheduled' && (
                              <Button size="sm" variant="ghost" title={t('cm.pages_SpaWellness.baslat')} aria-label={`${a.guest_name} — Hizmeti başlat`} disabled={statusBusy}
                                      onClick={() => updateStatus(a.id, 'in_progress')}>
                                <PlayCircle className="w-4 h-4 mr-1" />Başlat
                              </Button>
                            )}
                            {a.status === 'scheduled' && (
                              <Button size="sm" variant="ghost" title="Gelmedi" aria-label={`${a.guest_name} — Gelmedi olarak işaretle`} disabled={statusBusy}
                                      onClick={() => updateStatus(a.id, 'no_show')}>
                                <XCircle className="w-4 h-4 text-gray-500 mr-1" />Gelmedi
                              </Button>
                            )}
                            {(a.status === 'scheduled' || a.status === 'in_progress') && (
                              <Button size="sm" variant="ghost" title="Tamamla" aria-label={`${a.guest_name} — Hizmeti tamamla`} disabled={statusBusy}
                                      onClick={() => updateStatus(a.id, 'completed')}>
                                <CheckCircle2 className="w-4 h-4 text-emerald-600 mr-1" />Tamamla
                              </Button>
                            )}
                            {(a.status === 'scheduled' || a.status === 'in_progress') && (
                              <Button size="sm" variant="ghost" title={t('cm.pages_SpaWellness.iptal')} aria-label={`${a.guest_name} — Randevuyu iptal et`} disabled={statusBusy}
                                      onClick={() => updateStatus(a.id, 'cancelled')}>
                                <XCircle className="w-4 h-4 text-red-500 mr-1" />İptal
                              </Button>
                            )}
                            {canDeleteSpaAppointment(a) && <Button size="sm" variant="ghost" title="Randevuyu sil" onClick={() => remove(a.id)}>
                              <Trash2 className="w-4 h-4" />
                            </Button>}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </CardContent>
          </Card>
          {settlementAppointment && <div className="space-y-2">
            <Button variant="ghost" onClick={() => setSettlementAppointment(null)}>Ödeme alanını kapat</Button>
            <AppointmentSettlements key={settlementAppointment.id} appointmentId={settlementAppointment.id} onRecorded={load} />
          </div>}
        </TabsContent>

        <TabsContent value="services" className="space-y-3">
          <Button size="sm" onClick={() => setShowServiceForm(true)}>
            <Plus className="w-4 h-4 mr-1" /> {t('cm.pages_SpaWellness.hizmet_ekle')}
          </Button>
          {services.length === 0 && (
            <p className="text-sm text-gray-500" data-testid="spa-services-empty">
              Henüz spa hizmeti yok. Otelinizin hizmetlerini “Hizmet ekle” ile tanımlayın.
            </p>
          )}
          <div className="grid md:grid-cols-3 gap-3">
            {services.map((s) => (
              <Card key={s.id}>
                <CardHeader className="pb-2">
                  <CardTitle className="text-base">{s.name}</CardTitle>
                  <CardDescription>
                    <Badge variant="outline" className="text-xs">{spaCategoryLabel(s.category)}</Badge>
                    <span className="ml-2">{s.duration_minutes} dk</span>
                  </CardDescription>
                </CardHeader>
                <CardContent>
                  <div className="text-2xl font-bold text-indigo-600">
                    {money(s.price, s.currency)}
                  </div>
                  {s.commission_rate > 0 && (
                    <div className="text-xs text-gray-500">
                      Komisyon: %{(s.commission_rate * 100).toFixed(0)}
                    </div>
                  )}
                </CardContent>
              </Card>
            ))}
          </div>
        </TabsContent>

        <TabsContent value="therapists" className="space-y-3">
          <div className="flex items-center gap-2">
            <Button size="sm" onClick={() => setShowTherapistForm(true)} disabled={!canAddTherapist}>
              <Plus className="w-4 h-4 mr-1" /> {t('cm.pages_SpaWellness.terapist_ekle')}
            </Button>
            {!canAddTherapist && <Badge variant="secondary" className="text-xs"><Lock className="w-3 h-3 mr-1"/>Kota Dolu</Badge>}
          </div>
          <div className="grid md:grid-cols-2 gap-3">
            {therapists.length === 0 && (
              <p className="text-sm text-gray-500 col-span-full">{t('cm.pages_SpaWellness.henuz_terapist_yok')}</p>
            )}
            {therapists.map((th) => (
              <Card key={th.id}>
                <CardContent className="p-4 flex items-center justify-between gap-3">
                  <div>
                    <div className="font-semibold flex items-center gap-2">
                      <span className="w-3 h-3 rounded-full" style={{ backgroundColor: th.color }} />
                      {th.name}
                    </div>
                    <div className="text-xs text-gray-500">
                      {th.work_start}–{th.work_end} {t('cm.pages_SpaWellness.uzmanlik')} {(th.specialties || []).map(spaCategoryLabel).join(', ') || '—'}
                    </div>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        </TabsContent>

        <TabsContent value="rooms" className="space-y-3">
          <div className="flex items-center gap-2">
            <Button size="sm" onClick={() => setShowRoomForm(true)} disabled={!canAddRoom}>
              <Plus className="w-4 h-4 mr-1" /> {t('cm.pages_SpaWellness.oda_ekle')}
            </Button>
            {!canAddRoom && <Badge variant="secondary" className="text-xs"><Lock className="w-3 h-3 mr-1"/>Kota Dolu</Badge>}
          </div>
          <div className="grid md:grid-cols-3 gap-3">
            {rooms.length === 0 && (
              <p className="text-sm text-gray-500 col-span-full">{t('cm.pages_SpaWellness.henuz_tedavi_odasi_yok')}</p>
            )}
            {rooms.map((r) => (
              <Card key={r.id}>
                <CardContent className="p-4">
                  <div className="font-semibold flex items-center gap-2">
                    <DoorOpen className="w-4 h-4 text-indigo-600" /> {r.name}
                  </div>
                  <div className="text-xs text-gray-500 mt-1">
                    Tip: {spaRoomTypeLabel(r.room_type)} • Kapasite: {r.capacity}
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        </TabsContent>
        {hasGuestHistory && <TabsContent value="guest_history">
          {activeTab === 'guest_history' && <SpaGuestHistory timeZone={timeZone} statuses={STATUS} money={money} />}
        </TabsContent>}
        {hasAdvancedAvailability && <TabsContent value="availability">
          {activeTab === 'availability' && <SpaAvailability services={services} timeZone={timeZone} />}
        </TabsContent>}
        <TabsContent value="gift_vouchers">{activeTab === 'gift_vouchers' && <GiftVoucherPanel />}</TabsContent>
        <TabsContent value="retail">{activeTab === 'retail' && <SpaRetailPanel />}</TabsContent>
        <TabsContent value="health_forms">{activeTab === 'health_forms' && <HealthFormPanel />}</TabsContent>
        <TabsContent value="online_requests">{activeTab === 'online_requests' && <ActivityRequestsPanel kind="spa" />}</TabsContent>
        <TabsContent value="memberships">
          {activeTab === 'memberships' && <SpaMemberships currency={tenant?.currency || tenantCurrency} user={user} />}
        </TabsContent>
        {hasCrossDepartmentPackages && <TabsContent value="packages">
          <Card>
            <CardHeader>
              <CardTitle>SPA ve restoran paketleri</CardTitle>
              <CardDescription>Paket seçin, rezervasyon oluşturun ve yaklaşan paket rezervasyonlarını görün.</CardDescription>
            </CardHeader>
            <CardContent>
              <Button asChild><Link to="/spa-dining-packages">Paket yönetimini aç</Link></Button>
            </CardContent>
          </Card>
        </TabsContent>}
      </Tabs>

      {scheduleEdit && (
        <Dialog open onOpenChange={(open) => { if (!open && !scheduleSaving) setScheduleEdit(null); }}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Randevuyu yeniden planla</DialogTitle>
              <DialogDescription>
                {[scheduleEdit.appointment.guest_name, scheduleEdit.appointment.service_name,
                  roomById[scheduleEdit.appointment.room_id]?.name].filter(Boolean).join(' · ')}
              </DialogDescription>
            </DialogHeader>
            <form onSubmit={saveSchedule} className="space-y-4">
              <div className="space-y-1">
                <Label htmlFor="spa-reschedule-start">Başlangıç tarihi ve saati</Label>
                <Input id="spa-reschedule-start" type="datetime-local" required disabled={scheduleSaving}
                       value={scheduleEdit.startsAt} onChange={(event) => setScheduleEdit({ ...scheduleEdit, startsAt: event.target.value })} />
                <p className="text-xs text-muted-foreground">Tesis saati · {timeZone}</p>
              </div>
              <div className="space-y-1">
                <Label htmlFor="spa-reschedule-therapist">Terapist</Label>
                <select id="spa-reschedule-therapist" className="h-9 w-full rounded-md border bg-background px-2 text-sm"
                        value={scheduleEdit.therapistId} disabled={scheduleSaving}
                        onChange={(event) => setScheduleEdit({ ...scheduleEdit, therapistId: event.target.value })}>
                  {!scheduleEdit.appointment.therapist_id && <option value="" disabled>Terapist seçin</option>}
                  {scheduleEdit.appointment.therapist_id && !therapistById[scheduleEdit.appointment.therapist_id] &&
                    <option value={scheduleEdit.appointment.therapist_id}>Mevcut terapist</option>}
                  {therapists.filter((therapist) => therapist.active !== false || therapist.id === scheduleEdit.appointment.therapist_id)
                    .map((therapist) => <option key={therapist.id} value={therapist.id}>{therapist.name}</option>)}
                </select>
              </div>
              {scheduleError && <p role="alert" className="text-sm text-destructive">{scheduleError}</p>}
              <DialogFooter>
                <Button type="button" variant="outline" disabled={scheduleSaving} onClick={() => setScheduleEdit(null)}>Vazgeç</Button>
                <Button type="submit" disabled={!scheduleChanged || scheduleSaving}>{scheduleSaving ? 'Kaydediliyor…' : 'Değişiklikleri kaydet'}</Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      )}

      {/* ── Booking modal ── */}
      {showBook && (
        <Modal title={t('cm.pages_SpaWellness.yeni_randevu')} onClose={() => setShowBook(false)}>
          <form onSubmit={book} className="space-y-3">
            <Field label="Hizmet">
              <select required className="w-full border rounded px-2 py-1.5"
                      value={bookForm.service_id}
                      onChange={(e) => setBookForm({ ...bookForm, service_id: e.target.value, reservation_id: '', folio_id: '' })}>
                <option value="">{t('cm.pages_SpaWellness.secin')}</option>
                {services.map((s) => <option key={s.id} value={s.id}>
                  {s.name} ({s.duration_minutes}dk • {money(s.price, s.currency)})
                </option>)}
              </select>
            </Field>
            {bookingTaxMissing && <p role="alert" className="rounded border border-amber-300 p-2 text-sm">Bu hizmetin KDV oranı tanımlanmamış. Satışın doğru kaydedilmesi için önce Hizmetler bölümünden KDV oranı tanımlı bir hizmet seçin veya oluşturun.</p>}
            <div className="grid grid-cols-2 gap-2">
              <Field label={t('cm.pages_SpaWellness.terapist_otomatik_icin_bos')}>
                <select className="w-full border rounded px-2 py-1.5"
                        value={bookForm.therapist_id}
                        onChange={(e) => setBookForm({ ...bookForm, therapist_id: e.target.value })}>
                  <option value="">Otomatik</option>
                  {therapists.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                </select>
              </Field>
              <Field label={t('cm.pages_SpaWellness.oda_e4b47')}>
                <select className="w-full border rounded px-2 py-1.5"
                        value={bookForm.room_id}
                        onChange={(e) => setBookForm({ ...bookForm, room_id: e.target.value })}>
                  <option value="">Otomatik</option>
                  {rooms.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
                </select>
              </Field>
            </div>
            <Field label={t('cm.pages_SpaWellness.baslangic')}>
              <Input type="datetime-local" required value={bookForm.starts_at}
                     onChange={(e) => setBookForm({ ...bookForm, starts_at: e.target.value })} />
              <p className="text-xs text-muted-foreground">Tesis saati · {timeZone}</p>
            </Field>
            <div className="grid grid-cols-2 gap-2">
              <Field label={t('cm.pages_SpaWellness.misafir_adi')}>
                <Input required disabled={bookForm.charge_to_room} value={bookForm.guest_name}
                       onChange={(e) => setBookForm({ ...bookForm, guest_name: e.target.value })} />
              </Field>
              <Field label="Telefon">
                <Input value={bookForm.guest_phone}
                       onChange={(e) => setBookForm({ ...bookForm, guest_phone: e.target.value })} />
              </Field>
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={bookForm.charge_to_room}
                     onChange={(e) => setBookForm({ ...bookForm, charge_to_room: e.target.checked, reservation_id: '', folio_id: '' })} />
              {t('cm.pages_SpaWellness.oda_hesabina_yansitilsin')}
            </label>
            {bookForm.charge_to_room && <SpaResidentTarget key={bookForm.service_id} currency={services.find(service => service.id === bookForm.service_id)?.currency}
              onTargetChange={residentTargetChanged} />}
            <div className="flex justify-end gap-2 pt-2">
              <Button type="button" variant="ghost" onClick={() => setShowBook(false)}>{t('cm.pages_SpaWellness.iptal_25174')}</Button>
              <Button type="submit" disabled={bookingTaxMissing || residentTargetMissing}>{t('cm.pages_SpaWellness.randevu_olustur')}</Button>
            </div>
          </form>
        </Modal>
      )}

      {showServiceForm && (
        <Modal title={t('cm.pages_SpaWellness.yeni_hizmet')} onClose={() => setShowServiceForm(false)}>
          <form onSubmit={addService} className="space-y-3">
            <Field label="Ad"><Input required value={serviceForm.name}
              onChange={(e) => setServiceForm({ ...serviceForm, name: e.target.value })} /></Field>
            <div className="grid grid-cols-2 gap-2">
              <Field label="Kategori">
                <select className="w-full border rounded px-2 py-1.5"
                        value={serviceForm.category}
                        onChange={(e) => setServiceForm({ ...serviceForm, category: e.target.value })}>
                  {Object.entries(SPA_CATEGORIES).map(([code, label]) =>
                    <option key={code} value={code}>{label}</option>)}
                </select>
              </Field>
              <Field label={t('cm.pages_SpaWellness.sure_dk')}><Input type="number" required value={serviceForm.duration_minutes}
                onChange={(e) => setServiceForm({ ...serviceForm, duration_minutes: +e.target.value })} /></Field>
            </div>
            <Field label={`KDV dahil fiyat (${serviceForm.currency || tenantCurrency})`}><Input type="number" min="0" step="0.01" required value={serviceForm.price}
              onChange={(e) => setServiceForm({ ...serviceForm, price: +e.target.value })} /></Field>
            <Field label="KDV oranı (%)"><Input type="number" min="0" max="100" step="0.01" required value={serviceForm.tax_percent}
              onChange={(e) => setServiceForm({ ...serviceForm, tax_percent: e.target.value })} /></Field>
            <p className="text-xs text-muted-foreground">Vergi oranını tesis politikanıza göre girin. Odaya aktarımda fiyat ve vergi randevu kaydından alınır; sonradan değişen katalog fiyatı kullanılmaz.</p>
            <div className="flex justify-end gap-2"><Button type="submit">{t('cm.pages_SpaWellness.ekle')}</Button></div>
          </form>
        </Modal>
      )}

      {showTherapistForm && (
        <Modal title={t('cm.pages_SpaWellness.yeni_terapist')} onClose={() => setShowTherapistForm(false)}>
          <form onSubmit={addTherapist} className="space-y-3">
            <Field label="Ad"><Input required value={therapistForm.name}
              onChange={(e) => setTherapistForm({ ...therapistForm, name: e.target.value })} /></Field>
            <fieldset>
              <legend className="text-xs font-medium">Uzmanlık (boş bırakılırsa tüm hizmetler)</legend>
              <div className="mt-1 grid grid-cols-2 gap-1 sm:grid-cols-3">
                {Object.entries(SPA_CATEGORIES).map(([code, label]) => (
                  <label key={code} className="flex items-center gap-2 text-sm">
                    <input type="checkbox" checked={therapistForm.specialties.includes(code)}
                           onChange={(e) => setTherapistForm({
                             ...therapistForm,
                             specialties: e.target.checked
                               ? [...therapistForm.specialties, code]
                               : therapistForm.specialties.filter((value) => value !== code),
                           })} />
                    {label}
                  </label>
                ))}
              </div>
            </fieldset>
            <div className="grid grid-cols-2 gap-2">
              <Field label={t('cm.pages_SpaWellness.mesai_basi')}><Input type="time" value={therapistForm.work_start}
                onChange={(e) => setTherapistForm({ ...therapistForm, work_start: e.target.value })} /></Field>
              <Field label="Mesai Sonu"><Input type="time" value={therapistForm.work_end}
                onChange={(e) => setTherapistForm({ ...therapistForm, work_end: e.target.value })} /></Field>
            </div>
            <div className="flex justify-end gap-2"><Button type="submit">{t('cm.pages_SpaWellness.ekle_b9fc4')}</Button></div>
          </form>
        </Modal>
      )}

      {showRoomForm && (
        <Modal title={t('cm.pages_SpaWellness.yeni_oda')} onClose={() => setShowRoomForm(false)}>
          <form onSubmit={addRoom} className="space-y-3">
            <Field label="Ad"><Input required value={roomForm.name}
              onChange={(e) => setRoomForm({ ...roomForm, name: e.target.value })} /></Field>
            <div className="grid grid-cols-2 gap-2">
              <Field label="Tip">
                <select className="w-full border rounded px-2 py-1.5" value={roomForm.room_type}
                        onChange={(e) => setRoomForm({ ...roomForm, room_type: e.target.value })}>
                  {Object.entries(SPA_ROOM_TYPES).map(([code, label]) =>
                    <option key={code} value={code}>{label}</option>)}
                </select>
              </Field>
              <Field label="Kapasite"><Input type="number" min={1} value={roomForm.capacity}
                onChange={(e) => setRoomForm({ ...roomForm, capacity: +e.target.value })} /></Field>
            </div>
            <div className="flex justify-end gap-2"><Button type="submit">{t('cm.pages_SpaWellness.ekle_b9fc4')}</Button></div>
          </form>
        </Modal>
      )}
    </div>
    </>
  );
};

const Stat = ({ label, value, cls = 'text-foreground', children }) => (
  <Card className="min-w-0">
    <CardContent className="space-y-1.5 p-4">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className={`break-words text-2xl font-bold tabular-nums ${cls}`}>{value}</div>
      {children}
    </CardContent>
  </Card>
);
const Field = ({ label, children }) => (
  <div><Label className="text-xs">{label}</Label>{children}</div>
);
const Modal = ({ title, onClose, children }) => (
  <div className="fixed inset-0 bg-black/40 z-50 flex items-center justify-center p-4" onClick={onClose}>
    <Card className="w-full max-w-lg" onClick={(e) => e.stopPropagation()}>
      <CardHeader><CardTitle>{title}</CardTitle></CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  </div>
);

export default SpaWellness;
