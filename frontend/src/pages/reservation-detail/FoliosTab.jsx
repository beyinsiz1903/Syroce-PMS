import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { lazy, Suspense, useMemo, useState, useEffect, useCallback } from 'react';
import { folioPaymentLabel, isNonCashPayment, isRefundPayment, signedFolioPayment } from '@/lib/folioPayments';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import {
  CreditCard, ArrowRightLeft, Building2, DollarSign, ArrowDownUp,
  Plus, Receipt, FileText, Loader2, Split, Printer
} from 'lucide-react';
import { Checkbox } from '@/components/ui/checkbox';
import { Label } from '@/components/ui/label';
import { Input } from '@/components/ui/input';
import { Select as UiSelect, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { API, fmtCurrency, fmtTs, SummaryCard, FormField, SelectField, FormPanel } from './helpers';
import { reservationPaymentSummary } from './paymentSummary';
import { UnpostedRoomBreakdown } from './UnpostedRoomBreakdown';
import { isMoneyInput, parseMoneyInput } from '@/lib/moneyInput';
import { parseExchangeRate, parseMoney } from '@/lib/financialInput';
import { submitCariAgencyIntent, submitCariReconciliationIntent } from '@/lib/cariAgencyIntent';
import SplitFolioDialog from '@/components/SplitFolioDialog';
import FolioWindowsPanel from '@/components/folio/FolioWindowsPanel';
import LegacyExtraOwnership from '@/components/folio/LegacyExtraOwnership';
import FolioAllocationPanel from '@/components/folio/FolioAllocationPanel';
import ReservationFolioDetails from '@/components/folio/ReservationFolioDetails';
import FolioCardTools from '@/components/folio/FolioCardTools';
import FolioPrintOptions from '@/components/folio/FolioPrintOptions';
import { folioCategoryLabel, folioItemInScope, folioPayorLabel, serviceTimingLabel } from '@/lib/folioPresentation';
import {
  classifyGuestPayment,
  guestPaymentClassificationLabel,
} from '@/utils/paymentClassification';

const normalizeCurrency = (value) => String(value || 'TL').toUpperCase() === 'TL' ? 'TRY' : String(value || 'TL').toUpperCase();
const COMMON_PAYMENT_CURRENCIES = ['USD', 'EUR', 'GBP', 'CHF'];
const CariAccountLedger = lazy(() => import('./CariAccountLedger'));
const EnterpriseBillingPanel = lazy(() => import('@/components/folio/EnterpriseBillingPanel'));

export function calculateReceivedCurrency(amount, bookingCurrency, receivedCurrency, rates) {
  const numericAmount = parseMoney(amount);
  const base = normalizeCurrency(bookingCurrency);
  const received = normalizeCurrency(receivedCurrency);
  if (!Number.isFinite(numericAmount) || numericAmount <= 0) return null;

  const baseToTry = base === 'TRY' ? 1 : Number(rates?.[base]);
  const receivedToTry = received === 'TRY' ? 1 : Number(rates?.[received]);
  if (!Number.isFinite(baseToTry) || baseToTry <= 0 || !Number.isFinite(receivedToTry) || receivedToTry <= 0) return null;

  const rate = baseToTry / receivedToTry;
  return { rate, amount: numericAmount * rate };
}

export function parseReceivedCurrency(notes, payment = null) {
  const structuredAmount = Number(payment?.received_amount);
  const structuredCurrency = normalizeCurrency(payment?.received_currency);
  if (payment?.received_currency && Number.isFinite(structuredAmount) && structuredAmount > 0) {
    return { amount: structuredAmount, currency: structuredCurrency };
  }
  const match = String(notes || '').match(
    /\[Döviz Çevirici\]\s*[\d.,]+\s+[A-Z]{3}\s*=\s*([\d.,]+)\s+([A-Z]{3})/i,
  );
  if (!match) return null;
  const amount = Number(match[1].replace(',', '.'));
  if (!Number.isFinite(amount)) return null;
  return { amount, currency: match[2].toUpperCase() };
}

export function summarizeReceivedPayments(payments, fallbackAmount, fallbackCurrency) {
  const totals = (payments || [])
    .filter(payment => !payment.voided)
    .map(payment => parseReceivedCurrency(payment.notes, payment))
    .filter(Boolean)
    .reduce((result, payment) => {
      result[payment.currency] = (result[payment.currency] || 0) + payment.amount;
      return result;
    }, {});
  const received = Object.entries(totals).map(([currency, amount]) => ({ currency, amount }));
  if (received.length) return received;
  return Number(fallbackAmount) > 0
    ? [{ amount: Number(fallbackAmount), currency: normalizeCurrency(fallbackCurrency) }]
    : [];
}

export function FoliosTab({ folios, charges, payments, extra_charges, summary, booking, property, guest, room, onRefresh, onSwitchTab, readOnly = false }) {
  const currency = booking?.currency || "TL";
  const { t } = useTranslation();
  const [showDetails, setShowDetails] = useState(false);
  const [showTools, setShowTools] = useState(false);
  const [showPayment, setShowPayment] = useState(false);
  const [showCari, setShowCari] = useState(false);
  const [showAgency, setShowAgency] = useState(false);
  const [showCariTransfer, setShowCariTransfer] = useState(false);
  const [showReconcile, setShowReconcile] = useState(false);
  const [showPriceCorrection, setShowPriceCorrection] = useState(false);
  const [payForm, setPayForm] = useState({ amount: '', method: 'cash', reference: '' });
  const [cariAccounts, setCariAccounts] = useState([]);
  const [showCariLedger, setShowCariLedger] = useState(false);
  const [cariLedgerRevision, setCariLedgerRevision] = useState(0);
  const [cariForm, setCariForm] = useState({ amount: '', cari_account_id: '', description: '' });
  const [agencyForm, setAgencyForm] = useState({ amount: '', agency_name: '', reference: '' });
  const [cariTransferForm, setCariTransferForm] = useState({ source_id: '', target_id: '', amount: '', description: '' });
  const cariTransferSource = cariAccounts.find(a => a.id === cariTransferForm.source_id);
  const cariTransferCurrency = cariTransferSource?.currency ? normalizeCurrency(cariTransferSource.currency) : null;
  const [priceCorrectionForm, setPriceCorrectionForm] = useState({ target_total: '', reason: '' });
  const [showNewCari, setShowNewCari] = useState(false);
  const [newCariForm, setNewCariForm] = useState({ name: '', account_type: 'agency', currency: normalizeCurrency(currency), tax_id: '', tax_office: '', address: '', phone: '', email: '' });
  const [reconcileForm, setReconcileForm] = useState({ cari_account_id: '', amount: '', description: '' });
  const reconciliationAccounts = cariAccounts.filter(account =>
    account.account_source === 'cari_accounts' && /^(TL|[A-Z]{3})$/i.test(String(account.currency || '').trim()) &&
    account.is_active !== false && String(account.status || 'active').toLowerCase() === 'active' &&
    !account.deleted && !account.deleted_at);
  const reconciliationAccount = reconciliationAccounts.find(account => account.id === reconcileForm.cari_account_id);
  const reconciliationCurrency = reconciliationAccount ? normalizeCurrency(String(reconciliationAccount.currency).trim()) : '';
  const [showSplit, setShowSplit] = useState(false);
  const [showAllocation, setShowAllocation] = useState(false);
  const [showEnterprise, setShowEnterprise] = useState(false);
  const [enterpriseLocked, setEnterpriseLocked] = useState(false);
  const [windowRevision, setWindowRevision] = useState(0);
  const [showPrintableFolio, setShowPrintableFolio] = useState(false);
  const [splitSourceId, setSplitSourceId] = useState('');
  const [loading, setLoading] = useState(false);
  const [actionError, setActionError] = useState('');
  const [targetFolioId, setTargetFolioId] = useState('');
  const [reconcilingRoomCharge, setReconcilingRoomCharge] = useState(false);
  const [reconcilingStayTotal, setReconcilingStayTotal] = useState(false);
  // Currency Converter state
  const [useCurrencyConverter, setUseCurrencyConverter] = useState(false);
  const [foreignCurrency, setForeignCurrency] = useState('TL');
  const [foreignAmount, setForeignAmount] = useState('');
  const [exchangeRate, setExchangeRate] = useState('');
  const [tcmbRates, setTcmbRates] = useState({});
  const [ratesLoading, setRatesLoading] = useState(false);
  const [ratesError, setRatesError] = useState('');
  const [manualExchangeRate, setManualExchangeRate] = useState(false);
  const [cashierTryRate, setCashierTryRate] = useState('');
  const [showCashExchange, setShowCashExchange] = useState(false);
  const [cashExchangeForm, setCashExchangeForm] = useState({ source_currency: '', source_amount: '', rate: '', note: '' });
  const [postedExchanges, setPostedExchanges] = useState([]);

  const fetchExchangeRates = async () => {
    setRatesLoading(true);
    setRatesError('');
    try {
      const res = await axios.get('/exchange-rates', { timeout: 10000 });
      if (res.data?.rates) { setTcmbRates(res.data.rates); return res.data.rates; }
      else setRatesError('Güncel kur bilgisi alınamadı. Kuru elle girebilirsiniz.');
    } catch (e) {
      console.error('Failed to fetch exchange rates', e);
      setRatesError('Güncel kur bilgisi alınamadı. Kuru elle girebilirsiniz.');
    } finally {
      setRatesLoading(false);
    }
  };

  useEffect(() => {
    if (useCurrencyConverter && Object.keys(tcmbRates).length === 0) fetchExchangeRates();
  }, [useCurrencyConverter, tcmbRates]);

  useEffect(() => {
    if (!useCurrencyConverter || manualExchangeRate) return;
    const conversion = calculateReceivedCurrency(payForm.amount, currency, foreignCurrency, tcmbRates);
    if (!conversion) {
      setExchangeRate('');
      setForeignAmount('');
      return;
    }
    setExchangeRate(conversion.rate.toFixed(4));
    setForeignAmount(conversion.amount.toFixed(2));
  }, [useCurrencyConverter, manualExchangeRate, payForm.amount, currency, foreignCurrency, tcmbRates]);

  const folioList = useMemo(() => (Array.isArray(folios) ? folios : []), [folios]);
  const viewedFolio = folioList.find(f => f.id === targetFolioId);
  const targetFolio = folioList.find(f => f.id === targetFolioId && f.status === 'open');
  const selectTargetFolio = id => {
    setTargetFolioId(id);
    const target = folioList.find(f => f.id === id && f.status === 'open');
    if (target) {
      const amount = String(Math.max(0, Number(target.balance) || 0));
      setPayForm(p => ({ ...p, amount }));
      setCariForm(p => ({ ...p, amount, cari_account_id: target.cari_account_id || '' }));
    }
  };
  useEffect(() => { setTargetFolioId(''); }, [booking.id]);

  // Closed/historical windows are never financial mutation sources.
  const defaultSourceId = useMemo(() => {
    const open = folioList.filter(f => f.status === 'open');
    return (open.find(f => f.folio_type === 'guest') || open[0])?.id || '';
  }, [folioList]);

  // SplitFolioDialog tek bir folyo bekler: id, folio_number, balance ve KENDİ kalemleri.
  // charge_ids backend'de source_folio_id'den taşınır; bu yüzden kalemler folio.id ile AYNI folyoya ait olmalı.
  const splitFolio = useMemo(() => {
    const sid = splitSourceId || defaultSourceId;
    const src = folioList.find(f => f.id === sid && f.status === 'open');
    if (!src) return null;
    // Folio kalemleri (folio_id eşleşen) + booking kapsamlı ekstra masraflar.
    // Legacy extras can be unassigned; include them only when a single folio
    // owns that booking scope, never alongside another payer's explicit rows.
    const folioItems = (charges || []).filter(c => c.folio_id === src.id && !c.voided);
    const extraItems = (extra_charges || []).filter(c => !c.voided && folioItemInScope(c, folioList, [sid]));
    return {
      id: src.id,
      folio_number: src.folio_number,
      guest_name: guest?.name || guest?.full_name || booking?.guest_name,
      room_number: room?.room_number || room?.number || booking?.room_number,
      balance: src.balance,
      currency: src.currency || booking.currency,
      charges: [...folioItems, ...extraItems],
    };
  }, [splitSourceId, defaultSourceId, folioList, charges, extra_charges, booking, guest, room]);

  const hasCharges = useMemo(
    () => (charges || []).some(c => !c.voided) || (extra_charges || []).some(c => !c.voided),
    [charges, extra_charges]
  );
  const pendingRoomAmount = Number(summary?.unposted_room_amount) || 0;
  const pricingReconciliationRequired = Boolean(summary?.pricing_reconciliation_required);
  const pricingReconciliationDifference = Number(summary?.pricing_reconciliation_difference) || 0;
  const pricingReconciliationDirection = summary?.pricing_reconciliation_direction;
  const rawFolioBalance = Number(summary?.folio_balance ?? summary?.balance) || 0;
  const reservationTotalDue = Number(summary?.reservation_total_due ?? summary?.balance) || 0;
  const openPaymentForm = () => {
    if (!targetFolio && folioList.filter(f => f.status === 'open').length > 1) {
      setActionError('Hedef folyoyu seçin; ardından ödeme alın.');
      return;
    }
    setActionError('');
    const balance = targetFolio ? Number(targetFolio.balance) || 0 : reservationTotalDue;
    setPayForm(p => ({ ...p, amount: balance > 0 ? String(balance) : '' }));
    setShowPayment(!showPayment);
    setCashierTryRate('');
  };
  const openCariForm = () => {
    const open = folioList.filter(f => f.status === 'open');
    const source = targetFolio || (open.length === 1 ? open[0] : null);
    if (!source) {
      setActionError('Cari aktarımı için açık hedef folyoyu seçin.');
      return;
    }
    setActionError('');
    setTargetFolioId(source.id);
    const balance = Math.max(0, Number(source.balance) || 0);
    setCariForm(p => ({ ...p, amount: String(balance), cari_account_id: source.cari_account_id || p.cari_account_id }));
    setShowCari(!showCari); loadCari();
  };
  const hasAllocatedPrepayment = pendingRoomAmount > 0.01 && reservationTotalDue <= 0.01 && rawFolioBalance < -0.01;
  const hasHistoricalRoomCredit = readOnly && pendingRoomAmount > 0.01 && Number(summary?.folio_balance) < -0.01;
  const accommodationTotal = Number(summary?.accommodation_total ?? summary?.total_amount) || 0;
  const additionalChargeTotal = Number(summary?.additional_charge_total ?? summary?.total_extra) || 0;
  const prepaymentTotal = Number(summary?.prepayment_total) || 0;
  const grossTotal = Number(summary?.gross_total) || (accommodationTotal + additionalChargeTotal);
  const paymentOverview = reservationPaymentSummary(summary, booking);

  const completePendingRoomCharge = async () => {
    setActionError('');
    setReconcilingRoomCharge(true);
    try {
      const response = await axios.post(`/pms/reservations/${booking.id}/complete-pending-room-charge`);
      if (response.data?.posted) toast.success('Eksik konaklama tahakkuku folyoya işlendi');
      else toast.info('Konaklama tahakkuku zaten tamamlanmış');
      await onRefresh?.();
    } catch (e) {
      const message = 'Tahakkuk tamamlanamadı: ' + (e.response?.data?.detail || e.message);
      setActionError(message);
      toast.error(message);
    } finally {
      setReconcilingRoomCharge(false);
    }
  };

  const reconcileStayTotal = async () => {
    setActionError('');
    setReconcilingStayTotal(true);
    try {
      const response = await axios.post(`/pms/reservations/${booking.id}/reconcile-posted-stay-total`);
      toast.success(`Rezervasyon toplamı ${fmtCurrency(response.data?.new_total, currency)} olarak düzeltildi`);
      await onRefresh?.();
    } catch (e) {
      const message = 'Fiyat mutabakatı tamamlanamadı: ' + (e.response?.data?.detail || e.message);
      setActionError(message);
      toast.error(message);
    } finally {
      setReconcilingStayTotal(false);
    }
  };

  const openPriceCorrection = () => {
    setActionError('');
    setPriceCorrectionForm({ target_total: String(booking?.total_amount ?? ''), reason: '' });
    setShowPriceCorrection(true);
  };

  const openSplit = async () => {
    // Folio zaten varsa mevcut akış aynen çalışır.
    if (folioList.length > 0) {
      if (!defaultSourceId) { toast.error('Bölünebilecek açık folyo bulunmuyor'); return; }
      if (!splitSourceId) setSplitSourceId(defaultSourceId);
      setShowSplit(s => !s);
      return;
    }
    // Folio yok ama masraf var: önce garanti-folio uç noktasını çağır,
    // veriyi yenile, sonra bölme panelini aç.
    if (hasCharges) {
      setLoading(true);
      try {
        await axios.post(`/pms/reservations/${booking.id}/ensure-folio`);
        await onRefresh?.();
        setShowSplit(true);
      } catch (e) {
        const message = 'Folyo hazırlanamadı: ' + (e.response?.data?.detail || e.message);
        setActionError(message);
        toast.error(message);
      }
      setLoading(false);
      return;
    }
    // Ne masraf ne folio var: bilgilendirici mesaj.
    toast.error('Bölünecek folyo bulunmuyor');
  };

  const loadCari = async () => { try { const r = await axios.get(`/pms/cari-accounts`); setCariAccounts(r.data.accounts || []); } catch { /* fetch error */ } };

  const exec = async (fn) => { setLoading(true); setActionError(''); try { await fn(); onRefresh?.(); } catch (e) { const message = displayErrorMessage(e.response?.data?.detail || e.message) || 'İşlem tamamlanamadı.'; setActionError(message); toast.error('İşlem Hatası: ' + message); } setLoading(false); };

  const allItems = useMemo(() => {
    const seen = new Set();
    return [
      ...(charges || []).map(c => ({ ...c, _type: 'charge', _source: 'folio' })),
      ...(extra_charges || []).map(c => ({ ...c, _type: 'charge', _source: 'extra' })),
      ...(payments || []).map(p => ({ ...p, _type: 'payment' })),
    ].filter(item => {
      const key = `${item._type}:${item.id || item.charge_id || item.payment_id || `${item.description || item.charge_name}:${item.amount || item.total}:${item.created_at}`}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    }).filter(item => !targetFolioId || folioItemInScope(item, folioList, [targetFolioId]))
      .sort((a, b) => new Date(b.service_date || b.posted_at || b.created_at || b.processed_at || 0) - new Date(a.service_date || a.posted_at || a.created_at || a.processed_at || 0));
  }, [charges, extra_charges, payments, targetFolioId, folioList]);
  const allocatedPrepaymentReceipts = useMemo(
    () => summarizeReceivedPayments(payments, Math.abs(rawFolioBalance), currency),
    [payments, rawFolioBalance, currency],
  );
  const exchangeableReceipts = useMemo(() => {
    const exchanged = postedExchanges.reduce((totals, row) => {
      const code = normalizeCurrency(row.source_currency);
      totals[code] = (totals[code] || 0) + Number(row.source_amount || 0);
      return totals;
    }, {});
    return summarizeReceivedPayments(payments, 0, currency)
      .filter(receipt => normalizeCurrency(receipt.currency) !== 'TRY')
      .map(receipt => ({
        currency: normalizeCurrency(receipt.currency),
        amount: Math.max(0, Number(receipt.amount) - (exchanged[normalizeCurrency(receipt.currency)] || 0)),
      }))
      .filter(receipt => receipt.amount > 0.005);
  }, [payments, currency, postedExchanges]);

  const openCashExchange = async () => {
    setLoading(true);
    setActionError('');
    try {
      const response = await axios.get('/cashier/currency-exchanges', { params: { booking_id: booking.id } });
      const currentRates = Object.keys(tcmbRates).length ? tcmbRates : (await fetchExchangeRates()) || {};
      const rows = response.data?.exchanges || [];
      setPostedExchanges(rows);
      const used = rows.reduce((totals, row) => {
        const code = normalizeCurrency(row.source_currency);
        totals[code] = (totals[code] || 0) + Number(row.source_amount || 0);
        return totals;
      }, {});
      const first = summarizeReceivedPayments(payments, 0, currency)
        .find(receipt => normalizeCurrency(receipt.currency) !== 'TRY' && Number(receipt.amount) - (used[normalizeCurrency(receipt.currency)] || 0) > 0.005);
      if (!first) return toast.info('Bozdurulabilir yabancı para tahsilatı bulunmuyor');
      const code = normalizeCurrency(first.currency);
      setCashExchangeForm({ source_currency: code, source_amount: (Number(first.amount) - (used[code] || 0)).toFixed(2), rate: String(currentRates[code] || ''), note: '' });
      setShowCashExchange(true);
    } catch (e) {
      toast.error(displayErrorMessage('Döviz kayıtları alınamadı: ' + (e.response?.data?.detail || e.message)));
    } finally {
      setLoading(false);
    }
  };

  const itemKind = (item) => {
    if (item._type === 'payment') {
      if (String(item.method || '').toLowerCase() === 'discount') return 'Finansal düzeltme / indirim';
      if (isNonCashPayment(item)) return `${folioPaymentLabel(item)}${isRefundPayment(item) ? ' · ters kayıt' : ''}`;
      if (isRefundPayment(item)) return 'Ödeme iadesi';
      return String(item.payment_type || '').toLowerCase() === 'prepayment' ? 'Ön ödeme' : 'Tahsilat';
    }
    return folioCategoryLabel(item);
  };

  return (
    <div data-testid="folios-tab" className="space-y-4">
      <h3 className="text-sm font-semibold text-slate-700">Rezervasyonun genel hesap özeti</h3>
      {actionError && <div role="alert" className="flex items-start justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800"><span><b>İşlem tamamlanamadı:</b> {actionError}</span><button type="button" className="font-semibold text-rose-700 hover:text-rose-900" onClick={() => setActionError('')} aria-label="Hata mesajını kapat">×</button></div>}
      <div data-testid="primary-payment-summary">
        {paymentOverview.displayAmount == null
          ? <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-center text-xs text-amber-800">{paymentOverview.label}</div>
          : <SummaryCard currency={currency} label={paymentOverview.label} value={paymentOverview.displayAmount} color={paymentOverview.kind === 'reconciliation' ? 'amber' : paymentOverview.kind === 'due' ? 'red' : 'green'} />}
      </div>
      <details className="rounded-lg border border-slate-200 bg-white" data-testid="folio-account-details">
        <summary className="cursor-pointer p-3 text-sm font-semibold text-slate-700">Hesap detayları</summary>
        <div className="space-y-3 border-t border-slate-100 p-3">
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        <SummaryCard currency={currency} label="Konaklama" value={accommodationTotal} color="blue" />
        <SummaryCard currency={currency} label="Ekstralar" value={additionalChargeTotal} color="amber" />
        <SummaryCard currency={currency} label="Genel Toplam" value={grossTotal} color="blue" />
        <SummaryCard currency={currency} label="Alınan ödemeler" value={summary?.cash_collection_total ?? summary?.total_payments} color="emerald" />
        {(summary?.city_ledger_transfer_total || 0) > 0 && <SummaryCard currency={currency} label="Cariye Aktarılan (tahsilat değil)" value={summary.city_ledger_transfer_total} color="amber" />}
        {(summary?.security_application_total || 0) > 0 && <SummaryCard currency={currency} label="Depozitodan kullanılan tutar" value={summary.security_application_total} color="amber" />}
        {(summary?.instrument_settlement_total || 0) > 0 && <SummaryCard currency={currency} label="Kurumsal Mahsuplar (yeni tahsilat değil)" value={summary.instrument_settlement_total} color="amber" />}
        {(summary?.total_discounts || 0) > 0 && (
          <SummaryCard currency={currency} label={(summary?.complimentary_adjustment_total || 0) > 0 ? 'İkram / indirim' : (summary?.rate_correction_total || 0) > 0 ? 'Fiyat Düzeltmesi' : 'İndirimler'} value={summary?.total_discounts} color="rose" />
        )}
      </div>
      {Number(summary?.security_application_total) > 0 && <p className="text-xs text-slate-500">Bu tutar daha önce alınan depozitodan kullanıldı. Yeniden para alınmadı.</p>}
      <UnpostedRoomBreakdown payment={paymentOverview} currency={currency} testIdPrefix="folio-" />
      {prepaymentTotal > 0 && (
        <div className="rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-900" data-testid="prepayment-summary">
          <span className="font-semibold">Ön ödeme alındı:</span> {fmtCurrency(prepaymentTotal, currency)}
          <span className="ml-2 text-xs text-emerald-700">Toplam tahsilatın içinde; kalan ödemeden yeniden düşülmez.</span>
        </div>
      )}
      {hasAllocatedPrepayment && (
        <div className="rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800" data-testid="allocated-prepayment-note">
          Peşin tahsilat: {allocatedPrepaymentReceipts.map(receipt => fmtCurrency(receipt.amount, receipt.currency)).join(' + ')}.
          {' '}{fmtCurrency(Math.abs(rawFolioBalance), currency)} hesap borcundan düşüldü; {fmtCurrency(pendingRoomAmount, currency)} henüz işlenmemiş oda bedelini karşılıyor. Bu tutar yeniden tahsil edilmez.
        </div>
      )}
        </div>
      </details>
      {pricingReconciliationRequired && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900" data-testid="folio-pricing-reconciliation-alert">
          <span>{pricingReconciliationDirection === 'booking_above_posted'
            ? `Rezervasyon toplamı, tamamlanmış oda tahakkuklarından ${fmtCurrency(pricingReconciliationDifference, currency)} fazla görünüyor. Bu tutar misafire yeniden yansıtılmaz.`
            : `Oda tahakkukları, onaylı rezervasyon toplamından ${fmtCurrency(pricingReconciliationDifference, currency)} fazla. Bu fark tahsil edilmez; ödeme almadan önce mutabakatı tamamlayın.`}</span>
          {!readOnly && summary?.room_plan_fully_posted && pricingReconciliationDirection === 'booking_above_posted' && (
            <Button size="sm" variant="outline" onClick={reconcileStayTotal} disabled={reconcilingStayTotal} className="h-8 border-amber-400 bg-white text-xs text-amber-800" data-testid="btn-reconcile-posted-stay-total">
              {reconcilingStayTotal && <Loader2 className="mr-1 h-3 w-3 animate-spin" />}
              Tahakkuklarla Eşitle
            </Button>
          )}
          {!readOnly && summary?.room_plan_fully_posted && pricingReconciliationDirection === 'posted_above_booking' && (
            <Button size="sm" variant="outline" onClick={openPriceCorrection} className="h-8 border-amber-400 bg-white text-xs text-amber-800" data-testid="btn-posted-stay-rate-correction">
              Fiyat düzeltmesi oluştur
            </Button>
          )}
        </div>
      )}
      <Button type="button" variant="outline" onClick={() => setShowCariLedger(value => !value)}>Cari hesap hareketlerini göster</Button>
      {showCariLedger && <Suspense fallback={<p>Hareketler yükleniyor...</p>}><CariAccountLedger refreshVersion={cariLedgerRevision} /></Suspense>}
      <FolioWindowsPanel key={`windows:${booking.id}`} bookingId={booking.id} readOnly={readOnly} onChanged={onRefresh} currentFolioId={targetFolioId} onSelect={selectTargetFolio}
        revision={`${windowRevision}:${folioList.map(f => `${f.id}:${f.status}:${f.balance}`).join('|')}`} />
      <LegacyExtraOwnership key={`legacy-extras:${booking.id}`} bookingId={booking.id} folios={folioList}
        extras={extra_charges} currency={currency} readOnly={readOnly || enterpriseLocked} onChanged={onRefresh} />
      <Button type="button" variant="outline" disabled={enterpriseLocked} onClick={() => setShowEnterprise(value => !value)}>Kurumsal ödeme / ikram kontrolleri</Button>
      {showEnterprise && <Suspense fallback={<p>Kontroller yükleniyor…</p>}><EnterpriseBillingPanel key={`enterprise:${booking.id}`} bookingId={booking.id} currency={normalizeCurrency(currency)} folios={folioList} charges={charges || []} readOnly={readOnly} onChanged={onRefresh} onLockChange={setEnterpriseLocked} /></Suspense>}
      {!readOnly && showAllocation && <FolioAllocationPanel key={`allocation:${booking.id}`} bookingId={booking.id} currency={currency} folios={folioList} charges={charges || []}
        onClose={() => setShowAllocation(false)} onChanged={async id => { setWindowRevision(previous => previous + 1); await onRefresh?.(); setTargetFolioId(id); }} />}
      {!readOnly && <label className="block text-sm font-medium">Ödeme / cari aktarım hedefi
        <select aria-label="İşlem hedef folyo" value={targetFolioId} onChange={e => selectTargetFolio(e.target.value)} className="ml-2 rounded border p-2">
          <option value="">{folioList.filter(f => f.status === 'open').length > 1 ? 'Hedef folyoyu seçin' : 'Tek açık folyo (otomatik)'}</option>
          {folioList.filter(f => f.status === 'open').map(f => <option key={f.id} value={f.id}>{f.folio_number} · {folioPayorLabel(f)} · {fmtCurrency(f.balance, f.currency || currency)}</option>)}
        </select>
        <p className="mt-1 text-xs font-normal text-slate-600">Birden fazla açık hesapta hedef seçimi zorunludur. Cari aktarımı tahsilat değil, alacağın ilgili cari hesaba devridir.</p>
        <p className="mt-1 text-xs font-normal text-slate-600">Folyo Böl mevcut masrafları ayırır. Belirli masraf türleri ve tarihler için “Folyo birleştirme ve yönlendirme” alanından kural tanımlayabilirsiniz.</p>
      </label>}
      <div className="flex flex-wrap gap-2">
        {!readOnly && <>
          <Button size="sm" disabled={pricingReconciliationRequired} onClick={openPaymentForm} className="bg-emerald-600 hover:bg-emerald-700 text-white h-8 text-xs" data-testid="btn-odeme-al"><CreditCard className="w-3 h-3 mr-1" /> Ödeme Al</Button>
          <details className="order-last w-full rounded-lg border bg-slate-50 p-3">
          <summary className="cursor-pointer text-sm font-medium text-slate-700">Diğer hesap işlemleri</summary>
          <div className="mt-3 flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={openCariForm} className="h-8 text-xs border-amber-300 text-amber-700 hover:bg-amber-50" data-testid="btn-cariye-aktar"><ArrowRightLeft className="w-3 h-3 mr-1" /> Cariye Aktar</Button>
          <Button size="sm" variant="outline" onClick={() => { const bal = reservationTotalDue; setAgencyForm(p => ({ ...p, amount: bal > 0 ? String(bal) : p.amount })); setShowAgency(!showAgency); }} className="h-8 text-xs border-indigo-300 text-indigo-700 hover:bg-indigo-50" data-testid="btn-acente-odemesi"><Building2 className="w-3 h-3 mr-1" /> Acente Ödemesi</Button>
          <Button size="sm" variant="outline" onClick={() => { setShowCariTransfer(!showCariTransfer); loadCari(); }} className="h-8 text-xs border-indigo-300 text-indigo-700 hover:bg-indigo-50" data-testid="btn-acenteye-aktar"><ArrowDownUp className="w-3 h-3 mr-1" /> Acenteye Aktar</Button>
          <Button size="sm" variant="outline" onClick={() => { setShowReconcile(!showReconcile); loadCari(); }} className="h-8 text-xs border-teal-300 text-teal-700 hover:bg-teal-50" data-testid="btn-mahsuplastir"><DollarSign className="w-3 h-3 mr-1" /> Cari Mahsup</Button>
          <Button size="sm" variant="outline" onClick={openSplit} className="h-8 text-xs border-sky-300 text-sky-700 hover:bg-sky-50" data-testid="btn-folyo-bol"><Split className="w-3 h-3 mr-1" /> Folyo Böl</Button>
          <Button size="sm" variant="outline" onClick={() => setShowAllocation(value => !value)} className="h-8 text-xs" data-testid="btn-folyo-paylastir"><ArrowRightLeft className="w-3 h-3 mr-1" /> Hesaplar Arası Paylaştır</Button>
          {!readOnly && summary?.room_plan_fully_posted && (
            <Button size="sm" variant="outline" onClick={openPriceCorrection} className="h-8 text-xs border-amber-300 text-amber-800 hover:bg-amber-50" data-testid="btn-open-posted-stay-rate-correction"><Receipt className="w-3 h-3 mr-1" /> Fiyat Düzeltmesi</Button>
          )}
          {summarizeReceivedPayments(payments, 0, currency).some(receipt => normalizeCurrency(receipt.currency) !== 'TRY') && (
            <Button size="sm" variant="outline" onClick={openCashExchange} className="h-8 text-xs border-emerald-300 text-emerald-700 hover:bg-emerald-50" data-testid="btn-currency-exchange"><ArrowRightLeft className="w-3 h-3 mr-1" /> Döviz Bozdur</Button>
          )}
          </div>
          </details>
        </>}
        <Button size="sm" variant="outline" onClick={() => setShowPrintableFolio(value => !value)} className="h-8 text-xs border-slate-300 text-slate-700 hover:bg-slate-50" data-testid="btn-folyo-yazdir"><Printer className="w-3 h-3 mr-1" /> Folyo Yazdır</Button>
        <Button size="sm" variant="outline" onClick={() => onSwitchTab('invoice')} className="h-8 text-xs border-blue-300 text-blue-700 hover:bg-blue-50" data-testid="btn-fatura-pdf">
          <FileText className="w-3 h-3 mr-1" /> {readOnly ? 'Faturayı Görüntüle' : 'Fatura Oluştur'}
        </Button>
        {hasHistoricalRoomCredit && (
          <Button size="sm" variant="outline" onClick={completePendingRoomCharge} disabled={reconcilingRoomCharge} className="h-8 text-xs border-amber-300 text-amber-700 hover:bg-amber-50" data-testid="btn-complete-pending-room-charge">
            {reconcilingRoomCharge ? <Loader2 className="w-3 h-3 mr-1 animate-spin" /> : <Receipt className="w-3 h-3 mr-1" />}
            Eksik Konaklamayı Tahakkuk Ettir ({fmtCurrency(pendingRoomAmount, currency)})
          </Button>
        )}
      </div>

      {showCashExchange && (
        <FormPanel color="emerald" title="Döviz Bozdur" testid="currency-exchange-form" onClose={() => setShowCashExchange(false)} loading={loading}
          onSubmit={() => exec(async () => {
            const amount = Number(cashExchangeForm.source_amount);
            const rate = Number(cashExchangeForm.rate);
            if (!(amount > 0) || !(rate > 0)) throw new Error('Tutar ve kur 0’dan büyük olmalıdır');
            await axios.post('/cashier/currency-exchange', { booking_id: booking.id, ...cashExchangeForm, source_amount: amount, rate }, {
              headers: { 'X-Idempotency-Key': globalThis.crypto?.randomUUID?.() || `${booking.id}-${Date.now()}` },
            });
            toast.success(`${amount.toFixed(2)} ${cashExchangeForm.source_currency}, ${(amount * rate).toFixed(2)} TL olarak kasaya işlendi`);
            setShowCashExchange(false);
          })}>
          <div className="grid grid-cols-2 gap-3">
            <SelectField label="Bozdurulan Döviz" value={cashExchangeForm.source_currency} onChange={value => {
              const receipt = exchangeableReceipts.find(item => item.currency === value);
              setCashExchangeForm(form => ({ ...form, source_currency: value, source_amount: receipt ? receipt.amount.toFixed(2) : '', rate: String(tcmbRates[value] || '') }));
            }} options={exchangeableReceipts.map(item => [item.currency, `${item.currency} · kullanılabilir ${item.amount.toFixed(2)}`])} />
            <FormField label={`Bozdurulan Tutar (${cashExchangeForm.source_currency})`} type="number" value={cashExchangeForm.source_amount} onChange={value => setCashExchangeForm(form => ({ ...form, source_amount: value }))} />
            <FormField label={`Kur (1 ${cashExchangeForm.source_currency} = kaç TL)`} type="number" value={cashExchangeForm.rate} onChange={value => setCashExchangeForm(form => ({ ...form, rate: value }))} />
            <FormField label="Kasaya Girecek Tutar (TL)" value={(Number(cashExchangeForm.source_amount || 0) * Number(cashExchangeForm.rate || 0)).toFixed(2)} onChange={() => {}} disabled />
          </div>
          <FormField label="Açıklama" value={cashExchangeForm.note} onChange={value => setCashExchangeForm(form => ({ ...form, note: value }))} placeholder="Döviz bürosu / fiş numarası (opsiyonel)" />
          <div className="rounded-md border border-emerald-200 bg-white/70 px-3 py-2 text-xs text-emerald-800">Orijinal tahsilat değişmez. Kasa raporuna döviz çıkışı ve aynı işlemde TL girişi kaydedilir.</div>
        </FormPanel>
      )}

      {showSplit && (
        <div className="border rounded-lg p-4 bg-sky-50/40 space-y-3" data-testid="split-folio-panel">
          {folioList.length > 1 && (
            <SelectField
              label="Kaynak Folyo"
              value={splitSourceId || defaultSourceId}
              onChange={setSplitSourceId}
              options={folioList.filter(f => f.status === 'open').map(f => [f.id, `${f.folio_number} (${f.folio_type || ''}) — Bakiye ${fmtCurrency(f.balance, currency)}`])}
            />
          )}
          {splitFolio && (
            <SplitFolioDialog
              key={splitFolio.id}
              folio={splitFolio}
              onClose={() => setShowSplit(false)}
              onSuccess={() => { setShowSplit(false); onRefresh?.(); }}
            />
          )}
        </div>
      )}

      {showPayment && (
        <FormPanel color="emerald" title={t('common.paymentRecord')} testid="payment-form" onClose={() => setShowPayment(false)} loading={loading}
          onSubmit={() => exec(async () => {
            if (payForm.method === 'discount' && !payForm.reference) { toast.error('Lütfen indirim sebebini yazın'); return; }
            const amount = parseMoney(payForm.amount);
            if (!Number.isFinite(amount) || amount <= 0) {
              toast.error('Ödeme tutarını virgül veya nokta ile doğru girin.');
              return;
            }
            if (!targetFolioId && folioList.filter(f => f.status === 'open').length > 1) throw new Error('Hedef folyoyu seçin');
            const receivedAmount = parseMoney(foreignAmount);
            const appliedExchangeRate = parseExchangeRate(exchangeRate);
            if (useCurrencyConverter && (!Number.isFinite(receivedAmount) || receivedAmount <= 0 || !Number.isFinite(appliedExchangeRate) || appliedExchangeRate <= 0)) {
              toast.error('Alınan döviz tutarı ve kur virgül veya nokta ile doğru girilmelidir.');
              return;
            }
            const receivedCode = normalizeCurrency(useCurrencyConverter ? foreignCurrency : currency);
            const needsCashierRate = normalizeCurrency(currency) !== 'TRY' && receivedCode !== 'TRY';
            const receivedToTryRate = parseExchangeRate(cashierTryRate);
            if (needsCashierRate && (!Number.isFinite(receivedToTryRate) || receivedToTryRate <= 0)) {
              toast.error('Alınan dövizin TL kasa kurunu girin; 1:1 kur varsayılmaz.');
              return;
            }
            await axios.post(`/pms/reservations/${booking.id}/record-payment`, {
              ...payForm,
              ...(targetFolioId ? { folio_id: targetFolioId } : {}),
              amount,
              currency: normalizeCurrency(currency),
              ...(needsCashierRate ? { received_to_try_rate: receivedToTryRate } : {}),
              payment_type: classifyGuestPayment(amount, targetFolio ? Math.max(0, Number(targetFolio.balance) || 0) : reservationTotalDue),
              ...(useCurrencyConverter ? {
                received_currency: normalizeCurrency(foreignCurrency),
                received_amount: receivedAmount,
                exchange_rate: appliedExchangeRate,
                notes: `[Döviz Çevirici] ${amount.toFixed(2)} ${currency} = ${receivedAmount.toFixed(2)} ${foreignCurrency}. Kur: 1 ${currency} = ${appliedExchangeRate} ${foreignCurrency}`
              } : {
                received_currency: normalizeCurrency(currency),
                received_amount: amount,
                exchange_rate: 1,
              }),
            });
            toast.success('Ödeme kaydedildi'); setShowPayment(false); setPayForm({ amount: '', method: 'cash', reference: '' });
            setUseCurrencyConverter(false);
            setForeignAmount('');
            setExchangeRate('');
            setManualExchangeRate(false);
          })}>
          <div className="grid grid-cols-2 gap-3">
            <FormField label={`Tutar (${currency})`} type="text" inputMode="decimal" hint="Virgül veya nokta ile en fazla iki ondalık basamak girebilirsiniz." value={payForm.amount} onChange={v => { if (!isMoneyInput(v)) return; setPayForm(p => ({ ...p, amount: v })); const amount = parseMoney(v); const rate = parseExchangeRate(exchangeRate); if (useCurrencyConverter && manualExchangeRate && Number.isFinite(amount) && Number.isFinite(rate) && rate > 0) setForeignAmount((amount * rate).toFixed(2)); }} />
            {normalizeCurrency(currency) !== 'TRY' && normalizeCurrency(useCurrencyConverter ? foreignCurrency : currency) !== 'TRY' && (
              <div>
                <Label htmlFor={`cashier-try-rate-${booking.id}`} className="text-xs">TL kasa kuru (1 {normalizeCurrency(useCurrencyConverter ? foreignCurrency : currency)} = kaç TL)</Label>
                <Input id={`cashier-try-rate-${booking.id}`} inputMode="decimal" value={cashierTryRate} onChange={event => setCashierTryRate(event.target.value)} />
                <p className="text-xs text-slate-600">Alınan döviz ve kur işlemle birlikte saklanır; kasa toplamında döviz TL gibi toplanmaz.</p>
              </div>
            )}
            <SelectField label={t('common.paymentMethod')} value={payForm.method} onChange={v => setPayForm(p => ({ ...p, method: v }))}
              options={[['cash','Nakit'],['card','Harici POS / Kart'],['bank_transfer','Doğrulanmış Havale/EFT'],['online','Harici Online Tahsilat Kaydı']]} />
          </div>
          <FormField label={payForm.method === 'discount' ? 'İndirim Sebebi / Not' : 'Referans'} value={payForm.reference} onChange={v => setPayForm(p => ({ ...p, reference: v }))} placeholder={payForm.method === 'discount' ? 'İndirimin nedeni (zorunlu)' : 'Fiş / dekont no'} />
          {/* Currency Converter */}
          <div className="mt-4 border-t pt-3 border-slate-100">
            <div className="flex items-center space-x-2">
              <Checkbox id="useConverter" checked={useCurrencyConverter} onCheckedChange={(checked) => {
                setUseCurrencyConverter(checked);
                setManualExchangeRate(false);
              }} />
              <Label htmlFor="useConverter" className="text-sm font-medium text-slate-700 cursor-pointer">
                Farklı Döviz ile Hesapla (Kur Çevirici)
              </Label>
            </div>
            {useCurrencyConverter && (
              <div className="bg-slate-50 border border-slate-200 rounded p-3 mt-3 space-y-3">
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <Label className="text-xs">Alınan Döviz Cinsi</Label>
                    <UiSelect value={foreignCurrency} onValueChange={(val) => {
                      setForeignCurrency(val);
                      setManualExchangeRate(false);
                    }}>
                      <SelectTrigger className="h-8 mt-1"><SelectValue /></SelectTrigger>
                      <SelectContent className="z-[80]">
                        <SelectItem value="TL">TL (Türk Lirası)</SelectItem>
                        {[...new Set([...COMMON_PAYMENT_CURRENCIES, ...Object.keys(tcmbRates)])]
                          .filter(cur => !['TL', 'TRY'].includes(cur))
                          .sort()
                          .map(cur => <SelectItem key={cur} value={cur}>{cur}</SelectItem>)}
                      </SelectContent>
                    </UiSelect>
                  </div>
                  <div>
                    <Label className="text-xs">Uygulanan Kur (1 {currency} = kaç {foreignCurrency})</Label>
                    <Input type="text" inputMode="decimal" className="h-8 mt-1" value={exchangeRate} onChange={e => {
                      setExchangeRate(e.target.value);
                      setManualExchangeRate(true);
                      const rate = parseExchangeRate(e.target.value);
                      const baseAmt = parseMoney(payForm.amount);
                      if (Number.isFinite(rate) && Number.isFinite(baseAmt) && rate > 0) setForeignAmount((baseAmt * rate).toFixed(2));
                    }} />
                  </div>
                </div>
                {ratesLoading && <div className="flex items-center gap-2 text-xs text-slate-600" role="status"><Loader2 className="h-3 w-3 animate-spin" /> Güncel kurlar alınıyor…</div>}
                {ratesError && <div className="text-xs text-amber-700" role="alert">{ratesError}</div>}
                <div>
                  <Label className="text-xs">Misafirden Alınacak Tutar ({foreignCurrency})</Label>
                  <Input type="text" inputMode="decimal" className="h-8 mt-1 font-semibold text-emerald-600" value={foreignAmount} onChange={e => {
                    setForeignAmount(e.target.value);
                    const fAmt = parseMoney(e.target.value);
                    const rate = parseExchangeRate(exchangeRate);
                    if (Number.isFinite(fAmt) && Number.isFinite(rate) && rate > 0) setPayForm(p => ({...p, amount: (fAmt / rate).toFixed(2)}));
                  }} />
                </div>
                {exchangeRate && foreignAmount && (
                  <div className="text-xs text-slate-600" data-testid="currency-conversion-summary">
                    {(parseMoney(payForm.amount) || 0).toFixed(2)} {currency} = {(parseMoney(foreignAmount) || 0).toFixed(2)} {foreignCurrency} · 1 {currency} = {exchangeRate} {foreignCurrency}
                  </div>
                )}
              </div>
            )}
          </div>
          <div className="rounded-md border border-emerald-200 bg-white/70 px-3 py-2 text-xs text-emerald-800" data-testid="payment-classification">
            <div className="font-medium">{guestPaymentClassificationLabel(parseMoney(payForm.amount), targetFolio ? Math.max(0, Number(targetFolio.balance) || 0) : reservationTotalDue)}</div>
            {pendingRoomAmount > 0.01 && targetFolio && <p className="mt-1 text-emerald-800" data-testid="selected-folio-payment-scope">Yukarıdaki ödeme sınıflandırması yalnız seçili folyo içindir. Henüz işlenmemiş oda bedeli de toplam kalan ödemede dikkate alınır.</p>}
            <div className="mt-0.5 text-emerald-700">Ödeme türü otomatik belirlenir. Depozito için ayrı Depozito sekmesini kullanın.</div>
          </div>
        </FormPanel>
      )}

      {showCari && (
        <FormPanel color="amber" title="Cariye Aktar" testid="cari-transfer-form" onClose={() => setShowCari(false)} loading={loading}
          onSubmit={() => exec(async () => {
            const amount = parseMoney(cariForm.amount);
            if (!Number.isFinite(amount) || amount <= 0) throw new Error('Tutarı virgül veya nokta ile doğru girin.');
            if (!targetFolioId && folioList.filter(f => f.status === 'open').length > 1) throw new Error('Hedef folyoyu seçin');
            await axios.post(`/pms/reservations/${booking.id}/transfer-to-cari`, { ...cariForm, amount, ...(targetFolioId ? { folio_id: targetFolioId } : {}) });
            toast.success('Cariye aktarıldı'); setShowCari(false); setCariForm({ amount: '', cari_account_id: '', description: '' });
          })}>
          <div className="grid grid-cols-2 gap-3">
            <FormField label={`Tutar (${currency})`} type="text" inputMode="decimal" hint="Virgül veya nokta ile iki ondalık basamak." value={cariForm.amount} onChange={v => setCariForm(p => ({ ...p, amount: v }))} />
            <SelectField label="Cari Hesap" value={cariForm.cari_account_id} onChange={v => setCariForm(p => ({ ...p, cari_account_id: v }))}
              options={[['','Hesap Seçiniz...'], ...cariAccounts.map(a => [a.id, `${a.name} (${a.account_type || ''})`])]} />
          </div>
          <FormField label="Açıklama" value={cariForm.description} onChange={v => setCariForm(p => ({ ...p, description: v }))} placeholder="Opsiyonel" />
        </FormPanel>
      )}

      {showAgency && (
        <FormPanel color="blue" title="Acente Ödemesi" testid="agency-payment-form" onClose={() => setShowAgency(false)} loading={loading}
          onSubmit={() => exec(async () => {
            const amount = parseMoney(agencyForm.amount);
            if (!Number.isFinite(amount) || amount <= 0) throw new Error('Tutarı virgül veya nokta ile doğru girin.');
            await axios.post(`/pms/reservations/${booking.id}/record-agency-payment`, { ...agencyForm, amount });
            toast.success('Acente ödemesi kaydedildi'); setShowAgency(false); setAgencyForm({ amount: '', agency_name: '', reference: '' });
          })}>
          <div className="grid grid-cols-2 gap-3">
            <FormField label={`Tutar (${currency})`} type="text" inputMode="decimal" hint="Virgül veya nokta ile iki ondalık basamak." value={agencyForm.amount} onChange={v => setAgencyForm(p => ({ ...p, amount: v }))} />
            <FormField label="Acente Adı" value={agencyForm.agency_name} onChange={v => setAgencyForm(p => ({ ...p, agency_name: v }))} />
          </div>
          <FormField label="Referans" value={agencyForm.reference} onChange={v => setAgencyForm(p => ({ ...p, reference: v }))} placeholder="Voucher No" />
        </FormPanel>
      )}

      {showCariTransfer && (
        <FormPanel color="indigo" title="Cariyi Acenteye Aktar" testid="cari-agency-transfer-form" onClose={() => setShowCariTransfer(false)} loading={loading}
          onSubmit={() => exec(async () => {
            if (!cariTransferForm.source_id || !cariTransferForm.target_id) { toast.error('Kaynak ve hedef cari hesap seçiniz'); return; }
            if (cariTransferForm.source_id === cariTransferForm.target_id) { toast.error('Kaynak ve hedef cari hesap farklı olmalı'); return; }
            const amount = parseMoney(cariTransferForm.amount);
            if (!Number.isFinite(amount) || amount <= 0) throw new Error('Tutarı virgül veya nokta ile doğru girin.');
            const payload = { amount, cari_account_id: cariTransferForm.target_id,
              description: cariTransferForm.description || 'Acenteye aktarım' };
            await submitCariAgencyIntent(booking.tenant_id, cariTransferForm.source_id, payload,
              body => axios.post(`/pms/cari-accounts/${cariTransferForm.source_id}/transfer-to-agency`, body));
            toast.success('Cari bakiye acenteye aktarıldı');
            setShowCariTransfer(false);
            setCariTransferForm({ source_id: '', target_id: '', amount: '', description: '' });
          })}>
          <div className="grid grid-cols-2 gap-3">
            <SelectField label="Kaynak Cari Hesap" value={cariTransferForm.source_id} onChange={v => setCariTransferForm(p => ({ ...p, source_id: v, target_id: '' }))}
              options={[['','Hesap Seçiniz...'], ...cariAccounts.filter(a => a.account_source !== 'city_ledger_accounts' && a.currency && (!a.status || a.status === 'active') && a.is_active !== false).map(a => [a.id, `${a.name} (${normalizeCurrency(a.currency)})`])]} />
            <div>
              <SelectField label="Hedef Acente Hesabı" value={cariTransferForm.target_id} onChange={v => setCariTransferForm(p => ({ ...p, target_id: v }))}
                options={[['','Acente Seçiniz...'], ...cariAccounts.filter(a => a.account_type === 'agency' && a.id !== cariTransferForm.source_id && a.currency && normalizeCurrency(a.currency) === cariTransferCurrency && (!a.status || a.status === 'active') && a.is_active !== false).map(a => [a.id, `${a.name} (${normalizeCurrency(a.currency)})`])]} />
              <Button size="sm" variant="ghost" className="h-6 text-xs text-indigo-600 mt-1 px-0" onClick={() => setShowNewCari(true)} data-testid="btn-new-cari"><Plus className="w-3 h-3 mr-1" /> Yeni Cari Oluştur</Button>
            </div>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <FormField label={`Tutar (${cariTransferCurrency || 'kaynak hesabı seçin'})`} type="text" inputMode="decimal" hint="Yalnız aynı para birimindeki acenteye aktarılır. Bu işlem tahsilat oluşturmaz." value={cariTransferForm.amount} onChange={v => setCariTransferForm(p => ({ ...p, amount: v }))} />
            <FormField label="Açıklama" value={cariTransferForm.description} onChange={v => setCariTransferForm(p => ({ ...p, description: v }))} placeholder="Opsiyonel" />
          </div>
        </FormPanel>
      )}

      {showNewCari && (
        <div className="border rounded-lg p-4 bg-indigo-50/50 space-y-3" data-testid="new-cari-form">
          <div className="text-sm font-semibold text-indigo-800">Yeni Cari Hesap Oluştur</div>
          <div className="grid grid-cols-2 gap-3">
            <FormField label="Hesap adı" value={newCariForm.name} onChange={v => setNewCariForm(p => ({ ...p, name: v }))} placeholder="Acente veya şirket adı" />
            <SelectField label="Hesap Tipi" value={newCariForm.account_type} onChange={v => setNewCariForm(p => ({ ...p, account_type: v }))}
              options={[['agency','Acente'],['corporate','Kurumsal'],['individual','Bireysel']]} />
            <SelectField label="Para birimi" value={newCariForm.currency} onChange={v => setNewCariForm(p => ({ ...p, currency: v }))}
              options={[...new Set(['TRY', ...COMMON_PAYMENT_CURRENCIES, normalizeCurrency(currency)])].map(code => [code, code])} />
            <FormField label="Vergi No" value={newCariForm.tax_id} onChange={v => setNewCariForm(p => ({ ...p, tax_id: v }))} placeholder="Vergi / TC No" />
            <FormField label="Vergi Dairesi" value={newCariForm.tax_office} onChange={v => setNewCariForm(p => ({ ...p, tax_office: v }))} placeholder="Vergi dairesi" />
            <FormField label="Telefon" value={newCariForm.phone} onChange={v => setNewCariForm(p => ({ ...p, phone: v }))} placeholder="Telefon" />
            <FormField label="E-posta" value={newCariForm.email} onChange={v => setNewCariForm(p => ({ ...p, email: v }))} placeholder="E-posta" />
          </div>
          <FormField label="Adres" value={newCariForm.address} onChange={v => setNewCariForm(p => ({ ...p, address: v }))} placeholder="Adres" />
          <div className="flex gap-2">
            <Button size="sm" onClick={async () => {
              if (!newCariForm.name) { toast.error('Hesap adı zorunlu'); return; }
              setLoading(true);
              try {
                await axios.post(`/pms/cari-accounts/create`, newCariForm);
                toast.success('Yeni cari hesap oluşturuldu');
                setShowNewCari(false);
                setNewCariForm({ name: '', account_type: 'agency', currency: normalizeCurrency(currency), tax_id: '', tax_office: '', address: '', phone: '', email: '' });
                loadCari();
              } catch (e) { toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message))); }
              setLoading(false);
            }} disabled={loading} className="bg-indigo-600 hover:bg-indigo-700 text-white h-8 text-xs" data-testid="create-cari-btn">
              {loading ? <Loader2 className="w-3 h-3 animate-spin" /> : 'Oluştur'}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setShowNewCari(false)} className="h-8 text-xs">İptal</Button>
          </div>
        </div>
      )}

      {showReconcile && (
        <FormPanel color="teal" title="Cari mahsup" testid="reconcile-form" onClose={() => setShowReconcile(false)} loading={loading}
          onSubmit={() => exec(async () => {
            if (!reconciliationAccount) throw new Error('Cari hesap seçin.');
            const amount = parseMoney(reconcileForm.amount);
            if (!Number.isFinite(amount) || amount <= 0) throw new Error('Pozitif bir tutar girin.');
            if (amount > 1e9) throw new Error('Mahsup tutarı 1 milyarı aşamaz.');
            const payload = { amount, currency: reconciliationCurrency, description: reconcileForm.description || 'Mahsuplaştırma' };
            await submitCariReconciliationIntent(booking.tenant_id, reconciliationAccount.id, payload,
              body => axios.post(`/pms/cari-accounts/${encodeURIComponent(reconciliationAccount.id)}/reconcile`, body));
            toast.success('Cari mahsup kaydedildi');
            setShowReconcile(false);
            setReconcileForm({ cari_account_id: '', amount: '', description: '' });
            setCariLedgerRevision(value => value + 1);
            void loadCari();
          })}>
          <p className="text-xs text-slate-600">Mahsup, seçili cari hesabın alacağını azaltır. Şehir hesabı tahsilatları Cari Hesaplar ekranından işlenir.</p>
          <div className="grid gap-3 sm:grid-cols-2">
            <SelectField label="Cari hesap" value={reconcileForm.cari_account_id} onChange={v => setReconcileForm(p => ({ ...p, cari_account_id: v, amount: '' }))}
              options={[['', 'Hesap seçin'], ...reconciliationAccounts.map(account =>
                [account.id, `${account.name} (${normalizeCurrency(String(account.currency).trim())})`])]} />
            <FormField label={reconciliationCurrency ? `Tutar (${reconciliationCurrency})` : 'Tutar'} type="money" value={reconcileForm.amount} onChange={v => setReconcileForm(p => ({ ...p, amount: v }))}
              hint={reconciliationAccount ? `Açık bakiye ${fmtCurrency(reconciliationAccount.balance, reconciliationCurrency)}` : 'Para birimini görmek için cari hesabı seçin.'} />
          </div>
          <FormField label="Açıklama" value={reconcileForm.description} onChange={v => setReconcileForm(p => ({ ...p, description: v }))} placeholder="Mahsuplaştırma açıklaması" />
        </FormPanel>
      )}

      {showPriceCorrection && (
        <FormPanel color="amber" title="Kapanmış gece fiyat düzeltmesi" testid="posted-stay-rate-correction-form" onClose={() => setShowPriceCorrection(false)} loading={loading}
          onSubmit={() => exec(async () => {
            const targetTotal = parseMoney(priceCorrectionForm.target_total);
            if (!Number.isFinite(targetTotal) || targetTotal < 0) throw new Error('Hedef konaklama toplamını girin');
            if (!priceCorrectionForm.reason.trim()) throw new Error('Fiyat düzeltme gerekçesi zorunludur');
            const result = await axios.post(`/pms/reservations/${booking.id}/apply-posted-stay-rate-correction`, {
              target_total: targetTotal,
              reason: priceCorrectionForm.reason.trim(),
            });
            toast.success(`${fmtCurrency(result.data?.adjustment_amount, currency)} fiyat düzeltmesi kaydedildi`);
            setShowPriceCorrection(false);
            await onRefresh?.();
          })}>
          <p className="text-xs leading-5 text-amber-900">Night Audit ile kapanmış oda tahakkukları değişmez. Sistem, hedef toplam ile mevcut net tahakkuk arasındaki farkı denetim izli indirim kaydı olarak folyoya işler.</p>
          <FormField label={`Hedef konaklama toplamı (${currency})`} type="text" inputMode="decimal" hint="Virgül veya nokta ile iki ondalık basamak." value={priceCorrectionForm.target_total} onChange={v => setPriceCorrectionForm(p => ({ ...p, target_total: v }))} />
          <FormField label="Düzeltme gerekçesi" value={priceCorrectionForm.reason} onChange={v => setPriceCorrectionForm(p => ({ ...p, reason: v }))} placeholder="Örn. son gece fiyatı hatalı girildi" />
        </FormPanel>
      )}

      {showPrintableFolio && (
        <FolioPrintOptions key={`print:${booking.id}`} folios={folioList} charges={charges || []} extraCharges={extra_charges || []} payments={payments || []} booking={booking} property={property} guest={guest} room={room} currentFolioId={targetFolioId} onClose={() => setShowPrintableFolio(false)} />
      )}

      {showDetails && <ReservationFolioDetails key={booking.id} booking={booking} guest={guest} folios={folioList}
        initialFolioId={targetFolioId || (folioList.length === 1 ? folioList[0].id : '')}
        readOnly={readOnly} onClose={() => setShowDetails(false)} onChanged={onRefresh} />}
      {!readOnly && <Button variant="outline" onClick={() => setShowTools(v => !v)} disabled={folioList.filter(f => f.status === 'open').length < 2}>
        Folyo birleştirme ve yönlendirme
      </Button>}
      {showTools && !readOnly && <FolioCardTools key={booking.id} booking={booking} folios={folioList} onChanged={onRefresh} onClose={() => setShowTools(false)} />}

      <div className="space-y-3 rounded-xl border bg-white p-4">
        <div className="flex items-center justify-between">
          <div><h3 className="text-sm font-semibold text-slate-900">Hesap hareketleri</h3><p className="mt-1 text-xs text-slate-500">{viewedFolio ? `${viewedFolio.folio_number} · ${folioPayorLabel(viewedFolio)}` : 'Rezervasyona ait tüm hesaplar'} · Hizmet zamanı ile kayda alınma zamanı ayrı gösterilir.</p></div>
          <Button variant="link" size="sm" className="h-auto p-0 text-indigo-600 hover:text-indigo-700" onClick={() => setShowDetails(true)} disabled={!folios || folios.length === 0}>
            Aktarım, iade ve hesap ayrıntıları
          </Button>
        </div>
        {targetFolioId && <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
          <p>Yalnız seçili hesap gösteriliyor. Hesaba bağlanmamış eski kalemler, birden fazla hesap varsa bu listede ve misafir çıktısında gösterilmez.</p>
          <Button size="sm" variant="ghost" onClick={() => selectTargetFolio('')}>Tüm hareketleri göster</Button>
        </div>}
        {allItems.length === 0 ? <div className="text-center py-6 text-gray-400 text-sm">Bu kapsamda işlem bulunmuyor</div> : (
          allItems.map((item, i) => {
            const received = item._type === 'payment' ? parseReceivedCurrency(item.notes, item) : null;
            const refund = item._type === 'payment' && isRefundPayment(item);
            const effect = item._type === 'payment' ? -signedFolioPayment(item) : Number(item.total ?? item.charge_amount ?? item.amount);
            return (
            <div key={item.id || i} className={`flex flex-wrap items-start gap-3 border-t pt-3 ${item.voided ? 'opacity-60 bg-gray-50' : 'bg-white'}`}>
              <div className={`w-8 h-8 rounded-full flex items-center justify-center ${item._type === 'payment' ? 'bg-emerald-100' : 'bg-amber-100'}`}>
                {item._type === 'payment' ? <CreditCard className="w-4 h-4 text-emerald-600" /> : <Receipt className="w-4 h-4 text-amber-600" />}
              </div>
              <div className="flex-1 min-w-0">
                <div className="text-sm font-medium text-gray-800">
                  {item._type === 'payment' && isNonCashPayment(item) ? itemKind(item) : item.description || item.charge_name || (refund ? 'Ödeme iadesi' : item._type === 'payment' ? folioPaymentLabel(item) : item.method || item.payment_type || '-')}
                  {item.voided && <span className="ml-2 rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-semibold text-red-700">İPTAL</span>}
                </div>
                <div className="mt-1 text-xs text-slate-500">
                  <span className="font-medium text-slate-500">{itemKind(item)}</span>
                  {item._type !== 'payment' && <span className="ml-2">{serviceTimingLabel(item)}</span>}
                  {item.agency_name && <span className="ml-2 text-indigo-600">({item.agency_name})</span>}
                </div>
                {(item.created_at || item.posted_at || item.processed_at) && <p className="mt-1 text-[11px] text-slate-500">Kayda alınma: {fmtTs(item.created_at || item.posted_at || item.processed_at)}</p>}
                {item._type === 'payment' && item.voided && !isNonCashPayment(item) && (
                  <div className="mt-1 space-y-0.5 text-xs text-slate-600" data-testid={`voided-payment-source-${item.id || i}`}>
                    <p>Özgün hesap tutarı: {item.amount != null && Number.isFinite(Number(item.amount))
                      ? fmtCurrency(Math.abs(Number(item.amount)), item.currency || currency) : 'Doğrulanamadı'}</p>
                    {received && <p>Özgün alınan tutar: {fmtCurrency(Math.abs(received.amount), received.currency)}</p>}
                    {item.exchange_rate != null && Number.isFinite(Number(item.exchange_rate)) && Number(item.exchange_rate) > 0 && (
                      <p>Kayıtlı kur: {Number(item.exchange_rate).toLocaleString('tr-TR', { maximumFractionDigits: 12 })}</p>
                    )}
                    <p>İptal kaydıdır; güncel tahsilata ve bakiyeye eklenmez.</p>
                  </div>
                )}
                {received && !item.voided && !isNonCashPayment(item) && (
                  <div className="mt-1 text-xs font-semibold text-emerald-700" data-testid={`received-currency-${item.id || i}`}>
                    {refund ? 'İade edilen:' : 'Alınan:'} {fmtCurrency(Math.abs(received.amount), received.currency)}
                  </div>
                )}
              </div>
              <div data-testid={`folio-event-amount-${item.id || i}`} className={`ml-auto shrink-0 whitespace-nowrap text-sm font-semibold tabular-nums ${refund ? 'text-rose-700' : item._type === 'payment' ? 'text-emerald-700' : 'text-slate-900'}`}>
                {effect < 0 ? '−' : '+'}{fmtCurrency(Math.abs(effect), item.currency || currency)}
              </div>
            </div>
          );
          })
        )}
      </div>
    </div>
  );
}
