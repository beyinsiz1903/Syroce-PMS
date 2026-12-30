import { formatCalendarDay } from '@/lib/displayDate';
import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useMemo, useRef, useEffect } from 'react';
import { toast } from 'sonner';
import POSRoomChargeReversal from '@/components/folio/POSRoomChargeReversal';
import axios from 'axios';
import { useTranslation } from 'react-i18next';
import { Card, CardContent } from '@/components/ui/card';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { Plus, ClipboardList, DollarSign, RotateCcw, FileText, ArrowLeftRight, Printer, Send, Loader2, KeyRound, RefreshCw, AlertTriangle, Receipt, CreditCard } from 'lucide-react';
import {
  classifyGuestPayment,
  guestPaymentClassificationLabel,
} from '@/utils/paymentClassification';
import { folioPayorLabel, folioCategoryLabel, serviceTimingLabel, unpostedRoomAmount } from '@/lib/folioPresentation';
import { folioPaymentLabel, canVoidFolioEvent, signedFolioPayment, isNonCashPayment, isEffectivePayment } from '@/lib/folioPayments';
import { projectFrontdeskPresentation, storedPresentationTenant } from '@/lib/frontdeskPresentation';
import { submitFinancialIntent } from '@/lib/depositIntent';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { calculateFinancialLine, parseExchangeRate, parseMoney, parseQuantity, parseTaxRate } from '@/lib/financialInput';
import { HOTEL_EVENT_TIME_ZONE_LABEL, formatHotelEventTimestamp } from '@/lib/hotelEventTime';
const VAT_OPTIONS = [{
  value: '0',
  label: '%0'
}, {
  value: '1',
  label: '%1'
}, {
  value: '8',
  label: '%8'
}, {
  value: '10',
  label: '%10 (Konaklama/F&B)'
}, {
  value: '18',
  label: '%18'
}, {
  value: '20',
  label: '%20'
}];
const fmt = n => n == null || n === '' || !Number.isFinite(Number(n)) ? '—' : Number(n).toFixed(2);
const SPLIT_METHODS = [
  ['cash', 'folio.cash', 'Cash'],
  ['card', 'folio.card', 'Card'],
  ['bank_transfer', 'folio.bankTransfer', 'Bank transfer'],
];
const refundable = payment => canVoidFolioEvent({ ...payment, type: 'payment' });
const FolioViewDialog = ({
  open,
  onClose,
  selectedFolio,
  folios = [],
  folioCharges = [],
  folioPayments = [],
  guests = [],
  bookings = [],
  onChargePosted,
  onPaymentPosted,
  onPickFolio,
  isLoading = false,
  readOnly = false
}) => {
  const {
    t
  } = useTranslation();
  const folioCurrency = (selectedFolio?.currency || bookings.find(b => b.id === selectedFolio?.booking_id)?.currency || cachedTenantCurrency()).toUpperCase().replace(/^TL$/, 'TRY');
  const selectedBooking = bookings.find(b => b.id === selectedFolio?.booking_id);
  const guestId = selectedFolio?.guest_id || selectedBooking?.guest_id;
  const guestName = guests.find(g => g.id && g.id === guestId)?.name || selectedFolio?.guest_name || selectedBooking?.guest_name || '—';
  const unpostedRoom = selectedFolio?.status === 'open'
    ? unpostedRoomAmount({ booking: selectedBooking, folios, charges: folioCharges }) : 0;
  const expectedBalance = Math.round((Number(selectedFolio?.balance || 0) + unpostedRoom) * 100) / 100;
  // A negative ledger that the coming room nights will use up is a prepayment.
  const isPrepaid = Number(selectedFolio?.balance || 0) < 0 && unpostedRoom > 0 && expectedBalance >= 0;
  const canWrite = !readOnly && !isLoading && selectedFolio?.status === 'open';
  const writeLock = useRef(false);
  const viewGeneration = useRef(0);
  const writeIntents = useRef({});
  const [writing, setWriting] = useState(false);
  const [receivedToTryRate, setReceivedToTryRate] = useState('');
  const [splitAmounts, setSplitAmounts] = useState({});
  const [splitReferences, setSplitReferences] = useState({});
  const splitIntentKey = `pms:folio-split:v1:${selectedFolio?.id}`;
  const splitPayments = SPLIT_METHODS
    .filter(([method]) => (splitAmounts[method] || '').trim())
    .map(([method]) => ({
      method, amount: parseMoney(splitAmounts[method]), reference: splitReferences[method]?.trim() || null,
    }));
  const splitReady = splitPayments.length >= 2 && splitPayments.every(({ amount }) => Number.isFinite(amount) && amount > 0);
  const splitTotal = splitPayments.reduce((total, { amount }) => total + (Number.isFinite(amount) ? Math.round(amount * 100) : 0), 0) / 100;
  const money = (value) => value == null ? '—' : formatCurrency(value, folioCurrency, { decimals: 2 });
  const [subDialog, setSubDialog] = useState(null);
  const [expandedChargeItems, setExpandedChargeItems] = useState({});
  const [voidTarget, setVoidTarget] = useState(null);
  const [voidReason, setVoidReason] = useState('');
  const [voidLoading, setVoidLoading] = useState(false);
  const [pinGate, setPinGate] = useState({
    open: false,
    label: '',
    onVerified: null
  });
  const [pinValue, setPinValue] = useState('');
  const [pinSubmitting, setPinSubmitting] = useState(false);
  const [proforma, setProforma] = useState(null);
  const [proformaLoading, setProformaLoading] = useState(false);
  const [operations, setOperations] = useState(null);
  const [opsLoading, setOpsLoading] = useState(false);
  const [openFolios, setOpenFolios] = useState([]);
  const [transferTargetId, setTransferTargetId] = useState('');
  const [transferChargeIds, setTransferChargeIds] = useState([]);
  const [transferReason, setTransferReason] = useState('');
  const [transferLoading, setTransferLoading] = useState(false);
  const [newFolioCharge, setNewFolioCharge] = useState({
    charge_category: 'room',
    description: '',
    amount: 0,
    quantity: 1,
    auto_calculate_tax: false,
    vat_rate: '0',
    discount_amount: 0,
    discount_reason: ''
  });
  const [newFolioPayment, setNewFolioPayment] = useState({
    amount: 0,
    method: 'card',
    reference: '',
    notes: ''
  });
  useEffect(() => {
    viewGeneration.current += 1;
    setSubDialog(null);
    setVoidTarget(null);
    setVoidReason('');
    setPinGate({ open: false, label: '', onVerified: null });
    setPinValue('');
    setPinSubmitting(false);
    setTransferChargeIds([]);
    setTransferTargetId('');
    setOpenFolios([]);
    setProforma(null);
    setProformaLoading(false);
    setOperations(null);
    setOpsLoading(false);
    setExpandedChargeItems({});
    setReceivedToTryRate('');
    setNewFolioCharge({ charge_category: 'room', description: '', amount: 0, quantity: 1,
      auto_calculate_tax: false, vat_rate: '0', discount_amount: 0, discount_reason: '' });
    setNewFolioPayment({ amount: 0, method: 'card', reference: '', notes: '' });
    return () => { viewGeneration.current += 1; };
  }, [selectedFolio?.id, open]);
  const getWriteIntent = (kind, payload) => {
    const scope = `${kind}:${selectedFolio.id}`;
    // Payment classification is derived from a balance that can refresh after
    // a lost response. Retry the original payload, not a new classification.
    const signature = JSON.stringify(kind === 'payment' ? { ...payload, payment_type: undefined } : payload);
    const existing = writeIntents.current[scope];
    if (existing && existing.signature !== signature) {
      throw new Error('Önceki işlemin sonucu belirsiz. Tutarı değiştirmeden aynı işlemi tekrar deneyin veya folyo hareketlerini kontrol edin.');
    }
    const intent = existing || { signature, key: window.crypto.randomUUID(), payload };
    writeIntents.current[scope] = intent;
    return { scope, ...intent };
  };
  const refreshAfterWrite = async callback => {
    try {
      await callback?.(selectedFolio.id);
    } catch {
      // A read/refresh failure must not turn a committed receipt into a
      // failed-looking draft that the operator could submit a second time.
      toast.warning('İşlem kaydedildi, ancak folyo yenilenemedi. Yenile ile hareketleri kontrol edin.');
    }
  };
  const chargePreview = useMemo(() => {
    const line = calculateFinancialLine({
      unitAmount: newFolioCharge.amount,
      quantity: newFolioCharge.quantity,
      discountAmount: newFolioCharge.discount_amount,
      vatRate: newFolioCharge.vat_rate,
    });
    return {
      sub: line.subtotal,
      disc: line.discount,
      net: line.net,
      rate: line.vatRate,
      vat: line.vat,
      total: line.total
    };
  }, [newFolioCharge.amount, newFolioCharge.quantity, newFolioCharge.discount_amount, newFolioCharge.vat_rate]);
  const handlePostCharge = async e => {
    e.preventDefault();
    if (!canWrite || writeLock.current) return;
    if (chargePreview.disc > 0 && !newFolioCharge.discount_reason.trim()) {
      toast.error('İndirim için neden zorunlu');
      return;
    }
    const amount = parseMoney(newFolioCharge.amount);
    const quantity = parseQuantity(newFolioCharge.quantity);
    const vatRate = parseTaxRate(newFolioCharge.vat_rate);
    const discountAmount = parseMoney(newFolioCharge.discount_amount);
    if (!newFolioCharge.description.trim() || !Number.isFinite(amount) || amount < 0 || !Number.isFinite(quantity) || quantity <= 0 || !Number.isFinite(vatRate) || vatRate < 0 || !Number.isFinite(discountAmount) || discountAmount < 0) {
      toast.error('Birim fiyat, adet, indirim ve KDV değerlerini doğru girin.');
      return;
    }
    let intent;
    writeLock.current = true;
    setWriting(true);
    try {
      intent = getWriteIntent('charge', {
        charge_category: newFolioCharge.charge_category,
        description: newFolioCharge.description,
        amount,
        quantity,
        auto_calculate_tax: !!newFolioCharge.auto_calculate_tax,
        vat_rate: vatRate,
        discount_amount: discountAmount,
        discount_reason: newFolioCharge.discount_reason.trim() || null
      });
      await axios.post(`/folio/${selectedFolio.id}/charge`, intent.payload, { headers: { 'Idempotency-Key': intent.key } });
      delete writeIntents.current[intent.scope];
      toast.success('İşlem eklendi');
      setNewFolioCharge({
        charge_category: 'room',
        description: '',
        amount: 0,
        quantity: 1,
        auto_calculate_tax: false,
        vat_rate: '0',
        discount_amount: 0,
        discount_reason: ''
      });
      setSubDialog(null);
      await refreshAfterWrite(onChargePosted);
    } catch (error) {
      if (intent && error.response?.status >= 400 && error.response?.status < 500 && error.response?.status !== 409) delete writeIntents.current[intent.scope];
      toast.error(displayErrorMessage(error.response?.data?.detail || error.message || 'İşlem eklenemedi'));
    } finally {
      writeLock.current = false;
      setWriting(false);
    }
  };
  const handlePostPayment = async e => {
    e.preventDefault();
    if (!canWrite || writeLock.current) return;
    const amount = parseMoney(newFolioPayment.amount);
    const rate = parseExchangeRate(receivedToTryRate);
    if (!Number.isFinite(amount) || amount <= 0) {
      toast.error('Sıfırdan büyük tutarı virgül veya nokta ile girin.');
      return;
    }
    if (folioCurrency !== 'TRY' && (!Number.isFinite(rate) || rate <= 0)) {
      toast.error('Dövizli tahsilat için işlem anındaki TL kasa kurunu girin.');
      return;
    }
    let intent;
    writeLock.current = true;
    setWriting(true);
    try {
      intent = getWriteIntent('payment', {
        ...newFolioPayment,
        amount,
        currency: folioCurrency,
        ...(folioCurrency !== 'TRY' ? { received_to_try_rate: rate } : {}),
        payment_type: classifyGuestPayment(amount, selectedFolio.balance),
      });
      await axios.post(`/folio/${selectedFolio.id}/payment`, intent.payload, { headers: { 'Idempotency-Key': intent.key } });
      delete writeIntents.current[intent.scope];
      toast.success('Ödeme alındı');
      setNewFolioPayment({
        amount: 0,
        method: 'card',
        reference: '',
        notes: ''
      });
      setSubDialog(null);
      await refreshAfterWrite(onPaymentPosted);
    } catch (error) {
      if (intent && error.response?.status >= 400 && error.response?.status < 500 && error.response?.status !== 409) delete writeIntents.current[intent.scope];
      toast.error(displayErrorMessage(error.response?.data?.detail || error.message || 'Ödeme eklenemedi'));
    } finally {
      writeLock.current = false;
      setWriting(false);
    }
  };
  const openSplitPayment = () => {
    setSplitAmounts({});
    setSplitReferences({});
    setReceivedToTryRate('');
    try {
      const pending = JSON.parse(sessionStorage.getItem(splitIntentKey) || 'null')?.body?.payments;
      if (pending?.length) {
        setSplitAmounts(Object.fromEntries(pending.map(line => [line.method, String(line.amount)])));
        setSplitReferences(Object.fromEntries(pending.map(line => [line.method, line.reference || ''])));
        setReceivedToTryRate(String(pending[0].received_to_try_rate ?? ''));
      }
    } catch { /* An unusable draft will be checked before sending. */ }
    setSubDialog('post-split-payment');
  };
  const handleSplitPayment = async event => {
    event.preventDefault();
    if (!canWrite || writeLock.current || !splitReady) return;
    const rate = parseExchangeRate(receivedToTryRate);
    if (folioCurrency !== 'TRY' && (!Number.isFinite(rate) || rate <= 0)) return;
    writeLock.current = true;
    setWriting(true);
    try {
      await submitFinancialIntent(splitIntentKey, {
        currency: folioCurrency,
        payments: splitPayments.map(line => ({
          ...line, ...(folioCurrency !== 'TRY' ? { received_to_try_rate: rate } : {}),
        })),
      }, ({ request_id, ...body }) => axios.post(`/folio/${selectedFolio.id}/split-payment`, body, {
        headers: { 'Idempotency-Key': request_id },
      }), { conflictRejectsWrite: true });
      toast.success(t('folio.splitPaymentSaved', 'Split payment recorded'));
      setSubDialog(null);
      await refreshAfterWrite(onPaymentPosted);
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || error.message || t('messages.error.saveFailed')));
    } finally {
      writeLock.current = false;
      setWriting(false);
    }
  };
  const requirePin = (label, onVerified) => {
    setPinValue('');
    setPinGate({
      open: true,
      label,
      onVerified
    });
  };
  const closePinGate = () => {
    setPinGate({
      open: false,
      label: '',
      onVerified: null
    });
    setPinValue('');
    setPinSubmitting(false);
  };
  const verifyPin = async () => {
    const pin = pinValue.trim();
    if (!pin) {
      toast.error('PIN gerekli');
      return;
    }
    const generation = viewGeneration.current;
    setPinSubmitting(true);
    try {
      await axios.post(
        '/cashier/peer-verify',
        { pin },
        { _skipAuthRetry: true },
      );
      if (generation !== viewGeneration.current) return;
      const cb = pinGate.onVerified;
      closePinGate();
      if (cb) await cb();
    } catch (e) {
      if (e?.response?.status === 429) {
        const retry = e.response.headers?.['retry-after'] ?? e.response.data?.retry_after ?? null;
        const detail = e.response?.data?.detail || 'Çok fazla PIN denemesi, lütfen bekleyin';
        toast.error(displayErrorMessage(retry ? `${detail} (${retry}s)` : detail));
      } else if (e?.response?.status === 401) {
        toast.error(displayErrorMessage(e.response?.data?.detail || 'PIN hatalı'));
      } else {
        toast.error(displayErrorMessage('PIN doğrulanamadı: ' + (e.response?.data?.detail || e.message)));
      }
      setPinSubmitting(false);
    }
  };
  const doVoidPayment = async () => {
    if (!canWrite || !voidTarget || !refundable(voidTarget) || writeLock.current) return;
    writeLock.current = true;
    setVoidLoading(true);
    try {
      await axios.post(`/folio/${selectedFolio.id}/payment/${voidTarget.id}/void`, {
        reason: voidReason.trim()
      });
      toast.success('Ödeme iade edildi');
      await refreshAfterWrite(onPaymentPosted);
      setVoidTarget(null);
      setVoidReason('');
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || 'İade başarısız'));
    }
    writeLock.current = false;
    setVoidLoading(false);
  };
  const handleVoidPayment = () => {
    if (!canWrite || !voidTarget || !refundable(voidTarget) || writeLock.current) return;
    if (!voidReason.trim()) {
      toast.error('İade nedeni zorunlu');
      return;
    }
    requirePin('Ödeme iadesi öncesi PIN doğrulayın', doVoidPayment);
  };
  const loadProforma = async () => {
    if (!selectedFolio) return;
    const generation = viewGeneration.current;
    setProformaLoading(true);
    try {
      const res = await axios.post(`/folio/${selectedFolio.id}/proforma`);
      if (generation !== viewGeneration.current) return;
      setProforma(projectFrontdeskPresentation(res.data, storedPresentationTenant()));
      setSubDialog('proforma');
    } catch (error) {
      if (generation !== viewGeneration.current) return;
      toast.error(displayErrorMessage(error.response?.data?.detail || 'Proforma alınamadı'));
    }
    setProformaLoading(false);
  };
  const loadOperations = async () => {
    if (!selectedFolio) return;
    const generation = viewGeneration.current;
    setOpsLoading(true);
    try {
      const res = await axios.get(`/folio/${selectedFolio.id}/operations`);
      if (generation !== viewGeneration.current) return;
      setOperations(res.data);
      setSubDialog('operations');
    } catch (error) {
      if (generation !== viewGeneration.current) return;
      toast.error(displayErrorMessage(error.response?.data?.detail || 'Geçmiş alınamadı'));
    }
    setOpsLoading(false);
  };
  const openTransferDialog = async () => {
    if (!canWrite) return;
    const generation = viewGeneration.current;
    setTransferTargetId('');
    setTransferChargeIds([]);
    setTransferReason('');
    try {
      const res = await axios.get('/folio/list', {
        params: {
          status: 'open', limit: 500
        }
      });
      if (generation !== viewGeneration.current) return;
      const list = (res.data?.folios || res.data || []).filter(f => f.id !== selectedFolio.id &&
        f.booking_id && String(f.currency || '').toUpperCase().replace(/^TL$/, 'TRY') === folioCurrency);
      setOpenFolios(list);
    } catch (error) {
      if (generation !== viewGeneration.current) return;
      toast.error(displayErrorMessage(error.response?.data?.detail || 'Açık folio listesi alınamadı'));
      setOpenFolios([]);
    }
    if (generation === viewGeneration.current) setSubDialog('transfer');
  };
  const toggleTransferCharge = id => {
    setTransferChargeIds(prev => prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]);
  };
  const handleTransferSubmit = async () => {
    if (!canWrite || writeLock.current) return;
    if (!transferTargetId) {
      toast.error('Hedef folio seçin');
      return;
    }
    if (transferChargeIds.length === 0) {
      toast.error('En az bir işlem seçin');
      return;
    }
    if (!transferReason.trim()) {
      toast.error('Aktarım nedeni zorunlu');
      return;
    }
    let intent;
    writeLock.current = true;
    setTransferLoading(true);
    try {
      intent = getWriteIntent('transfer', {
        operation_type: 'transfer',
        from_folio_id: selectedFolio.id,
        to_folio_id: transferTargetId,
        charge_ids: [...transferChargeIds].sort(),
        reason: transferReason.trim()
      });
      await axios.post('/folio/transfer', { ...intent.payload, request_id: intent.key });
      delete writeIntents.current[intent.scope];
      toast.success('İşlemler aktarıldı');
      setSubDialog(null);
      await refreshAfterWrite(onChargePosted);
    } catch (error) {
      if (intent && error.response?.status >= 400 && error.response?.status < 500 && error.response?.status !== 409) delete writeIntents.current[intent.scope];
      toast.error(displayErrorMessage(error.response?.data?.detail || error.message || 'Aktarım başarısız'));
    } finally {
      writeLock.current = false;
      setTransferLoading(false);
    }
  };
  const printProforma = () => {
    const node = document.getElementById('proforma-printable');
    if (!node) return;
    const win = window.open('', '_blank', 'width=900,height=700');
    if (!win) return;
    win.document.write(`<html><head><title>Proforma ${proforma?.folio?.folio_number || ''}</title>
<style>
body{font-family:system-ui,sans-serif;padding:24px;color:#111}
h1,h2,h3{margin:8px 0}
table{width:100%;border-collapse:collapse;margin:10px 0}
th,td{border:1px solid #ddd;padding:6px 8px;font-size:12px;text-align:left}
th{background:#f5f5f5}
.right{text-align:right}
.muted{color:#666;font-size:11px}
.totals td{font-weight:600}
</style></head><body>${node.innerHTML}</body></html>`);
    win.document.close();
    win.focus();
    setTimeout(() => {
      win.print();
      win.close();
    }, 300);
  };
  return <>
      <Dialog open={open} onOpenChange={o => !o && onClose()}>
        <DialogContent className="z-[80] max-w-5xl max-h-[90vh] overflow-y-auto" overlayClassName="z-[70]">
          <DialogHeader>
            <DialogTitle>{t('pms.folioManagement', 'Folio Yönetimi')}</DialogTitle>
            <DialogDescription>
              {selectedFolio && `Folio ${selectedFolio.folio_number} - ${folioPayorLabel(selectedFolio)}`}
            </DialogDescription>
          </DialogHeader>

          {isLoading && <div className="py-12 text-center" data-testid="folio-loading">
              <Loader2 className="w-8 h-8 mx-auto animate-spin text-indigo-500 mb-3" />
              <p className="text-sm text-gray-600">Folyo yükleniyor…</p>
              <p className="text-xs text-gray-400 mt-1">
                Birkaç saniye sürebilir. Yanıt gelmezse sayfayı yenileyin.
              </p>
            </div>}

          {!isLoading && !selectedFolio && folios.length === 0 && <div className="py-16 text-center px-4" data-testid="folio-empty">
              <div className="mx-auto w-16 h-16 bg-gray-50 flex items-center justify-center rounded-full mb-4 border border-gray-100 shadow-sm">
                <FileText className="w-8 h-8 text-gray-400 opacity-80" />
              </div>
              <h3 className="text-lg font-bold text-gray-800 mb-2 font-['Space_Grotesk']">Folyo Bulunamadı</h3>
              <p className="text-sm text-gray-500 max-w-sm mx-auto leading-relaxed">
                Bu rezervasyon için henüz oluşturulmuş bir folyo yok. Genellikle check-in işlemi yapıldığında veya rezervasyona bir harcama işlendiğinde folyo otomatik olarak açılır.
              </p>
              <div className="mt-6 flex justify-center">
                <Button variant="outline" onClick={onClose} className="px-6">
                  Kapat
                </Button>
              </div>
            </div>}

          {!isLoading && !selectedFolio && folios.length > 0 && <div className="py-8 space-y-3" data-testid="folio-picker">
              <p className="text-sm text-gray-600 text-center">
                Bu rezervasyonda birden fazla folyo var — açmak istediğinizi seçin:
              </p>
              <div className="grid gap-2 max-w-md mx-auto">
                {folios.map(f => <Button key={f.id} variant="outline" onClick={() => onPickFolio?.(f.id)} className="justify-between h-auto py-2.5">
                    <span className="font-medium">
                      {f.folio_number || f.id?.slice(0, 8)} · {folioPayorLabel(f)} · {f.status === 'closed' ? 'Kapalı' : f.status === 'open' ? 'Açık' : 'Durum belirtilmemiş'}
                    </span>
                    <span className="text-xs text-gray-500">
                      Bakiye: {formatCurrency(f.balance, f.currency || bookings.find(b => b.id === f.booking_id)?.currency || folioCurrency, { decimals: 2 })}
                    </span>
                  </Button>)}
              </div>
            </div>}

          {!isLoading && selectedFolio && <div className="space-y-6">
              <div className="bg-white p-6 rounded-xl border border-gray-200 shadow-sm">
                <div className="grid grid-cols-3 gap-6 divide-x divide-gray-100">
                  <div className="px-4">
                    <div className="text-[11px] font-bold text-gray-400 uppercase tracking-wider mb-1">{t('pms.guest', 'Misafir Bilgileri')}</div>
                    <div className="font-semibold text-gray-900 text-lg">
                      {guestName}
                    </div>
                  </div>
                  <div className="px-6">
                    <div className="text-[11px] font-bold text-gray-400 uppercase tracking-wider mb-1">{t('pms.reservation', 'Konaklama Tarihleri')}</div>
                    <div className="font-semibold text-gray-800 text-base mt-1">
                      {(() => {
                    const booking = bookings.find(b => b.id === selectedFolio.booking_id);
                    if (!booking) return '—';
                    return `${formatCalendarDay(booking.check_in)}  →  ${formatCalendarDay(booking.check_out)}`;
                  })()}
                    </div>
                  </div>
                  <div className="px-6 flex flex-col items-end justify-center">
                    <div className="text-[11px] font-bold text-gray-400 uppercase tracking-wider mb-1">{t('pms.currentBalance', 'Güncel Bakiye')}</div>
                    <div className={`text-3xl font-black tabular-nums tracking-tight ${selectedFolio.balance > 0 ? 'text-blue-600' : selectedFolio.balance < 0 ? 'text-emerald-600' : 'text-gray-800'}`}>
                      {money(selectedFolio.balance)}
                    </div>
                    <div className="mt-2">
                      {selectedFolio.balance > 0 ? <span className="px-2.5 py-1 rounded-full text-xs font-semibold bg-blue-100 text-blue-700">Tahsilat Bekliyor</span> : selectedFolio.balance < 0 ? <span className="px-2.5 py-1 rounded-full text-xs font-semibold bg-emerald-100 text-emerald-700">{isPrepaid ? 'Ön ödeme' : 'İade Bekliyor'}</span> : <span className="px-2.5 py-1 rounded-full text-xs font-semibold bg-gray-100 text-gray-600">Bakiye Dengeli</span>}
                    </div>
                    {unpostedRoom > 0 && <div className="mt-2 text-right text-xs text-gray-600" data-testid="folio-unposted-room">
                        <div>Henüz tahakkuk etmemiş konaklama: {money(unpostedRoom)}</div>
                        <div className="font-semibold">Konaklama dahil bakiye: {money(expectedBalance)}</div>
                      </div>}
                  </div>
                </div>
              </div>

              <div className="flex flex-wrap gap-2 items-center justify-between bg-gray-50 p-2 rounded-lg border border-gray-100">
                <div className="flex flex-wrap gap-2">
                  <Button disabled={writing || !canWrite} onClick={() => setSubDialog('post-charge')} variant="default" className="bg-blue-600 hover:bg-blue-700 text-white shadow-sm">
                    <Plus className="w-4 h-4 mr-1.5" /> İşlem Ekle
                  </Button>
                  <Button disabled={writing || !canWrite} onClick={() => setSubDialog('post-payment')} variant="default" className="bg-emerald-600 hover:bg-emerald-700 text-white shadow-sm">
                    <Plus className="w-4 h-4 mr-1.5" /> Ödeme Ekle
                  </Button>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button onClick={loadProforma} variant="outline" disabled={proformaLoading} className="bg-white hover:bg-gray-50">
                    <FileText className="w-4 h-4 mr-1.5 text-gray-500" /> {proformaLoading ? 'Hazırlanıyor…' : 'Proforma Fatura'}
                  </Button>
                  <Button onClick={loadOperations} variant="outline" disabled={opsLoading} className="bg-white hover:bg-gray-50">
                    <ArrowLeftRight className="w-4 h-4 mr-1.5 text-gray-500" /> {opsLoading ? 'Yükleniyor…' : 'Transfer Geçmişi'}
                  </Button>
                  <Button disabled={!canWrite || writing} onClick={openTransferDialog} variant="outline" className="bg-white hover:bg-gray-50">
                    <Send className="w-4 h-4 mr-1.5 text-gray-500" /> İşlem Aktar
                  </Button>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-6">
                <div>
                  <h3 className="text-lg font-bold text-gray-800 mb-3 flex items-center">
                    <ClipboardList className="w-5 h-5 mr-2 text-blue-600" /> İşlemler
                  </h3>
                  <div className="space-y-2 max-h-[450px] overflow-y-auto pr-1">
                    {folioCharges.length === 0 ? <div className="flex flex-col items-center justify-center py-12 px-4 border border-dashed border-gray-200 rounded-xl bg-gray-50 text-gray-400">
                        <Receipt className="w-10 h-10 mb-3 text-gray-300" />
                        <span className="font-medium">Henüz bir işlem eklenmemiş</span>
                      </div> : folioCharges.map(charge => {
                  const isPOSCharge = ['restaurant', 'food', 'bar', 'beverage', 'room_service'].includes(charge.charge_category);
                  const hasLineItems = charge.line_items && charge.line_items.length > 0;
                  const isExpanded = expandedChargeItems[charge.id];
                  const hasDiscount = (charge.discount_amount || 0) > 0;
                  const hasVat = (charge.vat_amount || 0) > 0;
                  const inclusiveCharge = charge.tax_inclusive && charge.tax_snapshot?.status === 'verified'
                    && Number.isFinite(Number(charge.net_amount)) && charge.net_amount != null
                    && Math.abs(Number(charge.net_amount) + Number(charge.vat_amount) - Number(charge.total ?? charge.total_amount ?? charge.amount)) < 0.005
                    && [0, Number(charge.vat_amount)].includes(Number(charge.tax_amount || 0));
                  const hasCity = !inclusiveCharge && (charge.tax_amount || 0) > 0;
                  return <Card key={charge.id} className={charge.voided ? 'opacity-50 bg-gray-50' : ''}>
                            <CardContent className="p-4">
                              <div className={`flex justify-between items-start ${isPOSCharge && hasLineItems ? 'cursor-pointer hover:bg-gray-50' : ''}`} onClick={() => {
                        if (isPOSCharge && hasLineItems) {
                          setExpandedChargeItems(prev => ({
                            ...prev,
                            [charge.id]: !prev[charge.id]
                          }));
                        }
                      }}>
                                <div className="flex-1">
                                  <div className="flex items-center gap-2">
                                    <div className="font-semibold">{charge.description}</div>
                                    {charge.report_source === 'extra' && <span className="text-xs text-blue-700">Ek ücret · Düzenleme ve iptal için Ek Ücretler sekmesini kullanın</span>}
                                    {charge.voided && <span className="text-xs bg-red-100 text-red-700 px-1.5 py-0.5 rounded">İPTAL</span>}
                                  </div>
                                  <div className="text-xs text-gray-500 capitalize">{folioCategoryLabel(charge)}</div>
                                  <div title={HOTEL_EVENT_TIME_ZONE_LABEL} className="text-xs text-gray-400">
                                    {serviceTimingLabel(charge)}
                                    {charge.created_at && <span className="block">Kayıt: {formatHotelEventTimestamp(charge.created_at)}</span>}
                                  </div>
                                  {hasDiscount && <div className="text-xs text-amber-700 mt-1">
                                      İndirim: −{money(charge.discount_amount)}
                                      {charge.discount_reason ? ` (${charge.discount_reason})` : ''}
                                    </div>}
                                </div>
                                <div className="text-right">
                                  <div className="font-bold">{money(charge.total ?? charge.total_amount ?? charge.amount)}</div>
                                  {(hasVat || hasCity) && <div className="text-[11px] text-gray-500 leading-tight mt-0.5">
                                      {hasDiscount && <div>Net: {money(charge.amount)}</div>}
                                      {hasVat && <div>KDV{charge.vat_rate != null ? ` %${charge.vat_rate}` : inclusiveCharge ? ' (tutara dahil)' : ' (oran belirtilmemiş)'}: {money(charge.vat_amount)}</div>}
                                      {hasCity && <div>Şehir vergisi: {money(charge.tax_amount)}</div>}
                                    </div>}
                                </div>
                              </div>
                              {charge.source_pos_order_id && !charge.voided && Number(charge.total ?? charge.total_amount ?? charge.amount) > 0 && <div className="mt-3">
                                <POSRoomChargeReversal key={`${selectedFolio.id}:${charge.source_pos_order_id}`} orderId={charge.source_pos_order_id} disabled={!canWrite || writing}
                                  onChanged={() => refreshAfterWrite(onChargePosted)} />
                              </div>}
                              {isExpanded && hasLineItems && <div className="mt-3 pt-3 border-t space-y-1">
                                  {charge.line_items.map((li, i) => <div key={li.id || i} className="flex justify-between text-xs text-gray-600">
                                      <span>{li.name || li.description} x{li.quantity}</span>
                                      <span>{money(li.total ?? li.amount)}</span>
                                    </div>)}
                                </div>}
                            </CardContent>
                          </Card>;
                })}
                  </div>
                </div>

                <div>
                  <h3 className="text-lg font-bold text-gray-800 mb-3 flex items-center">
                    <DollarSign className="w-5 h-5 mr-2 text-emerald-600" /> Ödemeler
                  </h3>
                  <div className="space-y-2 max-h-[450px] overflow-y-auto pr-1">
                    {folioPayments.length === 0 ? <div className="flex flex-col items-center justify-center py-12 px-4 border border-dashed border-gray-200 rounded-xl bg-gray-50 text-gray-400">
                        <CreditCard className="w-10 h-10 mb-3 text-gray-300" />
                        <span className="font-medium">Henüz bir tahsilat yapılmamış</span>
                      </div> : folioPayments.map(payment => <Card key={payment.id} className={payment.voided ? 'opacity-60 bg-red-50/30' : ''}>
                          <CardContent className="p-4">
                            <div className="flex justify-between items-start">
                              <div className="flex-1">
                                <div className="flex items-center gap-2">
                                  <span className="font-semibold capitalize">{folioPaymentLabel(payment)}</span>
                                  {payment.voided && <span className="px-1.5 py-0.5 bg-red-100 text-red-700 rounded text-[10px] font-medium">İPTAL / İADE</span>}
                                </div>
                                <div className="text-xs text-gray-500 capitalize">{!isEffectivePayment(payment) ? 'Bakiye hesabına dahil değil' : isNonCashPayment(payment) ? 'Hesap mahsubu' : signedFolioPayment(payment) < 0 ? 'Ödeme iadesi' : 'Tahsilat'}</div>
                                {(payment.deposit_id || payment.payment_type === 'deposit') && <div className="text-xs text-gray-500">İade için rezervasyonun depozito işlemlerini kullanın.</div>}
                                {payment.reference && <div className="text-xs text-gray-400">Ref: {payment.reference}</div>}
                                <div className="text-xs text-gray-400">
                                  {formatHotelEventTimestamp(payment.created_at || payment.processed_at)} · {HOTEL_EVENT_TIME_ZONE_LABEL}
                                </div>
                                {payment.voided && payment.void_reason && <div className="text-xs text-red-600 mt-1">İade nedeni: {payment.void_reason}</div>}
                              </div>
                              <div className="text-right">
                                <div className={`font-bold ${payment.voided ? 'text-gray-400 line-through' : 'text-green-600'}`}>
                                  {money(isEffectivePayment(payment) ? signedFolioPayment(payment) : payment.amount)}
                                </div>
                                {canWrite && refundable(payment) && <Button type="button" variant="ghost" size="sm" className="mt-1 h-7 text-red-600 hover:text-red-700 hover:bg-red-50" onClick={() => {
                          setVoidTarget(payment);
                          setVoidReason('');
                        }}>
                                    <RotateCcw className="w-3 h-3 mr-1" /> İade
                                  </Button>}
                              </div>
                            </div>
                          </CardContent>
                        </Card>)}
                  </div>
                </div>
              </div>
            </div>}
        </DialogContent>
      </Dialog>

      <Dialog open={subDialog === 'post-charge'} onOpenChange={o => !o && setSubDialog(null)}>
        <DialogContent className="z-[100] max-w-2xl" overlayClassName="z-[90]">
          <DialogHeader>
            <DialogTitle>İşlem Ekle</DialogTitle>
          </DialogHeader>
          <form onSubmit={handlePostCharge} className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label>Kategori</Label>
                <Select value={newFolioCharge.charge_category} onValueChange={v => setNewFolioCharge({
                ...newFolioCharge,
                charge_category: v
              })}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent className="z-[110]">
                    <SelectItem value="room">Konaklama</SelectItem>
                    <SelectItem value="food">Yiyecek</SelectItem>
                    <SelectItem value="beverage">İçecek</SelectItem>
                    <SelectItem value="minibar">Minibar</SelectItem>
                    <SelectItem value="laundry">Çamaşır</SelectItem>
                    <SelectItem value="spa">Spa</SelectItem>
                    <SelectItem value="phone">Telefon</SelectItem>
                    <SelectItem value="internet">İnternet</SelectItem>
                    <SelectItem value="parking">Otopark</SelectItem>
                    <SelectItem value="service_charge">Servis Bedeli</SelectItem>
                    <SelectItem value="other">Diğer</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label>KDV Oranı</Label>
                <Select value={newFolioCharge.vat_rate} onValueChange={v => setNewFolioCharge({
                ...newFolioCharge,
                vat_rate: v
              })}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent className="z-[110]">
                    {VAT_OPTIONS.map(o => <SelectItem key={o.value} value={o.value}>{o.label}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div>
              <Label>Açıklama</Label>
              <Input value={newFolioCharge.description} onChange={e => setNewFolioCharge({
              ...newFolioCharge,
              description: e.target.value
            })} required />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label>Birim Fiyat ({folioCurrency})</Label>
                <Input type="text" inputMode="decimal" value={newFolioCharge.amount} onChange={e => setNewFolioCharge({
                ...newFolioCharge,
                amount: e.target.value
              })} required />
              </div>
              <div>
                <Label>Adet</Label>
                <Input type="text" inputMode="decimal" value={newFolioCharge.quantity} onChange={e => setNewFolioCharge({
                ...newFolioCharge,
                quantity: e.target.value
              })} required />
              </div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label>İndirim ({folioCurrency})</Label>
                <Input type="text" inputMode="decimal" value={newFolioCharge.discount_amount} onChange={e => setNewFolioCharge({
                ...newFolioCharge,
                discount_amount: e.target.value
              })} />
              </div>
              <div>
                <Label>İndirim Nedeni {chargePreview.disc > 0 && <span className="text-red-600">*</span>}</Label>
                <Input value={newFolioCharge.discount_reason} onChange={e => setNewFolioCharge({
                ...newFolioCharge,
                discount_reason: e.target.value
              })} placeholder="Ör: Sadakat indirimi" />
              </div>
            </div>

            <div className="bg-gray-50 rounded p-3 text-sm space-y-1">
              <div className="flex justify-between"><span>Ara Toplam</span><span>{money(chargePreview.sub)}</span></div>
              {chargePreview.disc > 0 && <div className="flex justify-between text-amber-700"><span>İndirim</span><span>−{money(chargePreview.disc)}</span></div>}
              <div className="flex justify-between"><span>Net</span><span>{money(chargePreview.net)}</span></div>
              {chargePreview.rate > 0 && <div className="flex justify-between text-gray-600"><span>KDV %{chargePreview.rate}</span><span>{money(chargePreview.vat)}</span></div>}
              <div className="flex justify-between font-bold pt-1 border-t"><span>Toplam</span><span>{money(chargePreview.total)}</span></div>
              <div className="text-[11px] text-gray-500">Şehir vergisi (varsa) sunucuda otomatik eklenir.</div>
            </div>

            <Button type="submit" disabled={writing || !canWrite} className="w-full">{writing ? 'İşleniyor…' : 'Kaydet'}</Button>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={subDialog === 'post-payment'} onOpenChange={o => !o && setSubDialog(null)}>
        <DialogContent className="z-[100]" overlayClassName="z-[90]">
          <DialogHeader>
            <DialogTitle>Ödeme Ekle</DialogTitle>
          </DialogHeader>
          <form onSubmit={handlePostPayment} className="space-y-4">
            <div>
              <Label htmlFor="folio-payment-amount">Tutar ({folioCurrency})</Label>
              <Input id="folio-payment-amount" type="text" inputMode="decimal" value={newFolioPayment.amount} onChange={e => setNewFolioPayment({
              ...newFolioPayment,
              amount: e.target.value
            })} required />
            </div>
            {folioCurrency !== 'TRY' && <div>
              <Label htmlFor="folio-payment-try-rate">TL kasa kuru (1 {folioCurrency} = kaç TRY?)</Label>
              <Input id="folio-payment-try-rate" type="text" inputMode="decimal" value={receivedToTryRate} onChange={e => setReceivedToTryRate(e.target.value)} required />
              <p className="text-xs text-slate-500">Tahsilat {folioCurrency} olarak kaydedilir. TL raporlama değeri işlem anındaki bu kurla saklanır; 1:1 varsayılmaz.</p>
            </div>}
            <div>
              <Label>Ödeme Yöntemi</Label>
              <Select value={newFolioPayment.method} onValueChange={v => setNewFolioPayment({
              ...newFolioPayment,
              method: v
            })}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent className="z-[110]">
                  <SelectItem value="cash">Nakit</SelectItem>
                  <SelectItem value="card">Kredi Kartı</SelectItem>
                  <SelectItem value="bank_transfer">Banka Havalesi</SelectItem>
                  <SelectItem value="online">Online</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-600" data-testid="payment-classification">
              <div className="font-medium text-slate-700">
                {guestPaymentClassificationLabel(newFolioPayment.amount, selectedFolio?.balance)}
              </div>
              <div className="mt-0.5">Ödeme türü otomatik belirlenir; depozito ayrı depozito akışından alınır.</div>
            </div>
            <div>
              <Label>Referans</Label>
              <Input value={newFolioPayment.reference} onChange={e => setNewFolioPayment({
              ...newFolioPayment,
              reference: e.target.value
            })} />
            </div>
            <div className="flex flex-col gap-2 sm:flex-row">
              <Button type="button" variant="outline" disabled={writing || !canWrite} onClick={openSplitPayment}>
                {t('folio.splitPayment', 'Split payment')}
              </Button>
              <Button type="submit" disabled={writing || !canWrite} className="flex-1">{writing ? 'İşleniyor…' : 'Kaydet'}</Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={subDialog === 'post-split-payment'} onOpenChange={open => !open && !writing && setSubDialog(null)}>
        <DialogContent className="z-[100] max-h-[90dvh] overflow-y-auto" overlayClassName="z-[90]">
          <DialogHeader>
            <DialogTitle>{t('folio.splitPayment', 'Split payment')}</DialogTitle>
            <DialogDescription>
              {t('folio.splitPaymentInstructions', 'Enter the amounts received using at least two payment methods.')}
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={handleSplitPayment} className="space-y-3">
            {SPLIT_METHODS.map(([method, key, fallback]) => (
              <div key={method} className="grid grid-cols-2 items-end gap-2">
                <div>
                  <Label htmlFor={`split-amount-${method}`}>{t(key, fallback)} ({folioCurrency})</Label>
                  <Input id={`split-amount-${method}`} type="text" inputMode="decimal" placeholder="0,00"
                    value={splitAmounts[method] || ''} disabled={writing}
                    onChange={event => setSplitAmounts(values => ({ ...values, [method]: event.target.value }))} />
                </div>
                {method !== 'cash' && <div>
                  <Label htmlFor={`split-reference-${method}`}>{t('folio.splitPaymentReference', 'Transaction reference')}</Label>
                  <Input id={`split-reference-${method}`} maxLength={200} disabled={writing}
                    value={splitReferences[method] || ''}
                    onChange={event => setSplitReferences(values => ({ ...values, [method]: event.target.value }))} />
                </div>}
              </div>
            ))}
            {folioCurrency !== 'TRY' && <div>
              <Label htmlFor="split-try-rate">{t('folio.splitPaymentExchangeRate', 'TRY per {{currency}}', { currency: folioCurrency })}</Label>
              <Input id="split-try-rate" type="text" inputMode="decimal" required disabled={writing}
                value={receivedToTryRate} onChange={event => setReceivedToTryRate(event.target.value)} />
            </div>}
            <p className="flex justify-between border-t pt-3 font-medium">
              <span>{t('common.total', 'Total')}</span><span>{money(splitTotal)}</span>
            </p>
            <Button type="submit" className="w-full" disabled={writing || !canWrite || !splitReady}>
              {writing ? t('common.loading', 'Loading…') : t('common.save', 'Save')}
            </Button>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={!!voidTarget} onOpenChange={o => {
      if (!o) {
        setVoidTarget(null);
        setVoidReason('');
      }
    }}>
        <DialogContent className="z-[100]" overlayClassName="z-[90]">
          <DialogHeader>
            <DialogTitle>Ödeme İadesi</DialogTitle>
            <DialogDescription>
              {voidTarget && <>
                  {folioPaymentLabel(voidTarget)} ödemesi {money(voidTarget.amount)} iade edilecek.
                  {voidTarget.method === 'cash' && ' Nakit iadesi için açık bir vardiya gerekir.'}
                </>}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div>
              <Label>İade Nedeni *</Label>
              <Textarea value={voidReason} onChange={e => setVoidReason(e.target.value)} placeholder="Ör: yanlış tutar, müşteri talebi" rows={3} />
            </div>
            <div className="flex gap-2 justify-end">
              <Button type="button" variant="outline" onClick={() => {
              setVoidTarget(null);
              setVoidReason('');
            }}>
                Vazgeç
              </Button>
              <Button type="button" onClick={handleVoidPayment} disabled={!canWrite || voidLoading || !voidReason.trim()} className="bg-red-600 hover:bg-red-700">
                {voidLoading ? 'İşleniyor...' : 'İadeyi Onayla'}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={subDialog === 'proforma'} onOpenChange={o => !o && setSubDialog(null)}>
        <DialogContent className="z-[100] max-w-4xl max-h-[90vh] min-w-0 overflow-y-auto overflow-x-hidden" overlayClassName="z-[90]">
          <DialogHeader>
            <div className="flex items-center justify-between">
              <DialogTitle>Proforma Fatura</DialogTitle>
              <Button type="button" size="sm" variant="outline" onClick={printProforma}>
                <Printer className="w-4 h-4 mr-1" /> Yazdır
              </Button>
            </div>
            <DialogDescription>Taslak — yasal fatura yerine geçmez.</DialogDescription>
          </DialogHeader>
          {proforma && <div id="proforma-printable" className="min-w-0 space-y-4 text-sm">
              <div className="flex flex-wrap gap-4 justify-between items-start border-b-2 border-gray-200 pb-6 mb-6">
                <div>
                  <div className="text-2xl font-black text-gray-900 tracking-tight">{proforma.hotel?.name || '—'}</div>
                  <div className="text-sm text-gray-500 mt-1">{proforma.hotel?.address || ''}</div>
                  {proforma.hotel?.tax_no && <div className="text-sm text-gray-500 mt-1">
                    <span className="font-medium text-gray-700">VKN:</span> {proforma.hotel.tax_no} {proforma.hotel?.tax_office ? `(${proforma.hotel.tax_office})` : ''}
                  </div>}
                </div>
                <div className="min-w-0 max-w-full break-words text-right">
                  <div className="text-3xl font-light text-gray-400 tracking-widest uppercase mb-2">PROFORMA</div>
                  <div className="text-sm text-gray-700"><span className="font-medium">Fatura No:</span> {proforma.folio?.folio_number}</div>
                  <div className="text-sm text-gray-700"><span className="font-medium">Düzenleme zamanı:</span> {formatHotelEventTimestamp(proforma.generated_at)} · {HOTEL_EVENT_TIME_ZONE_LABEL}</div>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 mb-8">
                <div className="min-w-0 break-words bg-gray-50 rounded-lg p-4 border border-gray-100">
                  <div className="text-xs font-bold text-gray-400 uppercase tracking-wider mb-2">Müşteri Bilgileri</div>
                  <div className="font-bold text-gray-800 text-lg">{proforma.guest?.name || '—'}</div>
                  {proforma.guest?.email && <div className="text-sm text-gray-600 mt-1">{proforma.guest.email}</div>}
                  {proforma.guest?.phone && <div className="text-sm text-gray-600 mt-1">{proforma.guest.phone}</div>}
                  {proforma.guest?.tc_no && <div className="text-sm text-gray-600 mt-1"><span className="font-medium">TC/Pasaport:</span> {proforma.guest.tc_no}</div>}
                </div>
                <div className="min-w-0 break-words bg-gray-50 rounded-lg p-4 border border-gray-100">
                  <div className="text-xs font-bold text-gray-400 uppercase tracking-wider mb-2">Konaklama Detayları</div>
                  {proforma.booking?.room_number && <div className="text-sm text-gray-700"><span className="font-medium">Oda:</span> {proforma.booking.room_number}</div>}
                  {proforma.booking?.check_in && <div className="text-sm text-gray-700 mt-1">
                      <span className="font-medium">Tarih:</span> {formatCalendarDay(proforma.booking.check_in)} → {proforma.booking?.check_out ? formatCalendarDay(proforma.booking.check_out) : ''}
                    </div>}
                  {proforma.booking?.adults != null && <div className="text-sm text-gray-700 mt-1">
                      <span className="font-medium">Kişi:</span> {proforma.booking.adults} yetişkin {proforma.booking.children ? `+ ${proforma.booking.children} çocuk` : ''}
                    </div>}
                </div>
              </div>

              <div className="mb-8">
                <div className="text-lg font-bold text-gray-800 mb-3">Hizmet Dökümü</div>
                <div className="min-w-0 max-w-full border border-gray-200 rounded-lg overflow-x-auto">
                  <table className="w-full text-left border-collapse">
                    <thead className="bg-gray-50 border-b border-gray-200">
                      <tr>
                        <th className="px-4 py-3 text-xs font-semibold text-gray-500 uppercase tracking-wider">Tarih</th>
                        <th className="px-4 py-3 text-xs font-semibold text-gray-500 uppercase tracking-wider">Açıklama</th>
                        <th className="px-4 py-3 text-xs font-semibold text-gray-500 uppercase tracking-wider text-right">Birim</th>
                        <th className="px-4 py-3 text-xs font-semibold text-gray-500 uppercase tracking-wider text-center">Adet</th>
                        <th className="px-4 py-3 text-xs font-semibold text-gray-500 uppercase tracking-wider text-right">Ara Toplam</th>
                        <th className="px-4 py-3 text-xs font-semibold text-gray-500 uppercase tracking-wider text-right">İnd.</th>
                        <th className="px-4 py-3 text-xs font-semibold text-gray-500 uppercase tracking-wider text-right">Net</th>
                        <th className="px-4 py-3 text-xs font-semibold text-gray-500 uppercase tracking-wider text-right">KDV</th>
                        <th className="px-4 py-3 text-xs font-bold text-gray-700 uppercase tracking-wider text-right">Toplam</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-gray-100 bg-white">
                      {(proforma.charges || []).map(c => <tr key={c.id} className="hover:bg-gray-50 transition-colors">
                          <td className="px-4 py-3 text-sm text-gray-600 whitespace-nowrap">{serviceTimingLabel(c)}</td>
                          <td className="px-4 py-3 text-sm text-gray-800 font-medium">{c.description}{c.discount_reason ? <span className="text-xs text-gray-400 block font-normal">({c.discount_reason})</span> : ''}</td>
                          <td className="px-4 py-3 text-sm text-gray-600 text-right tabular-nums">{fmt(c.unit_price)}</td>
                          <td className="px-4 py-3 text-sm text-gray-600 text-center">{c.quantity}</td>
                          <td className="px-4 py-3 text-sm text-gray-600 text-right tabular-nums">{fmt(c.subtotal)}</td>
                          <td className="px-4 py-3 text-sm text-red-600 text-right tabular-nums">{fmt(c.discount_amount ?? 0)}</td>
                          <td className="px-4 py-3 text-sm text-gray-600 text-right tabular-nums">{fmt(c.net_amount)}</td>
                          <td className="px-4 py-3 text-sm text-gray-600 text-right tabular-nums">{fmt(c.vat_amount)} <span className="text-xs text-gray-400">{c.vat_rate ? `(%${c.vat_rate})` : ''}</span></td>
                          <td className="px-4 py-3 text-sm text-gray-900 font-bold text-right tabular-nums">{money(c.total)}</td>
                        </tr>)}
                    </tbody>
                  </table>
                </div>
              </div>

              <div className="grid grid-cols-12 gap-8 mb-6">
                <div className="col-span-5">
                  <div className="text-sm font-bold text-gray-800 mb-2 border-b pb-2">KDV Özeti</div>
                  {proforma.totals?.tax_breakdown_complete === false && <p className="text-amber-700 text-xs mb-2">Bazı hareketlerin vergi ayrıntısı eksik. Eksik matrah ve vergi toplamları hesaplanmadı; mali belge için doğrulayın.</p>}
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="text-gray-500 border-b border-gray-100">
                        <th className="py-2 font-medium">Oran</th>
                        <th className="py-2 font-medium text-right">Matrah</th>
                        <th className="py-2 font-medium text-right">KDV Tutarı</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-gray-50">
                      {(proforma.vat_breakdown || []).map(g => <tr key={g.vat_rate ?? 'unknown'}>
                          <td className="py-2 text-gray-600">{g.vat_rate == null ? 'Oran belirtilmemiş' : `% ${g.vat_rate}`}</td>
                          <td className="py-2 text-gray-800 text-right tabular-nums">{money(g.net)}</td>
                          <td className="py-2 text-gray-800 text-right tabular-nums">{money(g.vat_amount)}</td>
                        </tr>)}
                    </tbody>
                  </table>
                </div>
                <div className="col-span-7 bg-gray-50 rounded-lg p-5 border border-gray-100">
                  <div className="space-y-3">
                    <div className="flex justify-between text-sm text-gray-600">
                      <span>Ara Toplam</span>
                      <span className="tabular-nums font-medium text-gray-800">{money(proforma.totals?.subtotal)}</span>
                    </div>
                    {proforma.totals?.discount_total > 0 && <div className="flex justify-between text-sm text-red-600">
                        <span>İndirim Toplamı</span>
                        <span className="tabular-nums font-medium">−{money(proforma.totals?.discount_total)}</span>
                      </div>}
                    <div className="flex justify-between text-sm text-gray-600">
                      <span>Net Toplam</span>
                      <span className="tabular-nums font-medium text-gray-800">{money(proforma.totals?.net_total)}</span>
                    </div>
                    <div className="flex justify-between text-sm text-gray-600">
                      <span>Hesaplanan KDV</span>
                      <span className="tabular-nums font-medium text-gray-800">{money(proforma.totals?.vat_total)}</span>
                    </div>
                    {proforma.totals?.city_tax_total > 0 && <div className="flex justify-between text-sm text-gray-600">
                        <span>Konaklama Vergisi (Şehir)</span>
                        <span className="tabular-nums font-medium text-gray-800">{money(proforma.totals?.city_tax_total)}</span>
                      </div>}
                    <div className="pt-3 mt-3 border-t border-gray-200 flex justify-between text-xl font-bold text-gray-900">
                      <span>Genel Toplam</span>
                      <span className="tabular-nums">{money(proforma.totals?.grand_total)}</span>
                    </div>
                    <div className="flex justify-between text-sm text-gray-600 mt-2">
                      <span>Net tahsilat (iadeler düşüldü)</span>
                      <span className="tabular-nums font-medium text-gray-800">{money(proforma.totals?.collections_total ?? proforma.totals?.payments_total)}</span>
                    </div>
                    {!!proforma.totals?.non_cash_total && <div className="flex justify-between text-sm text-gray-600"><span>İkram / cari / güvence mahsupları</span><span>{money(proforma.totals.non_cash_total)}</span></div>}
                    {!!proforma.totals?.opening_balance && <div className="flex justify-between text-sm text-gray-600"><span>Önceki hesap bakiyesi</span><span>{money(proforma.totals.opening_balance)}</span></div>}
                    <div className="pt-3 mt-3 border-t border-gray-200 flex justify-between text-lg font-bold text-emerald-600">
                      <span>Kalan Bakiye</span>
                      <span className="tabular-nums">{money(proforma.totals?.balance_due)}</span>
                    </div>
                  </div>
                </div>
              </div>

              <div className="text-[11px] text-gray-500 border-t pt-2">
                Bu belge taslak proformadır; resmi fatura yerine geçmez.
              </div>
            </div>}
        </DialogContent>
      </Dialog>

      <Dialog open={subDialog === 'transfer'} onOpenChange={o => !o && setSubDialog(null)}>
        <DialogContent className="z-[100] max-w-2xl max-h-[90vh] overflow-y-auto" overlayClassName="z-[90]">
          <DialogHeader>
            <DialogTitle>İşlem Aktar</DialogTitle>
            <DialogDescription>
              Seçili hizmetleri başka bir açık folyoya taşır. Ödemeler kaynak hesapta kalır; kaynak hesabın alacağı artabilir. Hedef hesaba hizmetlerin tutarı eklenir. Para iadesi veya yeni tahsilat yapılmaz.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div>
              <Label htmlFor="transfer-target-folio" className="text-sm font-semibold text-gray-700 mb-2 block">Hedef Folio *</Label>
              {/* Keep the picker inside the active dialog. A body-portaled menu
                  can lose selection to the guest-card's nested modal layers. */}
              <select id="transfer-target-folio" value={transferTargetId}
                onChange={event => setTransferTargetId(event.target.value)}
                className="w-full min-h-14 rounded-md border border-gray-200 bg-gray-50 px-3 py-2 text-sm"
                disabled={transferLoading || openFolios.length === 0}>
                <option value="">Aktarım yapılacak folio'yu seçin</option>
                {openFolios.map(f => <option key={f.id} value={f.id}>
                  {f.folio_number} · {f.guest_name || 'Misafir'} · Oda {f.room_number || 'atanmamış'} · {f.currency} · {folioPayorLabel(f)} hesabı · Bakiye {money(f.balance)}
                </option>)}
              </select>
              {openFolios.length === 0 && <p className="mt-2 text-sm text-muted-foreground">Aktarılabilir açık folio yok</p>}
            </div>
            <div>
              <Label className="text-sm font-semibold text-gray-700 mb-2 block flex items-center justify-between">
                <span>Aktarılacak İşlemler</span>
                <span className="text-xs bg-blue-100 text-blue-700 px-2 py-0.5 rounded-full">{transferChargeIds.length} seçili</span>
              </Label>
              <div className="border border-gray-200 rounded-lg max-h-[300px] overflow-y-auto divide-y divide-gray-100 bg-white shadow-sm">
                {folioCharges.filter(c => !c.voided && c.report_source !== 'extra').length === 0 ? <div className="p-8 text-center text-sm text-gray-400 flex flex-col items-center">
                    <AlertTriangle className="w-8 h-8 text-gray-300 mb-2" />
                    Aktarılabilir işlem yok
                  </div> : folioCharges.filter(c => !c.voided && c.report_source !== 'extra').map(c => <label key={c.id} className="flex items-center gap-4 p-3 hover:bg-blue-50/50 cursor-pointer transition-colors group">
                    <input type="checkbox" className="w-4 h-4 text-blue-600 rounded border-gray-300 focus:ring-blue-500 cursor-pointer" checked={transferChargeIds.includes(c.id)} onChange={() => toggleTransferCharge(c.id)} />
                    <div className="flex-1">
                      <div className="font-semibold text-gray-800 text-sm group-hover:text-blue-900 transition-colors">{c.description}</div>
                      <div className="text-[11px] text-gray-500 uppercase tracking-wider mt-0.5">{folioCategoryLabel(c)} • {serviceTimingLabel(c)}</div>
                    </div>
                    <div className="text-right">
                      <div className="font-bold tabular-nums text-gray-900">{money(c.total ?? c.amount)}</div>
                    </div>
                  </label>)}
              </div>
            </div>
            <div>
              <Label>Aktarım Nedeni *</Label>
              <Textarea value={transferReason} onChange={e => setTransferReason(e.target.value)} placeholder="Ör: misafir oda değişikliği, şirket folio'suna devir" rows={2} />
            </div>
            <div className="flex gap-2 justify-end">
              <Button type="button" variant="outline" onClick={() => setSubDialog(null)}>Vazgeç</Button>
              <Button type="button" onClick={handleTransferSubmit} disabled={!canWrite || transferLoading || !transferTargetId || transferChargeIds.length === 0 || !transferReason.trim()}>
                {transferLoading ? 'Aktarılıyor…' : 'Aktar'}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={subDialog === 'operations'} onOpenChange={o => !o && setSubDialog(null)}>
        <DialogContent className="z-[100] max-w-3xl max-h-[80vh] overflow-y-auto" overlayClassName="z-[90]">
          <DialogHeader>
            <DialogTitle>Transfer Geçmişi</DialogTitle>
            <DialogDescription>{operations?.folio_number} ({operations?.count || 0} kayıt)</DialogDescription>
          </DialogHeader>
          {operations && <div className="space-y-2">
              {(operations.operations || []).length === 0 ? <div className="text-center text-gray-400 py-8">Bu folioda transfer/işlem yok.</div> : (operations.operations || []).map(op => <Card key={op.id}>
                    <CardContent className="p-3">
                      <div className="flex justify-between items-start">
                        <div className="flex-1">
                          <div className="font-semibold capitalize">
                            {op.operation_type === 'transfer' ? 'Transfer' : op.operation_type}
                            <span className={`ml-2 text-xs px-1.5 py-0.5 rounded ${op.direction === 'in' ? 'bg-green-100 text-green-700' : 'bg-amber-100 text-amber-700'}`}>
                              {op.direction === 'in' ? 'Gelen' : 'Giden'}
                            </span>
                          </div>
                          <div className="text-xs text-gray-600 mt-1">
                            {op.from_folio_number} → {op.to_folio_number || '—'}
                          </div>
                          {op.reason && <div className="text-xs text-gray-700 mt-1">Neden: {op.reason}</div>}
                          {(op.charge_ids || []).length > 0 && <div className="text-xs text-gray-500">{op.charge_ids.length} işlem aktarıldı</div>}
                          <div className="text-[11px] text-gray-400 mt-1">
                            {op.performed_by_name || op.performed_by} • {op.performed_at ? formatHotelEventTimestamp(op.performed_at) : '—'} · {HOTEL_EVENT_TIME_ZONE_LABEL}
                          </div>
                        </div>
                        {op.amount != null && <div className="font-bold">{money(op.amount)}</div>}
                      </div>
                    </CardContent>
                  </Card>)}
            </div>}
        </DialogContent>
      </Dialog>

      <Dialog open={pinGate.open} onOpenChange={v => {
      if (!v) closePinGate();
    }}>
        <DialogContent className="z-[120] max-w-sm" overlayClassName="z-[110]">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <KeyRound className="w-5 h-5" /> PIN doğrulama
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-3">
            <p className="text-sm text-gray-600">{pinGate.label}</p>
            <Input type="password" autoFocus inputMode="numeric" autoComplete="off" placeholder="PIN / şifre" value={pinValue} onChange={e => setPinValue(e.target.value)} onKeyDown={e => {
            if (e.key === 'Enter' && !pinSubmitting) verifyPin();
          }} disabled={pinSubmitting} />
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={closePinGate} disabled={pinSubmitting}>
                İptal
              </Button>
              <Button onClick={verifyPin} disabled={pinSubmitting || !pinValue.trim()} className="bg-black hover:bg-gray-800 text-white">
                {pinSubmitting ? <RefreshCw className="w-4 h-4 mr-2 animate-spin" /> : <KeyRound className="w-4 h-4 mr-2" />}
                Doğrula
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </>;
};
export default FolioViewDialog;
