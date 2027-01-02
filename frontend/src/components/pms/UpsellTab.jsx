import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect, useCallback, useRef } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Badge } from '@/components/ui/badge';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Label } from '@/components/ui/label';
import { TrendingUp, Search, CheckCircle, XCircle, RefreshCw, Sparkles, ArrowUpRight, Clock, Car, LogIn, LogOut, Gift, BedDouble, BarChart3, DollarSign, Target, Percent, Building2, Settings as SettingsIcon } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import GuestExtraRequests from './GuestExtraRequests';
import ExtraServicesDialog from './ExtraServicesDialog';
import { cachedTenantCurrency, currencySymbol, formatCurrency } from '@/lib/currency';
const PRICE_FIELDS = [{
  key: 'late_checkout',
  label: 'Geç Check-out',
  icon: LogOut
}, {
  key: 'early_checkin',
  label: 'Erken Check-in',
  icon: LogIn
}, {
  key: 'airport_transfer',
  label: 'Havalimanı Transfer',
  icon: Car
}];
const TYPE_LABELS = {
  room_upgrade: {
    label: 'Oda Yükseltme',
    icon: ArrowUpRight,
    color: 'bg-blue-100 text-blue-800'
  },
  early_checkin: {
    label: 'Erken Check-in',
    icon: LogIn,
    color: 'bg-green-100 text-green-800'
  },
  late_checkout: {
    label: 'Geç Check-out',
    icon: LogOut,
    color: 'bg-indigo-100 text-indigo-800'
  },
  airport_transfer: {
    label: 'Transfer',
    icon: Car,
    color: 'bg-amber-100 text-amber-800'
  },
  spa_package: {
    label: 'SPA paketi',
    icon: Gift,
    color: 'bg-emerald-100 text-emerald-800'
  },
  dining_credit: {
    label: 'Yemek kredisi',
    icon: Gift,
    color: 'bg-emerald-100 text-emerald-800'
  },
  champagne: {
    label: 'Şampanya ikramı',
    icon: Gift,
    color: 'bg-emerald-100 text-emerald-800'
  },
  guest_request: {
    label: 'Misafir isteği',
    icon: Gift,
    color: 'bg-amber-100 text-amber-800'
  },
  custom: {
    label: 'Özel teklif',
    icon: Gift,
    color: 'bg-gray-100 text-gray-800'
  }
};
const UNKNOWN_TYPE = {
  label: 'Ek hizmet',
  icon: TrendingUp,
  color: 'bg-gray-100 text-gray-800'
};
const isExpired = offer => offer.status === 'pending' && offer.expired === true;
const offerStatusLabel = offer => offer.status === 'accepted' ? 'Kabul' : offer.status === 'rejected' ? 'Red' : isExpired(offer) ? 'Süresi doldu' : 'Bekliyor';
const INSIGHT_STYLES = {
  success: 'bg-emerald-50 border-emerald-200',
  warning: 'bg-amber-50 border-amber-200',
  info: 'bg-blue-50 border-blue-200'
};
const INSIGHT_DOT = {
  success: 'bg-emerald-500',
  warning: 'bg-amber-500',
  info: 'bg-blue-500'
};
const INSIGHT_TITLE_COLOR = {
  success: 'text-emerald-800',
  warning: 'text-amber-800',
  info: 'text-blue-800'
};
const INSIGHT_TEXT_COLOR = {
  success: 'text-emerald-700',
  warning: 'text-amber-700',
  info: 'text-blue-700'
};
const UpsellTab = ({
  bookings = []
}) => {
  const {
    t
  } = useTranslation();
  const currency = cachedTenantCurrency();
  const money = (value, code = currency) => code ? formatCurrency(value, code, { decimals: 2 }) : 'Para birimi doğrulanmamış';
  const currencyTotals = values => Object.entries(values || {}).map(([code, value]) => money(value, code)).join(' · ') || 'Doğrulanmış tutar yok';
  const [searchTerm, setSearchTerm] = useState('');
  const [selectedBooking, setSelectedBooking] = useState(null);
  const [offers, setOffers] = useState([]);
  const [allOffers, setAllOffers] = useState([]);
  const [servicesOpen, setServicesOpen] = useState(false);
  const [offerSummary, setOfferSummary] = useState(null);
  const [revenueInsights, setRevenueInsights] = useState(null);
  const [loading, setLoading] = useState(false);
  const [loadingAction, setLoadingAction] = useState(null);
  const [filterStatus, setFilterStatus] = useState('all');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsLoading, setSettingsLoading] = useState(false);
  const [settingsSaving, setSettingsSaving] = useState(false);
  const [settingsReady, setSettingsReady] = useState(false);
  const selectionRequestRef = useRef(0);
  const settingsRequestRef = useRef(0);
  const settingsSavingRef = useRef(false);
  useEffect(() => () => { selectionRequestRef.current += 1; settingsRequestRef.current += 1; }, []);
  const [priceDefaults, setPriceDefaults] = useState({});
  const [priceForm, setPriceForm] = useState({
    late_checkout: '',
    early_checkin: '',
    airport_transfer: ''
  });
  const openSettings = useCallback(async () => {
    const requestId = ++settingsRequestRef.current;
    setSettingsOpen(true);
    setSettingsLoading(true);
    setSettingsReady(false);
    setPriceForm({ late_checkout: '', early_checkin: '', airport_transfer: '' });
    setPriceDefaults({});
    try {
      const res = await axios.get('/ai/upsell/settings');
      if (settingsRequestRef.current !== requestId) return;
      const prices = res.data?.prices || {};
      setPriceDefaults(res.data?.defaults || {});
      setPriceForm({
        late_checkout: prices.late_checkout != null ? String(prices.late_checkout) : '',
        early_checkin: prices.early_checkin != null ? String(prices.early_checkin) : '',
        airport_transfer: prices.airport_transfer != null ? String(prices.airport_transfer) : ''
      });
      setSettingsReady(true);
    } catch {
      if (settingsRequestRef.current === requestId) toast.error('Fiyat ayarları yüklenemedi');
    } finally {
      if (settingsRequestRef.current === requestId) setSettingsLoading(false);
    }
  }, []);
  const closeSettings = open => {
    if (settingsSavingRef.current) return;
    if (!open) { settingsRequestRef.current += 1; setSettingsReady(false); }
    setSettingsOpen(open);
  };
  const savePriceSettings = async () => {
    if (!settingsReady || settingsLoading || settingsSavingRef.current) return;
    const payload = {
      prices: {}
    };
    for (const f of PRICE_FIELDS) {
      const raw = priceForm[f.key];
      if (raw == null || String(raw).trim() === '') continue;
      const num = Number(raw);
      if (!Number.isFinite(num) || num < 0 || num > 1_000_000 || Math.abs(num * 100 - Math.round(num * 100)) > 1e-6) {
        toast.error(`${f.label} için geçerli bir fiyat girin`);
        return;
      }
      payload.prices[f.key] = num;
    }
    if (Object.keys(payload.prices).length === 0) {
      toast.error('En az bir fiyat girmelisiniz');
      return;
    }
    settingsSavingRef.current = true;
    setSettingsSaving(true);
    try {
      await axios.put('/ai/upsell/settings', payload);
      toast.success('Upsell fiyatları güncellendi');
      setSettingsOpen(false);
      setSettingsReady(false);
    } catch (err) {
      toast.error(displayErrorMessage(err.response?.data?.detail || 'Fiyat kaydı başarısız'));
    }
    settingsSavingRef.current = false;
    setSettingsSaving(false);
  };
  const loadAllOffers = useCallback(async () => {
    try {
      const res = await axios.get('/ai/upsell/offers');
      setAllOffers(res.data.offers || []);
      setOfferSummary(res.data.summary || null);
    } catch {
      toast.error('Teklif geçmişi yüklenemedi');
    }
  }, []);
  const loadInsights = useCallback(async () => {
    try {
      const res = await axios.get('/ai/upsell/revenue-insights');
      setRevenueInsights(res.data);
    } catch {
      toast.error('Gelir analizi yüklenemedi');
    }
  }, []);
  useEffect(() => {
    loadAllOffers();
    loadInsights();
  }, [loadAllOffers, loadInsights]);
  const activeBookings = bookings.filter(b => ['confirmed', 'guaranteed', 'checked_in'].includes(b.status));
  const filteredBookings = activeBookings.filter(b => {
    const term = searchTerm.toLowerCase();
    if (!term) return true;
    return (b.guest_name || '').toLowerCase().includes(term) || (b.id || '').toLowerCase().includes(term) || (b.room_number || '').toString().includes(term);
  });
  const bookingId = booking => booking?.id || booking?.booking_id || booking?.reservation_id || '';
  const bookingReferences = booking => [...new Set([
    booking?.id,
    booking?.booking_id,
    booking?.reservation_id,
    booking?.booking_number,
    booking?.channel_booking_id,
    booking?.external_id,
    booking?.external_reservation_id,
  ].filter(Boolean).map(String))];
  const roomLabel = booking => booking?.room_number || 'Atanmamış';
  const generateOffers = async booking => {
    const references = bookingReferences(booking);
    if (references.length === 0) throw new Error('Rezervasyon kimliği bulunamadı');
    let lastError;
    for (const reference of references) {
      try {
        return await axios.post(`/ai/upsell/generate?booking_id=${encodeURIComponent(reference)}`, {}, {
          timeout: 10000
        });
      } catch (error) {
        lastError = error;
        if (error.response?.status !== 404) throw error;
      }
    }
    throw lastError;
  };
  const selectBooking = async booking => {
    const id = bookingId(booking);
    if (!id) {
      toast.error('Bu rezervasyonun geçerli kimliği bulunamadı');
      return;
    }
    const requestId = ++selectionRequestRef.current;
    setSelectedBooking(booking);
    setOffers([]);
    setLoading(true);
    try {
      const existing = allOffers.filter(o => o.booking_id === id);
      // Süresi dolmuş teklifler kabul edilemez; geriye yalnız onlar kaldıysa yenisi üretilir.
      if (existing.some(o => !isExpired(o) && o.source !== 'guest')) {
        if (selectionRequestRef.current === requestId) setOffers(existing);
        return;
      }
      const res = await generateOffers(booking);
      if (selectionRequestRef.current !== requestId) return;
      setOffers(res.data.offers || []);
      toast.success(`${res.data.total_offers} teklif üretildi`);
      loadAllOffers();
      loadInsights();
    } catch (err) {
      if (selectionRequestRef.current !== requestId) return;
      if (err.response?.status === 404) {
        toast.error(displayErrorMessage(err.response?.data?.detail || 'Rezervasyon bulunamadı'));
      } else {
        toast.error(displayErrorMessage(err.response?.data?.detail || 'Teklif üretilemedi'));
      }
    } finally {
      if (selectionRequestRef.current === requestId) setLoading(false);
    }
  };
  const regenerateOffers = async () => {
    if (!selectedBooking) return;
    const requestId = ++selectionRequestRef.current;
    setLoading(true);
    try {
      const res = await generateOffers(selectedBooking);
      if (selectionRequestRef.current !== requestId) return;
      setOffers(res.data.offers || []);
      toast.success(`${res.data.total_offers} yeni teklif üretildi`);
      loadAllOffers();
      loadInsights();
    } catch (err) {
      if (selectionRequestRef.current !== requestId) return;
      toast.error(displayErrorMessage(err.response?.data?.detail || 'Teklif üretilemedi'));
    } finally {
      if (selectionRequestRef.current === requestId) setLoading(false);
    }
  };
  const handleOfferAction = async (offerId, action) => {
    setLoadingAction(offerId);
    try {
      await axios.put(`/ai/upsell/offers/${offerId}?action=${action}`);
      toast.success(action === 'accepted' ? 'Teklif kabul edildi ve folioya eklendi' : 'Teklif reddedildi');
      setOffers(prev => prev.map(o => o.id === offerId ? {
        ...o,
        status: action
      } : o));
      loadAllOffers();
      loadInsights();
    } catch (err) {
      toast.error(displayErrorMessage(err.response?.data?.detail || 'İşlem başarısız'));
    }
    setLoadingAction(null);
  };
  const displayOffers = filterStatus === 'all' ? allOffers : allOffers.filter(o => o.status === filterStatus);
  const kpis = revenueInsights?.kpis;
  const upsellSummary = revenueInsights?.upsell_summary;
  return <div className="space-y-6">
      {(kpis?.unknown_currency_count > 0 || kpis?.limit_reached || upsellSummary?.limit_reached) && <p className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">Analiz kapsamını kontrol edin: para birimi eksik rezervasyonlar tutarlara katılmaz; sorgu sınırına ulaşan sonuçlar tüm kayıtları kapsamaz.</p>}
      <div className="flex justify-between items-center">
        <h2 className="text-2xl font-semibold">Upsell & Gelir Optimizasyonu</h2>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={() => setServicesOpen(true)} data-testid="btn-extra-services">
            <Gift className="w-4 h-4 mr-2" /> Ek hizmetler
          </Button>
          <Button variant="outline" size="sm" onClick={openSettings} data-testid="btn-upsell-settings">
            <SettingsIcon className="w-4 h-4 mr-2" /> {t('cm.components_pms_UpsellTab.fiyat_ayarlari')}
          </Button>
          <Button variant="outline" size="sm" onClick={() => {
          loadAllOffers();
          loadInsights();
        }}>
            <RefreshCw className="w-4 h-4 mr-2" /> {t('cm.components_pms_UpsellTab.yenile')}
          </Button>
        </div>
      </div>

      <ExtraServicesDialog open={servicesOpen} onOpenChange={setServicesOpen} />

      <GuestExtraRequests onAnswered={() => { loadAllOffers(); loadInsights(); }} />

      <Dialog open={settingsOpen} onOpenChange={closeSettings}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{t('cm.components_pms_UpsellTab.upsell_fiyat_ayarlari')}</DialogTitle>
            <DialogDescription>
              {t('cm.components_pms_UpsellTab.sabit_ucretli_upsell_tekliflerinin_fiyat')}
            </DialogDescription>
          </DialogHeader>
          {settingsLoading ? <div className="py-6 text-center text-sm text-gray-500">{t('cm.components_pms_UpsellTab.yukleniyor')}</div> : <div className="space-y-4 py-2">
              {PRICE_FIELDS.map(f => {
            const Icon = f.icon;
            const def = priceDefaults[f.key];
            return <div key={f.key} className="space-y-1">
                    <Label htmlFor={`upsell-price-${f.key}`} className="flex items-center gap-2 text-sm">
                      <Icon className="w-4 h-4 text-gray-500" />
                      {f.label}
                    </Label>
                    <div className="flex items-center gap-2">
                      <Input id={`upsell-price-${f.key}`} type="number" min="0" max="1000000" step="0.01" inputMode="decimal" disabled={settingsSaving || !settingsReady} value={priceForm[f.key]} onChange={e => setPriceForm(prev => ({
                  ...prev,
                  [f.key]: e.target.value
                }))} placeholder={def != null ? `Varsayılan: ${def}` : ''} data-testid={`input-upsell-price-${f.key}`} />
                      <span className="text-sm text-gray-500">{currencySymbol(currency)}</span>
                    </div>
                    {def != null && <p className="text-xs text-gray-400">{t('cm.components_pms_UpsellTab.sistem_varsayilani')} {money(def)}</p>}
                  </div>;
          })}
            </div>}
          <DialogFooter>
            <Button variant="outline" onClick={() => closeSettings(false)} disabled={settingsSaving}>
              {t('cm.components_pms_UpsellTab.vazgec')}
            </Button>
            <Button onClick={savePriceSettings} disabled={settingsLoading || settingsSaving || !settingsReady} data-testid="btn-save-upsell-prices">
              {settingsSaving ? 'Kaydediliyor...' : 'Kaydet'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {kpis && <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <Card className="border-l-4 border-l-blue-500">
            <CardContent className="pt-4 pb-3">
              <div className="flex items-center gap-2 text-sm text-gray-500 mb-1">
                <Percent className="w-4 h-4" /> Doluluk
              </div>
              <p className="text-2xl font-bold">%{kpis.occupancy_rate}</p>
              <p className="text-xs text-gray-400">{kpis.occupied_rooms} / {kpis.total_rooms} oda</p>
            </CardContent>
          </Card>
          <Card className="border-l-4 border-l-emerald-500">
            <CardContent className="pt-4 pb-3">
              <div className="flex items-center gap-2 text-sm text-gray-500 mb-1">
                <DollarSign className="w-4 h-4" /> ADR
              </div>
              <p className="text-base font-semibold tabular-nums">{currencyTotals(kpis.adr_by_currency)}</p>
              <p className="text-xs text-gray-400">{t('cm.components_pms_UpsellTab.ortalama_gunluk_fiyat')}</p>
            </CardContent>
          </Card>
          <Card className="border-l-4 border-l-indigo-500">
            <CardContent className="pt-4 pb-3">
              <div className="flex items-center gap-2 text-sm text-gray-500 mb-1">
                <BarChart3 className="w-4 h-4" /> RevPAR
              </div>
              <p className="text-base font-semibold tabular-nums">{currencyTotals(kpis.revpar_by_currency)}</p>
              <p className="text-xs text-gray-400">{t('cm.components_pms_UpsellTab.oda_basina_gelir')}</p>
            </CardContent>
          </Card>
          <Card className="border-l-4 border-l-amber-500">
            <CardContent className="pt-4 pb-3">
              <div className="flex items-center gap-2 text-sm text-gray-500 mb-1">
                <TrendingUp className="w-4 h-4" /> Folyoya İşlenen Upsell
              </div>
              <p className="text-base font-semibold tabular-nums">{currencyTotals(upsellSummary?.revenue_by_currency)}</p>
              <p className="text-xs text-gray-400">
                {upsellSummary?.accepted || 0} kabul / {upsellSummary?.total || 0} toplam
              </p>
              {upsellSummary?.unreconciled_accepted > 0 && <p className="text-xs text-amber-700">{upsellSummary.unreconciled_accepted} eski kabulün folyo kaynağı doğrulanmadı; tutara eklenmedi.</p>}
            </CardContent>
          </Card>
        </div>}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <Card className="lg:col-span-1">
          <CardHeader className="pb-3">
            <CardTitle className="text-base flex items-center gap-2">
              <Search className="w-4 h-4" /> {t('cm.components_pms_UpsellTab.rezervasyon_sec')}
            </CardTitle>
            <CardDescription>{t('cm.components_pms_UpsellTab.upsell_teklifi_uretmek_icin_bir_rezervas')}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <Input placeholder={t('cm.components_pms_UpsellTab.misafir_adi_oda_no_veya_rez_id')} value={searchTerm} onChange={e => setSearchTerm(e.target.value)} className="text-sm" />
            <div className="max-h-[400px] overflow-y-auto space-y-2">
              {filteredBookings.length === 0 ? <p className="text-sm text-gray-400 text-center py-4">{t('cm.components_pms_UpsellTab.aktif_rezervasyon_bulunamadi')}</p> : filteredBookings.slice(0, 20).map(b => <div key={bookingId(b)} onClick={() => selectBooking(b)} className={`border rounded-lg p-3 cursor-pointer transition-all hover:border-blue-400 hover:bg-blue-50/50 ${bookingId(selectedBooking) === bookingId(b) ? 'border-blue-500 bg-blue-50' : ''}`}>
                    <div className="flex justify-between items-start">
                      <div>
                        <p className="font-medium text-sm">{b.guest_name || 'Misafir'}</p>
                        <p className="text-xs text-gray-500">{t('cm.components_pms_UpsellTab.oda')} {roomLabel(b)}{b.room_type ? ` - ${b.room_type}` : ''}</p>
                      </div>
                      <Badge variant="outline" className="text-xs">
                        {b.status === 'checked_in' ? 'Konaklama' : 'Onaylanmış'}
                      </Badge>
                    </div>
                    <div className="flex gap-3 mt-1 text-xs text-gray-400">
                      <span>{b.check_in?.slice(0, 10)}</span>
                      <span>→</span>
                      <span>{b.check_out?.slice(0, 10)}</span>
                    </div>
                  </div>)}
            </div>
          </CardContent>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader className="pb-3">
            <div className="flex justify-between items-center">
              <div>
                <CardTitle className="text-base flex items-center gap-2">
                  <Sparkles className="w-4 h-4 text-amber-500" /> Upsell Teklifleri
                </CardTitle>
                <CardDescription>
                  {selectedBooking ? `${selectedBooking.guest_name || 'Misafir'} - Oda ${roomLabel(selectedBooking)}` : 'Sol taraftan bir rezervasyon seçin'}
                </CardDescription>
              </div>
              {selectedBooking && <Button variant="outline" size="sm" onClick={regenerateOffers} disabled={loading} className="h-7 text-xs">
                  <Sparkles className="w-3 h-3 mr-1" /> Yeniden Üret
                </Button>}
              {loading && <RefreshCw className="w-4 h-4 animate-spin text-blue-500" />}
            </div>
          </CardHeader>
          <CardContent>
            {(!selectedBooking || (!loading && offers.length === 0)) ? <div className="text-center py-12 text-gray-400">
                <Sparkles className="w-12 h-12 mx-auto mb-3 opacity-30" />
                <p className="font-medium">{selectedBooking ? 'Bu rezervasyon için teklif bulunamadı' : t('cm.components_pms_UpsellTab.henuz_teklif_yok')}</p>
                <p className="text-sm">{selectedBooking ? 'Teklifleri yeniden üretmeyi deneyebilirsiniz.' : 'Bir rezervasyon seçtiğinizde teklifler otomatik üretilecek.'}</p>
              </div> : <div className="space-y-3">
                {offers.map(offer => {
              const typeInfo = TYPE_LABELS[offer.type] || UNKNOWN_TYPE;
              const TypeIcon = typeInfo.icon;
              const isPending = offer.status === 'pending' && !isExpired(offer);
              return <div key={offer.id} className={`border rounded-lg p-4 transition-all ${offer.status === 'accepted' ? 'border-emerald-300 bg-emerald-50/30' : offer.status === 'rejected' ? 'border-red-200 bg-red-50/20 opacity-60' : ''}`}>
                      <div className="flex justify-between items-start mb-2">
                        <div className="flex items-center gap-2">
                          <TypeIcon className="w-4 h-4 text-gray-600" />
                          <Badge className={`text-xs ${typeInfo.color}`}>{typeInfo.label}</Badge>
                        </div>
                        <span className="font-bold text-lg">{money(offer.price, offer.currency || null)}</span>
                      </div>
                      <div className="text-sm text-gray-600 mb-2">
                        {offer.current_item && <span>{offer.current_item} → </span>}
                        <span className="font-medium">{offer.target_item}</span>
                      </div>
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-3 text-xs text-gray-400">
                          <span className="flex items-center gap-1">
                            <Target className="w-3 h-3" /> %{(offer.confidence * 100).toFixed(0)} güven
                          </span>
                          <span className="flex items-center gap-1">
                            <Clock className="w-3 h-3" /> {offer.valid_until ? `Son gün: ${offer.valid_until.slice(0, 10).split('-').reverse().join('.')}` : 'Süresiz'}
                          </span>
                        </div>
                        {isPending ? <div className="flex gap-2">
                            <Button size="sm" variant="outline" className="text-red-600 border-red-200 hover:bg-red-50 h-7 text-xs" disabled={loadingAction === offer.id} onClick={() => handleOfferAction(offer.id, 'rejected')}>
                              <XCircle className="w-3 h-3 mr-1" /> {t('cm.components_pms_UpsellTab.reddet')}
                            </Button>
                            <Button size="sm" className="bg-emerald-600 hover:bg-emerald-700 h-7 text-xs" disabled={loadingAction === offer.id} onClick={() => handleOfferAction(offer.id, 'accepted')}>
                              {loadingAction === offer.id ? <RefreshCw className="w-3 h-3 mr-1 animate-spin" /> : <CheckCircle className="w-3 h-3 mr-1" />}
                              Kabul Et
                            </Button>
                          </div> : <Badge variant={offer.status === 'accepted' ? 'default' : 'secondary'} className="text-xs">
                            {offer.status === 'accepted' ? 'Kabul Edildi' : isExpired(offer) ? 'Süresi doldu' : 'Reddedildi'}
                          </Badge>}
                      </div>
                    </div>;
            })}
              </div>}
          </CardContent>
        </Card>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <Card>
          <CardHeader className="pb-3">
            <div className="flex justify-between items-center">
              <CardTitle className="text-base flex items-center gap-2">
                <BarChart3 className="w-4 h-4" /> {t('cm.components_pms_UpsellTab.teklif_gecmisi')}
              </CardTitle>
              <Select value={filterStatus} onValueChange={setFilterStatus}>
                <SelectTrigger className="w-[140px] h-8 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">Tümü ({offerSummary?.total || 0})</SelectItem>
                  <SelectItem value="pending">Bekleyen ({offerSummary?.pending || 0})</SelectItem>
                  <SelectItem value="accepted">Kabul ({offerSummary?.accepted || 0})</SelectItem>
                  <SelectItem value="rejected">Red ({offerSummary?.rejected || 0})</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </CardHeader>
          <CardContent>
            {displayOffers.length === 0 ? <p className="text-sm text-gray-400 text-center py-6">{t('cm.components_pms_UpsellTab.henuz_teklif_gecmisi_yok')}</p> : <div className="max-h-[350px] overflow-y-auto space-y-2">
                {displayOffers.slice(0, 50).map(offer => {
              const typeInfo = TYPE_LABELS[offer.type] || UNKNOWN_TYPE;
              return <div key={offer.id} className="flex items-center justify-between border rounded-lg px-3 py-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <Badge className={`text-xs shrink-0 ${typeInfo.color}`}>{typeInfo.label}</Badge>
                        <span className="text-xs text-gray-500 truncate">{offer.guest_name || offer.room_number || 'Rezervasyon teklifi'}</span>
                      </div>
                      <div className="flex items-center gap-3">
                        <span className="text-sm font-medium">{money(offer.price, offer.currency || null)}</span>
                        <Badge variant={offer.status === 'accepted' ? 'default' : offer.status === 'rejected' ? 'secondary' : 'outline'} className="text-xs">
                          {offerStatusLabel(offer)}
                        </Badge>
                      </div>
                    </div>;
            })}
              </div>}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-base flex items-center gap-2">
              <Building2 className="w-4 h-4" /> Gelir Analizi
            </CardTitle>
            <CardDescription>Gerçek verilere dayalı öneriler</CardDescription>
          </CardHeader>
          <CardContent>
            {!revenueInsights?.insights?.length ? <p className="text-sm text-gray-400 text-center py-6">{t('cm.components_pms_UpsellTab.analiz_icin_yeterli_veri_yok')}</p> : <div className="space-y-3">
                {revenueInsights.insights.map((insight, i) => <div key={insight.id || i} className={`border rounded-lg p-4 ${INSIGHT_STYLES[insight.type] || 'bg-gray-50 border-gray-200'}`}>
                    <div className="flex items-center justify-between mb-2">
                      <div className="flex items-center gap-2">
                        <div className={`w-2 h-2 rounded-full ${INSIGHT_DOT[insight.type] || 'bg-gray-500'}`} />
                        <span className={`font-semibold text-sm ${INSIGHT_TITLE_COLOR[insight.type] || 'text-gray-800'}`}>
                          {insight.title}
                        </span>
                      </div>
                      {insight.metric && <Badge variant="outline" className="text-xs font-bold">{insight.metric}</Badge>}
                    </div>
                    <p className={`text-sm ${INSIGHT_TEXT_COLOR[insight.type] || 'text-gray-700'}`}>
                      {insight.text}
                    </p>
                  </div>)}
              </div>}
          </CardContent>
        </Card>
      </div>
    </div>;
};
export default UpsellTab;
