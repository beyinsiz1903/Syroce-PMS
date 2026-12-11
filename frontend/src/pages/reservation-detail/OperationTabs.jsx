import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Loader2, Home, Repeat2, AlertTriangle } from 'lucide-react';
import { API, fmtCurrency, fmtTs, reservationNights } from './helpers';

import { confirmDialog } from '@/lib/dialogs';
import { useTranslation } from 'react-i18next';
export function RoomChangeTab({ booking, room, roomMoves, onRefresh }) {
  const currency = booking?.currency || "TL";
  const { t } = useTranslation();
  const [roomTypes, setRoomTypes] = useState([]);
  const [selectedType, setSelectedType] = useState('');
  const [selectedRoomId, setSelectedRoomId] = useState('');
  const [reason, setReason] = useState('');
  const [pricingOption, setPricingOption] = useState('');
  const [customPrice, setCustomPrice] = useState('');
  const [loading, setLoading] = useState(false);
  const [loadingRooms, setLoadingRooms] = useState(false);

  useEffect(() => {
    const loadRooms = async () => {
      setLoadingRooms(true);
      try {
        const ci = booking?.check_in?.toString().slice(0, 10) || '';
        const co = booking?.check_out?.toString().slice(0, 10) || '';
        const res = await axios.get(`/pms/available-rooms-by-type?check_in=${ci}&check_out=${co}`);
        setRoomTypes(res.data.room_types || []);
      } catch (_e) { /* room load failed — empty list is acceptable UX */ }
      setLoadingRooms(false);
    };
    loadRooms();
  }, [booking]);

  const currentRoomType = room?.room_type || '';
  const currentRoomNumber = booking?.room_number || room?.room_number || '-';
  const selectedTypeData = roomTypes.find(rt => rt.type === selectedType);
  const nights = Math.max(1, reservationNights(booking?.check_in, booking?.check_out));
  const hasBookedPrice = booking?.total_amount !== null && booking?.total_amount !== undefined
    && String(booking.total_amount).trim() !== '' && Number.isFinite(Number(booking.total_amount));
  const currentNightlyPrice = Number(booking?.total_amount || 0) / nights;
  const selectedNightlyPrice = Number(selectedTypeData?.base_price || 0);
  const isDifferentRoomType = Boolean(selectedType && currentRoomType && selectedType !== currentRoomType);
  const isUpgrade = isDifferentRoomType && selectedNightlyPrice > currentNightlyPrice;
  const priceDiffPerNight = Math.max(0, selectedNightlyPrice - currentNightlyPrice);
  const suggestedTotalDifference = Math.round(priceDiffPerNight * nights * 100) / 100;

  const handleChange = async () => {
    if (!selectedRoomId || !reason) { toast.error('Oda ve sebep seçimi zorunlu'); return; }
    if (isDifferentRoomType && !pricingOption) { toast.error('Yeni oda için fiyat uygulamasını seçin'); return; }
    if (pricingOption === 'custom' && (!Number.isFinite(Number(customPrice)) || Number(customPrice) < 0)) {
      toast.error('Geçerli bir toplam fiyat farkı girin'); return;
    }
    setLoading(true);
    try {
      const extraCharge = pricingOption === 'upgrade' ? suggestedTotalDifference : pricingOption === 'custom' ? Number(customPrice) : 0;
      await axios.post(`/pms/reservations/${booking.id}/room-change`, {
        new_room_id: selectedRoomId, reason, transfer_folio: true, extra_charge: extraCharge
      });
      toast.success('Oda değiştirildi');
      setSelectedRoomId(''); setSelectedType(''); setReason(''); setPricingOption(''); setCustomPrice(''); onRefresh?.();
    } catch (e) { toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message))); }
    setLoading(false);
  };

  return (
    <div data-testid="room-change-tab" className="space-y-4">
      <div className="border rounded-lg p-4 bg-blue-50/50">
        <div className="text-xs font-semibold text-blue-600 uppercase mb-2">{t('cm.pages_reservationdetail_OperationTabs.mevcut_oda')}</div>
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 bg-blue-600 text-white rounded-lg flex items-center justify-center font-bold">{currentRoomNumber}</div>
          <div>
            <div className="text-sm font-semibold">{room?.room_type || 'Oda'} - {currentRoomNumber}</div>
            <div className="text-xs text-gray-500">Kat: {room?.floor ?? '-'} | Kayıtlı ortalama gecelik fiyat: {hasBookedPrice ? fmtCurrency(currentNightlyPrice, currency) : 'Belirtilmemiş'}</div>
          </div>
        </div>
      </div>

      <div className="border rounded-lg p-4 space-y-3">
        <div className="text-sm font-semibold text-gray-700">{t('cm.pages_reservationdetail_OperationTabs.yeni_oda_sec')}</div>
        {loadingRooms ? (
          <div className="flex items-center gap-2 text-sm text-gray-400"><Loader2 className="w-4 h-4 animate-spin" /> {t('cm.pages_reservationdetail_OperationTabs.musait_odalar_yukleniyor')}</div>
        ) : (
          <>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label className="text-xs">{t('cm.pages_reservationdetail_OperationTabs.oda_tipi')}</Label>
                <select value={selectedType} onChange={e => { setSelectedType(e.target.value); setSelectedRoomId(''); setPricingOption(''); setCustomPrice(''); }} className="w-full h-8 text-sm border rounded-md px-2 bg-white" data-testid="room-change-type-select">
                  <option value="">{t('cm.pages_reservationdetail_OperationTabs.oda_tipi_seciniz')}</option>
                  {roomTypes.map(rt => (
                    <option key={rt.type} value={rt.type}>
                      {rt.type} ({rt.rooms.filter(r => r.is_available && r.id !== booking?.room_id).length} {t('cm.pages_reservationdetail_OperationTabs.musait')} {fmtCurrency(rt.base_price, currency)}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <Label className="text-xs">{t('cm.pages_reservationdetail_OperationTabs.oda')}</Label>
                <select value={selectedRoomId} onChange={e => setSelectedRoomId(e.target.value)} className="w-full h-8 text-sm border rounded-md px-2 bg-white" data-testid="room-change-room-select">
                  <option value="">{t('cm.pages_reservationdetail_OperationTabs.oda_seciniz')}</option>
                  {selectedType && roomTypes.find(rt => rt.type === selectedType)?.rooms
                    .filter(r => r.is_available && r.id !== booking?.room_id)
                    .map(r => (
                      <option key={r.id} value={r.id}>{r.room_number} (Kat: {r.floor || '-'})</option>
                    ))
                  }
                </select>
              </div>
            </div>

            {isDifferentRoomType && selectedType && (
              <div className="bg-amber-50 border border-amber-200 rounded-lg p-3 space-y-2">
                <div className="text-xs font-semibold text-amber-800">
                  {isUpgrade ? 'Üst kategori oda seçildi' : 'Farklı oda kategorisi seçildi'} — yeni fiyat nasıl uygulansın?
                </div>
                <div className="flex gap-3">
                  <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                    <input type="radio" name="pricing" value="current" checked={pricingOption === 'current'} onChange={e => setPricingOption(e.target.value)} />
                    {t('cm.pages_reservationdetail_OperationTabs.mevcut_fiyat_ek_ucret_yok')}
                  </label>
                  <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                    <input type="radio" name="pricing" value="upgrade" checked={pricingOption === 'upgrade'} onChange={e => setPricingOption(e.target.value)} />
                    Önerilen toplam farkı uygula ({fmtCurrency(suggestedTotalDifference, currency)})
                  </label>
                  <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                    <input type="radio" name="pricing" value="custom" checked={pricingOption === 'custom'} onChange={e => setPricingOption(e.target.value)} />
                    {t('cm.pages_reservationdetail_OperationTabs.ozel_fiyat')}
                  </label>
                </div>
                {pricingOption === 'custom' && (
                  <Input type="number" min="0" step="0.01" value={customPrice} onChange={e => setCustomPrice(e.target.value)} placeholder="Toplam fiyat farkı" className="h-8 text-sm w-40" />
                )}
                <p className="text-xs text-amber-700">Seçilen fark oda geliri olarak misafir folyosuna işlenir ve gelir raporlarında görünür.</p>
              </div>
            )}

            <div>
              <Label className="text-xs">{t('cm.pages_reservationdetail_OperationTabs.degisiklik_sebebi')}</Label>
              <select value={reason} onChange={e => setReason(e.target.value)} className="w-full h-8 text-sm border rounded-md px-2 bg-white" data-testid="room-change-reason-select">
                <option value="">{t('cm.pages_reservationdetail_OperationTabs.sebep_seciniz')}</option>
                <option value="Misafir isteği">{t('cm.pages_reservationdetail_OperationTabs.misafir_istegi')}</option>
                <option value="Teknik arıza">{t('cm.pages_reservationdetail_OperationTabs.teknik_ariza')}</option>
                <option value="Upgrade">Upgrade</option>
                <option value="Downgrade">Downgrade</option>
                <option value="Temizlik sorunu">Temizlik sorunu</option>
                <option value="Diğer">{t('cm.pages_reservationdetail_OperationTabs.diger')}</option>
              </select>
            </div>
          </>
        )}
        <Button size="sm" onClick={handleChange} disabled={loading || !selectedRoomId || !reason || (isDifferentRoomType && !pricingOption)} className="bg-indigo-600 hover:bg-indigo-700 text-white h-8 text-xs" data-testid="room-change-submit-btn">
          {loading ? <Loader2 className="w-3 h-3 animate-spin mr-1" /> : <Repeat2 className="w-3 h-3 mr-1" />} {t('cm.pages_reservationdetail_OperationTabs.oda_degistir')}
        </Button>
      </div>

      <div className="space-y-2">
        <div className="text-xs font-semibold text-gray-500 uppercase">{t('cm.pages_reservationdetail_OperationTabs.oda_degisiklik_gecmisi')}</div>
        {(!roomMoves || roomMoves.length === 0) ? <div className="text-center py-4 text-gray-400 text-sm">{t('cm.pages_reservationdetail_OperationTabs.gecmis_oda_degisikligi_yok')}</div> : (
          roomMoves.map((rm, i) => (
            <div key={rm.id || i} className="border rounded-lg p-3 flex items-center gap-3">
              <div className="w-8 h-8 bg-indigo-100 rounded-full flex items-center justify-center"><Home className="w-4 h-4 text-indigo-600" /></div>
              <div className="flex-1">
                <div className="text-sm font-medium">{rm.from_room_number || '?'} → {rm.to_room_number || '?'}</div>
                <div className="text-xs text-gray-400">{rm.reason} | {rm.moved_by} | {fmtTs(rm.moved_at)}</div>
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

export function CancelTab({ booking, bookingId, onRefresh, onClose }) {
  const currency = booking?.currency || "TL";
  const { t } = useTranslation();
  const [reason, setReason] = useState('');
  const [cancelType, setCancelType] = useState('guest_request');
  const [applyNoshow, setApplyNoshow] = useState(false);
  const [noshowChargeType, setNoshowChargeType] = useState('per_night');
  const [noshowAmount, setNoshowAmount] = useState('');
  const [noshowVatRate, setNoshowVatRate] = useState('');
  const [loading, setLoading] = useState(false);

  const cancelTypes = {
    guest_request: 'Misafir Talebi', no_suitable_room: 'Uygun Oda Yok',
    force_majeure: 'Mücbir Sebep', overbooking: 'Overbooking',
    payment_issue: 'Ödeme Sorunu', other: 'Diğer'
  };

  const nights = booking ? Math.max(1, reservationNights(booking.check_in, booking.check_out)) : 1;
  const nightlyRate = booking ? (booking.total_amount || 0) / nights : 0;
  const isMarketplaceAgency = booking?.channel === 'marketplace' || booking?.source_channel === 'marketplace' || booking?.marketplace_agency_id;

  useEffect(() => {
    if (noshowChargeType === 'per_night') setNoshowAmount(String(Math.round(nightlyRate)));
    else if (noshowChargeType === 'full_stay') setNoshowAmount(String(booking?.total_amount || 0));
  }, [noshowChargeType, nightlyRate, booking]);

  const handleCancel = async () => {
    if (!reason) { toast.error('İptal nedeni giriniz'); return; }
    if (applyNoshow && !isMarketplaceAgency && Number(noshowAmount) > 0 && (noshowVatRate.trim() === '' || !Number.isFinite(Number(noshowVatRate)) || Number(noshowVatRate) < 0 || Number(noshowVatRate) > 100)) { toast.error('No-show ücretinin tanımlı KDV oranını girin (0–100).'); return; }
    if (!await confirmDialog({ message: applyNoshow ? 'No-show olarak iptal edilsin mi?' : 'Rezervasyon iptal edilsin mi?', variant: 'danger' })) return;
    setLoading(true);
    try {
      if (isMarketplaceAgency) {
        await axios.post(`/marketplace/v1/hotel/reservations/${bookingId}/cancellation-proposals`, { reason: `${cancelTypes[cancelType]}: ${reason}` });
        toast.success('İptal önerisi acenteye iletildi; rezervasyon acente kabul edene kadar korunacak');
        onRefresh?.();
        setLoading(false);
        return;
      } else if (applyNoshow) {
        await axios.post('/pms-core/no-show', { booking_id: bookingId });
        if (noshowChargeType && parseFloat(noshowAmount) > 0) {
          await axios.post(`/pms/reservations/${bookingId}/add-extra-charge`, {
            description: `No-Show Ücreti (${noshowChargeType})`,
            vat_rate: Number(noshowVatRate),
            amount: parseFloat(noshowAmount),
            category: 'other',
            quantity: 1
          });
        }
      } else {
        await axios.post('/pms-core/cancel', {
          booking_id: bookingId,
          reason: reason
        });
      }
      toast.success(applyNoshow ? 'No-show olarak işaretlendi' : booking?.source?.provider === 'exely'
        ? 'PMS’de iptal edildi. Exely teslimatını Genel Bilgiler bölümünden takip edebilirsiniz.' : 'Rezervasyon iptal edildi');
      onRefresh?.();
    } catch (e) { toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message))); }
    setLoading(false);
  };

  return (
    <div data-testid="cancel-tab" className="space-y-4 max-w-lg">
      <div className="bg-red-50 border border-red-200 rounded-lg p-4">
        <div className="text-sm font-semibold text-red-800 mb-3">{t('cm.pages_reservationdetail_OperationTabs.rezervasyon_iptali')}</div>
        {isMarketplaceAgency && <div className="mb-3 rounded-md border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900">Bu rezervasyon acente kanalıyla geldi. İşlem rezervasyonu tek taraflı iptal etmez; gerekçeli öneri acenteye gönderilir ve yalnız acente kabul ederse uygulanır.</div>}
        <div className="space-y-3">
          <div>
            <Label className="text-xs">{t('cm.pages_reservationdetail_OperationTabs.iptal_nedeni')}</Label>
            <select value={cancelType} onChange={e => setCancelType(e.target.value)} className="w-full h-8 text-sm border rounded-md px-2 bg-white" data-testid="cancel-type-select">
              {Object.entries(cancelTypes).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </div>
          <div>
            <Label className="text-xs">{t('cm.pages_reservationdetail_OperationTabs.aciklama')}</Label>
            <textarea value={reason} onChange={e => setReason(e.target.value)} className="w-full h-16 text-sm border rounded-md p-2 resize-none bg-white" placeholder={t('cm.pages_reservationdetail_OperationTabs.iptal_aciklamasi')} data-testid="cancel-reason-input" />
          </div>

          {!isMarketplaceAgency && <div className="border-t pt-3">
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={applyNoshow} onChange={e => setApplyNoshow(e.target.checked)} className="rounded" data-testid="noshow-checkbox" />
              <span className="text-sm font-medium text-red-700">No-Show Uygula</span>
            </label>
          </div>}

          {applyNoshow && !isMarketplaceAgency && (
            <div className="bg-white border rounded-lg p-3 space-y-2">
              <div className="text-xs font-semibold text-gray-700">{t('cm.pages_reservationdetail_OperationTabs.no_show_ucreti')}</div>
              <Label htmlFor="noshow-vat-rate">No-show hizmet KDV oranı (%)</Label>
              <Input id="noshow-vat-rate" type="number" min="0" max="100" value={noshowVatRate} onChange={e => setNoshowVatRate(e.target.value)} />
              <p className="text-xs text-gray-500">Tanımlı oran zorunludur. Ücret KDV dahil kaydedilir; boş alan sıfır oran sayılmaz.</p>
              <div className="flex gap-2">
                <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                  <input type="radio" name="noshowType" value="per_night" checked={noshowChargeType === 'per_night'} onChange={e => setNoshowChargeType(e.target.value)} />
                  1 Gecelik ({fmtCurrency(Math.round(nightlyRate), currency)})
                </label>
                <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                  <input type="radio" name="noshowType" value="full_stay" checked={noshowChargeType === 'full_stay'} onChange={e => setNoshowChargeType(e.target.value)} />
                  {t('cm.pages_reservationdetail_OperationTabs.tum_konaklama')}{fmtCurrency(booking?.total_amount, currency)})
                </label>
                <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                  <input type="radio" name="noshowType" value="custom" checked={noshowChargeType === 'custom'} onChange={e => setNoshowChargeType(e.target.value)} />
                  {t('cm.pages_reservationdetail_OperationTabs.ozel_tutar')}
                </label>
              </div>
              <Input type="number" value={noshowAmount} onChange={e => { setNoshowAmount(e.target.value); setNoshowChargeType('custom'); }} placeholder={t('cm.pages_reservationdetail_OperationTabs.tutar_tl')} className="h-8 text-sm w-40" data-testid="noshow-amount-input" />
            </div>
          )}

          <Button onClick={handleCancel} disabled={loading || !reason} className="bg-red-600 hover:bg-red-700 text-white h-9 text-sm w-full" data-testid="cancel-submit-btn">
            {loading ? <Loader2 className="w-4 h-4 animate-spin mr-1" /> : <AlertTriangle className="w-4 h-4 mr-1" />}
            {isMarketplaceAgency ? 'İptal Önerisini Acenteye Gönder' : applyNoshow ? 'No-Show Olarak İptal Et' : 'Rezervasyonu İptal Et'}
          </Button>
        </div>
      </div>
    </div>
  );
}
