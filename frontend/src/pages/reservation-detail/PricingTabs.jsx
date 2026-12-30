import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect, useRef } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Pencil, Check, Loader2, Plus, Receipt, ArrowRightLeft, Clock, Lock, Gift, X } from 'lucide-react';
import { API, fmtDate, fmtCurrency, fmtTs, FormField, SelectField } from './helpers';
import EarlyLateChargeModal from '@/components/EarlyLateChargeModal';
import { useTranslation } from 'react-i18next';
import { calculateFinancialLine, parseMoney, parseQuantity } from '@/lib/financialInput';
import { serviceTimingLabel } from '@/lib/folioPresentation';

const parseDecimalInput = value => parseMoney(value) ?? Number.NaN;

export const distributeTotalAcrossEditableRates = (rates, total, isLocked = () => false) => {
  const totalValue = parseDecimalInput(total);
  const editableIndexes = rates.map((rate, index) => isLocked(rate) ? -1 : index).filter(index => index >= 0);
  if (!Number.isFinite(totalValue) || totalValue <= 0 || editableIndexes.length === 0) return null;

  const targetCents = Math.round(totalValue * 100);
  const lockedCents = rates.reduce((sum, rate) => sum + (isLocked(rate) ? Math.round((parseDecimalInput(rate.rate) || 0) * 100) : 0), 0);
  const distributableCents = targetCents - lockedCents;
  if (distributableCents < editableIndexes.length) return null;

  const centsPerNight = Math.floor(distributableCents / editableIndexes.length);
  let remainder = distributableCents % editableIndexes.length;
  return rates.map((rate, index) => {
    if (!editableIndexes.includes(index)) return rate;
    const cents = centsPerNight + (remainder-- > 0 ? 1 : 0);
    return { ...rate, rate: (cents / 100).toFixed(2) };
  });
};

export const filterDailyRatesForStay = (dailyRates = [], booking = {}) => {
  const checkIn = String(booking?.check_in || '').slice(0, 10);
  const checkOut = String(booking?.check_out || '').slice(0, 10);
  if (!checkIn || !checkOut || checkOut <= checkIn) return dailyRates;
  return dailyRates.filter(rate => {
    const date = String(rate?.date || '').slice(0, 10);
    return date >= checkIn && date < checkOut;
  });
};

const addCalendarDay = dateValue => {
  const [year, month, day] = dateValue.split('-').map(Number);
  const next = new Date(Date.UTC(year, month - 1, day + 1));
  return next.toISOString().slice(0, 10);
};

export const completeDailyRatesForStay = (dailyRates = [], booking = {}) => {
  const checkIn = String(booking?.check_in || '').slice(0, 10);
  const checkOut = String(booking?.check_out || '').slice(0, 10);
  if (!checkIn || !checkOut || checkOut <= checkIn) return dailyRates;

  const expectedDates = [];
  for (let date = checkIn; date < checkOut; date = addCalendarDay(date)) expectedDates.push(date);

  const ratesByDate = new Map();
  filterDailyRatesForStay(dailyRates, booking).forEach(rate => {
    const date = String(rate?.date || '').slice(0, 10);
    if (date && !ratesByDate.has(date)) ratesByDate.set(date, rate);
  });
  const missingDates = expectedDates.filter(date => !ratesByDate.has(date));
  if (!missingDates.length) return expectedDates.map(date => ratesByDate.get(date));

  const targetCents = Math.round((Number(booking?.total_amount) || 0) * 100);
  const knownCents = [...ratesByDate.values()].reduce(
    (sum, rate) => sum + Math.round((parseDecimalInput(rate?.rate) || 0) * 100),
    0,
  );
  const remainingCents = targetCents - knownCents;
  const minimumTotal = booking?.is_complimentary ? 0 : missingDates.length;
  let distributableCents = remainingCents;
  if (remainingCents < minimumTotal) {
    const baseRateCents = Math.round((Number(booking?.base_rate) || 0) * 100);
    const averageKnownCents = ratesByDate.size ? Math.round(knownCents / ratesByDate.size) : 0;
    const averageStayCents = expectedDates.length ? Math.round(targetCents / expectedDates.length) : 0;
    const fallbackCents = Math.max(
      baseRateCents || averageKnownCents || averageStayCents,
      booking?.is_complimentary ? 0 : 1,
    );
    distributableCents = fallbackCents * missingDates.length;
  }

  const centsPerNight = Math.floor(distributableCents / missingDates.length);
  let remainder = distributableCents % missingDates.length;
  missingDates.forEach(date => {
    const cents = centsPerNight + (remainder-- > 0 ? 1 : 0);
    ratesByDate.set(date, {
      date,
      rate: (cents / 100).toFixed(2),
      generated: true,
      generated_reason: 'missing_daily_rate',
    });
  });
  return expectedDates.map(date => ratesByDate.get(date));
};

export function DailyRatesTab({
  dailyRates,
  booking,
  onRefresh,
  readOnly = false,
  businessDate,
  summary = {},
}) {
  const currency = booking?.currency || "TRY";
  const {
    t
  } = useTranslation();
  const [editMode, setEditMode] = useState(false);
  const [rates, setRates] = useState([]);
  const [totalInput, setTotalInput] = useState('');
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [showCompForm, setShowCompForm] = useState(false);
  const [compReason, setCompReason] = useState('');
  const [compMode, setCompMode] = useState('entire_stay');
  const bookingCheckIn = booking?.check_in;
  const bookingCheckOut = booking?.check_out;
  const stayRange = { check_in: bookingCheckIn, check_out: bookingCheckOut };
  const applicableDailyRates = completeDailyRatesForStay(dailyRates, { ...booking, ...stayRange });
  useEffect(() => {
    const stayRates = completeDailyRatesForStay(dailyRates, {
      ...booking,
      check_in: bookingCheckIn,
      check_out: bookingCheckOut,
    });
    setRates(stayRates);
    setTotalInput(stayRates.reduce((sum, rate) => sum + (parseDecimalInput(rate.rate) || 0), 0).toFixed(2));
  }, [dailyRates, booking, bookingCheckIn, bookingCheckOut]);
  const normalizedBusinessDate = String(businessDate || '').slice(0, 10);
  const isClosedRate = rate => Boolean(normalizedBusinessDate && String(rate?.date || '').slice(0, 10) < normalizedBusinessDate);
  const anyEditable = rates.some(rate => !isClosedRate(rate));
  const hasClosedRates = rates.some(isClosedRate);
  const hasCompletedRates = rates.some(rate => rate?.generated_reason === 'missing_daily_rate');
  const isComplimentary = Boolean(booking?.is_complimentary);
  const hasCompTreatment = isComplimentary || Boolean(booking?.is_partially_complimentary);
  const hasComplimentaryTotalDrift = isComplimentary && Number(booking?.total_amount || 0) > 0;
  const ratesTotal = rates.reduce((sum, rate) => sum + (parseDecimalInput(rate.rate) || 0), 0);
  const originalTotal = applicableDailyRates.reduce((sum, rate) => sum + (parseDecimalInput(rate.rate) || 0), 0);
  const paidTotal = Number(summary?.total_payments ?? summary?.paid_amount ?? summary?.prepayment_total ?? booking?.paid_amount ?? 0) || 0;
  const remainingAfterChange = Math.max(0, ratesTotal - paidTotal);
  const beginEditing = () => {
    setSaveError('');
    setTotalInput(ratesTotal.toFixed(2));
    setEditMode(true);
  };
  const cancelEditing = () => {
    setRates(applicableDailyRates);
    setTotalInput(originalTotal.toFixed(2));
    setSaveError('');
    setEditMode(false);
  };
  const handleTotalChange = event => {
    const value = event.target.value;
    setTotalInput(value);
    const distributed = distributeTotalAcrossEditableRates(rates, value, isClosedRate);
    if (distributed) setRates(distributed);
  };
  const handleReconcileComplimentaryTotal = async () => {
    setSaving(true);
    try {
      await axios.post(`/pms/reservations/${booking.id}/reconcile-complimentary-total`);
      toast.success('Comp konaklama tutarı düzeltildi');
      onRefresh?.();
    } catch (e) {
      toast.error(displayErrorMessage('Düzeltme yapılamadı: ' + (e.response?.data?.detail || e.message)));
    } finally {
      setSaving(false);
    }
  };
  const handleSave = async () => {
    setSaveError('');
    const requestedTotal = parseDecimalInput(totalInput);
    if (!Number.isFinite(requestedTotal) || Math.round(requestedTotal * 100) !== Math.round(ratesTotal * 100)) {
      const message = 'Toplam tutar açık gecelere dağıtılamadı; kapalı gecelerin toplamından büyük bir tutar girin';
      setSaveError(message);
      toast.error(message);
      return;
    }
    if (rates.some(rate => !Number.isFinite(parseDecimalInput(rate.rate)) || parseDecimalInput(rate.rate) <= 0)) {
      setSaveError('Günlük fiyat sıfırdan büyük olmalıdır');
      toast.error('Günlük fiyat sıfırdan büyük olmalıdır');
      return;
    }
    setSaving(true);
    try {
      const payloadRates = rates.map(r => ({ ...r, rate: parseDecimalInput(r.rate) }));
      await axios.put(`/pms/reservations/${booking.id}/daily-rates`, {
        rates: payloadRates
      });
      toast.success('Günlük fiyatlar güncellendi');
      setEditMode(false);
      onRefresh?.();
    } catch (e) {
      const detail = e.response?.status === 404
        ? 'Günlük fiyat güncelleme servisi bulunamadı. Uygulamanın backend sürümü güncel olmayabilir.'
        : (e.response?.data?.detail || e.message);
      setSaveError(detail);
      toast.error(displayErrorMessage('İşlem Hatası: ' + detail));
    }
    setSaving(false);
  };
  const handleComplimentary = async () => {
    const reason = compReason.trim();
    if (reason.length < 3) {
      toast.error('Comp gerekçesi en az 3 karakter olmalı');
      return;
    }
    setSaving(true);
    try {
      const response = await axios.post(`/pms/reservations/${booking.id}/apply-complimentary-plan`, { reason, mode: compMode });
      const adjustment = Number(response.data?.adjustment_amount || 0);
      const successMessages = {
        entire_stay: adjustment > 0
          ? `Tüm konaklama Comp yapıldı; kapanmış geceler için ${fmtCurrency(adjustment, currency)} finansal düzeltme oluşturuldu`
          : 'Tüm konaklama Comp yapıldı',
        open_nights: 'Açık ve kalan geceler Comp yapıldı',
        closed_nights_adjustment: `Kapanmış geceler için ${fmtCurrency(adjustment, currency)} finansal düzeltme oluşturuldu`,
      };
      toast.success(successMessages[compMode]);
      setShowCompForm(false);
      setCompReason('');
      onRefresh?.();
    } catch (e) {
      toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message)));
    }
    setSaving(false);
  };
  return <div data-testid="daily-rates-tab" className="space-y-3">
      <div className="flex items-center justify-between">
        <span className="text-sm font-semibold text-gray-700">{t('cm.pages_reservationdetail_PricingTabs.gunluk_fiyatlar')}</span>
        <div className="flex items-center gap-2">
          {!isComplimentary && <Button size="sm" variant="outline" onClick={() => setShowCompForm(value => !value)} disabled={saving || readOnly || (!anyEditable && !hasClosedRates)} className="h-7 text-xs border-amber-300 text-amber-800 hover:bg-amber-50" title={readOnly ? 'Geçmiş rezervasyonlar salt okunurdur' : 'Açık geceleri Comp yap veya kapanmış geceler için finansal düzeltme oluştur'}>
              <Gift className="w-3 h-3 mr-1" />
              Comp Ver
            </Button>}
          {editMode && <Button size="sm" variant="ghost" onClick={cancelEditing} disabled={saving} className="h-7 text-xs">Vazgeç</Button>}
          <Button size="sm" variant="outline" onClick={() => editMode ? handleSave() : beginEditing()} disabled={saving || readOnly || !anyEditable || hasCompTreatment} className="h-7 text-xs" title={hasCompTreatment ? 'Comp uygulanmış geceler normal fiyat düzenleme akışından değiştirilemez' : readOnly ? 'Geçmiş rezervasyonlar salt okunurdur' : !anyEditable ? 'Night Audit ile kapanmış günlerin fiyatı değiştirilemez' : undefined}>
            {saving ? <Loader2 className="w-3 h-3 animate-spin mr-1" /> : editMode ? <Check className="w-3 h-3 mr-1" /> : <Pencil className="w-3 h-3 mr-1" />}
            {editMode ? 'Kaydet' : 'Düzenle'}
          </Button>
        </div>
      </div>
      {(isComplimentary || booking?.is_partially_complimentary) && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-900" data-testid="complimentary-summary">
          <div className="flex items-center gap-1.5 font-medium"><Gift className="h-4 w-4" /> {isComplimentary ? 'Tüm Konaklama Comp' : 'Kısmi Comp / Finansal Düzeltme'}</div>
          {booking?.complimentary_reason && <p className="mt-0.5 text-xs text-emerald-800">Gerekçe: {booking.complimentary_reason}</p>}
          {booking?.complimentary_original_total > 0 && <p className="mt-0.5 text-xs text-emerald-800">Raporlanan konaklama değeri: {fmtCurrency(booking.complimentary_original_total, currency)}</p>}
        </div>}
      {hasComplimentaryTotalDrift && <div className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-950" data-testid="complimentary-total-drift">
          <p>Comp konaklamada {fmtCurrency(booking.total_amount, currency)} tutar hatalı görünüyor. Tahakkuk, ödeme veya fatura yoksa güvenli düzeltme yapılabilir.</p>
          <Button type="button" size="sm" variant="outline" onClick={handleReconcileComplimentaryTotal} disabled={saving || readOnly} className="mt-2 border-amber-400 text-amber-950">Comp konaklama tutarını düzelt</Button>
        </div>}
      {showCompForm && <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 space-y-2" data-testid="complimentary-form">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-sm font-semibold text-amber-950">Rezervasyonu comp yap</p>
              <p className="text-xs text-amber-800">Kapanmış iş günleri değiştirilmez. Gerekirse misafir folyosuna izlenebilir finansal düzeltme eklenir.</p>
            </div>
            <Button type="button" variant="ghost" size="icon" className="h-6 w-6" aria-label="Comp formunu kapat" onClick={() => setShowCompForm(false)}><X className="h-4 w-4" /></Button>
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-medium text-amber-950" htmlFor="complimentary-mode">Comp işlemi</label>
              <select id="complimentary-mode" value={compMode} onChange={event => setCompMode(event.target.value)} disabled={saving} className="h-9 w-full rounded-md border border-amber-300 bg-white px-3 text-sm">
                <option value="entire_stay">Tüm konaklamayı Comp yap</option>
                <option value="open_nights">Yalnızca açık/kalan geceleri Comp yap</option>
                <option value="closed_nights_adjustment">Kapanmış geceler için finansal düzeltme oluştur</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-amber-950" htmlFor="complimentary-reason">Komp gerekçesi</label>
              <Input id="complimentary-reason" value={compReason} onChange={event => setCompReason(event.target.value)} placeholder="Comp gerekçesi (zorunlu)" maxLength={500} disabled={saving} />
            </div>
          </div>
          <p className="text-xs text-amber-800">{
            compMode === 'entire_stay'
              ? 'Açık geceler sıfırlanır; kapanmış gecelerin tahakkuku değiştirilmeden karşı finansal düzeltme oluşturulur.'
              : compMode === 'open_nights'
                ? 'Sadece henüz Night Audit ile kapanmamış geceler sıfırlanır; geçmiş gelir korunur.'
                : 'Günlük fiyatlar değişmez; yalnız kapanmış gecelerin oda tahakkuku kadar gerekçeli folyo indirimi oluşturulur.'
          }</p>
          <div className="flex justify-end gap-2">
            <Button type="button" size="sm" variant="outline" onClick={() => setShowCompForm(false)} disabled={saving}>Vazgeç</Button>
            <Button type="button" size="sm" onClick={handleComplimentary} disabled={saving} className="bg-amber-600 hover:bg-amber-700">{saving && <Loader2 className="mr-1 h-3 w-3 animate-spin" />}Comp Olarak Kaydet</Button>
          </div>
        </div>}
      {readOnly && <p className="text-xs text-slate-500">Geçmiş veya tamamlanmış rezervasyonlarda fiyat değiştirilemez.</p>}
      {!readOnly && hasClosedRates && <p className="text-xs text-slate-500">Night Audit ile kapanan tarihler kilitlidir; yalnızca açık iş günü ve sonrası düzenlenebilir.</p>}
      {hasCompletedRates && <div className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-sm text-blue-900" data-testid="completed-daily-rates-notice">Eksik gece fiyatı rezervasyon toplamına göre tamamlandı. Kaydettiğinizde fiyat planına kalıcı olarak işlenir.</div>}
      <div className="border rounded-lg overflow-hidden">
        <table className="w-full text-sm">
          <thead className="bg-gray-50"><tr><th className="text-left py-2 px-3 text-xs text-gray-500 font-medium">{t('cm.pages_reservationdetail_PricingTabs.tarih')}</th><th className="text-right py-2 px-3 text-xs text-gray-500 font-medium">Fiyat ({currency === 'TRY' ? 'TL' : currency})</th></tr></thead>
          <tbody>
            {rates.map((r, i) => <tr key={r.id || i} className="border-t">
                <td className="py-2 px-3 text-gray-700">{fmtDate(r.date)}</td>
                <td className="py-2 px-3 text-right">
                  {editMode && !isClosedRate(r) ? <Input aria-label={`${fmtDate(r.date)} gece fiyatı`} type="text" inputMode="decimal" value={r.rate} onChange={e => {
                const u = [...rates];
                u[i] = {
                  ...u[i],
                  rate: e.target.value
                };
                setRates(u);
                setTotalInput(u.reduce((sum, rate) => sum + (parseDecimalInput(rate.rate) || 0), 0).toFixed(2));
              }} className="h-7 text-sm text-right w-24 ml-auto" /> : <span className="inline-flex items-center justify-end gap-1.5 font-medium text-gray-800">{editMode && isClosedRate(r) && <><Lock className="h-3 w-3 text-slate-400" /><span className="sr-only">Gün sonu kapalı</span></>}{fmtCurrency(r.rate, currency)}</span>}
                </td>
              </tr>)}
          </tbody>
          <tfoot className="bg-gray-50 border-t-2"><tr><td className="py-2 px-3 font-semibold">{t('cm.pages_reservationdetail_PricingTabs.toplam')}</td><td className="py-2 px-3 text-right font-bold">{editMode ? <Input aria-label="Toplam konaklama fiyatı" type="text" inputMode="decimal" value={totalInput} onChange={handleTotalChange} className="h-8 w-32 ml-auto text-right font-bold" /> : fmtCurrency(ratesTotal, currency)}</td></tr></tfoot>
        </table>
      </div>
      {editMode && <div className="grid grid-cols-3 gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs" data-testid="rate-change-summary">
        <div><span className="block text-slate-500">Yeni konaklama</span><strong className="text-slate-900">{fmtCurrency(ratesTotal, currency)}</strong>{Math.round(originalTotal * 100) !== Math.round(ratesTotal * 100) && <span className="mt-0.5 block text-amber-700">Önceki: {fmtCurrency(originalTotal, currency)}</span>}</div>
        <div><span className="block text-slate-500">Tahsil edilen</span><strong className="text-emerald-700">{fmtCurrency(paidTotal, currency)}</strong></div>
        <div><span className="block text-slate-500">Kaydetme sonrası kalan</span><strong className={remainingAfterChange > 0.01 ? 'text-rose-700' : 'text-emerald-700'}>{fmtCurrency(remainingAfterChange, currency)}</strong></div>
      </div>}
      {saveError && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">{saveError}</div>}
      {editMode && <p className="text-xs text-slate-500">Toplam tutar değiştirildiğinde açık gecelere kuruş farkı bırakmadan eşit dağıtılır. Night Audit ile kapanan geceler korunur.</p>}
    </div>;
}
export function ExtraChargesTab({
  extra_charges,
  charges,
  booking,
  onRefresh,
  allBookings,
  readOnly = false,
  onOpenEarlyLate,
  businessDate,
}) {
  const currency = booking?.currency || "TRY";
  const {
    t
  } = useTranslation();
  const [showAdd, setShowAdd] = useState(false);
  const [showSplit, setShowSplit] = useState(null);
  const splitIntent = useRef(null);
  const [elDirection, setElDirection] = useState(null);
  const [form, setForm] = useState({
    description: '',
    category: 'other',
    amount: '',
    quantity: '1',
    input_currency: currency === 'TRY' ? 'TRY' : currency,
    service_date: null, service_time: '', vat_rate: '',
  });
  // The hotel's open day is offered until the operator picks another one; before
  // arrival the first possible service day is the arrival date.
  const businessDay = String(businessDate || '').slice(0, 10);
  const arrivalDay = String(booking?.check_in || '').slice(0, 10);
  const serviceDate = form.service_date ?? (businessDay && arrivalDay > businessDay ? arrivalDay : businessDay);
  const [exchangeRates, setExchangeRates] = useState({});
  const [ratesLoading, setRatesLoading] = useState(false);
  const [ratesError, setRatesError] = useState('');
  const [splitForm, setSplitForm] = useState({
    target_booking_id: '',
    split_amount: '',
    reason: ''
  });
  const [loading, setLoading] = useState(false);
  const [voidingId, setVoidingId] = useState(null);
  const [formError, setFormError] = useState('');
  const isFullComp = booking?.is_complimentary && booking?.complimentary_scope === 'full';
  const lifecycleStatus = String(booking?.status || '').toLowerCase();
  const canAddEarlyCheckin = ['pending', 'confirmed', 'guaranteed'].includes(lifecycleStatus);
  const canAddLateCheckout = ['checked_in', 'in_house'].includes(lifecycleStatus);
  const allCharges = [...(extra_charges || []), ...(charges || [])].filter(c => !c.voided);
  const cats = {
    room_service: 'Oda Servisi',
    room: 'Oda',
    food: 'Yemek',
    beverage: 'İçecek',
    minibar: 'Minibar',
    spa: 'SPA',
    laundry: 'Çamaşır',
    parking: 'Otopark',
    telephone: 'Telefon',
    transfer: 'Transfer',
    other: 'Diğer'
  };
  useEffect(() => {
    setShowAdd(false);
    setForm({
      description: '',
      category: 'other',
      amount: '',
      quantity: '1',
      input_currency: currency === 'TRY' ? 'TRY' : currency,
      service_date: null, service_time: '', vat_rate: '',
    });
  }, [booking?.id, currency]);

  const normalizedInputCurrency = form.input_currency === 'TL' ? 'TRY' : form.input_currency;
  const bookingToTry = currency === 'TRY' ? 1 : Number(exchangeRates[currency]);
  const inputToTry = normalizedInputCurrency === 'TRY' ? 1 : Number(exchangeRates[normalizedInputCurrency]);
  const extraExchangeRate = normalizedInputCurrency === currency
    ? 1
    : inputToTry / bookingToTry;
  const unitAmount = parseMoney(form.amount);
  const quantity = parseQuantity(form.quantity);
  const enteredLine = calculateFinancialLine({ unitAmount, quantity });
  const enteredTotal = Number.isFinite(unitAmount) && Number.isFinite(quantity)
    ? enteredLine.total
    : Number.NaN;
  const convertedTotal = Number.isFinite(extraExchangeRate) ? calculateFinancialLine({ unitAmount: enteredTotal, quantity: 1, exchangeRate: extraExchangeRate }).accountingTotal : null;
  const inputCurrencyLabel = normalizedInputCurrency === 'TRY' ? 'TL' : normalizedInputCurrency;
  const buttonAmountLabel = normalizedInputCurrency === currency
    ? fmtCurrency(Number.isFinite(enteredTotal) ? enteredTotal : 0, currency)
    : `${fmtCurrency(Number.isFinite(enteredTotal) ? enteredTotal : 0, normalizedInputCurrency)} (${fmtCurrency(Number.isFinite(convertedTotal) ? convertedTotal : 0, currency)})`;

  const fetchExchangeRates = async () => {
    if (Object.keys(exchangeRates).length) return;
    setRatesLoading(true);
    setRatesError('');
    try {
      const response = await axios.get('/exchange-rates', { timeout: 10000 });
      if (!response.data?.rates) throw new Error('Kur bilgisi bulunamadı');
      setExchangeRates(response.data.rates);
    } catch (_error) {
      setRatesError('Güncel kur alınamadı. Farklı para birimiyle ek ücret girilemez.');
    } finally {
      setRatesLoading(false);
    }
  };
  const handleAdd = async () => {
    const amount = unitAmount;
    if (!form.description.trim() || !Number.isFinite(amount) || amount < 0 || !Number.isFinite(quantity) || quantity <= 0) {
      const message = 'Açıklama, sıfır veya üzeri tutar ve sıfırdan büyük adet zorunlu';
      setFormError(message);
      toast.error(message);
      return;
    }
    if (form.vat_rate === '' || (!Number.isFinite(Number(form.vat_rate)) || Number(form.vat_rate) < 0 || Number(form.vat_rate) > 100)) {
      setFormError('Ürün/hizmet KDV oranını girin (0–100). Boş oranla kayıt oluşturulamaz.');
      return;
    }
    if (!serviceDate || (form.category === 'spa' && !form.service_time)) {
      setFormError('Hizmet tarihini girin. Spa hizmetlerinde saat de gereklidir.');
      return;
    }
    if (normalizedInputCurrency !== currency && (!Number.isFinite(extraExchangeRate) || extraExchangeRate <= 0)) {
      const message = 'Güncel kur alınmadan farklı para birimiyle ek ücret kaydedilemez';
      setFormError(message);
      toast.error(message);
      return;
    }
    setFormError('');
    setLoading(true);
    try {
      await axios.post(`/pms/reservations/${booking.id}/add-extra-charge`, {
        ...form,
        amount,
        quantity,
        vat_rate: form.vat_rate === '' ? null : Number(form.vat_rate),
        input_currency: normalizedInputCurrency,
        exchange_rate: extraExchangeRate,
        service_date: serviceDate,
        service_time: form.service_time || null,
      });
      toast.success(amount === 0 || isFullComp ? 'Komp / ikram kaydı eklendi' : 'Ekstra ücret eklendi');
      setShowAdd(false);
      setForm({
        description: '',
        category: 'other',
        amount: '',
        quantity: '1',
        input_currency: currency === 'TRY' ? 'TRY' : currency,
        service_date: null, service_time: '', vat_rate: '',
      });
      onRefresh?.();
    } catch (e) {
      const message = 'İşlem Hatası: ' + (e.response?.data?.detail || e.message);
      setFormError(message);
      toast.error(message);
    }
    setLoading(false);
  };
  const handleSplit = async chargeId => {
    const splitAmount = parseMoney(splitForm.split_amount);
    if (!Number.isFinite(splitAmount) || splitAmount <= 0 || !splitForm.target_booking_id) {
      toast.error('Tutar ve hedef seçimi zorunlu');
      return;
    }
    setLoading(true);
    try {
      const payload = {
        charge_id: chargeId,
        target_booking_id: splitForm.target_booking_id,
        split_amount: splitAmount,
        reason: splitForm.reason
      };
      const fingerprint = JSON.stringify(payload);
      if (splitIntent.current?.fingerprint !== fingerprint) {
        splitIntent.current = { fingerprint, requestId: crypto.randomUUID() };
      }
      await axios.post(`/pms/reservations/${booking.id}/split-charge`, {
        ...payload,
        request_id: splitIntent.current.requestId,
      });
      splitIntent.current = null;
      toast.success('Masraf bölündü');
      setShowSplit(null);
      setSplitForm({
        target_booking_id: '',
        split_amount: '',
        reason: ''
      });
      onRefresh?.();
    } catch (e) {
      toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message)));
    }
    setLoading(false);
  };
  const handleVoid = async charge => {
    const chargeCurrency = charge.currency || currency;
    const reason = window.prompt(
      `${fmtCurrency(charge.total ?? charge.charge_amount ?? charge.amount, chargeCurrency)} tutarındaki ek ücreti iptal etme nedenini yazın:`,
    );
    if (reason === null) return;
    if (reason.trim().length < 3) {
      toast.error('İptal nedeni en az 3 karakter olmalı');
      return;
    }
    setVoidingId(charge.id);
    try {
      await axios.post(`/pms/reservations/${booking.id}/extra-charges/${charge.id}/void`, {
        reason: reason.trim(),
      });
      toast.success('Ek ücret iptal edildi');
      onRefresh?.();
    } catch (e) {
      toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message)));
    } finally {
      setVoidingId(null);
    }
  };
  return <div data-testid="extra-charges-tab" className="space-y-3">
      <div className="flex items-center justify-between">
        <span className="text-sm font-semibold text-gray-700">{t('cm.pages_reservationdetail_PricingTabs.ek_ucretler')}</span>
        <div className="flex gap-1.5">
          {!readOnly && <>
            {canAddEarlyCheckin && <Button size="sm" variant="outline" onClick={() => (onOpenEarlyLate || setElDirection)('early_checkin')} className="h-7 text-xs"><Clock className="w-3 h-3 mr-1" /> {t('cm.pages_reservationdetail_PricingTabs.erken_giris')}</Button>}
            {canAddLateCheckout && <Button size="sm" variant="outline" onClick={() => (onOpenEarlyLate || setElDirection)('late_checkout')} className="h-7 text-xs"><Clock className="w-3 h-3 mr-1" /> {t('cm.pages_reservationdetail_PricingTabs.gec_cikis')}</Button>}
            <Button size="sm" onClick={() => setShowAdd(!showAdd)} className="h-7 text-xs bg-amber-600 hover:bg-amber-700 text-white"><Plus className="w-3 h-3 mr-1" /> {t('cm.pages_reservationdetail_PricingTabs.ekle')}</Button>
          </>}
        </div>
      </div>
      <EarlyLateChargeModal open={!!elDirection} onClose={() => setElDirection(null)} bookingId={booking?.id} direction={elDirection || 'early_checkin'} defaultHour={elDirection === 'late_checkout' ? 14 : 10} serviceDate={String(elDirection === 'late_checkout' ? booking?.check_out || '' : booking?.check_in || '').slice(0, 10)} onApplied={onRefresh} />
      {showAdd && <div className="border rounded-lg p-4 bg-amber-50/50 space-y-3">
          <div className="flex items-center justify-between rounded-md border border-amber-200 bg-white px-3 py-2 text-sm">
            <span className="font-medium text-slate-700">Rezervasyon para birimi</span>
            <span className="rounded-full bg-amber-100 px-3 py-1 font-bold text-amber-800">{currency === 'TRY' ? 'TL' : currency}</span>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <FormField label={t('cm.pages_reservationdetail_PricingTabs.aciklama')} value={form.description} onChange={v => setForm(p => ({
          ...p,
          description: v
        }))} placeholder="Örnek: Minibar" />
            <SelectField label="Kategori" value={form.category} onChange={v => setForm(p => ({
          ...p,
          category: v
            }))} options={Object.entries(cats)} />
            <SelectField label="Girdiğiniz para birimi" value={form.input_currency} onChange={v => {
              setForm(p => ({ ...p, input_currency: v }));
              if ((v === 'TL' ? 'TRY' : v) !== currency) void fetchExchangeRates();
            }} options={[[currency, currency === 'TRY' ? 'TL (Türk Lirası)' : currency], ...['TRY', 'EUR', 'USD', 'GBP', 'CHF'].filter(code => code !== currency).map(code => [code, code === 'TRY' ? 'TL (Türk Lirası)' : code])]} />
            <FormField label={`Birim tutar (${inputCurrencyLabel})`} type="text" inputMode="decimal" hint="KDV dahil birim fiyat. KDV ayrıca eklenmez. En fazla iki ondalık basamak." value={form.amount} onChange={v => setForm(p => ({
          ...p,
          amount: v
        }))} />
            <FormField label="Adet" type="text" inputMode="decimal" hint="En fazla üç ondalık basamak." value={form.quantity} onChange={v => setForm(p => ({
          ...p,
          quantity: v
        }))} />
            <FormField label="KDV oranı (%)" type="number" hint="Ürün/hizmetin tanımlı KDV oranı zorunludur. Geçerli sıfır oranı açıkça 0 olarak girin; boş alan sıfır sayılmaz." value={form.vat_rate} onChange={v => setForm(p => ({ ...p, vat_rate: v }))} />
            <FormField label="Hizmet tarihi" type="date" value={serviceDate} onChange={v => setForm(p => ({ ...p, service_date: v }))} />
            <FormField label="Hizmet saati" type="time" hint="Otelin yerel saati. Spa için zorunlu; bilinmiyorsa diğer hizmetlerde boş bırakın." value={form.service_time} onChange={v => setForm(p => ({ ...p, service_time: v }))} />
          </div>
          {normalizedInputCurrency !== currency && <div className="rounded-md border border-blue-200 bg-blue-50 px-3 py-2 text-sm text-blue-800">
            {ratesLoading ? 'Güncel kur alınıyor…' : Number.isFinite(convertedTotal) && convertedTotal > 0 ? `${form.amount || 0} ${inputCurrencyLabel} × ${form.quantity || 1} = ${fmtCurrency(convertedTotal, currency)} olarak folyoya yansır.` : 'Tutar girildiğinde rezervasyon para birimi karşılığı gösterilir.'}
          </div>}
          {Number.isFinite(enteredTotal) && enteredTotal >= 0 && <p className="text-xs font-medium text-slate-700" data-testid="extra-charge-total-preview">
            {form.amount || 0} {inputCurrencyLabel} × {form.quantity || 0} = {fmtCurrency(enteredTotal, normalizedInputCurrency)}
          </p>}
          {ratesError && <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">{ratesError}</div>}
          <p className="text-xs text-amber-800">{isFullComp ? `Tam ikram kapsamında girdiğiniz tutar yalnızca ikram değeri olarak saklanır; bakiyeye 0 ${currency === 'TRY' ? 'TL' : currency} yansır.` : `0 ${currency === 'TRY' ? 'TL' : currency} girilen kalemler bakiyeyi etkilemeden ikram olarak kaydedilir.`}</p>
          {formError && <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">{formError}</div>}
          <div className="flex gap-2">
            <Button size="sm" onClick={handleAdd} disabled={loading || ratesLoading} className="bg-amber-600 hover:bg-amber-700 text-white h-8 text-xs">{loading ? <Loader2 className="w-3 h-3 animate-spin" /> : isFullComp ? 'İkramı kaydet' : `${buttonAmountLabel} Ekle`}</Button>
            <Button size="sm" variant="ghost" onClick={() => setShowAdd(false)} className="h-8 text-xs">{t('cm.pages_reservationdetail_PricingTabs.iptal')}</Button>
          </div>
        </div>}
      <div className="space-y-2">
        {allCharges.length === 0 ? <div className="text-center py-6 text-gray-400 text-sm">{t('cm.pages_reservationdetail_PricingTabs.ek_ucret_bulunmuyor')}</div> : allCharges.map((c, i) => <div key={c.id || i} className="border rounded-lg p-3 relative">
              <div className="flex items-center gap-3">
                <div className="w-8 h-8 bg-amber-100 rounded-full flex items-center justify-center"><Receipt className="w-4 h-4 text-amber-600" /></div>
                <div className="flex-1">
                  <div className="text-sm font-medium">{c.description || c.charge_name || '-'}</div>
                  <div className="mt-1 text-xs text-slate-600">{serviceTimingLabel(c)}</div>
                  <div className="text-xs text-gray-400">{cats[c.category || c.charge_category] || ''} {c.is_complimentary && <span className="font-medium text-emerald-600">Komp / İkram</span>} {c.complimentary_original_amount > 0 && <span className="text-slate-500">Liste değeri: {fmtCurrency(c.complimentary_original_amount, currency)}</span>} {c.entered_currency && c.entered_currency !== (c.currency || currency) && <span className="ml-1 text-blue-600">Girilen: {fmtCurrency(c.entered_total ?? c.entered_amount, c.entered_currency)} · Kur: {Number(c.exchange_rate || 0).toFixed(4)}</span>} {c.split_from_booking_id && <span className="text-blue-500">{t('cm.pages_reservationdetail_PricingTabs.aktarildi')}</span>}</div>
                </div>
                <div className="text-sm font-bold text-amber-700">{fmtCurrency(c.total ?? c.charge_amount ?? c.amount, c.currency || currency)}</div>
                {!readOnly && c.id && (extra_charges || []).some(extra => extra.id === c.id) && <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => handleVoid(c)}
                  disabled={voidingId === c.id}
                  className="h-7 px-2 text-xs text-rose-600 hover:bg-rose-50 hover:text-rose-700"
                  aria-label={`${c.description || c.charge_name || 'Ek ücret'} kaydını iptal et`}
                  title="Ek ücreti iptal et"
                >{voidingId === c.id ? <Loader2 className="w-3 h-3 animate-spin" /> : <X className="w-3 h-3" />}</Button>}
                {!readOnly && !c.is_complimentary && <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setShowSplit(showSplit === c.id ? null : c.id)}
                  className="h-7 px-2 text-xs text-blue-600"
                  aria-label={`${c.description || c.charge_name || 'Masraf'} masrafını böl`}
                  title="Masrafı böl"
                ><ArrowRightLeft className="w-3 h-3" /></Button>}
              </div>
              {showSplit === c.id && <div className="mt-3 border-t pt-3 space-y-2">
                  <div className="text-xs font-semibold text-gray-700">{t('cm.pages_reservationdetail_PricingTabs.masraf_bol')}</div>
                  <div className="grid grid-cols-3 gap-2">
                    <FormField label={t('cm.pages_reservationdetail_PricingTabs.tutar')} type="number" value={splitForm.split_amount} onChange={v => setSplitForm(p => ({
              ...p,
              split_amount: v
            }))} />
                    <SelectField label={t('cm.pages_reservationdetail_PricingTabs.hedef_oda')} value={splitForm.target_booking_id} onChange={v => setSplitForm(p => ({
              ...p,
              target_booking_id: v
            }))} options={[['', 'Seçiniz...'], ...(allBookings || []).filter(b => b.id !== booking.id && ['confirmed', 'guaranteed', 'checked_in'].includes(b.status) && (b.currency || 'TRY') === currency && !(b.is_complimentary && b.complimentary_scope === 'full')).map(b => [b.id, `${b.room_number || ''} - ${b.guest_name || b.id?.slice(0, 8)}`])]} />
                    <div className="flex items-end">
                      <Button size="sm" onClick={() => handleSplit(c.id)} disabled={loading} className="w-full h-8 text-xs bg-blue-600">{t('cm.pages_reservationdetail_PricingTabs.bol')}</Button>
                    </div>
                  </div>
                  <div>
                    <label htmlFor={`service-split-reason-${c.id}`} className="text-xs font-medium">Aktarım gerekçesi</label>
                    <Input id={`service-split-reason-${c.id}`} value={splitForm.reason} onChange={e => setSplitForm(p => ({ ...p, reason: e.target.value }))} className="h-8 text-sm" />
                  </div>
                </div>}
            </div>)}
      </div>
    </div>;
}
