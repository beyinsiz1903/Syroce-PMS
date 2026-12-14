import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect } from 'react';
import { confirmDialog } from '@/lib/dialogs';
import { useTranslation } from 'react-i18next';
import { formatCancellationPolicy } from '@/lib/cancellationPolicy';
import axios from 'axios';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Pencil, Check, Globe, Phone, Star, Building2, Users, X, Mail, CreditCard, Loader2, ScanLine, Crown, AlertTriangle, ShieldAlert, Cake, Repeat, BedDouble, CalendarDays, UserCircle2, CalendarClock, Clock, Moon, Wallet, StickyNote, Tag, CheckCircle2, Activity , UserPlus, LogOut} from 'lucide-react';
import { fmtDate, fmtDateTime, fmtTL, fmtCurrency, Avatar, EmptyState, translateValue, translateView, SectionHeader, StatCard, InfoLine, reservationNights } from './helpers';
import QuickIdScanDialog from '@/components/QuickIdScanDialog';
import { useOptionalEntitlements } from '@/context/EntitlementContext';
import api from '@/api/axios';
import ExelyDemographicsNotice from '@/components/ExelyDemographicsNotice';
import { exelyDemographicsUnverified } from '@/utils/exelyDemographics';
import ReservationOccupancyEditor from './ReservationOccupancyEditor';
import ReservationAccountOverview from './ReservationAccountOverview';
import ExelyCancellationStatus from './ExelyCancellationStatus';
import { exelyReservationDetails } from '@/utils/exelyReservation';
import { reservationPaymentSummary } from './paymentSummary';
import { latestCollectionPayment, paymentMethod } from '@/lib/folioPayments';
import { HOTEL_EVENT_TIME_ZONE_LABEL } from '@/lib/hotelEventTime';
const ALERT_LEVEL_BG = {
  danger: 'bg-red-50 border-red-300 text-red-800',
  warning: 'bg-amber-50 border-amber-300 text-amber-800',
  gold: 'bg-yellow-50 border-yellow-300 text-yellow-900',
  info: 'bg-blue-50 border-blue-300 text-blue-800'
};
const ALERT_ICON = {
  vip: Crown,
  repeat: Repeat,
  blacklist: ShieldAlert,
  allergy: AlertTriangle,
  note: AlertTriangle,
  special_date: Cake
};
const PAYMENT_METHOD_LABELS = {
  cash: 'Nakit',
  card: 'Kredi Kartı',
  credit_card: 'Kredi Kartı',
  debit_card: 'Banka Kartı',
  bank_transfer: 'Havale/EFT',
  transfer: 'Havale/EFT',
  online: 'Online Ödeme',
  pos: 'POS',
  cari: 'Cari Hesap',
  virtual_card: 'Sanal Kart',
  vcc: 'Sanal Kart'
};
const ACTIVITY_LABELS = {
  reservation_created: 'Rezervasyon oluşturuldu',
  payment_recorded: 'Ödeme kaydedildi',
  transferred_to_cari: 'Cariye aktarıldı',
  agency_payment_recorded: 'Acente ödemesi',
  charge_split: 'Masraf bölündü',
  note_added: 'Not eklendi',
  room_changed: 'Oda değiştirildi',
  early_checkin: 'Erken giriş',
  late_checkout: 'Geç çıkış',
  marked_noshow: 'No-show işaretlendi',
  vip_status_changed: 'VIP durumu güncellendi',
  deposit_recorded: 'Depozito alındı',
  deposit_refunded: 'Depozito iade edildi',
  extra_charge_added: 'Ekstra ücret eklendi',
  extra_charge_voided: 'Ekstra ücret iptal edildi',
  daily_rates_updated: 'Fiyat güncellendi',
  guest_updated: 'Misafir güncellendi',
  communication_logged: 'İletişim kaydedildi',
  group_checkin: 'Grup giriş',
  group_checkout: 'Grup çıkış',
  stay_dates_updated: 'Konaklama tarihleri güncellendi',
  complimentary_total_reconciled: 'Comp konaklama tutarı düzeltildi',
  concession_applied: 'İkram / indirim uygulandı',
  concession_rejected: 'Bekleyen ikram / indirim iptal edildi',
  reservation_modified: 'Rezervasyon güncellendi',
  checked_in: 'Giriş yapıldı',
  checked_out: 'Çıkış yapıldı',
  confirmed: 'Onaylandı'
};
const activityLabel = a => ACTIVITY_LABELS[a] || (a ? String(a).replace(/_/g, ' ') : 'İşlem');
const changeLabel = field => ({
  check_in: 'Giriş', check_out: 'Çıkış', total_amount: 'Toplam tutar', room_number: 'Oda',
  status: 'Durum', adults: 'Yetişkin', children: 'Çocuk', guests_count: 'Konuk sayısı',
  rate_plan: 'Tarife planı', special_requests: 'Özel istekler',
}[field] || field.replace(/_/g, ' '));
const compactChangeSummary = details => {
  if (Number.isSafeInteger(details?.amount_minor) && details?.reason) {
    return `${fmtCurrency(details.amount_minor / 100, details.currency || 'TRY')} · ${details.reason}`;
  }
  const changes = details?.changes || {};
  const entries = Object.entries(changes).filter(([field]) => field !== 'room_id');
  if (!entries.length) return details?.source || '';
  const [field, value] = entries[0];
  const from = field.includes('date') || field === 'check_in' || field === 'check_out'
    ? fmtDate(value?.from) : value?.from;
  const to = field.includes('date') || field === 'check_in' || field === 'check_out'
    ? fmtDate(value?.to) : value?.to;
  if (field === 'special_requests') return 'Özel istekler güncellendi';
  return `${changeLabel(field)}: ${from ?? '-'} → ${to ?? '-'}`;
};
export function GeneralInfoTab({
  booking,
  guest,
  room,
  company,
  onGuestUpdate,
  notes,
  history,
  summary,
  payments,
  deposits,
  onSwitchTab,
  onStayEdit,
  canEditStay = false,
  readOnly = false,
}) {
  const currency = booking?.currency || "TL";
  const {
    t
  } = useTranslation();
  const [editing, setEditing] = useState(false);
  const [guestForm, setGuestForm] = useState({});
  const [highlights, setHighlights] = useState(null);
  const [enablingLongStay, setEnablingLongStay] = useState(false);
  useEffect(() => {
    if (guest) setGuestForm({
      ...guest
    });
  }, [guest]);
  useEffect(() => {
    const gid = guest?.id || booking?.guest_id;
    if (!gid) return;
    api.get(`/pms/guests/${gid}/highlights`).then(r => setHighlights(r.data)).catch(() => setHighlights(null));
  }, [guest?.id, booking?.guest_id]);
  const handleSave = async () => {
    try {
      await axios.put(`/pms/reservations/${booking.id}/update-guest`, guestForm);
      toast.success('Misafir bilgileri güncellendi');
      setEditing(false);
      onGuestUpdate?.();
    } catch (e) {
      toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message)));
    }
  };
  const enableLongStay = async () => {
    if (!booking?.id || !window.confirm('Bu rezervasyon için aylık dönemsel faturalama etkinleştirilsin mi?')) return;
    setEnablingLongStay(true);
    try {
      await api.post('/long-stay/configure', { booking_id: booking.id, billing_cycle: 'monthly', start_date: String(booking.check_in || '').slice(0, 10), notes: 'Rezervasyon detayından etkinleştirildi.' });
      toast.success('Aylık dönemsel faturalama etkinleştirildi');
    } catch (error) {
      toast.error(displayErrorMessage(error?.response?.data?.detail || 'Dönemsel faturalama etkinleştirilemedi'));
    } finally { setEnablingLongStay(false); }
  };
  const nights = booking?.check_in && booking?.check_out ? Math.max(1, reservationNights(booking.check_in, booking.check_out)) : 1;
  const paymentOverview = reservationPaymentSummary(summary, booking);
  const paymentTone = ['unknown', 'reconciliation'].includes(paymentOverview.kind) ? 'text-amber-700'
    : paymentOverview.kind === 'due' ? 'text-rose-600' : 'text-emerald-600';
  const paymentStatus = ['unknown', 'reconciliation'].includes(paymentOverview.kind) ? paymentOverview.label
    : paymentOverview.kind === 'due' ? 'Ödeme bekleniyor'
    : paymentOverview.kind === 'credit' ? 'Misafir alacağı var' : 'Kalan ödeme yok';
  const lastPayment = latestCollectionPayment(payments);
  const exelySource = exelyReservationDetails(booking);
  const depositAmt = summary?.total_deposits || 0;
  const hasDeposit = depositAmt > 0 || deposits && deposits.length > 0;
  const roomImg = room?.images && room.images.length > 0 ? room.images[0] : null;
  const totalGuests = booking?.guests_count || (booking?.adults || 0) + (booking?.children || 0) || 1;
  const flow = [{
    key: 'created',
    label: 'Rezervasyon Oluşturuldu',
    ts: booking?.created_at,
    done: !!booking?.created_at
  }, {
    key: 'checkin',
    label: booking?.checked_in_at ? 'Giriş Yapıldı' : 'Planlanan Giriş',
    ts: booking?.checked_in_at || booking?.check_in,
    done: !!booking?.checked_in_at
  }, {
    key: 'checkout',
    label: booking?.checked_out_at ? 'Çıkış Yapıldı' : 'Planlanan Çıkış',
    ts: booking?.checked_out_at || booking?.check_out,
    done: !!booking?.checked_out_at
  }].filter(s => s.ts);
  const recentNotes = (notes || []).slice(0, 2);
  const recentHistory = (history || []).slice(0, 3);
  return <div className="grid grid-cols-1 lg:grid-cols-3 gap-6" data-testid="general-info-tab">
      {booking?.status === 'cancelled' && exelySource && <div className="lg:col-span-3"><ExelyCancellationStatus booking={booking} /></div>}
      {exelySource && <div className="min-w-0 lg:col-span-3"><ReservationAccountOverview booking={booking} summary={summary} onSwitchTab={onSwitchTab} /></div>}
      <div className="lg:col-span-2 space-y-5">
        {highlights?.has_alerts && <div className="space-y-1.5" data-testid="guest-highlights-banner">
            {highlights.alerts.map((a, i) => {
          const Icon = ALERT_ICON[a.type] || AlertTriangle;
          return <div key={a.id || i} className={`flex items-start gap-2 px-3 py-2 rounded-lg border text-sm ${ALERT_LEVEL_BG[a.level] || ALERT_LEVEL_BG.info}`}>
                  <Icon className="w-4 h-4 mt-0.5 shrink-0" />
                  <span className="font-medium">{a.message}</span>
                </div>;
        })}
          </div>}
        {guest?.total_stays > 1 && <div className="flex items-center gap-2 px-3 py-2 rounded-lg border bg-sky-50 border-sky-200 text-sky-800 text-sm">
            <Repeat className="w-4 h-4 shrink-0" />
            <span className="font-medium">Tekrar misafir — {guest.total_stays}. ziyareti</span>
          </div>}

        {/* Bölüm 1: Konaklama Bilgileri */}
        <section className="space-y-3">
          <div className="flex items-center justify-between gap-3">
            <SectionHeader icon={CalendarDays} title="Konaklama Bilgileri" />
            {canEditStay && <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={onStayEdit}
              className="h-8 shrink-0 text-xs"
              data-testid="edit-stay-dates"
            >
              <Pencil className="w-3.5 h-3.5 mr-1.5" /> Tarihleri Düzenle
            </Button>}
            {!readOnly && booking?.id && !['checked_out', 'cancelled', 'no_show'].includes(booking?.status) && <Button
              type="button" size="sm" variant="outline" onClick={enableLongStay} disabled={enablingLongStay}
              className="h-8 shrink-0 text-xs" data-testid="enable-long-stay"
            >
              <Repeat className="w-3.5 h-3.5 mr-1.5" /> {enablingLongStay ? 'Etkinleştiriliyor...' : 'Dönemsel Faturalama'}
            </Button>}
          </div>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <StatCard icon={CalendarDays} label="Giriş Tarihi" value={fmtDate(booking?.check_in)} sub={booking?.check_in_time || booking?.checkin_time || '14:00'} tone="emerald" />
            <StatCard icon={CalendarClock} label="Çıkış Tarihi" value={fmtDate(booking?.check_out)} sub={booking?.check_out_time || booking?.checkout_time || '12:00'} tone="amber" />
            <StatCard icon={Moon} label="Konaklama Süresi" value={`${nights} gece`} tone="indigo" />
            {booking?.created_at && <StatCard icon={Clock} label="Rezervasyon Tarihi" value={fmtDateTime(booking.created_at)} sub={HOTEL_EVENT_TIME_ZONE_LABEL} tone="slate" />}
          </div>
          {(booking?.checked_in_at || booking?.checked_out_at) && <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
              {booking?.checked_in_at && <StatCard icon={CheckCircle2} label="Gerçekleşen Giriş" value={fmtDateTime(booking.checked_in_at)} sub={HOTEL_EVENT_TIME_ZONE_LABEL} tone="emerald" />}
              {booking?.checked_out_at && <StatCard icon={CheckCircle2} label="Gerçekleşen Çıkış" value={fmtDateTime(booking.checked_out_at)} sub={HOTEL_EVENT_TIME_ZONE_LABEL} tone="slate" />}
            </div>}
        </section>

        {/* Bölüm 2: Konuk Bilgileri */}
        <section className="space-y-3">
          <SectionHeader icon={UserCircle2} title="Konuk Bilgileri" />
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <StatCard icon={Users} label="Yetişkin" value={exelyDemographicsUnverified(booking) ? 'Doğrulanmadı' : booking?.adults ?? booking?.guests_count ?? 1} tone="sky" />
            <StatCard icon={Users} label="Çocuk" value={exelyDemographicsUnverified(booking) ? 'Doğrulanmadı' : booking?.children ?? 0} tone="sky" />
            <StatCard icon={UserCircle2} label="Toplam Konuk" value={totalGuests} tone="indigo" />
            <StatCard icon={Tag} label="Tarife Planı" value={translateValue(booking?.rate_plan) || 'Standart'} tone="amber" />
          </div>
          <ExelyDemographicsNotice booking={booking} />
          {!readOnly && canEditStay && <ReservationOccupancyEditor key={booking.id} booking={booking} onSaved={onGuestUpdate} />}
        </section>

        {/* Bölüm 3: Oda & Tarife Bilgileri */}
        <section className="space-y-3">
          <SectionHeader icon={BedDouble} title="Oda & Tarife Bilgileri" />
          <div className={`grid gap-4 ${roomImg ? 'lg:grid-cols-2' : 'grid-cols-1'}`}>
            <div className="border border-slate-200 rounded-xl bg-white px-4 py-2 shadow-sm">
              <InfoLine label="Oda Tipi" value={room?.room_type || booking?.room_type || '-'} />
              <InfoLine label="Oda No" value={booking?.room_number || room?.room_number || '-'} />
              {Number.isFinite(room?.floor) && <InfoLine label="Kat" value={`${room.floor}. Kat`} />}
              {translateView(room?.view) && <InfoLine label="Manzara" value={translateView(room.view)} />}
              {room?.bed_type && <InfoLine label="Yatak Tipi" value={room.bed_type} />}
              <InfoLine label="Konaklama Türü" value={translateValue(booking?.rate_plan) || 'Standart'} />
              <InfoLine label={t('common.cancellationPolicy')} value={formatCancellationPolicy(booking?.cancellation_policy)} />
            </div>
            {roomImg && <div className="border border-slate-200 rounded-xl bg-white overflow-hidden shadow-sm min-h-[10rem]">
                <img src={roomImg} alt={room?.room_type || 'Oda'} className="w-full h-full max-h-52 object-cover" onError={e => {
              e.currentTarget.parentElement.style.display = 'none';
            }} />
              </div>}
          </div>
        </section>

        {booking?.special_requests && <section className="space-y-2">
            <SectionHeader icon={StickyNote} title="Özel İstekler" />
            <div className="border border-amber-200 bg-amber-50 rounded-xl px-4 py-3 text-sm text-amber-900">{booking.special_requests}</div>
          </section>}

        {exelySource && <details className="rounded-xl border border-slate-200 p-4" data-testid="exely-source-details">
          <summary className="cursor-pointer text-sm font-semibold text-slate-700">Rezervasyon kaynak bilgileri ve hizmet ayrıntıları</summary>
          <div className="mt-4 space-y-3">
          <SectionHeader icon={Globe} title="Exely kaynak bilgileri" />
          <div className="border border-slate-200 rounded-xl bg-white px-4 py-2 shadow-sm">
            <InfoLine label="Entegrasyon" value="Exely" />
            {exelySource.channel && <InfoLine label="Rezervasyon kanalı" value={exelySource.channel} />}
            {exelySource.reservationId && <InfoLine label="Exely rezervasyon no" value={exelySource.reservationId} />}
            {exelySource.channelReservationIds.length > 0 && <InfoLine label="Kanal rezervasyon no" value={exelySource.channelReservationIds.join(' · ')} />}
            <InfoLine label="Exely ödeme yöntemi" value={exelySource.paymentMethod || 'Belirtilmemiş'} />
          </div>
          <p className="text-xs text-slate-500">Sağlayıcının ödeme/garanti talimatıdır; PMS tahsilat kaydı değildir.</p>
          {Array.isArray(booking.provider_services) && booking.provider_services.length > 0 && <div className="rounded-xl border border-slate-200 bg-white p-4 space-y-3" data-testid="exely-booked-services">
            <h4 className="text-sm font-semibold text-slate-800">Rezervasyona eklenen hizmetler</h4>
            <p className="text-xs text-slate-500">Exely sipariş bilgileri. Hizmetin verilmesi ve folyoya işlenmesi ayrıca takip edilir.</p>
            <div className="divide-y divide-slate-100">
              {booking.provider_services.map(service => <div key={service.reference} className="flex items-start justify-between gap-4 py-3 text-sm">
                <div className="min-w-0">
                  <p className="font-medium text-slate-800">{service.name}</p>
                  <p className="text-xs text-slate-500">{service.start_date ? fmtDate(service.start_date) : 'Tarih belirtilmemiş'} · {service.duration} gün · {service.quantity} adet</p>
                  {service.scope === 'reservation' && <p className="text-xs text-slate-500">Rezervasyon genelinde</p>}
                </div>
                <p className="shrink-0 tabular-nums font-medium">{service.inclusive && Number(service.amount) === 0 ? 'Ücrete dahil' : fmtCurrency(service.amount, service.currency)}</p>
              </div>)}
            </div>
            {booking.provider_booking_total != null && <InfoLine label="Exely rezervasyon toplamı (hizmetler dahil)" value={fmtCurrency(booking.provider_booking_total, currency)} />}
          </div>}
          </div>
        </details>}

        {/* Bölüm 4: Ödeme Bilgileri */}
        {summary && !exelySource && <section className="space-y-3" data-testid="general-payment-info">
            <SectionHeader icon={Wallet} title={exelySource ? 'PMS Hesap Bilgileri' : 'Ödeme Bilgileri'} />
            {exelySource && <p className="text-xs text-slate-600">{paymentOverview.description}</p>}
            <div className="border border-slate-200 rounded-xl bg-white px-4 py-2 shadow-sm grid grid-cols-1 sm:grid-cols-2 sm:gap-x-6">
              <InfoLine label={exelySource ? 'PMS hesap durumu' : 'Ödeme Durumu'} value={<span className={paymentTone}>{exelySource && paymentOverview.kind === 'due' ? 'PMS kayıtlarında açık bakiye var' : paymentStatus}</span>} />
              <InfoLine label="Para Birimi" value={currency} />
              <InfoLine label="Konaklama bedeli" value={fmtCurrency(summary.accommodation_total ?? summary.total_amount, currency)} />
              {Number(summary.additional_charge_total ?? summary.total_extra) > 0 && <InfoLine label="Ekstra bedeli" value={fmtCurrency(summary.additional_charge_total ?? summary.total_extra, currency)} />}
              {summary.gross_total != null && <InfoLine label={exelySource ? 'PMS toplamı (indirim öncesi)' : 'Genel toplam (indirim öncesi)'} value={fmtCurrency(summary.gross_total, currency)} />}
              {Number(summary.total_discounts) > 0 && <InfoLine label="İkram / indirim" value={`−${fmtCurrency(summary.total_discounts, currency)}`} />}
              <InfoLine label={exelySource ? 'PMS tahsilatı' : 'Toplam tahsilat'} value={fmtCurrency(summary.cash_collection_total ?? summary.total_payments, currency)} />
              {Number(summary.city_ledger_transfer_total) > 0 && <InfoLine label="Cariye aktarılan (tahsilat değil)" value={fmtCurrency(summary.city_ledger_transfer_total, currency)} />}
              <InfoLine label={paymentOverview.label} value={<span className={`font-semibold ${paymentTone}`}>{paymentOverview.displayAmount == null ? '—' : fmtCurrency(paymentOverview.displayAmount, currency)}</span>} />
              <InfoLine label="Son tahsilat yöntemi" value={lastPayment
                ? PAYMENT_METHOD_LABELS[paymentMethod(lastPayment)] || paymentMethod(lastPayment)
                : Array.isArray(payments) ? 'Tahsilat kaydı yok' : 'Doğrulanamadı'} />
              {hasDeposit && <InfoLine label="Depozito Durumu" value={depositAmt > 0 ? 'Depozito alındı' : 'Depozito alınmadı'} />}
              {depositAmt > 0 && <InfoLine label="Depozito Tutarı" value={`${fmtCurrency(depositAmt, currency)}`} />}
            </div>
          </section>}
      </div>
      <div className="space-y-4">
        <div className="border border-slate-200 rounded-xl bg-white p-4 space-y-3 shadow-sm">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-slate-500 uppercase tracking-wider">Misafir & İletişim</span>
            <Button variant="ghost" size="sm" onClick={() => setEditing(!editing)} disabled={readOnly} title={readOnly ? 'Geçmiş rezervasyonlar salt okunurdur' : undefined} className="h-7 px-2">
              <Pencil className="w-3 h-3 mr-1" /> {editing ? 'İptal' : 'Düzenle'}
            </Button>
          </div>
          {editing ? <div className="space-y-2">
              <Input value={guestForm.name || ''} onChange={e => setGuestForm(p => ({
            ...p,
            name: e.target.value
          }))} placeholder="Ad Soyad" className="h-8 text-sm" />
              <Input value={guestForm.email || ''} onChange={e => setGuestForm(p => ({
            ...p,
            email: e.target.value
          }))} placeholder="E-posta" className="h-8 text-sm" />
              <Input value={guestForm.phone || ''} onChange={e => setGuestForm(p => ({
            ...p,
            phone: e.target.value
          }))} placeholder="Telefon" className="h-8 text-sm" />
              <div className="border-t pt-2 mt-2 space-y-1.5">
                <Label className="text-[10px] uppercase text-gray-500 tracking-wide">VIP / Tercihler</Label>
                <label className="flex items-center gap-2 text-xs cursor-pointer">
                  <input type="checkbox" checked={!!guestForm.vip_status} onChange={e => setGuestForm(p => ({
                ...p,
                vip_status: e.target.checked
              }))} />
                  <span>VIP misafir</span>
                </label>
                <Input value={guestForm.allergies || ''} onChange={e => setGuestForm(p => ({
              ...p,
              allergies: e.target.value
            }))} placeholder="Alerjiler (Ananas, fındık)" className="h-8 text-xs" />
                <Input value={guestForm.dietary_restrictions || ''} onChange={e => setGuestForm(p => ({
              ...p,
              dietary_restrictions: e.target.value
            }))} placeholder="Beslenme tercihi (Vejeteryan)" className="h-8 text-xs" />
                <Input value={guestForm.pillow_preference || ''} onChange={e => setGuestForm(p => ({
              ...p,
              pillow_preference: e.target.value
            }))} placeholder="Yastık tercihi" className="h-8 text-xs" />
                <Input value={guestForm.room_preference || ''} onChange={e => setGuestForm(p => ({
              ...p,
              room_preference: e.target.value
            }))} placeholder="Oda tercihi" className="h-8 text-xs" />
                <Input value={guestForm.important_notes || ''} onChange={e => setGuestForm(p => ({
              ...p,
              important_notes: e.target.value
            }))} placeholder="Resepsiyon önemli notu" className="h-8 text-xs" />
                <div className="border-t pt-2 mt-2 space-y-1.5 bg-red-50 -mx-1 px-1 py-1.5 rounded">
                  <Label className="text-[10px] uppercase text-red-700 tracking-wide">Kara Liste</Label>
                  <label className="flex items-center gap-2 text-xs cursor-pointer">
                    <input type="checkbox" checked={!!guestForm.blacklisted} onChange={e => setGuestForm(p => ({
                  ...p,
                  blacklisted: e.target.checked
                }))} />
                    <span className="text-red-700 font-medium">Misafiri kara listeye al</span>
                  </label>
                  {guestForm.blacklisted && <Input value={guestForm.blacklist_reason || ''} onChange={e => setGuestForm(p => ({
                ...p,
                blacklist_reason: e.target.value
              }))} placeholder="Sebep (zorunlu)" className="h-8 text-xs border-red-300" />}
                </div>
                <div className="grid grid-cols-2 gap-1.5">
                  <Input value={guestForm.birthday || ''} onChange={e => setGuestForm(p => ({
                ...p,
                birthday: e.target.value
              }))} placeholder="Doğum (MM-DD)" className="h-8 text-xs" />
                  <Input value={guestForm.anniversary_date || ''} onChange={e => setGuestForm(p => ({
                ...p,
                anniversary_date: e.target.value
              }))} placeholder="Yıldönümü (MM-DD)" className="h-8 text-xs" />
                </div>
              </div>
              <Button size="sm" onClick={async () => {
            await handleSave(); /* highlights refresh */
            const gid = guest?.id || booking?.guest_id;
            if (gid) api.get(`/pms/guests/${gid}/highlights`).then(r => setHighlights(r.data)).catch(e => {
              console.warn('[InfoTabs] highlights refresh failed:', e?.response?.status ?? e?.message);
            });
          }} className="w-full h-8"><Check className="w-3 h-3 mr-1" /> Kaydet</Button>
            </div> : <div className="space-y-3">
              <div className="flex items-center gap-3">
                <Avatar name={guest?.name || booking?.guest_name} size="lg" />
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-semibold text-slate-800 truncate">{guest?.name || booking?.guest_name || '—'}</div>
                  <div className="flex flex-wrap items-center gap-1 mt-0.5">
                    {guest?.vip_status && <Badge className="bg-amber-100 text-amber-700 border-amber-200 text-[10px] h-4 px-1.5"><Star className="w-2.5 h-2.5 mr-0.5" /> VIP</Badge>}
                    {guest?.total_stays > 1 && <Badge className="bg-sky-100 text-sky-700 border-sky-200 text-[10px] h-4 px-1.5"><Repeat className="w-2.5 h-2.5 mr-0.5" /> Tekrar Misafir</Badge>}
                  </div>
                </div>
              </div>
              <div className="space-y-1.5 pt-1 border-t border-slate-100">
                {guest?.email ? <a href={`mailto:${guest.email}`} className="flex items-center gap-2 text-xs text-slate-700 hover:text-amber-700 transition-colors group">
                    <Mail className="w-3.5 h-3.5 text-slate-400 group-hover:text-amber-600 shrink-0" />
                    <span className="truncate">{guest.email}</span>
                  </a> : <div className="flex items-center gap-2 text-xs text-slate-400">
                    <Mail className="w-3.5 h-3.5 shrink-0" /> E-posta yok
                  </div>}
                {guest?.phone ? <a href={`tel:${guest.phone}`} className="flex items-center gap-2 text-xs text-slate-700 hover:text-amber-700 transition-colors group">
                    <Phone className="w-3.5 h-3.5 text-slate-400 group-hover:text-amber-600 shrink-0" />
                    <span className="truncate">{guest.phone}</span>
                  </a> : <div className="flex items-center gap-2 text-xs text-slate-400">
                    <Phone className="w-3.5 h-3.5 shrink-0" /> Telefon yok
                  </div>}
                {guest?.nationality && <div className="flex items-center gap-2 text-xs text-slate-700">
                    <Globe className="w-3.5 h-3.5 text-slate-400 shrink-0" /> {guest.nationality}
                  </div>}
              </div>
            </div>}
        </div>

        {/* Konaklama Akışı — gerçek zaman damgaları */}
        {flow.length > 0 && <div className="border border-slate-200 rounded-xl bg-white p-4 shadow-sm">
            <div className="text-xs font-semibold text-slate-500 uppercase tracking-wider mb-3">Konaklama Akışı</div>
            <div className="relative">
              {flow.map((s, i) => <div key={s.key} className="relative flex gap-3 pb-3 last:pb-0">
                  {i < flow.length - 1 && <div className="absolute left-[5px] top-4 bottom-0 w-px bg-slate-200" />}
                  <div className={`mt-1 w-2.5 h-2.5 rounded-full border-2 z-10 shrink-0 ${s.done ? 'bg-emerald-500 border-emerald-500' : 'bg-white border-slate-300'}`} />
                  <div className="flex-1 -mt-0.5 min-w-0">
                    <div className="text-xs font-medium text-slate-800">{s.label}</div>
                    <div className="text-[11px] text-slate-400">{s.done ? fmtDateTime(s.ts) : fmtDate(s.ts)}</div>
                  </div>
                </div>)}
            </div>
          </div>}

        {/* Notlar — son kayıtlar */}
        {recentNotes.length > 0 && <div className="border border-slate-200 rounded-xl bg-white p-4 shadow-sm">
            <div className="flex items-center justify-between mb-2">
              <span className="text-xs font-semibold text-slate-500 uppercase tracking-wider">Notlar</span>
              <button type="button" onClick={() => onSwitchTab?.('notes')} className="text-[11px] font-medium text-amber-700 hover:underline">Tümünü Gör</button>
            </div>
            <div className="space-y-2">
              {recentNotes.map((n, i) => <div key={n.id || i} className="bg-slate-50 border border-slate-100 rounded-lg px-3 py-2">
                  <p className="text-xs text-slate-700 whitespace-pre-wrap break-words">{n.content}</p>
                  <div className="text-[10px] text-slate-400 mt-1">{n.created_at ? fmtDateTime(n.created_at) : ''}{n.created_by ? ` · ${n.created_by}` : ''}</div>
                </div>)}
            </div>
          </div>}

        {/* İşlemler — son geçmiş */}
        {recentHistory.length > 0 && <div className="border border-slate-200 rounded-xl bg-white p-4 shadow-sm">
            <div className="flex items-center justify-between mb-2">
              <span className="text-xs font-semibold text-slate-500 uppercase tracking-wider">İşlemler</span>
              <button type="button" onClick={() => onSwitchTab?.('history')} className="text-[11px] font-medium text-amber-700 hover:underline">Tüm Geçmiş</button>
            </div>
            <div className="space-y-2.5">
              {recentHistory.map((h, i) => <div key={h.id || i} className="flex items-start gap-2">
                  <div className="mt-0.5 w-6 h-6 rounded-full bg-slate-100 flex items-center justify-center shrink-0">
                    <Activity className="w-3 h-3 text-slate-500" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-medium text-slate-800">{activityLabel(h.action)}</div>
                    {compactChangeSummary(h.details) && <div className="text-[10px] text-slate-500 truncate">{compactChangeSummary(h.details)}</div>}
                    <div className="text-[10px] text-slate-400">{h.created_at ? fmtDateTime(h.created_at) : ''}{h.actor ? ` · ${h.actor}` : ''}</div>
                  </div>
                </div>)}
            </div>
          </div>}

        {company && <div className="border border-slate-200 rounded-xl bg-white p-4 space-y-2 shadow-sm">
            <span className="text-xs font-semibold text-slate-500 uppercase tracking-wider">Şirket</span>
            <div className="flex items-center gap-2"><Building2 className="w-4 h-4 text-slate-500" /><span className="text-sm text-slate-800">{company.name}</span></div>
          </div>}
      </div>
    </div>;
}
const ID_TYPES = [{
  code: 'tc_kimlik',
  label: 'TC Kimlik'
}, {
  code: 'foreign_identity_card',
  label: 'Yabancı Kimlik Kartı (YKN)'
}, {
  code: 'passport',
  label: 'Pasaport'
}, {
  code: 'driving_license',
  label: 'Ehliyet'
}, {
  code: 'other',
  label: 'Diğer'
}];
function isQuickIdEnabled() {
  try {
    const m = JSON.parse(localStorage.getItem("modules") || "null");
    return !m || m.quick_id !== false;
  } catch {
    return true;
  }
}
const NEW_GUEST_SCAN_ID = '__new_guest__';
const emptyGuestForm = () => ({
  name: '',
  email: '',
  phone: '',
  nationality: 'TR',
  id_type: 'tc_kimlik',
  id_number: '',
  date_of_birth: '',
  gender: '',
  address: '',
  city: '',
  country: '',
  notes: ''
});
export function GuestsTab({
  guests,
  booking,
  onRefresh,
  readOnly = false,
}) {
  // Quick-ID is a paid add-on: show the scan only where the server allows it
  // (same decision as the menu); the cached map is a fallback outside it.
  const entitlements = useOptionalEntitlements();
  const quickIdOn = entitlements ? entitlements.hasModule('quick_id') : isQuickIdEnabled();
  const [editingId, setEditingId] = useState(null);
  const [addingGuest, setAddingGuest] = useState(false);
  const [form, setForm] = useState({});
  const [saving, setSaving] = useState(false);
  const [scanGuestId, setScanGuestId] = useState(null);
  const [addingFromScan, setAddingFromScan] = useState(false);
  const [checkoutGuestId, setCheckoutGuestId] = useState(null);
  const inHouse = ['checked_in', 'in_house'].includes(booking?.status);
  const hasMultipleOccupants = new Set(guests?.filter(guest => guest.id && !guest.checkout_date).map(guest => guest.id)).size > 1;

  const checkoutGuest = async (guest, name) => {
    const confirmed = await confirmDialog({
      title: 'Misafir çıkışını onaylayın',
      message: `${name} için çıkış kaydedilecek ve QR erişimi kapanacak. Odada kalan misafirlerin konaklaması devam edecek.`,
      confirmText: 'Misafir çıkışını kaydet',
      variant: 'danger',
    });
    if (!confirmed) return;
    setCheckoutGuestId(guest.id);
    try {
      await axios.post(`/pms/reservations/${booking.id}/guests/${guest.id}/checkout`);
      toast.success('Misafirin çıkışı kaydedildi');
      await onRefresh?.();
    } catch (e) {
      toast.error(displayErrorMessage(e.response?.data?.detail) || 'Misafirin çıkışı kaydedilemedi.');
    } finally {
      setCheckoutGuestId(null);
    }
  };
  const startEdit = g => {
    setEditingId(g.id);
    setForm({
      name: g.name || (g.first_name ? `${g.first_name} ${g.last_name || ''}`.trim() : ''),
      email: g.email || '',
      phone: g.phone || '',
      id_type: g.id_type || 'tc_kimlik',
      id_number: g.id_number || '',
      nationality: g.nationality || '',
      date_of_birth: g.date_of_birth || '',
      gender: g.gender || '',
      address: g.address || '',
      city: g.city || '',
      country: g.country || '',
      notes: g.notes || ''
    });
  };
  const cancelEdit = () => {
    setEditingId(null);
    setForm({});
  };
  const mapIdType = dt => {
    if (!dt) return 'tc_kimlik';
    const s = String(dt).toLowerCase();
    if (s.includes('foreign') || s.includes('yabancı') || s.includes('yabanci') || s === 'ykn') return 'foreign_identity_card';
    if (s.includes('passport') || s.includes('pasaport')) return 'passport';
    if (s.includes('driv') || s.includes('ehliyet')) return 'driving_license';
    if (s.includes('tc') || s.includes('kimlik') || s.includes('national')) return 'tc_kimlik';
    return 'other';
  };
  const mapGender = gender => {
    const value = String(gender || '').trim().toLocaleLowerCase('tr-TR');
    if (['m', 'male', 'erkek'].includes(value)) return 'male';
    if (['f', 'female', 'kadın', 'kadin'].includes(value)) return 'female';
    return value ? 'other' : '';
  };
  const guestFormFromDocument = doc => ({
    ...emptyGuestForm(),
    name: [doc.first_name, doc.last_name].filter(Boolean).join(' ').trim(),
    id_number: doc.id_number || doc.document_number || '',
    id_type: mapIdType(doc.document_type),
    nationality: doc.nationality || 'TR',
    date_of_birth: doc.birth_date || '',
    gender: mapGender(doc.gender),
    address: doc.address || ''
  });
  const applyExtractedData = (g, doc) => {
    const fullName = [doc.first_name, doc.last_name].filter(Boolean).join(' ').trim();
    const prev = editingId === g.id ? form : {
      name: g.name || (g.first_name ? `${g.first_name} ${g.last_name || ''}`.trim() : ''),
      email: g.email || '',
      phone: g.phone || '',
      id_type: g.id_type || 'tc_kimlik',
      id_number: g.id_number || '',
      nationality: g.nationality || '',
      date_of_birth: g.date_of_birth || '',
      gender: g.gender || '',
      address: g.address || '',
      city: g.city || '',
      country: g.country || '',
      notes: g.notes || ''
    };
    const next = {
      ...prev,
      name: fullName || prev.name,
      id_number: doc.id_number || doc.document_number || prev.id_number,
      id_type: mapIdType(doc.document_type) || prev.id_type,
      nationality: doc.nationality || prev.nationality,
      date_of_birth: doc.birth_date || prev.date_of_birth,
      gender: mapGender(doc.gender) || prev.gender,
      address: doc.address || prev.address
    };
    setEditingId(g.id);
    setForm(next);
    setScanGuestId(null);
  };
  const handleSave = async (guestId, isPrimary) => {
    setSaving(true);
    try {
      if (isPrimary && booking?.id) {
        await axios.put(`/pms/reservations/${booking.id}/update-guest`, {
          name: form.name || undefined,
          email: form.email || undefined,
          phone: form.phone || undefined,
          id_number: form.id_number || undefined,
          nationality: form.nationality || undefined,
          id_type: form.id_type || undefined,
          date_of_birth: form.date_of_birth || undefined,
          gender: form.gender || undefined,
          address: form.address || undefined,
          city: form.city || undefined,
          country: form.country || undefined,
          notes: form.notes || undefined,
        });
      } else {
        await axios.put(`/pms/guests/${guestId}`, form);
      }
      toast.success('Misafir bilgileri güncellendi');
      cancelEdit();
      onRefresh?.();
    } catch (e) {
      toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message)));
    }
    setSaving(false);
  };
  return <div data-testid="guests-tab" className="space-y-3">
      <div className="flex flex-wrap justify-end gap-2 mb-2">
        {quickIdOn && <Button variant="outline" size="sm" disabled={readOnly} title={readOnly ? 'Geçmiş rezervasyonlar salt okunurdur' : undefined} onClick={() => {
          setAddingGuest(false);
          setAddingFromScan(false);
          setEditingId(null);
          setScanGuestId(NEW_GUEST_SCAN_ID);
        }} className="bg-indigo-50 text-indigo-700 border-indigo-200 hover:bg-indigo-100" data-testid="btn-scan-new-guest"><ScanLine className="w-4 h-4 mr-2" /> Kimlikten Misafir Ekle</Button>}
        <Button variant="outline" size="sm" disabled={readOnly} title={readOnly ? 'Geçmiş rezervasyonlar salt okunurdur' : undefined} onClick={() => {
          setForm(emptyGuestForm());
          setAddingGuest(true);
          setAddingFromScan(false);
          setEditingId(null);
        }}><UserPlus className="w-4 h-4 mr-2" /> Misafir Ekle</Button>
      </div>
      {addingGuest && (
        <div className="border rounded-lg bg-gray-50 p-4 space-y-3 mb-4">
          <h4 className="text-sm font-semibold mb-2">{addingFromScan ? 'Kimlikten Yeni Misafir Ekle' : 'Yeni Misafir Ekle'}</h4>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div><Label className="text-xs">Ad Soyad</Label><Input value={form.name} onChange={e => setForm(p => ({ ...p, name: e.target.value }))} className="h-8 text-sm" /></div>
            <div><Label className="text-xs">Uyruk</Label><Input value={form.nationality} onChange={e => setForm(p => ({ ...p, nationality: e.target.value }))} placeholder="TR" className="h-8 text-sm" /></div>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div><Label className="text-xs">Kimlik Tipi</Label><Select value={form.id_type} onValueChange={v => setForm(p => ({ ...p, id_type: v }))}><SelectTrigger className="h-8 text-sm"><SelectValue placeholder="Seçiniz" /></SelectTrigger><SelectContent className="z-[70]">{ID_TYPES.map(t => <SelectItem key={t.code} value={t.code}>{t.label}</SelectItem>)}</SelectContent></Select></div>
            <div><Label className="text-xs">Kimlik / Pasaport No</Label><Input value={form.id_number} onChange={e => setForm(p => ({ ...p, id_number: e.target.value }))} className="h-8 text-sm" /></div>
            <div><Label className="text-xs">Doğum Tarihi</Label><Input type="date" value={form.date_of_birth} onChange={e => setForm(p => ({ ...p, date_of_birth: e.target.value }))} className="h-8 text-sm" /></div>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div><Label className="text-xs">Cinsiyet</Label><Select value={form.gender || ''} onValueChange={v => setForm(p => ({ ...p, gender: v }))}><SelectTrigger className="h-8 text-sm"><SelectValue placeholder="Seçiniz" /></SelectTrigger><SelectContent className="z-[70]"><SelectItem value="male">Erkek</SelectItem><SelectItem value="female">Kadın</SelectItem><SelectItem value="other">Diğer</SelectItem></SelectContent></Select></div>
            <div><Label className="text-xs">Şehir</Label><Input value={form.city || ''} onChange={e => setForm(p => ({ ...p, city: e.target.value }))} className="h-8 text-sm" /></div>
            <div><Label className="text-xs">Ülke</Label><Input value={form.country || ''} onChange={e => setForm(p => ({ ...p, country: e.target.value }))} className="h-8 text-sm" /></div>
          </div>
          <div><Label className="text-xs">Adres</Label><Input value={form.address || ''} onChange={e => setForm(p => ({ ...p, address: e.target.value }))} className="h-8 text-sm" /></div>
          <div className="flex gap-2 pt-1">
            <Button size="sm" onClick={async () => {
              setSaving(true);
              try {
                const payload = Object.fromEntries(
                  Object.entries(form).map(([key, value]) => [key, typeof value === 'string' ? value.trim() : value]),
                );
                const response = await axios.post(`/pms/reservations/${booking.id}/guests`, payload);
                toast.success(response.data?.already_linked
                  ? 'Bu misafir rezervasyonda zaten kayıtlı'
                  : response.data?.created
                    ? 'Yeni misafir odaya eklendi'
                    : 'Mevcut misafir odaya eklendi');
                setAddingGuest(false);
                setAddingFromScan(false);
                setForm({});
                onRefresh?.();
              } catch (e) { toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message))); }
              setSaving(false);
            }} disabled={saving || !form.name?.trim()} className="h-8">{saving ? <Loader2 className="w-3 h-3 mr-1 animate-spin" /> : <Check className="w-3 h-3 mr-1" />} Ekle</Button>
            <Button size="sm" variant="outline" onClick={() => { setAddingGuest(false); setAddingFromScan(false); }} className="h-8">İptal</Button>
          </div>
        </div>
      )}
      
      {!guests || guests.length === 0 ? <EmptyState icon={Users} text="Kayıtlı misafir bulunamadı" /> : guests.map((g, i) => {
      const isPrimary = booking?.guest_id ? g.id === booking.guest_id : i === 0;
      const isEditing = editingId === g.id;
      const guestName = g.name || (g.first_name ? `${g.first_name} ${g.last_name || ''}`.trim() : 'İsimsiz Misafir');
      return <div key={g.id || i} className="border rounded-lg overflow-hidden">
              <div className="p-4 flex items-center gap-4">
                <Avatar name={g.name || (g.first_name ? `${g.first_name} ${g.last_name || ''}`.trim() : '')} size="lg" />
                <div className="flex-1">
                  <div className="text-sm font-semibold">{guestName}</div>
                  <div className="text-xs text-gray-500 flex items-center gap-3 mt-0.5">
                    {g.email && <span className="flex items-center gap-1"><Mail className="w-3 h-3" />{g.email}</span>}
                    {g.phone && <span className="flex items-center gap-1"><Phone className="w-3 h-3" />{g.phone}</span>}
                    {g.nationality && <span className="flex items-center gap-1"><Globe className="w-3 h-3" />{g.nationality}</span>}
                    {g.id_number && <span className="flex items-center gap-1"><CreditCard className="w-3 h-3" />{g.id_type === 'passport' ? 'Pasaport' : g.id_type === 'foreign_identity_card' ? 'YKN' : 'Kimlik'}: {g.id_number}</span>}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                                    {g.vip_status && <Badge className="bg-amber-100 text-amber-700">VIP</Badge>}
                  {isPrimary && <Badge className="bg-blue-100 text-blue-700">Ana Misafir</Badge>}
                  {g.checkout_date && <Badge className="bg-rose-100 text-rose-700">Ayrıldı</Badge>}
                  {quickIdOn && <Button variant="outline" size="sm" disabled={readOnly || g.checkout_date} className="h-8 px-2 bg-indigo-50 text-indigo-700 border-indigo-200 hover:bg-indigo-100" onClick={() => setScanGuestId(g.id)} data-testid={`btn-scan-id-${g.id}`}>
                      <ScanLine className="w-3.5 h-3.5" />
                      <span className="ml-1 text-xs">Kimlik Tara</span>
                    </Button>}
                  <Button variant="ghost" size="sm" disabled={readOnly || g.checkout_date} className="h-8 px-2" onClick={() => isEditing ? cancelEdit() : startEdit(g)}>
                    {isEditing ? <X className="w-3.5 h-3.5" /> : <Pencil className="w-3.5 h-3.5" />}
                    <span className="ml-1 text-xs">{isEditing ? 'İptal' : 'Düzenle'}</span>
                  </Button>
                  {!isEditing && (
                    <Button variant="ghost" size="sm" disabled={readOnly} className="h-8 px-2 text-rose-600 hover:text-rose-700 hover:bg-rose-50" onClick={async () => {
                      if (!window.confirm('Bu misafiri odadan tamamen SİLMEK istediğinize emin misiniz?')) return;
                      try {
                        await axios.delete(`/pms/reservations/${booking.id}/guests/${g.id}`);
                        toast.success('Misafir odadan çıkarıldı');
                        onRefresh?.();
                      } catch (e) {
                        toast.error(displayErrorMessage('Silinemedi: ' + (e.response?.data?.detail || e.message)));
                      }
                    }}>
                      <X className="w-3.5 h-3.5" />
                      <span className="ml-1 text-xs">Çıkar</span>
                    </Button>
                  )}
                  {!isEditing && g.id && !g.checkout_date && inHouse && hasMultipleOccupants && (
                    <Button variant="ghost" size="sm" disabled={readOnly || Boolean(checkoutGuestId)} className="h-8 px-2 text-amber-600 hover:text-amber-700 hover:bg-amber-50" onClick={() => checkoutGuest(g, guestName)}>
                      <LogOut className="w-3.5 h-3.5" />
                      <span className="ml-1 text-xs">Çıkış Yap</span>
                    </Button>
                  )}
                </div>
              </div>

              {isEditing && <div className="border-t bg-gray-50 p-4 space-y-3">
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <div><Label className="text-xs">Ad Soyad</Label><Input value={form.name} onChange={e => setForm(p => ({
                ...p,
                name: e.target.value
              }))} className="h-8 text-sm" /></div>
                    <div><Label className="text-xs">E-posta</Label><Input type="email" value={form.email} onChange={e => setForm(p => ({
                ...p,
                email: e.target.value
              }))} className="h-8 text-sm" /></div>
                    <div><Label className="text-xs">Telefon</Label><Input value={form.phone} onChange={e => setForm(p => ({
                ...p,
                phone: e.target.value
              }))} className="h-8 text-sm" /></div>
                    <div><Label className="text-xs">Uyruk</Label><Input value={form.nationality} onChange={e => setForm(p => ({
                ...p,
                nationality: e.target.value
              }))} placeholder="TR" className="h-8 text-sm" /></div>
                  </div>

                  <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                    <div>
                      <Label className="text-xs">Kimlik Tipi</Label>
                      <Select value={form.id_type} onValueChange={v => setForm(p => ({
                ...p,
                id_type: v
              }))}>
                        <SelectTrigger className="h-8 text-sm"><SelectValue /></SelectTrigger>
                        <SelectContent className="z-[70]">{ID_TYPES.map(t => <SelectItem key={t.code} value={t.code}>{t.label}</SelectItem>)}</SelectContent>
                      </Select>
                    </div>
                    <div><Label className="text-xs">Kimlik / Pasaport No</Label><Input value={form.id_number} onChange={e => setForm(p => ({
                ...p,
                id_number: e.target.value
              }))} className="h-8 text-sm" /></div>
                    <div><Label className="text-xs">Doğum Tarihi</Label><Input type="date" value={form.date_of_birth} onChange={e => setForm(p => ({
                ...p,
                date_of_birth: e.target.value
              }))} className="h-8 text-sm" /></div>
                  </div>

                  <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                    <div>
                      <Label className="text-xs">Cinsiyet</Label>
                      <Select value={form.gender || ''} onValueChange={v => setForm(p => ({
                ...p,
                gender: v
              }))}>
                        <SelectTrigger className="h-8 text-sm"><SelectValue placeholder="Seçiniz" /></SelectTrigger>
                        <SelectContent className="z-[70]">
                          <SelectItem value="male">Erkek</SelectItem>
                          <SelectItem value="female">Kadın</SelectItem>
                          <SelectItem value="other">Diğer</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                    <div><Label className="text-xs">Şehir</Label><Input value={form.city} onChange={e => setForm(p => ({
                ...p,
                city: e.target.value
              }))} className="h-8 text-sm" /></div>
                    <div><Label className="text-xs">Ülke</Label><Input value={form.country} onChange={e => setForm(p => ({
                ...p,
                country: e.target.value
              }))} className="h-8 text-sm" /></div>
                  </div>

                  <div><Label className="text-xs">Adres</Label><Input value={form.address} onChange={e => setForm(p => ({
              ...p,
              address: e.target.value
            }))} className="h-8 text-sm" /></div>
                  <div><Label className="text-xs">Notlar</Label><Input value={form.notes} onChange={e => setForm(p => ({
              ...p,
              notes: e.target.value
            }))} className="h-8 text-sm" /></div>

                  <div className="flex gap-2 pt-1">
                    <Button size="sm" onClick={() => handleSave(g.id, isPrimary)} disabled={saving} className="h-8">
                      {saving ? <Loader2 className="w-3 h-3 mr-1 animate-spin" /> : <Check className="w-3 h-3 mr-1" />} Kaydet
                    </Button>
                    <Button size="sm" variant="outline" onClick={cancelEdit} className="h-8">Vazgeç</Button>
                  </div>
                </div>}
            </div>;
    })}
      <QuickIdScanDialog open={!!scanGuestId} onClose={() => setScanGuestId(null)} onExtracted={doc => {
      if (scanGuestId === NEW_GUEST_SCAN_ID) {
        setForm(guestFormFromDocument(doc));
        setAddingGuest(true);
        setAddingFromScan(true);
        setEditingId(null);
        setScanGuestId(null);
        return;
      }
      const g = guests?.find(x => x.id === scanGuestId);
      if (g) applyExtractedData(g, doc);
    }} />
    </div>;
}
