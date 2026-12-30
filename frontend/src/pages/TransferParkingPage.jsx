import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect, useCallback, useRef } from 'react';
import { useEntitlements } from '@/context/EntitlementContext';
import axios from 'axios';
import { toast } from 'sonner';
import { Card, CardContent } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select';
import { Badge } from '@/components/ui/badge';
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter,
} from '@/components/ui/dialog';
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs';
import { PageHeader } from '@/components/ui/page-header';
import { confirmDialog } from '@/lib/dialogs';
import { useBusinessDate } from '@/hooks/useBusinessDate';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { formatCurrencyBreakdown } from '@/lib/reportCurrency';
import {
  Car, ParkingSquare, Plus, RefreshCw, Trash2, Receipt, AlertTriangle,
  KeyRound, ScanLine, BarChart3, CheckCircle2,
} from 'lucide-react';

const KIND_OPTIONS = [
  { value: 'transfer_vehicle', label: 'Transfer Aracı', icon: Car },
  { value: 'parking_spot', label: 'Otopark Yeri', icon: ParkingSquare },
];
const KIND_LABELS = Object.fromEntries(KIND_OPTIONS.map((k) => [k.value, k.label]));

const EMPTY_RESOURCE = { name: '', kind: 'transfer_vehicle', price: '', capacity: 1, active: true };
const EMPTY_BOOKING = {
  customer_type: 'hotel_guest', resource_id: '', room_number: '', guest_name: '', booking_id: '',
  start_date: '', num_days: 1, pickup_at: '', note: '', vat_rate: '',
};
const EMPTY_VALET = { plate: '', guest_name: '', room_number: '', vehicle_info: '', parking_spot: '', note: '' };
const EMPTY_LPR = { plate: '', direction: 'in', camera: '', confidence: '' };

const BOOKING_LABELS = {
  reserved: 'Rezerve edildi',
  cancelled: 'İptal edildi',
};
const VALET_LABELS = {
  waiting: 'Park edilmeyi bekliyor',
  parked: 'Park edildi',
  requested: 'Araç istendi',
  delivered: 'Teslim edildi',
  cancelled: 'İptal edildi',
};
const CHARGE_LABELS = {
  pending_review: 'İnceleme bekliyor',
  posted: 'Folyoya işlendi',
  cancelled: 'İptal edildi',
};

const dateTimeFormatter = new Intl.DateTimeFormat('tr-TR', {
  day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

function formatDay(value) {
  return /^\d{4}-\d{2}-\d{2}$/.test(value || '') ? value.split('-').reverse().join('.') : '—';
}

function formatDateTime(value) {
  const instant = value ? new Date(value) : null;
  return instant && Number.isFinite(instant.getTime()) ? dateTimeFormatter.format(instant) : '—';
}

function paymentStatus(booking) {
  if (booking.customer_type === 'external') {
    if (booking.payment_status === 'refunded') return 'İade edildi';
    if (booking.payment_status === 'paid') return 'Tahsil edildi';
    return booking.status === 'cancelled' ? 'Tahsilat yok' : 'Tahsilat bekliyor';
  }
  if (booking.status === 'cancelled') return '—';
  return booking.folio_charged ? 'Folyoya işlendi' : 'Folyo tahakkuku bekliyor';
}

const TransferParkingPage = () => {
  const [tab, setTab] = useState('bookings');
  const businessDate = useBusinessDate();
  const [paymentDay, setPaymentDay] = useState('');
  const analyticsDay = paymentDay || businessDate;
  const tenantCurrency = cachedTenantCurrency();
  const money = (amount, currency) => formatCurrency(amount, currency || tenantCurrency, { locale: 'tr-TR', decimals: 2 });

  const [resources, setResources] = useState([]);
  const [bookings, setBookings] = useState([]);
  const [lateCharges, setLateCharges] = useState([]);
  const [valetTickets, setValetTickets] = useState([]);
  const [lprEvents, setLprEvents] = useState([]);
  const [analytics, setAnalytics] = useState(null);
  const [glBusy, setGlBusy] = useState(null);
  const glLock = useRef(false);
  const [loading, setLoading] = useState(true);

  const [showResourceDialog, setShowResourceDialog] = useState(false);
  const [resourceForm, setResourceForm] = useState(EMPTY_RESOURCE);

  const [showBookingDialog, setShowBookingDialog] = useState(false);
  const [bookingForm, setBookingForm] = useState(EMPTY_BOOKING);
  const [submitting, setSubmitting] = useState(false);
  const [showValetDialog, setShowValetDialog] = useState(false);
  const [valetForm, setValetForm] = useState(EMPTY_VALET);
  const [showLprDialog, setShowLprDialog] = useState(false);
  const [lprForm, setLprForm] = useState(EMPTY_LPR);
  const pendingKeyRef = useRef(null);
  const [settlement, setSettlement] = useState(null);
  const [settlementMethod, setSettlementMethod] = useState('cash');
  const [settlementReference, setSettlementReference] = useState('');
  const settlementKey = useRef(null);
  const settlementBusy = useRef(false);

  const activeResources = resources.filter((r) => r.active);
  const selectedResource = activeResources.find((r) => r.id === bookingForm.resource_id);
  const selectedKind = selectedResource?.kind;

  const { getLimit, hasFeature } = useEntitlements();
  const vehicleLimit = getLimit('parking', 'transfer_vehicles', 0);
  const spotLimit = getLimit('parking', 'parking_spots', 0);

  const vehicleCount = activeResources.filter((r) => r.kind === 'transfer_vehicle').length;
  const spotCount = activeResources.filter((r) => r.kind === 'parking_spot').length;

  // Backend treats a zero limit as no entitlement.  Fail closed in the UI too,
  // instead of opening a form that the server can only reject.
  const canAddVehicle = vehicleLimit > 0 && vehicleCount < vehicleLimit;
  const canAddSpot = spotLimit > 0 && spotCount < spotLimit;
  const canAddResource = canAddVehicle || canAddSpot;

  const loadResources = useCallback(async () => {
    try {
      const res = await axios.get('/transfer-parking/resources', {
        params: { include_inactive: true },
      });
      setResources(res.data.resources || []);
    } catch {
      toast.error('Kaynaklar yüklenemedi');
      setResources([]);
    }
  }, []);

  const loadBookings = useCallback(async () => {
    try {
      const res = await axios.get('/transfer-parking/bookings');
      setBookings(res.data.bookings || []);
    } catch {
      toast.error('Rezervasyonlar yüklenemedi');
      setBookings([]);
    }
  }, []);

  const loadLateCharges = useCallback(async () => {
    try {
      const res = await axios.get('/transfer-parking/late-charges');
      setLateCharges(res.data.late_charges || []);
    } catch {
      toast.error('Bekleyen tahakkuklar yüklenemedi.');
    }
  }, []);

  const loadValet = useCallback(async () => {
    try {
      const res = await axios.get('/transfer-parking/valet');
      setValetTickets(res.data.tickets || []);
    } catch { toast.error('Vale kayıtları yüklenemedi.'); }
  }, []);

  const loadLpr = useCallback(async () => {
    try {
      const res = await axios.get('/transfer-parking/lpr-events');
      setLprEvents(res.data.events || []);
    } catch { toast.error('Plaka geçişleri yüklenemedi.'); }
  }, []);

  const loadAnalytics = useCallback(async () => {
    try {
      const res = await axios.get('/transfer-parking/analytics', { params: { business_date: analyticsDay } });
      setAnalytics(res.data);
    } catch { setAnalytics(null); toast.error('Operasyon özeti yüklenemedi.'); }
  }, [analyticsDay]);

  const postParkingGL = async payment => {
    if (glLock.current) return;
    glLock.current = true;
    setGlBusy(payment.id);
    try {
      await axios.post(`/transfer-parking/external-payments/${encodeURIComponent(payment.id)}/post-to-gl`);
      toast.success('Otopark muhasebe fişi kaydedildi');
      await loadAnalytics();
    } catch (error) { toast.error(displayErrorMessage(error.response?.data?.detail || 'Muhasebe kaydı doğrulanamadı; aynı kaydın durumunu yenileyin')); }
    finally { glLock.current = false; setGlBusy(null); }
  };

  const refreshAll = useCallback(async () => {
    setLoading(true);
    await Promise.all([loadResources(), loadBookings(), loadLateCharges()]);
    setLoading(false);
  }, [loadResources, loadBookings, loadLateCharges]);

  useEffect(() => {
    refreshAll();
  }, [refreshAll]);

  useEffect(() => {
    if (tab === 'valet') loadValet();
    if (tab === 'lpr') loadLpr();
    if (tab === 'analytics') loadAnalytics();
  }, [tab, loadValet, loadLpr, loadAnalytics]);

  const submitValet = async () => {
    if (!valetForm.plate.trim()) return toast.error('Plaka gerekli');
    setSubmitting(true);
    try {
      await axios.post('/transfer-parking/valet', valetForm);
      toast.success('Vale kaydı açıldı');
      setShowValetDialog(false); setValetForm(EMPTY_VALET); await loadValet();
    } catch (err) { toast.error(displayErrorMessage(err?.response?.data?.detail || 'Vale kaydı açılamadı')); }
    finally { setSubmitting(false); }
  };

  const setValetStatus = async (ticket, status) => {
    try {
      await axios.patch(`/transfer-parking/valet/${ticket.id}`, { status });
      toast.success('Vale durumu güncellendi'); await loadValet();
    } catch (err) { toast.error(displayErrorMessage(err?.response?.data?.detail || 'Vale durumu güncellenemedi')); }
  };

  const submitLpr = async () => {
    if (!lprForm.plate.trim()) return toast.error('Plaka gerekli');
    setSubmitting(true);
    try {
      await axios.post('/transfer-parking/lpr-events', {
        ...lprForm,
        confidence: lprForm.confidence === '' ? undefined : Number(lprForm.confidence),
      });
      toast.success('Plaka geçişi kaydedildi');
      setShowLprDialog(false); setLprForm(EMPTY_LPR); await loadLpr();
    } catch (err) { toast.error(displayErrorMessage(err?.response?.data?.detail || 'Plaka geçişi kaydedilemedi')); }
    finally { setSubmitting(false); }
  };

  // ── Kaynak (katalog) ──
  const saveResource = async () => {
    if (!resourceForm.name.trim()) {
      toast.error('Kaynak adı gerekli');
      return;
    }
    const price = parseFloat(resourceForm.price);
    if (Number.isNaN(price) || price < 0) {
      toast.error('Geçerli bir fiyat girin');
      return;
    }
    setSubmitting(true);
    try {
      await axios.post('/transfer-parking/resources', {
        name: resourceForm.name.trim(),
        kind: resourceForm.kind,
        price,
        capacity: parseInt(resourceForm.capacity, 10) || 1,
        active: true,
      });
      toast.success('Kaynak eklendi');
      setShowResourceDialog(false);
      setResourceForm(EMPTY_RESOURCE);
      await loadResources();
    } catch (err) {
      toast.error(displayErrorMessage(err?.response?.data?.detail || 'Kaynak kaydedilemedi'));
    } finally {
      setSubmitting(false);
    }
  };

  const deactivateResource = async (resource) => {
    const ok = await confirmDialog({
      title: 'Kaynağı pasifleştir',
      description: `"${resource.name}" pasifleştirilsin mi?`,
    });
    if (!ok) return;
    try {
      await axios.delete(`/transfer-parking/resources/${resource.id}`);
      toast.success('Kaynak pasifleştirildi');
      await loadResources();
    } catch (err) {
      toast.error(displayErrorMessage(err?.response?.data?.detail || 'İşlem başarısız'));
    }
  };

  const openSettlement = (booking, refund = false) => {
    settlementKey.current = crypto.randomUUID(); setSettlement({ booking, refund });
    setSettlementMethod(refund ? booking.payment_method : 'cash'); setSettlementReference('');
  };
  const saveSettlement = async () => {
    if (!settlement || settlementBusy.current || settlementReference.trim().length < 3) return;
    settlementBusy.current = true; setSubmitting(true);
    try {
      const { booking, refund } = settlement;
      await axios.post(`/transfer-parking/bookings/${booking.id}/settlement${refund ? '/refund' : ''}`, {
        request_id: settlementKey.current, amount: booking.total, currency: booking.currency || tenantCurrency,
        method: settlementMethod, reference: settlementReference.trim(),
      });
      toast.success(refund ? 'Otopark iadesi kaydedildi' : 'Otopark ödemesi kaydedildi');
      setSettlement(null); await loadBookings(); await loadAnalytics();
    } catch (e) { toast.error(displayErrorMessage(e.response?.data?.detail || 'Sonuç doğrulanamadı. Kaydı yenileyip kontrol edin.')); }
    finally { settlementBusy.current = false; setSubmitting(false); }
  };

  // ── Rezervasyon ──
  const openBookingDialog = () => {
    setBookingForm(EMPTY_BOOKING);
    pendingKeyRef.current = (typeof crypto !== 'undefined' && crypto.randomUUID)
      ? crypto.randomUUID()
      : `tp-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    setShowBookingDialog(true);
  };

  const submitBooking = async () => {
    if (!bookingForm.resource_id) {
      toast.error('Kaynak seçin');
      return;
    }
    if (bookingForm.customer_type === 'hotel_guest' && !bookingForm.room_number.trim()) {
      toast.error('Oda numarası gerekli');
      return;
    }
    if (!/^\d+(\.\d{1,2})?$/.test(String(bookingForm.vat_rate).replace(',', '.')) || Number(String(bookingForm.vat_rate).replace(',', '.')) > 100) {
      toast.error('Toplama dahil KDV oranını belirtin; vergisiz ise açıkça 0 girin');
      return;
    }
    if (bookingForm.customer_type === 'external' && (selectedKind !== 'parking_spot' || !bookingForm.guest_name.trim())) {
      toast.error('Dış müşteri için otopark kaynağı ve müşteri adı gerekli'); return;
    }
    const payload = {
      customer_type: bookingForm.customer_type,
      vat_rate: Number(String(bookingForm.vat_rate).replace(',', '.')),
      resource_id: bookingForm.resource_id,
      room_number: bookingForm.customer_type === 'hotel_guest' ? bookingForm.room_number.trim() : undefined,
      guest_name: bookingForm.guest_name.trim() || undefined,
      booking_id: bookingForm.customer_type === 'hotel_guest' ? bookingForm.booking_id.trim() || undefined : undefined,
      note: bookingForm.note.trim() || undefined,
      idempotency_key: pendingKeyRef.current,
    };
    if (selectedKind === 'parking_spot') {
      if (!bookingForm.start_date) {
        toast.error('Başlangıç günü gerekli');
        return;
      }
      payload.start_date = bookingForm.start_date;
      payload.num_days = parseInt(bookingForm.num_days, 10) || 1;
    } else {
      if (!bookingForm.pickup_at) {
        toast.error('Transfer saatini seçin');
        return;
      }
      payload.pickup_at = new Date(bookingForm.pickup_at).toISOString();
    }
    setSubmitting(true);
    try {
      const res = await axios.post('/transfer-parking/bookings', payload);
      const fc = res.data.folio_charge;
      if (fc?.charged) {
        toast.success(`Rezervasyon oluşturuldu, folyoya ${money(fc.amount, fc.currency)} işlendi`);
      } else if (fc?.reason === 'no_active_booking_or_folio') {
        toast.warning('Rezervasyon oluşturuldu ancak açık folyo yok — geç tahakkuk listesine eklendi');
      } else {
        toast.success('Rezervasyon oluşturuldu');
      }
      setShowBookingDialog(false);
      pendingKeyRef.current = null;
      await Promise.all([loadBookings(), loadLateCharges()]);
    } catch (err) {
      if (err?.response?.status === 409) {
        toast.error(displayErrorMessage(err?.response?.data?.detail || 'Bu kaynak seçilen zaman diliminde dolu'));
      } else {
        toast.error(displayErrorMessage(err?.response?.data?.detail || 'Rezervasyon oluşturulamadı'));
      }
    } finally {
      setSubmitting(false);
    }
  };

  const cancelBooking = async (bk) => {
    const ok = await confirmDialog({
      title: 'Rezervasyonu iptal et',
      description: `${KIND_LABELS[bk.kind] || 'Hizmet'} - ${bk.resource_name} rezervasyonu iptal edilsin mi?`,
    });
    if (!ok) return;
    try {
      await axios.delete(`/transfer-parking/bookings/${bk.id}`);
      toast.success('Rezervasyon iptal edildi');
      // Cancellation also closes a possible late-charge record. Refresh both
      // views together so the badge and table never expose stale receivables.
      await Promise.all([loadBookings(), loadLateCharges()]);
    } catch (err) {
      toast.error(displayErrorMessage(err?.response?.data?.detail || 'İptal başarısız'));
    }
  };

  const formatSchedule = (booking) => {
    const schedule = booking.schedule || {};
    if (booking.kind !== 'parking_spot') return formatDateTime(schedule.pickup_at);
    const firstDay = formatDay(schedule.start_date);
    const lastDay = formatDay(schedule.end_date || (schedule.num_days === 1 ? schedule.start_date : null));
    const days = Number(schedule.num_days);
    const range = firstDay === lastDay ? firstDay : `${firstDay} – ${lastDay}`;
    return days > 0 ? `${range} (${days} gün)` : range;
  };

  const refreshCurrentView = () => {
    if (tab === 'valet') return loadValet();
    if (tab === 'lpr') return loadLpr();
    if (tab === 'analytics') return loadAnalytics();
    return refreshAll();
  };

  return (
    <div className="p-6 space-y-6">
      <PageHeader
        title="Transfer ve Otopark"
        subtitle="Transfer araçlarını, park yerlerini ve hizmet tahsilatlarını yönetin."
        actions={(
          <Button variant="outline" onClick={refreshCurrentView} disabled={loading}>
            <RefreshCw className={`h-4 w-4 mr-2 ${loading ? 'animate-spin' : ''}`} />
            Yenile
          </Button>
        )}
      />

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="h-auto max-w-full flex-wrap justify-start">
          <TabsTrigger value="bookings">Rezervasyonlar</TabsTrigger>
          <TabsTrigger value="resources">Kaynaklar</TabsTrigger>
          <TabsTrigger value="late">
            Bekleyen Tahakkuklar
            {lateCharges.length > 0 && (
              <Badge variant="destructive" className="ml-2">{lateCharges.length}</Badge>
            )}
          </TabsTrigger>
          {hasFeature('parking', 'valet_service') && <TabsTrigger value="valet">Vale</TabsTrigger>}
          {hasFeature('parking', 'lpr_integration') && <TabsTrigger value="lpr">Plaka Tanıma</TabsTrigger>}
          {hasFeature('parking', 'parking_analytics') && <TabsTrigger value="analytics">Operasyon Özeti</TabsTrigger>}
        </TabsList>

        {/* ── Rezervasyonlar ── */}
        <TabsContent value="bookings" className="space-y-4">
          <div className="flex justify-end">
            <Button className="bg-black text-white" onClick={openBookingDialog}>
              <Plus className="h-4 w-4 mr-2" />
              Yeni Rezervasyon
            </Button>
          </div>
          <Card>
            <CardContent className="min-w-0 overflow-x-auto p-0">
              <table className="w-full text-sm">
                <thead className="border-b bg-muted/40">
                  <tr className="text-left">
                    <th className="p-3">Hizmet</th>
                    <th className="p-3">Kaynak</th>
                    <th className="p-3">Oda</th>
                    <th className="p-3">Misafir</th>
                    <th className="p-3">Tarih ve Saat</th>
                    <th className="p-3 text-right">Tutar</th>
                    <th className="p-3">Tahakkuk ve Tahsilat</th>
                    <th className="p-3">Durum</th>
                    <th className="p-3" />
                  </tr>
                </thead>
                <tbody>
                  {bookings.length === 0 && (
                    <tr><td colSpan={9} className="p-6 text-center text-muted-foreground">Rezervasyon yok</td></tr>
                  )}
                  {bookings.map((bk) => (
                    <tr key={bk.id} className="border-b last:border-0">
                      <td className="p-3">{KIND_LABELS[bk.kind] || 'Bilinmeyen hizmet'}</td>
                      <td className="p-3">{bk.resource_name}</td>
                      <td className="p-3">{bk.customer_type === 'external' ? 'Dış müşteri' : bk.room_number || '-'}</td>
                      <td className="p-3">{bk.guest_name || '-'}</td>
                      <td className="p-3">{formatSchedule(bk)}</td>
                      <td className="p-3 text-right">{money(bk.total, bk.currency)}</td>
                      <td className="p-3">
                        <Badge variant="outline">{paymentStatus(bk)}</Badge>
                      </td>
                      <td className="p-3">
                        <Badge variant={bk.status === 'reserved' ? 'default' : 'outline'}>
                          {BOOKING_LABELS[bk.status] || 'Durum bilinmiyor'}
                        </Badge>
                      </td>
                      <td className="p-3 text-right">
                        {bk.status === 'reserved' && bk.customer_type === 'external' && bk.payment_status !== 'refunded' && (
                          <Button size="sm" variant="outline" onClick={() => openSettlement(bk, bk.payment_status === 'paid')}>
                            {bk.payment_status === 'paid' ? 'Ödemeyi iade et' : 'Ödeme kaydet'}
                          </Button>
                        )}
                        {bk.status === 'reserved' && !(bk.customer_type === 'external' && bk.payment_status === 'paid') && (
                          <Button size="sm" variant="ghost" aria-label="Rezervasyonu iptal et" title="Rezervasyonu iptal et" onClick={() => cancelBooking(bk)}>
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </TabsContent>

        {/* ── Kaynaklar ── */}
        <TabsContent value="resources" className="space-y-4">
          <div className="flex justify-end">
            <Button
              className="bg-black text-white"
              onClick={() => { setResourceForm(EMPTY_RESOURCE); setShowResourceDialog(true); }}
              disabled={!canAddResource}
            >
              <Plus className="h-4 w-4 mr-2" />
              {canAddResource ? 'Yeni Kaynak' : 'Limit Doldu'}
            </Button>
          </div>
          <Card>
            <CardContent className="min-w-0 overflow-x-auto p-0">
              <table className="w-full text-sm">
                <thead className="border-b bg-muted/40">
                  <tr className="text-left">
                    <th className="p-3">Ad</th>
                    <th className="p-3">Hizmet</th>
                    <th className="p-3 text-right">Fiyat</th>
                    <th className="p-3">Kapasite</th>
                    <th className="p-3">Durum</th>
                    <th className="p-3" />
                  </tr>
                </thead>
                <tbody>
                  {resources.length === 0 && (
                    <tr><td colSpan={6} className="p-6 text-center text-muted-foreground">Kaynak yok</td></tr>
                  )}
                  {resources.map((r) => (
                    <tr key={r.id} className="border-b last:border-0">
                      <td className="p-3">{r.name}</td>
                      <td className="p-3">{KIND_LABELS[r.kind] || 'Bilinmeyen hizmet'}</td>
                      <td className="p-3 text-right">{money(r.price, r.currency)}{r.kind === 'parking_spot' ? ' /gün' : ' /sefer'}</td>
                      <td className="p-3">{r.capacity}</td>
                      <td className="p-3">
                        {r.active ? <Badge variant="default">Aktif</Badge> : <Badge variant="outline">Pasif</Badge>}
                      </td>
                      <td className="p-3 text-right">
                        {r.active && (
                          <Button size="sm" variant="ghost" onClick={() => deactivateResource(r)}>
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </TabsContent>

        {/* ── Geç Tahakkuk ── */}
        <TabsContent value="late" className="space-y-4">
          <Card>
            <CardContent className="min-w-0 overflow-x-auto p-0">
              <table className="w-full text-sm">
                <thead className="border-b bg-muted/40">
                  <tr className="text-left">
                    <th className="p-3">Hizmet</th>
                    <th className="p-3">Kaynak</th>
                    <th className="p-3">Oda</th>
                    <th className="p-3 text-right">Tutar</th>
                    <th className="p-3">Durum</th>
                  </tr>
                </thead>
                <tbody>
                  {lateCharges.length === 0 && (
                    <tr><td colSpan={5} className="p-6 text-center text-muted-foreground">Bekleyen tahakkuk kaydı yok</td></tr>
                  )}
                  {lateCharges.map((lc) => (
                    <tr key={lc.source_transport_booking_id} className="border-b last:border-0">
                      <td className="p-3">{KIND_LABELS[lc.kind] || 'Bilinmeyen hizmet'}</td>
                      <td className="p-3">{lc.resource_name || '-'}</td>
                      <td className="p-3">{lc.room_number || '-'}</td>
                      <td className="p-3 text-right">{money(lc.total, lc.currency)}</td>
                      <td className="p-3">
                        <Badge variant="outline" className="gap-1">
                          <AlertTriangle className="h-3 w-3" />
                          {CHARGE_LABELS[lc.status] || 'Durum bilinmiyor'}
                        </Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="valet" className="space-y-4">
          <div className="flex items-center justify-between">
            <p className="text-sm text-muted-foreground">Araç teslim alma, park etme ve geri getirme kuyruğu</p>
            <Button className="bg-black text-white" onClick={() => setShowValetDialog(true)}>
              <KeyRound className="h-4 w-4 mr-2" />Vale kaydı aç
            </Button>
          </div>
          <Card><CardContent className="p-0 overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="border-b bg-muted/40"><tr className="text-left">
                <th className="p-3">Plaka</th><th className="p-3">Misafir / Oda</th>
                <th className="p-3">Araç / Yer</th><th className="p-3">Durum</th><th className="p-3">İşlem</th>
              </tr></thead>
              <tbody>
                {valetTickets.length === 0 && <tr><td colSpan={5} className="p-6 text-center text-muted-foreground">Açık vale kaydı yok</td></tr>}
                {valetTickets.map(ticket => <tr key={ticket.id} className="border-b last:border-0">
                  <td className="p-3 font-semibold">{ticket.plate}</td>
                  <td className="p-3">{ticket.guest_name || '-'}{ticket.room_number ? ` · Oda ${ticket.room_number}` : ''}</td>
                  <td className="p-3">{ticket.vehicle_info || '-'}{ticket.parking_spot ? ` · ${ticket.parking_spot}` : ''}</td>
                  <td className="p-3"><Badge variant="outline">{VALET_LABELS[ticket.status] || 'Durum bilinmiyor'}</Badge></td>
                  <td className="p-3 flex flex-wrap gap-1">
                    {ticket.status === 'waiting' && <Button size="sm" variant="outline" onClick={() => setValetStatus(ticket, 'parked')}>Park edildi olarak işaretle</Button>}
                    {ticket.status === 'parked' && <Button size="sm" variant="outline" onClick={() => setValetStatus(ticket, 'requested')}>Aracı çağır</Button>}
                    {ticket.status === 'requested' && <Button size="sm" onClick={() => setValetStatus(ticket, 'delivered')}><CheckCircle2 className="h-4 w-4 mr-1" />Teslimi kaydet</Button>}
                  </td>
                </tr>)}
              </tbody>
            </table>
          </CardContent></Card>
        </TabsContent>

        <TabsContent value="lpr" className="space-y-4">
          <div className="flex items-center justify-between">
            <p className="text-sm text-muted-foreground">Kameradan gelen ve elle kaydedilen araç giriş ve çıkışlarını izleyin.</p>
            <Button className="bg-black text-white" onClick={() => setShowLprDialog(true)}>
              <ScanLine className="h-4 w-4 mr-2" />Elle geçiş kaydet
            </Button>
          </div>
          <Card><CardContent className="p-0 overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="border-b bg-muted/40"><tr className="text-left">
                <th className="p-3">Zaman</th><th className="p-3">Plaka</th><th className="p-3">Yön</th>
                <th className="p-3">Kamera</th><th className="p-3">Okuma güveni</th>
              </tr></thead>
              <tbody>
                {lprEvents.length === 0 && <tr><td colSpan={5} className="p-6 text-center text-muted-foreground">Plaka geçişi yok</td></tr>}
                {lprEvents.map(event => <tr key={event.id} className="border-b last:border-0">
                  <td className="p-3">{formatDateTime(event.occurred_at)}</td>
                  <td className="p-3 font-semibold">{event.plate}</td>
                  <td className="p-3"><Badge variant={event.direction === 'in' ? 'default' : 'outline'}>{event.direction === 'in' ? 'Giriş' : 'Çıkış'}</Badge></td>
                  <td className="p-3">{event.camera || 'Manuel'}</td>
                  <td className="p-3">{event.confidence == null ? '-' : `%${Math.round(event.confidence * 100)}`}</td>
                </tr>)}
              </tbody>
            </table>
          </CardContent></Card>
        </TabsContent>

        <TabsContent value="analytics" className="space-y-4">
          <div><Label htmlFor="parking-analytics-day">Dış müşteri ödemelerinin iş günü</Label><Input id="parking-analytics-day" type="date" value={analyticsDay} onChange={e => setPaymentDay(e.target.value)} /></div>
          {!analytics ? <Card><CardContent className="p-8 text-center text-muted-foreground">Operasyon özeti yüklenemedi</CardContent></Card> : <>
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
              {[
                ['Aktif Rezervasyon', analytics.bookings?.active || 0],
                ['Folyo Tahakkuku', analytics.bookings?.folio_charged || 0],
                ['Vale Kuyruğu', analytics.valet?.active || 0],
                ['Aktif hizmet tutarı', formatCurrencyBreakdown(
                  analytics.bookings?.revenue_by_currency,
                  analytics.bookings?.revenue || 0,
                  analytics.bookings?.currency || tenantCurrency,
                )],
              ].map(([label, value]) => <Card key={label}><CardContent className="p-5">
                <div className="flex items-center gap-2 text-muted-foreground text-sm"><BarChart3 className="h-4 w-4" />{label}</div>
                <div className="text-2xl font-bold mt-2">{value}</div>
              </CardContent></Card>)}
            </div>
            <Card><CardContent className="p-5 space-y-2"><h3 className="font-semibold">Dış müşteri ödeme defteri · {analytics.external_payment_business_date ? formatDay(analytics.external_payment_business_date) : 'Tüm günler'}</h3>
              {Object.entries(analytics.external_payments_by_currency || {}).length === 0 ? <p>Kayıtlı dış müşteri ödemesi yok.</p> : Object.entries(analytics.external_payments_by_currency || {}).map(([code, values]) => <div key={code} className="grid gap-2 md:grid-cols-5 text-sm">
                <p>Ödeme: <strong>{money(values.receipts, code)}</strong></p><p>İade: <strong>{money(values.refunds, code)}</strong></p>
                <p>Kalan tahsilat: <strong>{money(values.net_receipts, code)}</strong></p><p>Hizmet bedeli: <strong>{money(values.net_revenue, code)}</strong></p><p>KDV: <strong>{money(values.vat, code)}</strong></p>
              </div>)}
            </CardContent></Card>
            <Card><CardContent className="p-5 space-y-3">
              <h3 className="font-semibold">Otopark muhasebe aktarımı</h3>
              <p className="text-sm text-muted-foreground">Tahsilat ve iadeler ayrı fişlerle aktarılır. Önce tahsilatı, sonra bağlı iadeyi aktarın. Yeni para tahsil edilmez; oda hesabı değişmez.</p>
              {(analytics.external_payment_entries || []).map(payment => <div key={payment.id} className="flex flex-wrap items-center justify-between gap-2 border-t pt-2 text-sm">
                <span>{payment.kind === 'refund' ? 'İade' : 'Tahsilat'} · {payment.reference} · {money(payment.amount, payment.currency)}</span>
                {payment.gl?.status === 'posted' ? <span>{payment.gl.entry_no}</span> : payment.gl?.status === 'conflict' ? <span role="alert">{payment.gl.error}</span> :
                  <Button disabled={Boolean(glBusy)} onClick={() => postParkingGL(payment)}>{glBusy === payment.id ? 'Aktarılıyor…' : 'Muhasebeye aktar'}</Button>}
              </div>)}
            </CardContent></Card>
            <Card><CardContent className="p-5 grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
              <div>Park yeri <strong>{analytics.resources?.parking_spots || 0}</strong></div>
              <div>Transfer aracı <strong>{analytics.resources?.transfer_vehicles || 0}</strong></div>
              <div>Plaka girişi <strong>{analytics.lpr?.entries || 0}</strong></div>
              <div>Plaka çıkışı <strong>{analytics.lpr?.exits || 0}</strong></div>
            </CardContent></Card>
          </>}
        </TabsContent>
      </Tabs>

      {/* ── Kaynak Dialog ── */}
      <Dialog open={showResourceDialog} onOpenChange={setShowResourceDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Yeni Kaynak</DialogTitle>
          </DialogHeader>
          <div className="space-y-4">
            <div>
              <Label>Ad</Label>
              <Input
                value={resourceForm.name}
                onChange={(e) => setResourceForm((f) => ({ ...f, name: e.target.value }))}
                placeholder="VIP Araç / Otopark A1"
              />
            </div>
            <div>
              <Label>Tip</Label>
              <Select value={resourceForm.kind} onValueChange={(v) => setResourceForm((f) => ({ ...f, kind: v }))}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  {KIND_OPTIONS.map((k) => (
                    <SelectItem
                      key={k.value}
                      value={k.value}
                      disabled={
                        (k.value === 'transfer_vehicle' && !canAddVehicle) ||
                        (k.value === 'parking_spot' && !canAddSpot)
                      }
                    >
                      {k.label}
                      {k.value === 'transfer_vehicle' && !canAddVehicle && ' (Limit dolu)'}
                      {k.value === 'parking_spot' && !canAddSpot && ' (Limit dolu)'}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid grid-cols-2 gap-4">
              <div>
                <Label>Fiyat ({tenantCurrency} · {resourceForm.kind === 'parking_spot' ? '/gün' : '/sefer'})</Label>
                <Input
                  type="number" min="0" step="0.01"
                  value={resourceForm.price}
                  onChange={(e) => setResourceForm((f) => ({ ...f, price: e.target.value }))}
                />
              </div>
              <div>
                <Label>Kapasite</Label>
                <Input
                  type="number" min="1"
                  value={resourceForm.capacity}
                  onChange={(e) => setResourceForm((f) => ({ ...f, capacity: e.target.value }))}
                />
              </div>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowResourceDialog(false)}>İptal</Button>
            <Button className="bg-black text-white" onClick={saveResource} disabled={submitting}>{submitting ? 'Kaydediliyor...' : 'Kaydet'}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(settlement)} onOpenChange={open => { if (!open && !submitting) setSettlement(null); }}>
        <DialogContent><DialogHeader><DialogTitle>{settlement?.refund ? 'Otopark ödemesini iade et' : 'Dış müşteri otopark ödemesi'}</DialogTitle></DialogHeader>
          <p>{settlement?.booking.guest_name} · {money(settlement?.booking.total, settlement?.booking.currency)}</p>
          <p className="text-sm">Bu kayıt otopark hesabında tutulur; oda folyosuna yazılmaz. Kart ve banka işlemleri ayrıca kendi ödeme sisteminizde yapılır.</p>
          <Label htmlFor="parking-payment-method">Ödeme yöntemi</Label><select id="parking-payment-method" value={settlementMethod} disabled={submitting || settlement?.refund}
            onChange={e => setSettlementMethod(e.target.value)}><option value="cash">Nakit</option><option value="card">Kart</option><option value="bank_transfer">Banka havalesi</option></select>
          <Label htmlFor="parking-payment-reference">Ödeme / iade açıklaması</Label><Input id="parking-payment-reference" value={settlementReference} disabled={submitting}
            maxLength={240} onChange={e => setSettlementReference(e.target.value)} />
          <DialogFooter><Button variant="outline" disabled={submitting} onClick={() => setSettlement(null)}>Vazgeç</Button>
            <Button disabled={submitting || settlementReference.trim().length < 3} onClick={saveSettlement}>{settlement?.refund ? 'İadeyi kaydet' : 'Ödemeyi kaydet'}</Button></DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ── Rezervasyon Dialog ── */}
      <Dialog open={showBookingDialog} onOpenChange={setShowBookingDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Yeni Rezervasyon</DialogTitle>
          </DialogHeader>
          <div className="space-y-4">
            <div>
              <Label>Kaynak</Label>
              <Select
                value={bookingForm.resource_id}
                onValueChange={(v) => setBookingForm((f) => ({ ...f, resource_id: v }))}
              >
                <SelectTrigger><SelectValue placeholder="Kaynak seçin" /></SelectTrigger>
                <SelectContent>
                  {activeResources.map((r) => (
                    <SelectItem key={r.id} value={r.id}>
                      {KIND_LABELS[r.kind]} - {r.name} ({money(r.price, r.currency)})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div><Label htmlFor="parking-customer-type">Müşteri türü</Label><select id="parking-customer-type" className="border rounded p-2 w-full" value={bookingForm.customer_type}
              onChange={e => setBookingForm(f => ({ ...f, customer_type: e.target.value, room_number: '', booking_id: '' }))}>
              <option value="hotel_guest">Otelde konaklayan</option><option value="external" disabled={selectedKind !== 'parking_spot'}>Dış müşteri (otopark)</option>
            </select></div>
            <div className="grid grid-cols-2 gap-4">
              <div>
                <Label>Oda No</Label>
                <Input
                  disabled={bookingForm.customer_type === 'external'}
                  value={bookingForm.room_number}
                  onChange={(e) => setBookingForm((f) => ({ ...f, room_number: e.target.value }))}
                />
              </div>
              <div>
                <Label>Misafir adı (isteğe bağlı)</Label>
                <Input
                  value={bookingForm.guest_name}
                  onChange={(e) => setBookingForm((f) => ({ ...f, guest_name: e.target.value }))}
                />
              </div>
            </div>

            {selectedKind === 'parking_spot' && (
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <Label>Başlangıç Günü</Label>
                  <Input
                    type="date"
                    value={bookingForm.start_date}
                    onChange={(e) => setBookingForm((f) => ({ ...f, start_date: e.target.value }))}
                  />
                </div>
                <div>
                  <Label>Gün Sayısı</Label>
                  <Input
                    type="number" min="1"
                    value={bookingForm.num_days}
                    onChange={(e) => setBookingForm((f) => ({ ...f, num_days: e.target.value }))}
                  />
                </div>
              </div>
            )}

            {selectedKind === 'transfer_vehicle' && (
              <div>
                <Label>Transfer saati</Label>
                <Input
                  type="datetime-local"
                  value={bookingForm.pickup_at}
                  onChange={(e) => setBookingForm((f) => ({ ...f, pickup_at: e.target.value }))}
                />
              </div>
            )}

            <div className="space-y-2"><Label htmlFor="transport-vat-rate">Toplama dahil KDV (%)</Label><Input id="transport-vat-rate" inputMode="decimal" value={bookingForm.vat_rate} onChange={(e) => setBookingForm(f => ({ ...f, vat_rate: e.target.value }))} placeholder="Vergi oranını girin" /></div>
              <div>
              <Label>Not (isteğe bağlı)</Label>
              <Input
                value={bookingForm.note}
                onChange={(e) => setBookingForm((f) => ({ ...f, note: e.target.value }))}
              />
            </div>

            {selectedResource && (
              <div className="flex items-center gap-2 text-sm text-muted-foreground">
                <Receipt className="h-4 w-4" />
                Tahmini tutar:{' '}
                <span className="font-medium text-foreground">
                  {money(
                    selectedResource.price * (selectedKind === 'parking_spot' ? (parseInt(bookingForm.num_days, 10) || 1) : 1),
                    selectedResource.currency,
                  )}
                </span>
              </div>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowBookingDialog(false)}>İptal</Button>
            <Button className="bg-black text-white" onClick={submitBooking} disabled={submitting}>
              {submitting ? 'Kaydediliyor...' : 'Rezervasyon Oluştur'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={showValetDialog} onOpenChange={setShowValetDialog}>
        <DialogContent>
          <DialogHeader><DialogTitle>Yeni Vale Kaydı</DialogTitle></DialogHeader>
          <div className="grid grid-cols-2 gap-4">
            <div><Label>Plaka *</Label><Input value={valetForm.plate} onChange={(e) => setValetForm(f => ({ ...f, plate: e.target.value }))} placeholder="34ABC123" /></div>
            <div><Label>Oda No</Label><Input value={valetForm.room_number} onChange={(e) => setValetForm(f => ({ ...f, room_number: e.target.value }))} /></div>
            <div><Label>Misafir</Label><Input value={valetForm.guest_name} onChange={(e) => setValetForm(f => ({ ...f, guest_name: e.target.value }))} /></div>
            <div><Label>Araç Bilgisi</Label><Input value={valetForm.vehicle_info} onChange={(e) => setValetForm(f => ({ ...f, vehicle_info: e.target.value }))} placeholder="Marka / renk" /></div>
            <div><Label>Park Yeri</Label><Input value={valetForm.parking_spot} onChange={(e) => setValetForm(f => ({ ...f, parking_spot: e.target.value }))} /></div>
            <div><Label>Not</Label><Input value={valetForm.note} onChange={(e) => setValetForm(f => ({ ...f, note: e.target.value }))} /></div>
          </div>
          <DialogFooter><Button variant="outline" onClick={() => setShowValetDialog(false)}>İptal</Button><Button onClick={submitValet} disabled={submitting}>Kaydı Aç</Button></DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={showLprDialog} onOpenChange={setShowLprDialog}>
        <DialogContent>
          <DialogHeader><DialogTitle>Plaka Geçişi Kaydet</DialogTitle></DialogHeader>
          <div className="grid grid-cols-2 gap-4">
            <div><Label>Plaka *</Label><Input value={lprForm.plate} onChange={(e) => setLprForm(f => ({ ...f, plate: e.target.value }))} placeholder="34ABC123" /></div>
            <div><Label>Yön</Label><Select value={lprForm.direction} onValueChange={(v) => setLprForm(f => ({ ...f, direction: v }))}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="in">Giriş</SelectItem><SelectItem value="out">Çıkış</SelectItem></SelectContent></Select></div>
            <div><Label>Kamera</Label><Input value={lprForm.camera} onChange={(e) => setLprForm(f => ({ ...f, camera: e.target.value }))} placeholder="Ana kapı" /></div>
            <div><Label>Okuma güveni (0–1)</Label><Input type="number" min="0" max="1" step="0.01" value={lprForm.confidence} onChange={(e) => setLprForm(f => ({ ...f, confidence: e.target.value }))} /></div>
          </div>
          <DialogFooter><Button variant="outline" onClick={() => setShowLprDialog(false)}>İptal</Button><Button onClick={submitLpr} disabled={submitting}>Kaydet</Button></DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
};

export default TransferParkingPage;
