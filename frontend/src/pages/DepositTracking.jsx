import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect, useCallback } from 'react';
import DOMPurify from 'dompurify';
import axios from 'axios';
import { toast } from 'sonner';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { PageHeader } from '@/components/ui/page-header';
import { KpiCard } from '@/components/ui/kpi-card';
import { Loader2, Shield, Banknote, RefreshCw, Plus, RotateCcw, FileText, Search, X, ArrowDownCircle, ArrowUpCircle, Receipt, Info } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import {
  depositCurrency,
  depositTotalsByCurrency,
  formatDepositAmount,
  formatDepositTotals,
  normalizeDepositCurrency
} from '@/lib/depositCurrency';
import { depositGuestLabel, formatDepositDate } from '@/lib/depositDisplay';
import { submitDepositIntent } from '@/lib/depositIntent';
import { RESERVATION_EDIT_LOCK_HEADER, withReservationEditLock } from '@/lib/reservationEditLockManager';
import DepositIntentRecovery from '@/components/pms/DepositIntentRecovery';
const API = "";
export default function DepositTracking({
  user,
  tenant,
  onLogout
}) {
  const { t, i18n } = useTranslation();
  const [deposits, setDeposits] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [searchTerm, setSearchTerm] = useState('');
  const [filterStatus, setFilterStatus] = useState('all');

  // New Deposit Dialog
  const [showNewDeposit, setShowNewDeposit] = useState(false);
  const [newDepositData, setNewDepositData] = useState({
    booking_id: '',
    amount: '',
    method: 'cash',
    received_to_try_rate: '',
    reference: ''
  });
  const [savingDeposit, setSavingDeposit] = useState(false);
  const [bookingSearch, setBookingSearch] = useState('');
  const [bookingResults, setBookingResults] = useState([]);
  const [selectedBooking, setSelectedBooking] = useState(null);
  const [openDepositFolios, setOpenDepositFolios] = useState([]);
  const [depositFolio, setDepositFolio] = useState('');
  const [folioLoading, setFolioLoading] = useState(false);
  const [folioError, setFolioError] = useState('');
  const [searchingBookings, setSearchingBookings] = useState(false);

  // Refund Dialog
  const [showRefund, setShowRefund] = useState(false);
  const [refundTarget, setRefundTarget] = useState(null);
  const [refundData, setRefundData] = useState({
    amount: '',
    method: 'cash',
    reason: ''
  });
  const [savingRefund, setSavingRefund] = useState(false);

  // Invoice Dialog
  const [showInvoice, setShowInvoice] = useState(false);
  const [invoiceTarget, setInvoiceTarget] = useState(null);
  const [invoiceHtml, setInvoiceHtml] = useState('');
  const [generatingInvoice, setGeneratingInvoice] = useState(false);
  const headers = {};
  const loadDeposits = useCallback(async () => {
    setLoading(true);
    setLoadError('');
    try {
      const res = await axios.get(`/pms/deposits/all`, {
        headers
      });
      setDeposits(res.data.deposits || []);
    } catch (e) {
      setLoadError(displayErrorMessage(e.response?.data?.detail || 'Depozito kayıtları yüklenemedi.'));
    }
    setLoading(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mevcut davranış korunuyor; toplu temizlik turunda eklendi, niyet inceleme bekliyor
  }, []);
  useEffect(() => {
    loadDeposits();
  }, [loadDeposits]);
  useEffect(() => {
    let cancelled = false;
    setOpenDepositFolios([]); setDepositFolio(''); setFolioError('');
    if (!selectedBooking?.id) { setFolioLoading(false); return; }
    setFolioLoading(true);
    axios.get(`/pms/reservations/${selectedBooking.id}/full-detail`).then(res => {
      if (cancelled) return;
      const items = (res.data.folios || []).filter(f => f.status === 'open');
      setOpenDepositFolios(items);
      if (items.length === 1) setDepositFolio(items[0].id);
    }).catch(() => { if (!cancelled) setFolioError('Hedef folyolar doğrulanamadı. Rezervasyonu yeniden seçin.'); })
      .finally(() => { if (!cancelled) setFolioLoading(false); });
    return () => { cancelled = true; };
  }, [selectedBooking?.id]);

  // Search bookings for new deposit
  useEffect(() => {
    if (!bookingSearch || bookingSearch.length < 2) {
      setBookingResults([]);
      return;
    }
    const timer = setTimeout(async () => {
      setSearchingBookings(true);
      try {
        const res = await axios.get(`/pms/bookings?search=${encodeURIComponent(bookingSearch)}&limit=10`, {
          headers
        });
        setBookingResults(Array.isArray(res.data) ? res.data : res.data.bookings || []);
      } catch {
        setBookingResults([]);
      }
      setSearchingBookings(false);
    }, 300);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mevcut davranış korunuyor; toplu temizlik turunda eklendi, niyet inceleme bekliyor
  }, [bookingSearch]);
  const handleNewDeposit = async () => {
    if (!selectedBooking) {
      toast.error('Lütfen bir rezervasyon seçin');
      return;
    }
    if (folioLoading || folioError || (openDepositFolios.length > 1 && !depositFolio)) {
      toast.error(folioError || 'Depozitonun işleneceği folyoyu seçin'); return;
    }
    const amount = parseFloat(newDepositData.amount);
    if (!amount || amount <= 0) {
      toast.error('Geçerli bir tutar girin');
      return;
    }
    const foreign = normalizeDepositCurrency(selectedBooking.currency) !== 'TRY';
    if (foreign && (!(Number(newDepositData.received_to_try_rate) > 0) || !newDepositData.reference.trim())) {
      toast.error('Döviz depozitosu için kaynak TL kuru ve dekont/kur referansı girin'); return;
    }
    setSavingDeposit(true);
    try {
      await submitDepositIntent(selectedBooking.id, 'receive', {
        amount,
        folio_id: depositFolio || null,
        method: newDepositData.method,
        reference: newDepositData.reference || null,
        ...(foreign ? { received_to_try_rate: Number(newDepositData.received_to_try_rate) } : {})
      }, body => withReservationEditLock(selectedBooking.id, lock => axios.post(
        `/pms/reservations/${selectedBooking.id}/record-deposit`,
        body,
        { headers: { ...headers, [RESERVATION_EDIT_LOCK_HEADER]: lock.lockId } },
      )));
      toast.success('Depozito kaydedildi');
      setShowNewDeposit(false);
      setNewDepositData({
        booking_id: '',
        amount: '',
        method: 'cash',
        received_to_try_rate: '',
        reference: ''
      });
      setSelectedBooking(null);
      setBookingSearch('');
      loadDeposits();
    } catch (e) {
      toast.error(e?.isReservationEditLockError ? e.message : displayErrorMessage(e.response?.data?.detail || 'Depozito kaydedilemedi'));
    }
    setSavingDeposit(false);
  };
  const handleRefund = async () => {
    if (!refundTarget) return;
    const amount = parseFloat(refundData.amount);
    if (!amount || amount <= 0) {
      toast.error('Geçerli bir iade tutarı girin');
      return;
    }
    if (amount > refundTarget.amount - (refundTarget.refunded_amount || 0)) {
      toast.error('İade tutarı depozito bakiyesinden büyük olamaz');
      return;
    }
    setSavingRefund(true);
    try {
      await submitDepositIntent(refundTarget.booking_id, 'refund', {
        deposit_id: refundTarget.id,
        refund_amount: amount,
        refund_method: refundData.method,
        reason: refundData.reason || null
      }, body => withReservationEditLock(refundTarget.booking_id, lock => axios.post(
        `/pms/reservations/${refundTarget.booking_id}/refund-deposit`,
        body,
        { headers: { ...headers, [RESERVATION_EDIT_LOCK_HEADER]: lock.lockId } },
      )));
      toast.success('Depozito iadesi başarılı');
      setShowRefund(false);
      setRefundTarget(null);
      setRefundData({
        amount: '',
        method: 'cash',
        reason: ''
      });
      loadDeposits();
    } catch (e) {
      toast.error(e?.isReservationEditLockError ? e.message : displayErrorMessage(e.response?.data?.detail || 'İade işlemi başarısız'));
    }
    setSavingRefund(false);
  };
  const handleGenerateInvoice = async deposit => {
    setInvoiceTarget(deposit);
    setShowInvoice(true);
    setGeneratingInvoice(true);
    try {
      const res = await withReservationEditLock(deposit.booking_id, lock => axios.post(`/pms/reservations/${deposit.booking_id}/generate-invoice`, {
        selected_charge_ids: [],
        billing_name: deposit.guest_name || null
      }, {
        headers: { ...headers, [RESERVATION_EDIT_LOCK_HEADER]: lock.lockId }
      }));
      // XSS guard: sanitize backend-generated invoice HTML before rendering.
      // ALLOW_DATA_ATTR: false prevents data-* attribute exfiltration.
      // FORCE_BODY: true ensures top-level tags (html/head/body) are stripped.
      const rawHtml = res.data.invoice_html || res.data.html || '';
      const clean = DOMPurify.sanitize(rawHtml, {
        USE_PROFILES: {
          html: true
        },
        FORCE_BODY: true,
        ALLOW_DATA_ATTR: false
      });
      setInvoiceHtml(clean);
    } catch (e) {
      toast.error('Fatura oluşturulamadı');
      setInvoiceHtml('');
    }
    setGeneratingInvoice(false);
  };
  const printInvoice = () => {
    const win = window.open('', '_blank');
    if (win) {
      // invoiceHtml is already sanitized at fetch time; re-sanitize defensively
      // since document.write() bypasses React's HTML escaping entirely.
      const safe = DOMPurify.sanitize(invoiceHtml, {
        USE_PROFILES: {
          html: true
        },
        FORCE_BODY: true
      });
      win.document.write(safe);
      win.document.close();
      setTimeout(() => win.print(), 500);
    }
  };

  // Filtering
  const filtered = deposits.filter(d => {
    if (filterStatus !== 'all' && d.status !== filterStatus) return false;
    if (searchTerm) {
      const term = searchTerm.toLowerCase();
      return (d.guest_name || '').toLowerCase().includes(term) || (d.room_number || '').toLowerCase().includes(term) || (d.booking_id || '').toLowerCase().includes(term);
    }
    return true;
  });
  const activeTotals = depositTotalsByCurrency(deposits.filter(d => d.status !== 'refunded'), d => Number(d.amount || 0) - Number(d.refunded_amount || 0));
  const refundedTotals = depositTotalsByCurrency(deposits, d => d.refunded_amount != null ? d.refunded_amount : d.status === 'refunded' ? d.amount : 0);
  return <>
      <div className="p-4 md:p-6 space-y-5 max-w-7xl mx-auto">
        <PageHeader icon={Shield} iconClassName="text-emerald-600" title={t('cm.pages_DepositTracking.depozito_folio_yonetimi')} subtitle={t('cm.pages_DepositTracking.depozito_kaydi_iade_islemi_ve_fatura_olu')} actions={<>
              <Button variant="outline" size="sm" onClick={loadDeposits} data-testid="refresh-deposits-btn">
                <RefreshCw className="w-4 h-4 mr-1.5" /> {t('cm.pages_DepositTracking.yenile')}
              </Button>
              <Button size="sm" onClick={() => setShowNewDeposit(true)} data-testid="new-deposit-btn">
                <Plus className="w-4 h-4 mr-1.5" /> {t('cm.pages_DepositTracking.yeni_depozito')}
              </Button>
            </>} />

        <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 p-4 dark:border-emerald-800 dark:bg-emerald-950/30" data-testid="deposit-folio-explanation">
          <div className="flex items-start gap-3">
            <div className="mt-0.5 rounded-lg bg-white p-2 text-emerald-700 shadow-sm">
              <Info className="h-4 w-4" />
            </div>
            <div className="space-y-1">
              <p className="font-semibold text-slate-900">Depozito rezervasyona nasıl yansır?</p>
              <p className="text-sm leading-6 text-slate-600">
                Rezervasyon için ön ödeme aldığınızda bu ekranı kullanın. Kayıt, rezervasyon kartındaki Depozito sekmesinde ve misafir folyosunda ödeme olarak görünür. İade, folyoda ters ödeme olarak görünür ve kalan bakiyeyi artırır.
              </p>
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <KpiCard icon={ArrowDownCircle} label={t('cm.pages_DepositTracking.aktif_depozitolar')} value={formatDepositTotals(activeTotals, i18n.language)} sub={`${deposits.filter(d => d.status === 'received').length} kayıt`} intent="success" />
          <KpiCard icon={ArrowUpCircle} label={t('cm.pages_DepositTracking.iade_edilen')} value={formatDepositTotals(refundedTotals, i18n.language)} sub={`${deposits.filter(d => d.status === 'refunded').length} iade`} intent="warning" />
          <KpiCard icon={Receipt} label="Toplam depozito kaydı" value={deposits.length} sub={`${deposits.length} işlem`} intent="info" />
        </div>

        {loadError && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 p-3 text-sm text-red-700" role="alert">
            <span>{loadError}</span>
            <Button type="button" variant="outline" size="sm" onClick={loadDeposits}>Yeniden dene</Button>
          </div>
        )}

        {/* Filters */}
        <div className="flex items-center gap-3 flex-wrap">
          <div className="relative flex-1 max-w-sm">
            <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" />
            <Input placeholder={t('cm.pages_DepositTracking.misafir_oda_no_veya_rezervasyon_ara')} value={searchTerm} onChange={e => setSearchTerm(e.target.value)} className="pl-9 h-9" data-testid="deposit-search-input" />
          </div>
          <Select value={filterStatus} onValueChange={setFilterStatus}>
            <SelectTrigger className="w-[160px] h-9" data-testid="deposit-status-filter">
              <SelectValue placeholder={t('cm.pages_DepositTracking.durum')} />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{t('cm.pages_DepositTracking.tum_durumlar')}</SelectItem>
              <SelectItem value="received">{t('cm.pages_DepositTracking.aktif')}</SelectItem>
              <SelectItem value="partially_refunded">{t('cm.pages_DepositTracking.kismi_iade')}</SelectItem>
              <SelectItem value="refunded">{t('cm.pages_DepositTracking.iade_edildi')}</SelectItem>
            </SelectContent>
          </Select>
        </div>

        {/* Deposits Table */}
        {loading ? <div className="flex items-center justify-center py-16"><Loader2 className="w-8 h-8 animate-spin text-gray-400" /></div> : filtered.length === 0 ? <div className="text-center py-16 text-gray-400">
            <Shield className="w-12 h-12 mx-auto mb-3 opacity-50" />
            <p className="text-lg font-medium">
              {searchTerm || filterStatus !== 'all' ? 'Eşleşen depozito bulunamadı' : 'Henüz depozito yok'}
            </p>
          </div> : <div className="border rounded-xl overflow-hidden bg-white" data-testid="deposits-table">
            <table className="w-full text-sm">
              <thead className="bg-gray-50 border-b">
                <tr>
                  <th className="text-left py-3 px-4 font-semibold text-xs text-gray-500 uppercase">{t('cm.pages_DepositTracking.misafir')}</th>
                  <th className="text-left py-3 px-4 font-semibold text-xs text-gray-500 uppercase">{t('cm.pages_DepositTracking.oda')}</th>
                  <th className="text-left py-3 px-4 font-semibold text-xs text-gray-500 uppercase">{t('cm.pages_DepositTracking.yontem')}</th>
                  <th className="text-right py-3 px-4 font-semibold text-xs text-gray-500 uppercase">{t('cm.pages_DepositTracking.tutar')}</th>
                  <th className="text-left py-3 px-4 font-semibold text-xs text-gray-500 uppercase">{t('cm.pages_DepositTracking.durum_074f4')}</th>
                  <th className="text-left py-3 px-4 font-semibold text-xs text-gray-500 uppercase">{t('cm.pages_DepositTracking.tarih')}</th>
                  <th className="text-left py-3 px-4 font-semibold text-xs text-gray-500 uppercase">Kaydeden</th>
                  <th className="text-center py-3 px-4 font-semibold text-xs text-gray-500 uppercase">{t('cm.pages_DepositTracking.islemler')}</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((d, i) => <tr key={d.id || i} className="border-t hover:bg-gray-50" data-testid={`deposit-row-${d.id || i}`}>
                    <td className="py-3 px-4 font-medium text-gray-800">
                      <span className={d.guest_name ? '' : 'text-amber-700'}>{depositGuestLabel(d)}</span>
                      {!d.guest_name && d.booking_id && <span className="mt-0.5 block text-[11px] font-normal text-gray-500">Rezervasyon: {d.booking_id}</span>}
                    </td>
                    <td className="py-3 px-4">{d.room_number || '-'}</td>
                    <td className="py-3 px-4">
                      <div className="flex items-center gap-1.5">
                        <Banknote className="w-3.5 h-3.5 text-gray-400" />
                        {d.method === 'cash' ? 'Nakit' : d.method === 'card' ? 'Kart' : d.method === 'bank_transfer' ? 'Havale' : d.method || '-'}
                      </div>
                    </td>
                    <td className="py-3 px-4 text-right font-bold text-gray-800">{formatDepositAmount(d.amount, d.currency, i18n.language)}</td>
                    <td className="py-3 px-4">
                      <Badge className={`text-xs ${d.status === 'refunded' ? 'bg-red-100 text-red-700' : d.status === 'partially_refunded' ? 'bg-amber-100 text-amber-700' : 'bg-emerald-100 text-emerald-700'}`}>
                        {d.status === 'refunded' ? 'İade Edildi' : d.status === 'partially_refunded' ? 'Kısmi İade' : 'Aktif'}
                      </Badge>
                    </td>
                    <td className="py-3 px-4 text-xs text-gray-500">{formatDepositDate(d.created_at, i18n.language)}</td>
                    <td className="py-3 px-4 text-xs text-gray-500">{d.recorded_by || '-'}</td>
                    <td className="py-3 px-4">
                      <div className="flex items-center justify-center gap-1">
                        {d.status !== 'refunded' && <Button variant="ghost" size="sm" className="h-7 text-xs text-amber-600 hover:text-amber-700 hover:bg-amber-50" onClick={() => {
                    setRefundTarget(d);
                    setRefundData({
                      amount: String(d.amount - (d.refunded_amount || 0)),
                      method: 'cash',
                      reason: ''
                    });
                    setShowRefund(true);
                  }} data-testid={`refund-btn-${d.id}`} aria-label={`Depozito iade işlemini aç - ${d.guest_name || 'misafir'}`}>
                            <RotateCcw className="w-3 h-3 mr-1" /> {t('cm.pages_DepositTracking.iade')}
                          </Button>}
                        {d.booking_id && <Button variant="ghost" size="sm" className="h-7 text-xs text-blue-600 hover:text-blue-700 hover:bg-blue-50" onClick={() => handleGenerateInvoice(d)} data-testid={`invoice-btn-${d.id}`} aria-label={`Rezervasyon faturasını aç - ${depositGuestLabel(d)}`}>
                            <FileText className="w-3 h-3 mr-1" /> Fatura
                          </Button>}
                      </div>
                    </td>
                  </tr>)}
              </tbody>
            </table>
          </div>}
      </div>

      {/* New Deposit Dialog */}
      <Dialog open={showNewDeposit} onOpenChange={setShowNewDeposit}>
        <DialogContent className="sm:max-w-md" data-testid="new-deposit-dialog">
          <DialogHeader>
            <DialogTitle>{t('cm.pages_DepositTracking.yeni_depozito_kaydi')}</DialogTitle>
            <DialogDescription>{t('cm.pages_DepositTracking.bir_rezervasyon_secin_ve_depozito_tutari')}</DialogDescription>
          </DialogHeader>

          <div className="space-y-4">
            {/* Booking Search */}
            {selectedBooking && <DepositIntentRecovery bookingId={selectedBooking.id} onRecovered={loadDeposits} />}
            {!selectedBooking ? <div>
                <Label className="text-sm">{t('cm.pages_DepositTracking.rezervasyon_ara')}</Label>
                <div className="relative mt-1">
                  <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" />
                  <Input placeholder={t('cm.pages_DepositTracking.misafir_adi_oda_no_veya_rezervasyon_id')} value={bookingSearch} onChange={e => setBookingSearch(e.target.value)} className="pl-9" data-testid="deposit-booking-search" />
                  {searchingBookings && <Loader2 className="w-4 h-4 animate-spin absolute right-3 top-1/2 -translate-y-1/2 text-gray-400" />}
                </div>
                {bookingResults.length > 0 && <div className="mt-2 border rounded-lg max-h-[200px] overflow-y-auto" data-testid="booking-search-results">
                    {bookingResults.map(b => <button key={b.id} className="w-full text-left px-3 py-2 hover:bg-blue-50 border-b last:border-b-0 text-sm" onClick={() => {
                setSelectedBooking(b);
                setBookingSearch('');
                setBookingResults([]);
              }} data-testid={`booking-result-${b.id}`}>
                        <div className="font-medium text-gray-800">{b.guest_name || 'Misafir'}</div>
                        <div className="text-xs text-gray-500">
                          {t('cm.pages_DepositTracking.oda_99a58')} {b.room_number || '-'} | {(b.check_in || '').toString().slice(0, 10)} - {(b.check_out || '').toString().slice(0, 10)}
                        </div>
                      </button>)}
                  </div>}
              </div> : <div className="bg-blue-50 border border-blue-200 rounded-lg p-3 flex items-start justify-between" data-testid="selected-booking-card">
                <div>
                  <div className="font-medium text-blue-800">{selectedBooking.guest_name || 'Misafir'}</div>
                  <div className="text-xs text-blue-600">
                    {t('cm.pages_DepositTracking.oda_99a58')} {selectedBooking.room_number || '-'} {t('cm.pages_DepositTracking.tutar_48fcf')} {formatDepositAmount(selectedBooking.total_amount, selectedBooking.currency, i18n.language)}
                  </div>
                </div>
                <Button variant="ghost" size="sm" className="h-6 w-6 p-0" onClick={() => setSelectedBooking(null)} aria-label="Seçili rezervasyonu kaldır">
                  <X className="w-4 h-4" />
                </Button>
              </div>}

            <div>
              <Label className="text-sm">Depozito Tutarı ({normalizeDepositCurrency(selectedBooking?.currency)})</Label>
              <Input type="number" step="0.01" min="0" placeholder="0.00" value={newDepositData.amount} onChange={e => setNewDepositData(prev => ({
              ...prev,
              amount: e.target.value
            }))} className="mt-1" data-testid="deposit-amount-input" />
            </div>

            {folioLoading && <p role="status">Hedef folyolar kontrol ediliyor…</p>}
            {selectedBooking && normalizeDepositCurrency(selectedBooking.currency) !== 'TRY' && <div>
              <Label htmlFor="deposit-source-rate">Kaynak TL kuru (1 {normalizeDepositCurrency(selectedBooking.currency)})</Label>
              <Input id="deposit-source-rate" type="number" step="any" min="0" value={newDepositData.received_to_try_rate || ''}
                onChange={e => setNewDepositData(prev => ({ ...prev, received_to_try_rate: e.target.value }))} />
            </div>}
            {folioError && <p role="alert" className="text-red-700">{folioError}</p>}
            {openDepositFolios.length > 1 && <div>
              <Label htmlFor="deposit-target-folio">Hedef folyo</Label>
              <select id="deposit-target-folio" className="mt-1 w-full rounded border p-2" value={depositFolio} onChange={e => setDepositFolio(e.target.value)}>
                <option value="">Folyo seçin</option>
                {openDepositFolios.map(f => <option key={f.id} value={f.id}>{f.folio_number || f.id} · {f.folio_type || 'Misafir'}</option>)}
              </select>
            </div>}

            <div>
              <Label className="text-sm">{t('cm.pages_DepositTracking.odeme_yontemi')}</Label>
              <Select value={newDepositData.method} onValueChange={v => setNewDepositData(prev => ({
              ...prev,
              method: v
            }))}>
                <SelectTrigger className="mt-1" data-testid="deposit-method-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="cash">Nakit</SelectItem>
                  <SelectItem value="card">{t('cm.pages_DepositTracking.kredi_karti')}</SelectItem>
                  <SelectItem value="bank_transfer">Banka Havalesi</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div>
              <Label className="text-sm">Referans (Opsiyonel)</Label>
              <Input placeholder={t('cm.pages_DepositTracking.dekont_no_islem_referansi')} value={newDepositData.reference} onChange={e => setNewDepositData(prev => ({
              ...prev,
              reference: e.target.value
            }))} className="mt-1" data-testid="deposit-reference-input" />
            </div>
          </div>

          <DialogFooter>
            <Button variant="outline" onClick={() => setShowNewDeposit(false)}>{t('cm.pages_DepositTracking.iptal')}</Button>
            <Button onClick={handleNewDeposit} disabled={savingDeposit || !selectedBooking || folioLoading || Boolean(folioError) || (openDepositFolios.length > 1 && !depositFolio)} data-testid="save-deposit-btn">
              {savingDeposit ? <Loader2 className="w-4 h-4 animate-spin mr-1.5" /> : <Plus className="w-4 h-4 mr-1.5" />}
              {t('cm.pages_DepositTracking.depozito_kaydet')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Refund Dialog */}
      <Dialog open={showRefund} onOpenChange={setShowRefund}>
        <DialogContent className="sm:max-w-md" data-testid="refund-dialog">
          <DialogHeader>
            <DialogTitle>{t('cm.pages_DepositTracking.depozito_iadesi')}</DialogTitle>
            <DialogDescription>
              {refundTarget && `${refundTarget.guest_name || 'Misafir'} - ${formatDepositAmount(refundTarget.amount, refundTarget.currency, i18n.language)} depozito`}
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4">
            {refundTarget && <DepositIntentRecovery bookingId={refundTarget.booking_id} onRecovered={loadDeposits} />}
            <div>
              <Label className="text-sm">İade Tutarı ({depositCurrency(refundTarget)})</Label>
              <Input type="number" step="0.01" min="0" max={refundTarget ? refundTarget.amount - (refundTarget.refunded_amount || 0) : 0} value={refundData.amount} onChange={e => setRefundData(prev => ({
              ...prev,
              amount: e.target.value
            }))} className="mt-1" data-testid="refund-amount-input" />
              {refundTarget && <p className="text-xs text-gray-500 mt-1">
                  Maks: {formatDepositAmount((refundTarget.amount || 0) - (refundTarget.refunded_amount || 0), refundTarget.currency, i18n.language)}
                </p>}
            </div>

            <div>
              <Label className="text-sm">{t('cm.pages_DepositTracking.iade_yontemi')}</Label>
              <Select value={refundData.method} onValueChange={v => setRefundData(prev => ({
              ...prev,
              method: v
            }))}>
                <SelectTrigger className="mt-1" data-testid="refund-method-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="cash">Nakit</SelectItem>
                  <SelectItem value="card">{t('cm.pages_DepositTracking.kredi_karti_839d5')}</SelectItem>
                  <SelectItem value="bank_transfer">Banka Havalesi</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div>
              <Label className="text-sm">{t('cm.pages_DepositTracking.iade_nedeni_opsiyonel')}</Label>
              <Input placeholder={t('cm.pages_DepositTracking.iade_nedeni')} value={refundData.reason} onChange={e => setRefundData(prev => ({
              ...prev,
              reason: e.target.value
            }))} className="mt-1" data-testid="refund-reason-input" />
            </div>
          </div>

          <DialogFooter>
            <Button variant="outline" onClick={() => setShowRefund(false)}>{t('cm.pages_DepositTracking.iptal_25174')}</Button>
            <Button className="bg-amber-600 hover:bg-amber-700 text-white" onClick={handleRefund} disabled={savingRefund} data-testid="confirm-refund-btn">
              {savingRefund ? <Loader2 className="w-4 h-4 animate-spin mr-1.5" /> : <RotateCcw className="w-4 h-4 mr-1.5" />}
              {t('cm.pages_DepositTracking.iade_onayla')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Invoice Dialog */}
      <Dialog open={showInvoice} onOpenChange={setShowInvoice}>
        <DialogContent className="sm:max-w-3xl max-h-[90vh] overflow-y-auto" data-testid="invoice-dialog">
          <DialogHeader>
            <DialogTitle>{t('cm.pages_DepositTracking.fatura_onizleme')}</DialogTitle>
            <DialogDescription>
              {invoiceTarget && `${invoiceTarget.guest_name || 'Misafir'} - Rezervasyon Faturası`}
            </DialogDescription>
          </DialogHeader>

          {generatingInvoice ? <div className="flex items-center justify-center py-12">
              <Loader2 className="w-8 h-8 animate-spin text-gray-400" />
              <span className="ml-3 text-gray-500">{t('cm.pages_DepositTracking.fatura_olusturuluyor')}</span>
            </div> : invoiceHtml ? <div className="border rounded-lg overflow-hidden" dangerouslySetInnerHTML={{
          __html: invoiceHtml
        }} data-testid="invoice-preview" /> : <div className="text-center py-8 text-gray-400">
              {t('cm.pages_DepositTracking.fatura_olusturulamadi')}
            </div>}

          <DialogFooter>
            <Button variant="outline" onClick={() => setShowInvoice(false)}>{t('cm.pages_DepositTracking.kapat')}</Button>
            {invoiceHtml && <Button className="bg-blue-600 hover:bg-blue-700 text-white" onClick={printInvoice} data-testid="print-invoice-btn">
                <FileText className="w-4 h-4 mr-1.5" /> {t('cm.pages_DepositTracking.yazdir')}
              </Button>}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>;
}
