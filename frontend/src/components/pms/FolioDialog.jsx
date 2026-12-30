import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useRef, useState } from 'react';
import { toast } from 'sonner';
import axios from 'axios';
import { useTranslation } from 'react-i18next';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { hasEffectivePermission } from '@/utils/moduleAccess';
import { folioPaymentLabel } from '@/lib/folioPayments';
import { folioCategoryLabel } from '@/lib/folioPresentation';

const FolioDialog = ({ user, open, onClose, folio, bookingId, onFolioUpdated }) => {
  const { t } = useTranslation();
  const canPostCharge = hasEffectivePermission(user, 'post_charge');
  const canPostPayment = hasEffectivePermission(user, 'post_payment');
  const [newCharge, setNewCharge] = useState({
    charge_type: 'food', description: '', amount: 0, quantity: 1
  });
  const [newPayment, setNewPayment] = useState({
    amount: 0, method: 'card', reference: '', notes: ''
  });
  const [chargeSubmitting, setChargeSubmitting] = useState(false);
  const [paymentSubmitting, setPaymentSubmitting] = useState(false);
  const [receivedToTryRate, setReceivedToTryRate] = useState('');
  const chargeSubmittingRef = useRef(false);
  const paymentSubmittingRef = useRef(false);
  const folioCurrency = folio?.currency || folio?.currency_code || cachedTenantCurrency();
  const foreignFolio = folioCurrency !== 'TRY';

  // The write is already committed here: a failed reload must not look like a
  // failed charge or payment that the operator would enter a second time.
  const refreshAfterWrite = async () => {
    try {
      await onFolioUpdated?.();
    } catch {
      toast.warning('İşlem kaydedildi ancak folyo yenilenemedi. Tekrar girmeden önce folyoyu kapatıp açın.');
    }
  };

  const handleAddCharge = async (e) => {
    e.preventDefault();
    if (!canPostCharge || chargeSubmittingRef.current) return;
    if (!newCharge.description.trim() || !Number.isFinite(newCharge.amount) || newCharge.amount <= 0) {
      toast.error('Açıklama ve sıfırdan büyük tutar gerekli');
      return;
    }
    chargeSubmittingRef.current = true;
    setChargeSubmitting(true);
    try {
      const idempotencyKey = window.crypto?.randomUUID?.() || `folio-charge-${Date.now()}-${Math.random()}`;
      await axios.post(`/frontdesk/folio/${bookingId}/charge`, newCharge, {
        headers: { 'Idempotency-Key': idempotencyKey },
      });
      toast.success('Harcama eklendi');
      await refreshAfterWrite();
      setNewCharge({ charge_type: 'food', description: '', amount: 0, quantity: 1 });
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || 'Harcama eklenemedi'));
    } finally {
      chargeSubmittingRef.current = false;
      setChargeSubmitting(false);
    }
  };

  const handleProcessPayment = async (e) => {
    e.preventDefault();
    if (!canPostPayment || paymentSubmittingRef.current) return;
    if (!Number.isFinite(newPayment.amount) || newPayment.amount <= 0) {
      toast.error('Sıfırdan büyük ödeme tutarı gerekli');
      return;
    }
    const rate = Number(receivedToTryRate);
    if (foreignFolio && (!receivedToTryRate.trim() || !Number.isFinite(rate) || rate <= 0)) {
      toast.error('Yabancı para tahsilatı için işlem anındaki TL kuru gerekli');
      return;
    }
    paymentSubmittingRef.current = true;
    setPaymentSubmitting(true);
    try {
      const idempotencyKey = window.crypto?.randomUUID?.() || `folio-payment-${Date.now()}-${Math.random()}`;
      await axios.post(`/frontdesk/folio/${bookingId}/payment`, {
        ...newPayment, currency: folioCurrency,
        ...(foreignFolio ? { received_to_try_rate: rate } : {}),
      }, {
        headers: { 'Idempotency-Key': idempotencyKey },
      });
      toast.success('Ödeme işlendi');
      await refreshAfterWrite();
      setNewPayment({ amount: 0, method: 'card', reference: '', notes: '' });
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || 'Ödeme işlenemedi'));
    } finally {
      paymentSubmittingRef.current = false;
      setPaymentSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-4xl max-h-[80vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t('pms.guestFolio', 'Misafir Folyosu')}</DialogTitle>
        </DialogHeader>
        {folio && (
          <div className="space-y-6">
            <div>
              <h3 className="font-semibold mb-2">{t('pms.charges', 'Harcamalar')}</h3>
              <div className="space-y-2">
                {folio.charges.map((charge, idx) => (
                  <div key={idx} className="flex justify-between text-sm border-b pb-2">
                    <div>
                      <div className="font-medium">{charge.description}</div>
                      <div className="text-xs text-gray-500">{folioCategoryLabel(charge)}</div>
                    </div>
                    <div className="text-right">
                      <div>{formatCurrency(charge.total, charge.currency || folioCurrency, { decimals: 2 })}</div>
                      <div className="text-xs text-gray-500">{charge.quantity} × {formatCurrency(charge.amount, charge.currency || folioCurrency, { decimals: 2 })}</div>
                    </div>
                  </div>
                ))}
              </div>

              {canPostCharge && <form onSubmit={handleAddCharge} className="mt-4 p-4 bg-gray-50 rounded">
                <div className="grid grid-cols-2 gap-4">
                  <Select value={newCharge.charge_type} onValueChange={(v) => setNewCharge((prev) => ({...prev, charge_type: v}))}>
                    <SelectTrigger><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="food">{t('pms.foodBeverage', 'Food & Beverage')}</SelectItem>
                      <SelectItem value="laundry">{t('pms.laundry', 'Laundry')}</SelectItem>
                      <SelectItem value="minibar">Minibar</SelectItem>
                      <SelectItem value="spa">Spa</SelectItem>
                      <SelectItem value="phone">{t('pms.phone', 'Phone')}</SelectItem>
                      <SelectItem value="other">{t('common.other', 'Other')}</SelectItem>
                    </SelectContent>
                  </Select>
                  <Input
                    placeholder={t("common.description")}
                    value={newCharge.description}
                    onChange={(e) => setNewCharge((prev) => ({...prev, description: e.target.value}))}
                    required
                  />
                  <Input
                    type="number"
                    step="0.01"
                    placeholder={t('common.amount', 'Amount')}
                    value={newCharge.amount}
                    onChange={(e) => setNewCharge((prev) => ({...prev, amount: Number(e.target.value) || 0}))}
                    required
                  />
                  <Button
                    type="submit"
                    disabled={chargeSubmitting || !newCharge.description.trim() || !Number.isFinite(newCharge.amount) || newCharge.amount <= 0}
                  >
                    {t('pms.addCharge', 'Add Charge')}
                  </Button>
                </div>
              </form>}
            </div>

            <div>
              <h3 className="font-semibold mb-2">{t('pms.payments', 'Ödemeler')}</h3>
              <div className="space-y-2">
                {folio.payments.map((payment, idx) => (
                  <div key={idx} className="flex justify-between text-sm border-b pb-2">
                    <div>
                      <div className="font-medium">{folioPaymentLabel(payment)}</div>
                      {payment.reference && <div className="text-xs text-gray-500">Ref: {payment.reference}</div>}
                    </div>
                    <div className="text-green-600 font-medium">{formatCurrency(payment.amount, payment.currency || folioCurrency, { decimals: 2 })}</div>
                  </div>
                ))}
              </div>

              {canPostPayment && <form onSubmit={handleProcessPayment} className="mt-4 p-4 bg-gray-50 rounded">
                <div className="grid grid-cols-2 gap-4">
                  <Input
                    type="number"
                    step="0.01"
                    aria-label="Folyo tahsilat tutarı"
                    placeholder={t('common.amount', 'Amount')}
                    value={newPayment.amount}
                    onChange={(e) => setNewPayment((prev) => ({...prev, amount: Number(e.target.value) || 0}))}
                    required
                  />
                  {foreignFolio && <label className="text-sm">1 {folioCurrency} için TL kuru
                    <Input aria-label="Tahsilat TL kuru" type="number" step="0.000001" min="0.000001"
                      value={receivedToTryRate} onChange={event => setReceivedToTryRate(event.target.value)} placeholder="İşlem anındaki kur" />
                  </label>}
                  <Select value={newPayment.method} onValueChange={(v) => setNewPayment((prev) => ({...prev, method: v}))}>
                    <SelectTrigger><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="cash">{t('pms.cash', 'Cash')}</SelectItem>
                      <SelectItem value="card">{t('pms.creditCard', 'Credit Card')}</SelectItem>
                      <SelectItem value="bank_transfer">{t('pms.bankTransfer', 'Bank Transfer')}</SelectItem>
                      <SelectItem value="online">Online</SelectItem>
                    </SelectContent>
                  </Select>
                  <Input
                    placeholder={t('pms.referenceOptional', 'Reference (optional)')}
                    value={newPayment.reference}
                    onChange={(e) => setNewPayment((prev) => ({...prev, reference: e.target.value}))}
                  />
                  <Button
                    type="submit"
                    disabled={paymentSubmitting || !Number.isFinite(newPayment.amount) || newPayment.amount <= 0}
                  >
                    {t('pms.processPayment', 'Process Payment')}
                  </Button>
                </div>
              </form>}
            </div>

            <div className="border-t pt-4">
              {Number(folio.unposted_room_amount || 0) > 0 && <div className="mb-2 flex justify-between text-sm text-gray-600"><span>Henüz tahakkuk etmemiş konaklama:</span><span>{formatCurrency(folio.unposted_room_amount, folioCurrency, { decimals: 2 })}</span></div>}
              {Number(folio.opening_balance || 0) !== 0 && <div className="flex justify-between text-sm"><span>Önceki PMS devir bakiyesi (gelir/tahsilat değil):</span><span>{formatCurrency(folio.opening_balance, folioCurrency, { decimals: 2 })}</span></div>}
              <div className="flex justify-between text-lg font-bold">
                <span>{t('pms.totalCharges', 'Total Charges')}:</span>
                <span>{formatCurrency(folio.total_charges, folioCurrency, { decimals: 2 })}</span>
              </div>
              <div className="flex justify-between text-lg font-bold text-green-600">
                <span>{t('pms.totalPayments', 'Total Payments')}:</span>
                <span>{formatCurrency(folio.total_paid, folioCurrency, { decimals: 2 })}</span>
              </div>
              <div className={`flex justify-between text-2xl font-bold ${folio.balance > 0 ? 'text-red-600' : 'text-gray-600'}`}>
                <span>{t('pms.balance', 'Balance')}:</span>
                <span>{formatCurrency(folio.balance, folioCurrency, { decimals: 2 })}</span>
              </div>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
};

export default FolioDialog;
