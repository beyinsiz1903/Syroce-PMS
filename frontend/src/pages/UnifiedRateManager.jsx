import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { confirmDialog } from '@/lib/dialogs';
import MaybeLayout from '@/components/MaybeLayout';
import { Badge } from '@/components/ui/badge';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Checkbox } from '@/components/ui/checkbox';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Grid3X3, CalendarDays, Ban, CheckCircle2, Eye, Loader2, Building2, ChevronDown, ChevronUp, Settings2, Percent, DollarSign, X, AlertTriangle, ShieldAlert, ShieldCheck } from 'lucide-react';
import { BulkUpdatePanel } from './rate-manager/BulkUpdatePanel';
import { CalendarGridView } from './rate-manager/CalendarGridView';
import { StopSalePanel } from './rate-manager/StopSalePanel';
import { UPDATE_FIELDS, usesExpandedAriLayout } from './rate-manager/constants';
import { buildRateUpdateReview, exelyPriceOccupancy, isValidExelyAvailability } from './rate-manager/updateReview';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { compileExelyGuestPrices, sameExelyGuestPrices } from './rate-manager/exelyPlacements';
import { RateDeliveryCard } from './rate-manager/RateDeliveryCard';
const UNIFIED_PREFIX = '/channel-manager/unified-rate-manager';

export const unifiedBulkUpdatePath = ({ provider, agenciesOnly, enabledFields }) =>
  `${UNIFIED_PREFIX}/${provider === 'exely' && !agenciesOnly && enabledFields.has('availability') ? 'bulk-remaining-update' : 'bulk-grid-update'}`;

export const verifiedProviderChannels = providerStatus => {
  if (providerStatus?.connected !== true || providerStatus?.channels_stale === true) return [];
  return Array.isArray(providerStatus?.channels) ? providerStatus.channels : [];
};

export const providerWriteNotice = providers => providers
  .filter(item => item.mode === 'shadow' || item.mode === 'read_only')
  .map(item => `${item.name || 'Kanal'}: gönderim kapalı${item.block_reason ? ` (${item.block_reason})` : ''}.`)
  .join(' ');

export const RateDeliveryReceipt = ({ receipt, onDismiss }) => {
  if (!receipt) return null;
  const feedback = getUnifiedRateDeliveryFeedback(receipt.data);
  return <RateDeliveryCard receipt={receipt} feedback={feedback} onDismiss={onDismiss} />;
};

export const confirmUnifiedRateMutation = ({ roomCount, dateFrom, dateTo, agenciesOnly = false, currency }) => confirmDialog({
  title: 'Fiyat ve müsaitlik güncellemesini onayla',
  message: agenciesOnly
    ? `${roomCount} oda tipi için ${dateFrom} - ${dateTo} tarihleri arasındaki fiyat ve kontenjan yalnız seçili acentelere ${currency || ''} olarak kaydedilecek; kanal yöneticisine ve otel takvimine gönderilmeyecek. Devam edilsin mi?`
    : `${roomCount} oda tipi için ${dateFrom} - ${dateTo} tarihleri arasındaki yerel kayıtlar güncellenecek; seçilen acentelere ve bağlı kanallara iletim başlatılacak. Devam edilsin mi?`,
  confirmText: 'Güncellemeyi Başlat',
  cancelText: 'Vazgeç',
  variant: 'danger'
});

export const getUnifiedRateDeliveryFeedback = data => {
  if (data?.provider_preflight_message) {
    return { level: 'error', message: data.provider_preflight_message };
  }
  if (data?.provider_delivery_state === 'UNKNOWN' || data?.outcome_unknown) {
    return { level: 'warning', message: 'Gönderim sonucu belirsiz. Tekrar göndermeden önce sağlayıcı kayıtlarıyla uzlaştırın.' };
  }
  if (data?.provider === 'agency' && data?.agency_push_count > 0) {
    return { level: 'success', message: `${data.saved || 0} kayıt güncellendi ve ${data.agency_push_count} acenteye anında iletildi.` };
  }
  if (data?.provider_verified === true) {
    return { level: 'success', message: `${data.saved || 0} kayıt güncellendi ve kanal sağlayıcısına teslimat doğrulandı.` };
  }
  if (data?.provider_delivery_state === 'UNCHANGED') {
    return { level: 'info', message: 'Seçili fiyatlar Exely’deki son onaylı fiyatlarla aynı. Yeni gönderim gerekmedi.' };
  }
  if (data?.provider_delivery_state === 'SCHEDULED' || data?.provider_delivery_state === 'QUEUED' || data?.provider_delivery_state === 'PENDING') {
    return { level: 'warning', message: `${data.saved || 0} yerel kayıt güncellendi; kanal sağlayıcısına teslimat henüz doğrulanmadı.` };
  }
  if (data?.provider_delivery_state === 'PARTIAL') {
    return { level: 'error', message: `${data?.saved || 0} yerel kayıt güncellendi; kanal sağlayıcısına teslimat kısmen tamamlandı. İşlem günlüğünü kontrol edin.` };
  }
  const providerError = data?.provider_error_codes?.[0];
  if (providerError === 'EXELY_ARI_RATE_DELTA_PERIOD_LIMIT') {
    return { level: 'error', message: 'Fiyatlar PMS’ye kaydedildi. Exely’ye iletmek için daha kısa bir tarih aralığı seçin.' };
  }
  if (providerError === 'EXELY_ARI_RATE_WRITE_IN_PROGRESS') {
    return { level: 'warning', message: 'Fiyatlar PMS’ye kaydedildi. Exely’de devam eden fiyat gönderimi tamamlanınca tekrar yayınlayın.' };
  }
  if (providerError) {
    return { level: 'error', message: `${data?.saved || 0} yerel kayıt güncellendi; kanal sağlayıcısına teslimat başarısız: ${providerError}` };
  }
  return { level: 'warning', message: `${data?.saved || 0} yerel kayıt güncellendi; kanal sağlayıcısına teslimat yapılmadı.` };
};
const UnifiedRateManager = ({
  user,
  tenant,
  onLogout,
  embedded = false
}) => {
  const { t, i18n } = useTranslation();
  const [loading, setLoading] = useState(false);
  const [initialGridSettled, setInitialGridSettled] = useState(false);
  const [saving, setSaving] = useState(false);
  const [deliveryReceipt, setDeliveryReceipt] = useState(null);
  const [activeView, setActiveView] = useState('bulk');
  const [mobileBulkStep, setMobileBulkStep] = useState(1);

  // Provider detection
  const [provider, setProvider] = useState(null);
  const [providerConfigurationError, setProviderConfigurationError] = useState(null);
  const [detecting, setDetecting] = useState(true);

  // Grid data
  const [roomTypes, setRoomTypes] = useState([]);
  const [ratePlans, setRatePlans] = useState([]);
  const [grid, setGrid] = useState([]);
  const [pricingSettings, setPricingSettings] = useState({});
  const [occupancyPricingRules, setOccupancyPricingRules] = useState({});
  const [exelyPlacementsSupported, setExelyPlacementsSupported] = useState(false);
  const [currency, setCurrency] = useState('TRY');
  const [pushProviders, setPushProviders] = useState([]);
  const [activeChannels, setActiveChannels] = useState([]);
  const [activeChannelsStale, setActiveChannelsStale] = useState(false);
  const [selectedChannelCodes, setSelectedChannelCodes] = useState(new Set());

  // Agencies
  const [agencies, setAgencies] = useState([]);
  const [agenciesLoading, setAgenciesLoading] = useState(false);
  const [selectedAgencies, setSelectedAgencies] = useState(new Set());
  const [agencyPanelOpen, setAgencyPanelOpen] = useState(true);
  // Syroce agency extranet distribution without the channel manager.
  const [agenciesOnly, setAgenciesOnly] = useState(false);
  const agenciesOnlyRef = useRef(false);
  const [agencyOverrides, setAgencyOverrides] = useState({});
  const [editingOverride, setEditingOverride] = useState(null);
  const CURRENCY_SYMBOLS = {
    TRY: '\u20BA',
    USD: '$',
    EUR: '\u20AC',
    GBP: '\u00A3',
    RUB: '\u20BD'
  };
  const currencySymbol = CURRENCY_SYMBOLS[currency] || currency;
  const pushModeGroups = useMemo(() => pushProviders.reduce((groups, item) => {
    const mode = item.mode || 'inactive';
    groups[mode] = (groups[mode] || 0) + 1;
    return groups;
  }, {}), [pushProviders]);

  // Bulk update state
  const [selections, setSelections] = useState({});
  const [enabledFields, setEnabledFields] = useState(new Set());
  const [allDays, setAllDays] = useState(true);
  const [selectedDays, setSelectedDays] = useState(new Set([0, 1, 2, 3, 4, 5, 6]));
  const today = new Date().toISOString().slice(0, 10);
  const nextWeek = new Date(Date.now() + 7 * 86400000).toISOString().slice(0, 10);
  const [dateFrom, setDateFrom] = useState(today);
  const [dateTo, setDateTo] = useState(nextWeek);
  const [roomValues, setRoomValues] = useState({});
  const [expandedRoomTypes, setExpandedRoomTypes] = useState(new Set());

  // Circuit breaker statuses (per provider)
  const [breakers, setBreakers] = useState([]);

  // Calendar grid state
  const [gridRoomType, setGridRoomType] = useState('all');
  const [gridRatePlan, setGridRatePlan] = useState('all');
  const [startDate, setStartDate] = useState(today);
  const [endDate, setEndDate] = useState(() => {
    const d = new Date();
    d.setDate(d.getDate() + 13);
    return d.toISOString().slice(0, 10);
  });
  // Date navigation may start a second grid request before the first one
  // completes. Only the newest response may update availability or rates.
  const gridRequestRef = useRef(0);
  const headers = useMemo(() => ({}), []);

  // Fetch circuit breaker status (CM-Hardening Stop-Sale Circuit Breaker, May 2026)
  const fetchBreakers = useCallback(async () => {
    try {
      const {
        data
      } = await axios.get(`${UNIFIED_PREFIX}/circuit-breakers`, {
        headers
      });
      setBreakers(Array.isArray(data?.breakers) ? data.breakers : []);
    } catch (e) {
      // silent — admin-level endpoint, not all roles can read
      console.warn('[UnifiedRateManager] fetchBreakers skipped (likely insufficient role):', e?.response?.status);
    }
  }, [headers]);
  useEffect(() => {
    if (!provider || !initialGridSettled) return undefined;
    fetchBreakers();
    const id = setInterval(fetchBreakers, 30000);
    return () => clearInterval(id);
  }, [fetchBreakers, initialGridSettled, provider]);

  // Lookup helper: current provider's breaker state ('closed' | 'half_open' | 'open')
  const activeBreaker = useMemo(() => breakers.find(b => b.provider === provider) || null, [breakers, provider]);

  // Detect active provider — operatore saglayici ADI gosterilmez; yalnizca
  // hangi altyapinin aktif oldugunu icsel olarak (grid/push yonlendirmesi
  // icin) biliriz. Otel icin secili altyapi backend'de fail-closed uygulanir.
  useEffect(() => {
    const detect = async () => {
      try {
        const {
          data
        } = await axios.get(`${UNIFIED_PREFIX}/detect-provider`, {
          headers
        });
        setProvider(data.provider || null);
        setProviderConfigurationError(data.configuration_error || null);
      } catch {
        toast.error('Kanal sağlayıcısı tespit edilemedi');
      }
      setDetecting(false);
    };
    detect();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mount-only detection
  }, []);

  // Fetch grid
  const switchAgenciesOnly = async enabled => {
    setAgenciesOnly(enabled);
    agenciesOnlyRef.current = enabled;
    setSelections({});
    if (!enabled) return fetchGrid();
    try {
      const { data } = await axios.get(`${UNIFIED_PREFIX}/room-types`, { headers });
      setRoomTypes(data.agency_room_types || []);
      setRatePlans([{ code: 'AGENCY', name: 'Acente Satış' }]);
      if (data.agency_currency) setCurrency(data.agency_currency);
    } catch {
      setAgenciesOnly(false);
      toast.error('PMS oda tipleri yüklenemedi.');
    }
  };
  const fetchGrid = useCallback(async () => {
    if (!provider) return;
    const requestId = ++gridRequestRef.current;
    setLoading(true);
    try {
      const {
        data
      } = await axios.get(`${UNIFIED_PREFIX}/grid?start_date=${startDate}&end_date=${endDate}&provider=${encodeURIComponent(provider)}`, {
        headers
      });
      if (requestId !== gridRequestRef.current) return;
      setGrid(data.grid || []);
      setExelyPlacementsSupported(data.exely_placement_tariffs_version === 1);
      if (!agenciesOnlyRef.current || provider === 'agency') {
        setRoomTypes(data.room_types || []);
        setRatePlans(data.rate_plans || []);
      }
      if (data.pricing_settings) setPricingSettings(data.pricing_settings);
      if (data.occupancy_pricing_rules) setOccupancyPricingRules(data.occupancy_pricing_rules);
      if (data.currency && (!agenciesOnlyRef.current || provider === 'agency')) setCurrency(data.currency);
    } catch {
      if (requestId === gridRequestRef.current) toast.error('Veriler yüklenemedi');
    } finally {
      if (requestId === gridRequestRef.current) {
        setLoading(false);
        setInitialGridSettled(true);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mevcut davranış korunuyor; toplu temizlik turunda eklendi, niyet inceleme bekliyor
  }, [startDate, endDate, provider]);
  useEffect(() => {
    if (provider) fetchGrid();
  }, [fetchGrid, provider]);

  // Fetch push providers
  useEffect(() => {
    if (!provider || !initialGridSettled) return;
    let cancelled = false;
    const refresh = () => axios.get(`${UNIFIED_PREFIX}/push-providers`, { headers })
      .then(res => { if (!cancelled) setPushProviders(res.data?.providers || []); })
      .catch(() => { if (!cancelled) setPushProviders([{ slug: provider, name: 'Kanal', mode: 'read_only', block_reason: 'Durum doğrulanamadı' }]); });
    refresh();
    window.addEventListener('focus', refresh);
    const timer = setInterval(refresh, 30000);
    return () => { cancelled = true; clearInterval(timer); window.removeEventListener('focus', refresh); };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mevcut davranış korunuyor; toplu temizlik turunda eklendi, niyet inceleme bekliyor
  }, [initialGridSettled, provider]);

  // HotelRunner's /infos/channels response is the complete catalogue, not the
  // hotel's active destinations. The connections overview exposes only the
  // provider-verified connected_channels list.
  useEffect(() => {
    if (!initialGridSettled || provider !== 'hotelrunner') {
      setActiveChannels([]);
      setActiveChannelsStale(false);
      return;
    }
    axios.get('/channel-manager/connections/overview', { headers }).then(res => {
      const hotelrunner = (res.data?.providers || []).find(item => item.provider === 'hotelrunner');
      const channels = verifiedProviderChannels(hotelrunner);
      setActiveChannels(channels);
      const validCodes = new Set(channels.map(channel => String(channel?.code || '').trim()).filter(Boolean));
      setSelectedChannelCodes(previous => new Set([...previous].filter(code => validCodes.has(code))));
      setActiveChannelsStale(hotelrunner?.channels_stale === true);
    }).catch(error => {
      console.warn('[UnifiedRateManager] active HotelRunner channels unavailable:', error?.response?.status ?? error?.message);
      setActiveChannels([]);
      setActiveChannelsStale(true);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- cookie auth headers are stable for this mounted view
  }, [initialGridSettled, provider]);

  // Fetch agencies
  useEffect(() => {
    if (!initialGridSettled) return;
    setAgenciesLoading(true);
    axios.get(`${UNIFIED_PREFIX}/agencies`, {
      headers
    }).then(res => setAgencies(res.data?.agencies || [])).catch(e => {
      console.warn('[UnifiedRateManager] fetchAgencies failed (non-critical):', e?.response?.status ?? e?.message);
    }).finally(() => setAgenciesLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mevcut davranış korunuyor; toplu temizlik turunda eklendi, niyet inceleme bekliyor
  }, [initialGridSettled]);

  // Room type tree
  const roomTypeTree = useMemo(() => {
    const map = new Map();
    for (const rt of roomTypes) {
      map.set(rt.code, {
        ...rt,
        plans: []
      });
    }
    for (const rp of ratePlans) {
      for (const [, rtObj] of map) {
        rtObj.plans.push(rp);
      }
    }
    return Array.from(map.values());
  }, [roomTypes, ratePlans]);

  // Selection helpers (same pattern as individual managers)
  const getDefaultValues = () => ({
    rate: '',
    availability: '',
    min_stay: '',
    min_los_arrival: '',
    max_stay: '',
    stop_sell: false,
    cta: false,
    ctd: false
  });
  const updateRoomValue = (roomTypeCode, field, value) => {
    setRoomValues(prev => ({
      ...prev,
      [roomTypeCode]: {
        ...(prev[roomTypeCode] || getDefaultValues()),
        [field]: value
      }
    }));
  };
  const applyToAllSelected = (field, value) => {
    setRoomValues(prev => {
      const next = {
        ...prev
      };
      Object.keys(selections).forEach(rtCode => {
        next[rtCode] = {
          ...(next[rtCode] || getDefaultValues()),
          [field]: value
        };
      });
      return next;
    });
  };
  const toggleExpanded = code => {
    setExpandedRoomTypes(prev => {
      const next = new Set(prev);
      if (next.has(code)) next.delete(code);else next.add(code);
      return next;
    });
  };
  const toggleRoomType = code => {
    setSelections(prev => {
      const next = {
        ...prev
      };
      const allPlans = ratePlans.map(rp => rp.code);
      if (next[code] && next[code].size === allPlans.length) {
        delete next[code];
      } else {
        next[code] = new Set(allPlans);
      }
      return next;
    });
    setRoomValues(prev => prev[code] ? prev : {
      ...prev,
      [code]: getDefaultValues()
    });
  };
  const toggleAllRoomTypes = () => {
    const allPlans = ratePlans.map(rp => rp.code);
    const allSelected = roomTypes.length > 0 && roomTypes.every(rt => selections[rt.code] && selections[rt.code].size === allPlans.length);
    if (allSelected) {
      setSelections({});
    } else {
      const next = {};
      const rv = {
        ...roomValues
      };
      roomTypes.forEach(rt => {
        next[rt.code] = new Set(allPlans);
        if (!rv[rt.code]) rv[rt.code] = getDefaultValues();
      });
      setSelections(next);
      setRoomValues(rv);
    }
  };
  const toggleRatePlan = (roomTypeCode, ratePlanCode) => {
    setSelections(prev => {
      const next = {
        ...prev
      };
      const current = next[roomTypeCode] ? new Set(next[roomTypeCode]) : new Set();
      if (current.has(ratePlanCode)) {
        current.delete(ratePlanCode);
      } else {
        current.add(ratePlanCode);
      }
      if (current.size === 0) {
        delete next[roomTypeCode];
      } else {
        next[roomTypeCode] = current;
      }
      return next;
    });
  };
  const isRoomTypeSelected = code => (selections[code]?.size ?? 0) > 0;
  const isRoomTypeFullySelected = code => Boolean(selections[code]) && selections[code].size === ratePlans.length;
  const isRatePlanSelected = (roomTypeCode, ratePlanCode) => Boolean(selections[roomTypeCode]?.has(ratePlanCode));
  const totalSelectedRoomTypes = Object.keys(selections).length;
  const totalSelectedPlans = Object.values(selections).reduce((sum, s) => sum + s.size, 0);
  const toggleField = key => {
    setEnabledFields(prev => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);else next.add(key);
      return next;
    });
  };
  const applyFieldPreset = fields => {
    const allowedFields = UPDATE_FIELDS
      .filter(field => !field.providers || field.providers.includes(provider))
      .map(field => field.key);
    setEnabledFields(new Set(fields.filter(field => allowedFields.includes(field))));
  };
  const toggleDay = day => {
    setAllDays(false);
    setSelectedDays(prev => {
      const next = new Set(prev);
      if (next.has(day)) next.delete(day);else next.add(day);
      return next;
    });
  };
  const toggleAllDays = () => {
    if (allDays) {
      setAllDays(false);
      setSelectedDays(new Set());
    } else {
      setAllDays(true);
      setSelectedDays(new Set([0, 1, 2, 3, 4, 5, 6]));
    }
  };
  const getPricingLabel = roomTypeCode => {
    const type = pricingSettings[roomTypeCode] || 'per_person';
    return type === 'per_room' ? 'Oda bazlı fiyatlandırma' : 'Kişi bazlı fiyatlandırma';
  };
  const togglePricingType = async (roomTypeCode, e) => {
    e.preventDefault();
    e.stopPropagation();
    const current = pricingSettings[roomTypeCode] || 'per_person';
    const newType = current === 'per_person' ? 'per_room' : 'per_person';
    const currentRule = occupancyPricingRules[roomTypeCode] || {};
    const nextRule = { ...currentRule, pricing_type: newType, currency,
      exely_placements_reviewed: currentRule.currency === currency && currentRule.exely_placements_reviewed === true };
    setPricingSettings(prev => ({
      ...prev,
      [roomTypeCode]: newType
    }));
    try {
      await axios.put(`${UNIFIED_PREFIX}/pricing-settings`, {
        settings: [{
          room_type_code: roomTypeCode,
          ...nextRule,
        }]
      }, {
        headers
      });
      toast.success(`${newType === 'per_room' ? 'Oda bazlı' : 'Kişi bazlı'} fiyatlandırma ayarlandı`);
      setOccupancyPricingRules(prev => ({
        ...prev,
        [roomTypeCode]: nextRule
      }));
    } catch {
      setPricingSettings(prev => ({
        ...prev,
        [roomTypeCode]: current
      }));
      toast.error('Fiyatlandırma ayarı güncellenemedi');
    }
  };
  const saveOccupancyPricingRule = async (roomTypeCode, rule) => {
    if (provider === 'exely' && rule.exely_price_placements?.length && !exelyPlacementsSupported) {
      throw new Error('Exely yerleşim tarife servisi bu sunucuda henüz hazır değil; backend deployunu tamamlayıp ekranı yenileyin.');
    }
    const pricingType = rule.pricing_type || 'per_person';
    await axios.put(`${UNIFIED_PREFIX}/pricing-settings`, {
      settings: [{ room_type_code: roomTypeCode, ...rule, pricing_type: pricingType, currency }]
    }, { headers });
    setPricingSettings(prev => ({ ...prev, [roomTypeCode]: pricingType }));
    setOccupancyPricingRules(prev => ({
      ...prev,
      [roomTypeCode]: { ...rule, pricing_type: pricingType, base_occupancy_explicit: true, currency }
    }));
    toast.success('Fiyatlandırma ve yetişkin yerleşim kuralı kaydedildi');
  };
  const handleReset = () => {
    setSelections({});
    setEnabledFields(new Set());
    setAllDays(true);
    setSelectedDays(new Set([0, 1, 2, 3, 4, 5, 6]));
    setRoomValues({});
    setExpandedRoomTypes(new Set());
    setDateFrom(today);
    setDateTo(nextWeek);
  };

  // Toggle agency selection
  const toggleAgency = agencyId => {
    setSelectedAgencies(prev => {
      const next = new Set(prev);
      if (next.has(agencyId)) next.delete(agencyId);else next.add(agencyId);
      return next;
    });
  };
  const toggleAllAgencies = () => {
    if (selectedAgencies.size === agencies.length) {
      setSelectedAgencies(new Set());
    } else {
      setSelectedAgencies(new Set(agencies.map(a => a.id)));
    }
  };
  const toggleChannel = channelCode => {
    setSelectedChannelCodes(previous => {
      const next = new Set(previous);
      if (next.has(channelCode)) next.delete(channelCode);else next.add(channelCode);
      return next;
    });
  };
  const toggleAllChannels = () => {
    const codes = activeChannels.map(channel => String(channel?.code || '').trim()).filter(Boolean);
    setSelectedChannelCodes(previous => previous.size === codes.length ? new Set() : new Set(codes));
  };

  // Save agency override
  const saveAgencyOverride = async (agencyId, roomTypeCode, overrideType, value) => {
    try {
      const override = {
        agency_id: agencyId,
        room_type_code: roomTypeCode
      };
      if (overrideType === 'multiplier') {
        override.rate_multiplier = parseFloat(value);
      } else {
        override.fixed_rate = parseFloat(value);
      }
      await axios.post(`${UNIFIED_PREFIX}/agency-rates`, {
        overrides: [override]
      }, {
        headers
      });
      toast.success('Acente fiyat tanimi kaydedildi');
      setEditingOverride(null);
      // Refresh agencies
      const {
        data
      } = await axios.get(`${UNIFIED_PREFIX}/agencies`, {
        headers
      });
      setAgencies(data?.agencies || []);
    } catch {
      toast.error('Fiyat tanimi kaydedilemedi');
    }
  };

  // Delete agency override
  const deleteAgencyOverride = async agencyId => {
    try {
      await axios.delete(`${UNIFIED_PREFIX}/agency-rates/${agencyId}`, {
        headers
      });
      toast.success('Acente özel fiyati silindi');
      const {
        data
      } = await axios.get(`${UNIFIED_PREFIX}/agencies`, {
        headers
      });
      setAgencies(data?.agencies || []);
    } catch {
      toast.error('Silinemedi');
    }
  };

  // Unified bulk update
  const handleBulkUpdate = async () => {
    const review = buildRateUpdateReview({ dateFrom, dateTo, allDays, selectedDays, selections, enabledFields,
      roomValues, selectedChannelCodes, activeChannelsStale, channelProvider: provider, agenciesOnly, ratePlans, roomTypes, occupancyPricingRules, currency, exelyPlacementsSupported });
    if (provider === 'exely' && !agenciesOnly && review.errors.length > 0) {
      toast.error(review.errors[0], { duration: 8000 });
      return;
    }
    if (totalSelectedRoomTypes === 0) {
      toast.error('Lutfen en az bir oda tipi seçin');
      return;
    }
    if (totalSelectedPlans === 0) {
      toast.error('Lutfen en az bir fiyat plani seçin');
      return;
    }
    if (enabledFields.size === 0) {
      toast.error('Lütfen güncellenecek en az bir alan seçin');
      return;
    }
    if (!dateFrom || !dateTo) {
      toast.error('Lutfen tarih araligi seçin');
      return;
    }
    if (!allDays && selectedDays.size === 0) {
      toast.error('Lütfen en az bir gün seçin');
      return;
    }
    const selectedRoomCodes = Object.keys(selections);
    const hasValue = value => value !== null && value !== undefined && value !== '';
    const netAvailability = provider === 'exely' && !agenciesOnly && enabledFields.has('availability');
    if (netAvailability && selectedRoomCodes.some(code => {
      return !isValidExelyAvailability(roomValues[code]?.availability);
    })) {
      toast.error('Müsaitliği otomatik hesap için boş bırakın veya 0–999 arasında tam sayı girin.');
      return;
    }
    const hasAnyValue = netAvailability || selectedRoomCodes.some(rtCode => {
      const rv = roomValues[rtCode];
      if (!rv) return false;
      return enabledFields.has('rate') && hasValue(rv.rate) || enabledFields.has('availability') && hasValue(rv.availability) || enabledFields.has('min_stay') && hasValue(rv.min_stay) || enabledFields.has('min_los_arrival') && hasValue(rv.min_los_arrival) || enabledFields.has('max_stay') && hasValue(rv.max_stay) || enabledFields.has('stop_sell') && typeof rv.stop_sell === 'boolean' || enabledFields.has('cta') && typeof rv.cta === 'boolean' || enabledFields.has('ctd') && typeof rv.ctd === 'boolean';
    });
    if (!hasAnyValue) {
      toast.error('Lutfen en az bir oda tipi için değer girin');
      return;
    }
    if (!await confirmUnifiedRateMutation({
      roomCount: selectedRoomCodes.length,
      dateFrom,
      dateTo,
      agenciesOnly,
      currency
    })) return;
    setSaving(true);
    try {
      const perRoomValues = selectedRoomCodes.map(rtCode => {
        const rv = roomValues[rtCode] || getDefaultValues();
        return {
          room_type_code: rtCode,
          rate_plan_codes: Array.from(selections[rtCode]),
          rate: enabledFields.has('rate') && hasValue(rv.rate) ? parseFloat(rv.rate) : null,
          ...(provider === 'exely' && !agenciesOnly && enabledFields.has('rate')
            ? { rate_number_of_guests: exelyPriceOccupancy(occupancyPricingRules[rtCode]),
              rate_guest_prices: compileExelyGuestPrices(occupancyPricingRules[rtCode], rv.rate, currency) } : {}),
          availability: enabledFields.has('availability') && hasValue(rv.availability) ? Number(rv.availability) : null,
          min_stay: enabledFields.has('min_stay') && hasValue(rv.min_stay) ? parseInt(rv.min_stay) : null,
          min_los_arrival: enabledFields.has('min_los_arrival') && hasValue(rv.min_los_arrival) ? parseInt(rv.min_los_arrival) : null,
          max_stay: enabledFields.has('max_stay') && hasValue(rv.max_stay) ? parseInt(rv.max_stay) : null,
          stop_sell: enabledFields.has('stop_sell') ? rv.stop_sell : null,
          cta: enabledFields.has('cta') ? rv.cta : null,
          ctd: enabledFields.has('ctd') ? rv.ctd : null
        };
      });
      const agencyIds = selectedAgencies.size > 0 ? Array.from(selectedAgencies) : null;
      if (agenciesOnly && !agencyIds) {
        toast.error('Yalnız acente gönderimi için en az bir acente seçin.');
        setSaving(false);
        return;
      }
      const response = await axios.post(unifiedBulkUpdatePath({ provider, agenciesOnly, enabledFields }), {
        per_room_values: perRoomValues,
        start_date: dateFrom,
        end_date: dateTo,
        selected_days: allDays ? null : Array.from(selectedDays),
        update_fields: Array.from(enabledFields),
        agency_ids: agencyIds,
        agencies_only: agenciesOnly || provider === 'agency',
        channel_codes: agenciesOnly || provider === 'agency' ? [] : Array.from(selectedChannelCodes),
      }, {
        headers
      });
      let data = response.data;
      if (provider === 'exely' && !agenciesOnly && perRoomValues.some(row => row.rate_guest_prices?.length > 1
        && !sameExelyGuestPrices(row.rate_guest_prices, data.price_guest_prices?.[row.room_type_code]))) {
        // A stale worker can accept the old request model but drop the new
        // placement list. Never show a base-only receipt as full delivery.
        data = { ...data, provider_verified: false, provider_delivery_state: 'UNKNOWN' };
      }
      const feedback = getUnifiedRateDeliveryFeedback(data);
      setDeliveryReceipt({ data, dateFrom, dateTo, roomCount: selectedRoomCodes.length, fields: Array.from(enabledFields), currency,
        roomNames: Object.fromEntries(roomTypes.map(room => [room.code, room.name])) });
      toast[feedback.level](feedback.message, { duration: 8000 });
      if (data.agency_push_count > 0) {
        toast.success(`${data.agency_push_count} acente için acente fiyatı kaydedildi`, {
          duration: 5000
        });
      }
      fetchGrid();
      setTimeout(fetchBreakers, 1500);
    } catch (e) {
      const detail = e.response?.data?.detail;
      const safeCode = typeof detail === 'object' && typeof detail?.error_code === 'string' ? detail.error_code : null;
      const netMessage = typeof detail?.message === 'string' ? detail.message : null;
      const capacityContext = safeCode === 'EXELY_REMAINING_EXCEEDS_CAPACITY'
        ? ` (${detail.date}: en fazla ${detail.maximum} oda)` : '';
      const detailStr = typeof detail === 'string' ? detail : null;
      // A missing module comes with a sentence saying which one and why.
      const entitlementText = safeCode === 'ENTITLEMENT_DENIED' && typeof detail?.detail === 'string' ? detail.detail : null;
      setDeliveryReceipt({ data: { provider_delivery_state: !e.response || e.response.status >= 500 ? 'UNKNOWN' : 'NOT_SENT',
        provider_preflight_message: safeCode?.startsWith('EXELY_SINGLE_REQUEST_') || safeCode?.startsWith('EXELY_RATE_OCCUPANCY_') || safeCode?.startsWith('EXELY_RATE_PLACEMENT') || safeCode === 'EXELY_RATE_PLAN_PRICE_UPLOAD_DISABLED' ? netMessage : null,
        provider_error_codes: [safeCode || detailStr || 'İstek tamamlanamadı'] }, dateFrom, dateTo, roomCount: selectedRoomCodes.length, fields: Array.from(enabledFields) });
      toast.error(displayErrorMessage(entitlementText || (netMessage ? `${netMessage}${capacityContext}` : netAvailability && e.response?.status === 404
        ? 'Net müsaitlik servisi bu sunucuda henüz hazır değil. Gönderim yapılmadı; güncel deployu kontrol edin.'
        : safeCode ? `Güncelleme engellendi: ${safeCode}` : detailStr || 'Güncelleme hatası')), { duration: 8000 });
    }
    setSaving(false);
  };

  // Breaker status pill UI helper
  const renderBreakerPill = b => {
    if (!b) return null;
    const map = {
      closed: {
        Icon: ShieldCheck,
        cls: 'bg-emerald-50 text-emerald-700 border-emerald-200',
        label: 'Sağlıklı'
      },
      half_open: {
        Icon: AlertTriangle,
        cls: 'bg-amber-50 text-amber-800 border-amber-200',
        label: 'Kurtarılıyor'
      },
      open: {
        Icon: ShieldAlert,
        cls: 'bg-rose-50 text-rose-700 border-rose-200',
        label: 'Devre Dışı'
      }
    };
    const meta = map[b.state] || map.closed;
    const {
      Icon
    } = meta;
    const providerLabel = 'Kanal';
    const failBit = b.state !== 'closed' ? ` · ${b.failure_count}/${b.failure_threshold} hata` : '';
    return <div key={b.provider} className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border text-xs font-medium ${meta.cls}`} title={b.last_failure ? `Son hata: ${new Date(b.last_failure).toLocaleString(i18n.language)}` : 'Henüz hata yok'}>
        <Icon className="w-3.5 h-3.5" />
        <span>{providerLabel}: {meta.label}{failBit}</span>
      </div>;
  };

  // Grid helpers
  const filteredGrid = grid.filter(row => {
    if (gridRoomType !== 'all' && row.room_type_code !== gridRoomType) return false;
    if (gridRatePlan !== 'all' && row.rate_plan_code !== gridRatePlan) return false;
    return true;
  });
  const shiftDates = days => {
    const s = new Date(startDate);
    const e = new Date(endDate);
    s.setDate(s.getDate() + days);
    e.setDate(e.getDate() + days);
    setStartDate(s.toISOString().slice(0, 10));
    setEndDate(e.toISOString().slice(0, 10));
  };
  const dates = [];
  if (filteredGrid.length > 0 && filteredGrid[0].dates) {
    filteredGrid[0].dates.forEach(d => dates.push(d.date));
  }
  const formatDate = ds => {
    const d = new Date(ds + 'T00:00:00');
    const dayNames = ['Paz', 'Pzt', 'Sal', 'Çar', 'Per', 'Cum', 'Cmt'];
    return {
      day: d.getDate(),
      month: d.toLocaleDateString('tr-TR', {
        month: 'short'
      }),
      weekday: dayNames[d.getDay()],
      isWeekend: d.getDay() === 0 || d.getDay() === 6
    };
  };

  // Provider badge config
  const modeConfig = {
    live: {
      className: 'bg-emerald-600 text-white',
      icon: <CheckCircle2 className="w-3 h-3 mr-1" />,
      label: 'Push Aktif'
    },
    shadow: {
      className: 'bg-amber-500 text-white',
      icon: <Eye className="w-3 h-3 mr-1" />,
      label: 'Gönderim Kapalı'
    },
    inactive: {
      className: 'bg-slate-400 text-white',
      icon: null,
      label: 'Pasif'
    },
    read_only: {
      className: 'bg-sky-500 text-white',
      icon: <Eye className="w-3 h-3 mr-1" />,
      label: 'Salt Okunur'
    }
  };
  if (detecting) {
    return <MaybeLayout embedded={embedded} user={user} tenant={tenant} onLogout={onLogout} currentModule="unified_rate_manager">
        <div className="flex items-center justify-center min-h-[400px]" data-testid="unified-rate-loading">
          <Loader2 className="w-8 h-8 animate-spin text-zinc-400" />
          <span className="ml-3 text-zinc-500">Kanal sağlayıcısı tespit ediliyor...</span>
        </div>
      </MaybeLayout>;
  }
  if (!provider) {
    const providerErrorCopy = providerConfigurationError === 'multiple_active_providers' ? {
      title: 'Kanal yöneticisi seçimi gerekli',
      description: 'Bu otelde birden fazla aktif entegrasyon var. Süperadmin ekranından otelin kullanacağı kanal yöneticisini seçin.'
    } : providerConfigurationError === 'connection_missing' ? {
      title: 'Seçilen kanal bağlantısı aktif değil',
      description: 'Süperadmin tarafından seçilen entegrasyonun bağlantısını tamamlayın veya otel için doğru kanal yöneticisini seçin.'
    } : {
      title: t('cm.pages_UnifiedRateManager.aktif_kanal_saglayici_bulunamadi'),
      description: t('cm.pages_UnifiedRateManager.fiyat_ve_musaitlik_yonetimi_icin_once_bi')
    };
    return <MaybeLayout embedded={embedded} user={user} tenant={tenant} onLogout={onLogout} currentModule="unified_rate_manager">
        <div className="flex flex-col items-center justify-center min-h-[400px] gap-4" data-testid="unified-rate-no-provider">
          <Building2 className="w-16 h-16 text-zinc-300" />
          <h2 className="text-xl font-semibold text-zinc-600">{providerErrorCopy.title}</h2>
          <p className="text-sm text-zinc-500 text-center max-w-md">
            {providerErrorCopy.description}
          </p>
          <Button onClick={() => {setProvider('agency'); setProviderConfigurationError(null);}}>Kanal yöneticisi olmadan acente dağıtımına geç</Button>
        </div>
      </MaybeLayout>;
  }
  const expandedBulkEditor = activeView === 'bulk' && usesExpandedAriLayout(enabledFields.size);
  return <MaybeLayout embedded={embedded} user={user} tenant={tenant} onLogout={onLogout} currentModule="unified_rate_manager">
      <div className="p-4 md:p-6 space-y-4" data-testid="unified-rate-manager-page">
        {/* Header */}
        <div className="flex flex-col gap-3 sm:flex-row sm:justify-between sm:items-start">
          <div className="min-w-0">
            <h1 className="text-2xl sm:text-3xl lg:text-4xl font-bold" style={{
            fontFamily: 'Space Grotesk'
          }}>
              {t('cm.pages_UnifiedRateManager.fiyat_musaitlik_yonetimi')}
            </h1>
            <p className="text-sm text-zinc-500 mt-1">
              {t('cm.pages_UnifiedRateManager.tum_kanallara_ve_acentelere_tek_noktadan')}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2" data-testid="unified-push-provider-badges">
            {pushProviders.length > 0 ? Object.entries(pushModeGroups).map(([mode, count]) => {
            const cfg = modeConfig[mode] || modeConfig.inactive;
            return <Badge key={mode} className={cfg.className} data-testid={`unified-push-badge-${mode}`}>
                  {cfg.icon}
                  {count > 1 ? `${count} kanal bağlantısı` : 'Kanal bağlantısı'}: {cfg.label}
                </Badge>;
          }) : <Badge className="bg-zinc-600 text-white" data-testid="unified-push-badge-default">
                {provider === 'agency' ? 'Acente Dağıtımı' : 'Kanal Yöneticisi'}
              </Badge>}
            {selectedAgencies.size > 0 && <Badge className="bg-slate-600 text-white" data-testid="unified-agency-badge">
                <Building2 className="w-3 h-3 mr-1" />
                {selectedAgencies.size} Acente
              </Badge>}
          </div>
        </div>

        {pushProviders.some(item => item.mode === 'shadow' || item.mode === 'read_only') && <div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900" data-testid="unified-push-disabled-notice">
            <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
            <div>
              <span className="font-semibold">{providerWriteNotice(pushProviders)}</span>{' '}
              Gönderim ayarını sağlayıcı bağlantı ekranından kontrol edin; teslimat doğrulanmadan işlem tamamlanmış sayılmaz.
              {provider === 'exely' && <Link className="ml-2 underline" to="/exely">Exely gönderim ayarları</Link>}
            </div>
          </div>}

        <RateDeliveryReceipt receipt={deliveryReceipt} onDismiss={() => setDeliveryReceipt(null)} />

        {/* Circuit breaker status pills (CM-Hardening Stop-Sale, May 2026) */}
        {breakers.some(b => b.state !== 'closed') && <div className="flex flex-wrap items-center gap-2" data-testid="circuit-breaker-pills">
            <span className="text-xs text-zinc-500">Kanal sağlığı:</span>
            {breakers.map(renderBreakerPill)}
          </div>}

        {/* Main content with agency panel */}
        <div
          className={`flex flex-col gap-4 ${expandedBulkEditor ? '' : 'lg:flex-row'}`}
          data-layout={expandedBulkEditor ? 'expanded-editor' : 'standard'}
          data-testid="unified-rate-workspace"
        >
          {/* Main tabs area */}
          <div className="flex-1 min-w-0">
            <Tabs value={activeView} onValueChange={setActiveView}>
              <TabsList className="grid w-full max-w-md grid-cols-3">
                <TabsTrigger value="bulk" className="px-1 text-[11px] sm:px-3 sm:text-sm" data-testid="unified-bulk-tab">
                  <Grid3X3 className="mr-1 h-4 w-4" /> <span className="sm:hidden">Toplu</span><span className="hidden sm:inline">Toplu Güncelle</span>
                </TabsTrigger>
                <TabsTrigger value="grid" className="px-1 text-[11px] sm:px-3 sm:text-sm" data-testid="unified-grid-tab">
                  <CalendarDays className="mr-1 h-4 w-4" /> <span className="sm:hidden">Takvim</span><span className="hidden sm:inline">Takvim Görünümü</span>
                </TabsTrigger>
                <TabsTrigger value="stop-sale" className="px-1 text-[11px] sm:px-3 sm:text-sm" data-testid="unified-stop-sale-tab">
                  <Ban className="mr-1 h-4 w-4" /> Satışı Durdur
                </TabsTrigger>
              </TabsList>

              <TabsContent value="bulk" className="mt-4">
                <BulkUpdatePanel exelyPlacementsSupported={exelyPlacementsSupported} roomTypeTree={roomTypeTree} roomTypes={roomTypes} ratePlans={ratePlans} enabledFields={enabledFields} toggleField={toggleField} applyFieldPreset={applyFieldPreset} dateFrom={dateFrom} setDateFrom={setDateFrom} dateTo={dateTo} setDateTo={setDateTo} allDays={allDays} selectedDays={selectedDays} toggleDay={toggleDay} toggleAllDays={toggleAllDays} selections={selections} toggleRoomType={toggleRoomType} toggleAllRoomTypes={toggleAllRoomTypes} toggleRatePlan={toggleRatePlan} isRoomTypeSelected={isRoomTypeSelected} isRoomTypeFullySelected={isRoomTypeFullySelected} isRatePlanSelected={isRatePlanSelected} roomValues={roomValues} updateRoomValue={updateRoomValue} getDefaultValues={getDefaultValues} applyToAllSelected={applyToAllSelected} expandedRoomTypes={expandedRoomTypes} toggleExpanded={toggleExpanded} pricingSettings={pricingSettings} occupancyPricingRules={occupancyPricingRules} saveOccupancyPricingRule={saveOccupancyPricingRule} getPricingLabel={getPricingLabel} togglePricingType={togglePricingType} currencySymbol={currencySymbol} currency={currency} totalSelectedRoomTypes={totalSelectedRoomTypes} totalSelectedPlans={totalSelectedPlans} saving={saving} handleBulkUpdate={handleBulkUpdate} handleReset={handleReset} loading={loading} activeChannels={activeChannels} activeChannelsStale={activeChannelsStale} selectedChannelCodes={selectedChannelCodes} toggleChannel={toggleChannel} toggleAllChannels={toggleAllChannels} channelProvider={provider} agenciesOnly={agenciesOnly} mobileStep={mobileBulkStep} setMobileStep={setMobileBulkStep} />
              </TabsContent>

              <TabsContent value="grid" className="mt-4">
                <CalendarGridView filteredGrid={filteredGrid} dates={dates} roomTypes={roomTypes} ratePlans={ratePlans} gridRoomType={gridRoomType} setGridRoomType={setGridRoomType} gridRatePlan={gridRatePlan} setGridRatePlan={setGridRatePlan} startDate={startDate} setStartDate={setStartDate} endDate={endDate} setEndDate={setEndDate} shiftDates={shiftDates} fetchGrid={fetchGrid} loading={loading} formatDate={formatDate} currency={currency} />
              </TabsContent>

              <TabsContent value="stop-sale" className="mt-4">
                <StopSalePanel roomTypes={roomTypes} ratePlans={ratePlans} fetchGrid={fetchGrid} loading={loading} apiPrefix={UNIFIED_PREFIX} />
              </TabsContent>
            </Tabs>
          </div>

          {/* Agency Panel (right side) */}
          <div className={`${activeView === 'bulk' && mobileBulkStep === 3 ? 'block' : 'hidden'} w-full flex-shrink-0 lg:block lg:w-[260px] ${expandedBulkEditor ? 'lg:self-end' : ''}`} data-testid="agency-panel">
            <Card className="sticky top-4">
              <CardHeader className="pb-2 pt-4 px-4">
                <div className="flex items-center justify-between">
                  <CardTitle className="text-sm font-semibold text-zinc-700 flex items-center gap-1.5">
                    <Building2 className="w-4 h-4" />
                    Acentelere İlet
                  </CardTitle>
                  <button onClick={() => setAgencyPanelOpen(p => !p)} className="text-zinc-400 hover:text-zinc-600" data-testid="agency-panel-toggle">
                    {agencyPanelOpen ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
                  </button>
                </div>
              </CardHeader>

              {agencyPanelOpen && <CardContent className="px-4 pb-4 space-y-3">
                  {agenciesLoading ? <p className="text-xs text-zinc-400 text-center py-3" data-testid="agency-panel-loading">
                      Acenteler yükleniyor...
                    </p> : agencies.length === 0 ? <p className="text-xs text-zinc-400 text-center py-3">
                      Yürürlükte sözleşmesi olan acente bulunmuyor. <Link className="underline" to="/app/incoming-agency-contracts">Acente ağını keşfedin ve şartlarını isteyin.</Link> Sözleşme onaylanmadan fiyat ve müsaitlik gönderilemez.
                    </p> : <>
                      {provider && provider !== 'agency' && <label className="flex items-start gap-2 cursor-pointer rounded border border-sky-200 bg-sky-50 p-2 text-xs text-sky-900" data-testid="agencies-only-toggle">
                        <Checkbox checked={agenciesOnly} onCheckedChange={value => switchAgenciesOnly(Boolean(value))} />
                        <span><strong>Yalnız acentelere gönder</strong> — PMS oda tipleri ve otelin satış para birimiyle; kanal yöneticisine ({provider}) ve otel takvimine gönderilmez.</span>
                      </label>}
                      {/* Select all */}
                      <label className="flex items-center gap-2 cursor-pointer text-xs font-medium text-zinc-600 pb-1 border-b border-zinc-100" data-testid="agency-select-all">
                        <Checkbox checked={selectedAgencies.size === agencies.length && agencies.length > 0} onCheckedChange={toggleAllAgencies} />
                        Tümünü Seç ({agencies.length})
                      </label>

                      {/* Agency list */}
                      <div className="space-y-1.5 max-h-[300px] overflow-y-auto">
                        {agencies.map(agency => <div key={agency.id} className="group" data-testid={`agency-item-${agency.id}`}>
                            <label className="flex items-center gap-2 cursor-pointer text-xs">
                              <Checkbox checked={selectedAgencies.has(agency.id)} onCheckedChange={() => toggleAgency(agency.id)} data-testid={`agency-checkbox-${agency.id}`} />
                              <div className="flex-1 min-w-0">
                                <span className={`block truncate ${selectedAgencies.has(agency.id) ? 'text-zinc-900 font-medium' : 'text-zinc-600'}`}>
                                  {agency.name}
                                </span>
                                {agency.has_custom_rates && <span className="text-[10px] text-sky-600 font-medium">{t('cm.pages_UnifiedRateManager.ozel_fiyat')}</span>}
                              </div>
                              <span className="text-[10px] text-zinc-400">%{agency.commission_rate}</span>
                            </label>

                            {/* Override controls */}
                            {selectedAgencies.has(agency.id) && <div className="ml-6 mt-1 flex gap-1">
                                {editingOverride === agency.id ? <AgencyOverrideEditor agency={agency} roomTypes={roomTypes} onSave={saveAgencyOverride} onCancel={() => setEditingOverride(null)} onDelete={() => deleteAgencyOverride(agency.id)} currencySymbol={currencySymbol} /> : <button onClick={() => setEditingOverride(agency.id)} className="text-[10px] text-sky-600 hover:text-sky-800 flex items-center gap-0.5" data-testid={`agency-override-btn-${agency.id}`}>
                                    <Settings2 className="w-3 h-3" />
                                    {agency.has_custom_rates ? 'Özel fiyat düzenle' : 'Özel fiyat tanımla'}
                                  </button>}
                              </div>}
                          </div>)}
                      </div>

                      {/* Summary */}
                      {selectedAgencies.size > 0 && <div className="text-[10px] text-zinc-500 pt-2 border-t border-zinc-100">
                          {t('cm.pages_UnifiedRateManager.guncelleme_yapildiginda_secili')} {selectedAgencies.size} acenteye
                          afise fiyat iletilecektir.
                          {agencies.some(a => selectedAgencies.has(a.id) && a.has_custom_rates) && <span className="block text-sky-600 mt-0.5">
                              {t('cm.pages_UnifiedRateManager.ozel_fiyat_tanimli_acentelerde_indirimli')}
                            </span>}
                        </div>}
                    </>}
                </CardContent>}
            </Card>
          </div>
        </div>
      </div>
    </MaybeLayout>;
};

// Agency Override Editor (inline mini form)
const AgencyOverrideEditor = ({
  agency,
  roomTypes,
  onSave,
  onCancel,
  onDelete,
  currencySymbol
}) => {
  const { t, i18n } = useTranslation();
  const [overrideType, setOverrideType] = useState('multiplier');
  const [value, setValue] = useState(agency.has_custom_rates ? '' : '0.90');
  const [roomType, setRoomType] = useState('*');
  return <div className="bg-zinc-50 rounded p-2 space-y-1.5 w-full" data-testid={`agency-override-editor-${agency.id}`}>
      <div className="flex items-center gap-1">
        <button onClick={() => setOverrideType('multiplier')} className={`flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] font-medium transition-colors ${overrideType === 'multiplier' ? 'bg-sky-100 text-sky-700' : 'bg-zinc-200 text-zinc-500'}`}>
          <Percent className="w-2.5 h-2.5" /> Çarpan
        </button>
        <button onClick={() => setOverrideType('fixed')} className={`flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] font-medium transition-colors ${overrideType === 'fixed' ? 'bg-sky-100 text-sky-700' : 'bg-zinc-200 text-zinc-500'}`}>
          <DollarSign className="w-2.5 h-2.5" /> Sabit
        </button>
      </div>

      <select value={roomType} onChange={e => setRoomType(e.target.value)} className="w-full text-[10px] h-6 rounded border border-zinc-200 px-1">
        <option value="*">{t('cm.pages_UnifiedRateManager.tum_oda_tipleri')}</option>
        {roomTypes.map(rt => <option key={rt.code} value={rt.code}>{rt.name}</option>)}
      </select>

      <div className="flex items-center gap-1">
        <Input type="number" step={overrideType === 'multiplier' ? '0.01' : '1'} value={value} onChange={e => setValue(e.target.value)} placeholder={overrideType === 'multiplier' ? '0.90 = %10 indirim' : `${currencySymbol}500`} className="h-6 text-[10px] flex-1" data-testid={`agency-override-value-${agency.id}`} />
      </div>

      <div className="flex justify-between">
        <div className="flex gap-1">
          <Button size="sm" variant="default" className="h-5 text-[10px] px-2" onClick={() => onSave(agency.id, roomType, overrideType, value)} data-testid={`agency-override-save-${agency.id}`}>
            {t('cm.pages_UnifiedRateManager.kaydet')}
          </Button>
          <Button size="sm" variant="ghost" className="h-5 text-[10px] px-2" onClick={onCancel}>
            {t('cm.pages_UnifiedRateManager.iptal')}
          </Button>
        </div>
        {agency.has_custom_rates && <Button size="sm" variant="ghost" className="h-5 text-[10px] px-1.5 text-rose-500 hover:text-rose-700" onClick={() => onDelete(agency.id)} data-testid={`agency-override-delete-${agency.id}`}>
            <X className="w-3 h-3" />
          </Button>}
      </div>

      {overrideType === 'multiplier' && <p className="text-[9px] text-zinc-400">
          Ornek: 0.85 = %15 indirim, 1.10 = %10 zam
        </p>}
    </div>;
};
export default UnifiedRateManager;
