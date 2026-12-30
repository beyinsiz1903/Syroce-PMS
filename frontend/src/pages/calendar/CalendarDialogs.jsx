import { formatHotelEventTimestamp } from '@/lib/hotelEventTime';
import { interfaceLabel } from '@/utils/interfaceLabel';
import React, { useState, useCallback, useRef, useEffect, useMemo } from "react";
import axios from "axios";
import WhatsAppConsent from '@/components/pms/WhatsAppConsent';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Search, CheckCircle, AlertCircle, Clock, Gift, UserCheck, UserPlus } from "lucide-react";
import { getSegmentColor, getStatusColor, getStatusLabel } from "./calendarHelpers";
import { alertDialog } from '@/lib/dialogs';
import { useTranslation } from 'react-i18next';
import { calculateOccupancyPrice, findOccupancyRule, nightsBetween } from '@/utils/occupancyPricing';
import { deduplicateGuestSearchResults, maskGuestDocument } from './guestIdentity';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { moneyInputProps, parseMoneyInput } from '@/lib/moneyInput';

// New Booking Dialog
export const NewBookingDialog = ({
  open, onOpenChange, newBooking, setNewBooking,
  selectedRoom, guests, rooms, onSubmit, minDate,
  occupancyPricingRules = {},
  canRecordPrepayment = false,
}) => {
  const { t } = useTranslation();
  const roomTypes = rooms ? [...new Set(rooms.map(r => r.room_type).filter(Boolean))] : [];
  const effectiveMinDate = minDate || new Date().toISOString().split('T')[0];
  const activeRoom = selectedRoom || (rooms || []).find(room => room.id === newBooking.room_id);
  const currency = newBooking.currency || activeRoom?.currency || cachedTenantCurrency();
  const occupancyRule = useMemo(
    () => findOccupancyRule(occupancyPricingRules, activeRoom),
    [occupancyPricingRules, activeRoom],
  );
  const nights = Math.max(1, nightsBetween(newBooking.check_in, newBooking.check_out));
  const priceInputMode = newBooking.price_input_mode || 'nightly';
  const occupancyQuote = useMemo(() => (
    occupancyRule?.pricing_type === 'per_person' && priceInputMode !== 'total'
    && Number(newBooking.children || 0) === (newBooking.children_ages || []).length
  )
    ? calculateOccupancyPrice({
        baseNightlyRate: newBooking.base_rate,
        nights,
        adults: Number(newBooking.adults || 1),
        childrenAges: newBooking.children_ages || [],
        rule: occupancyRule,
      })
    : null, [
      occupancyRule,
      priceInputMode,
      nights,
      newBooking.base_rate,
      newBooking.adults,
      newBooking.children_ages,
      newBooking.children,
    ]);

  const recalculateNightlyTotal = useCallback((draft) => {
    if ((draft.price_input_mode || 'nightly') === 'total'
      || (occupancyRule?.pricing_type === 'per_person' && !draft.manual_price_override)) {
      return draft;
    }
    const rate = Number(draft.base_rate);
    const draftNights = Math.max(1, nightsBetween(draft.check_in, draft.check_out));
    return {
      ...draft,
      total_amount: draft.base_rate === '' || !Number.isFinite(rate) ? '' : rate * draftNights,
    };
  }, [occupancyRule]);

  useEffect(() => {
    setNewBooking(prev => {
      if (!occupancyQuote || prev.manual_price_override) {
        if (!prev.apply_occupancy_pricing) return prev;
        return { ...prev, apply_occupancy_pricing: false, pricing_rule_version: null };
      }
      if (
        prev.total_amount === occupancyQuote.totalAmount
        && prev.apply_occupancy_pricing === true
        && prev.pricing_rule_version === occupancyQuote.rule.pricing_version
      ) return prev;
      return {
        ...prev,
        total_amount: occupancyQuote.totalAmount,
        apply_occupancy_pricing: true,
        pricing_rule_version: occupancyQuote.rule.pricing_version,
      };
    });
  }, [occupancyQuote, setNewBooking]);

  // Guest search state
  const [guestSearchQuery, setGuestSearchQuery] = useState('');
  const [guestSearchResults, setGuestSearchResults] = useState([]);
  const [guestSearchLoading, setGuestSearchLoading] = useState(false);
  const [selectedGuest, setSelectedGuest] = useState(null);
  const [showGuestDropdown, setShowGuestDropdown] = useState(false);
  const guestSearchTimerRef = useRef(null);

  // Reset guest search state when dialog opens/closes
  useEffect(() => {
    if (!open) {
      setGuestSearchQuery('');
      setGuestSearchResults([]);
      setSelectedGuest(null);
      setShowGuestDropdown(false);
    }
  }, [open]);

  // Guest search with debounce
  const handleGuestSearch = useCallback((query) => {
    setGuestSearchQuery(query);
    setSelectedGuest(null);
    // Also update newBooking for new guest creation fallback
    setNewBooking(prev => ({ ...prev, guest_id: '', guest_name: query, guest_phone: prev.guest_id ? '' : prev.guest_phone }));

    if (guestSearchTimerRef.current) clearTimeout(guestSearchTimerRef.current);

    if (query.trim().length < 2) {
      setGuestSearchResults([]);
      setShowGuestDropdown(false);
      return;
    }

    setGuestSearchLoading(true);
    guestSearchTimerRef.current = setTimeout(async () => {
      try {
        const res = await axios.get(`/pms/guests/search?q=${encodeURIComponent(query.trim())}&limit=8`);
        setGuestSearchResults(deduplicateGuestSearchResults(res.data));
        setShowGuestDropdown(true);
      } catch {
        setGuestSearchResults([]);
      } finally {
        setGuestSearchLoading(false);
      }
    }, 300);
  }, [setNewBooking]);

  // Select an existing guest from search results
  const handleSelectGuest = useCallback((guest) => {
    setSelectedGuest(guest);
    setGuestSearchQuery(guest.name);
    setShowGuestDropdown(false);
    setGuestSearchResults([]);
    setNewBooking(prev => ({
      ...prev,
      guest_id: guest.id,
      guest_name: guest.name,
      guest_email: guest.email || '',
      guest_phone: guest.phone || '',
      guest_id_number: guest.id_number || '',
    }));
  }, [setNewBooking]);

  // Clear selected guest
  const handleClearGuest = useCallback(() => {
    setSelectedGuest(null);
    setGuestSearchQuery('');
    setGuestSearchResults([]);
    setShowGuestDropdown(false);
    setNewBooking(prev => ({
      ...prev,
      guest_id: '',
      guest_name: '',
      guest_email: '',
      guest_phone: '',
      guest_id_number: '',
    }));
  }, [setNewBooking]);

  return (
  <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
      <DialogHeader>
        <DialogTitle>{t('cm.pages_calendar_CalendarDialogs.hizli_rezervasyon')}</DialogTitle>
      </DialogHeader>
      <form onSubmit={onSubmit} className="space-y-4">
        {selectedRoom ? (
          <div className="bg-blue-50 border border-blue-200 rounded-lg p-3" data-testid="selected-room-info">
            <div className="text-xs text-blue-600 font-medium mb-1">{t('cm.pages_calendar_CalendarDialogs.secilen_oda')}</div>
            <div className="font-bold text-lg text-gray-900">
              {t('cm.pages_calendar_CalendarDialogs.oda')} {selectedRoom.room_number}
              <span className="text-sm font-normal text-gray-500 ml-2">
                {selectedRoom.room_type} - Kat {selectedRoom.floor}
              </span>
            </div>
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-4">
            <div>
              <Label>{t('cm.pages_calendar_CalendarDialogs.oda_tipi')}</Label>
              <select
                className="w-full border rounded-md p-2"
                value={newBooking.room_type || ''}
                onChange={(e) => {
                  setNewBooking((current) => ({...current, room_type: e.target.value, room_id: ''}));
                }}
                data-testid="new-booking-room-type"
              >
                <option value="">{t('cm.pages_calendar_CalendarDialogs.oda_tipi_secin')}</option>
                {roomTypes.map(t => <option key={t} value={t}>{t}</option>)}
              </select>
            </div>
            <div>
              <Label>{t('cm.pages_calendar_CalendarDialogs.oda_e4b47')}</Label>
              <select
                className="w-full border rounded-md p-2"
                value={newBooking.room_id || ''}
                onChange={(e) => {
                  const room = (rooms || []).find(item => item.id === e.target.value);
                  const baseRate = Number(room?.base_price || 0);
                  setNewBooking((current) => ({
                    ...current,
                    room_id: e.target.value,
                    base_rate: baseRate,
                    total_amount: baseRate * Math.max(1, nightsBetween(current.check_in, current.check_out)),
                    manual_price_override: true,
                    apply_occupancy_pricing: false,
                    pricing_rule_version: null,
                  }));
                }}
                data-testid="new-booking-room-select"
              >
                <option value="">{t('cm.pages_calendar_CalendarDialogs.oda_secin')}</option>
                {(rooms || [])
                  .filter(r => !newBooking.room_type || r.room_type === newBooking.room_type)
                  .map(r => (
                    <option key={r.id} value={r.id}>{r.room_number} - {r.room_type} (Kat: {r.floor})</option>
                  ))
                }
              </select>
            </div>
          </div>
        )}

        {/* Guest search field */}
        <div>
          <Label>{t('cm.pages_calendar_CalendarDialogs.misafir')}</Label>
          {selectedGuest ? (
            <div className="mt-1 flex items-center gap-2 bg-blue-50 border border-blue-200 rounded-md p-2.5" data-testid="new-booking-selected-guest">
              <UserCheck className="w-4 h-4 text-blue-600 flex-shrink-0" />
              <div className="flex-1 min-w-0">
                <p className="text-sm font-medium text-blue-900 truncate">{selectedGuest.name}</p>
                <p className="text-xs text-blue-600 truncate">
                  {selectedGuest.email && !selectedGuest.email.includes('placeholder') ? selectedGuest.email : ''}
                  {selectedGuest.phone ? (selectedGuest.email && !selectedGuest.email.includes('placeholder') ? ' | ' : '') + selectedGuest.phone : ''}
                  {selectedGuest.total_stays > 0 && ` | ${selectedGuest.total_stays} konaklama`}
                </p>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-6 w-6 p-0 text-blue-400 hover:text-blue-600 hover:bg-blue-100"
                onClick={handleClearGuest}
                data-testid="new-booking-clear-guest"
              >
                &times;
              </Button>
            </div>
          ) : (
            <div className="relative mt-1">
              <div className="relative">
                <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400" />
                <Input
                  value={guestSearchQuery}
                  onChange={(e) => handleGuestSearch(e.target.value)}
                  onFocus={() => { if (guestSearchResults.length > 0) setShowGuestDropdown(true); }}
                  placeholder={t('cm.pages_calendar_CalendarDialogs.misafir_ara_veya_yeni_isim_gir')}
                  className="pl-9"
                  data-testid="new-booking-guest-search"
                />
                {guestSearchLoading && (
                  <span className="absolute right-2.5 top-1/2 -translate-y-1/2 w-4 h-4 border-2 border-blue-400 border-t-transparent rounded-full animate-spin" />
                )}
              </div>

              {/* Search results dropdown */}
              {showGuestDropdown && guestSearchResults.length > 0 && (
                <div
                  className="absolute z-50 w-full mt-1 bg-white border border-gray-200 rounded-md shadow-lg max-h-48 overflow-y-auto"
                  data-testid="new-booking-guest-dropdown"
                >
                  {guestSearchResults.map((g) => (
                    <button
                      key={g.id}
                      type="button"
                      className="w-full text-left px-3 py-2 hover:bg-blue-50 border-b border-gray-50 last:border-b-0 transition-colors"
                      onClick={() => handleSelectGuest(g)}
                      data-testid={`new-booking-guest-option-${g.id}`}
                    >
                      <div className="flex items-center gap-2">
                        <UserCheck className="w-3.5 h-3.5 text-blue-500 flex-shrink-0" />
                        <div className="min-w-0">
                          <p className="text-sm font-medium text-gray-900 truncate">
                            {g.name}
                            {g.vip_status && <span className="ml-1 text-amber-500 text-xs">VIP</span>}
                          </p>
                          <p className="text-xs text-gray-500 truncate">
                            {g.email && !g.email.includes('placeholder') ? g.email : ''}
                            {g.phone ? (g.email && !g.email.includes('placeholder') ? ' | ' : '') + g.phone : ''}
                            {g.id_number ? ` | Kimlik: ${maskGuestDocument(g.id_number)}` : ''}
                          </p>
                        </div>
                      </div>
                    </button>
                  ))}
                </div>
              )}

              {/* "New guest" hint when typing but no match selected */}
              {guestSearchQuery.trim().length >= 2 && !guestSearchLoading && showGuestDropdown && guestSearchResults.length === 0 && (
                <div className="absolute z-50 w-full mt-1 bg-white border border-gray-200 rounded-md shadow-lg px-3 py-2">
                  <div className="flex items-center gap-2 text-gray-500">
                    <UserPlus className="w-3.5 h-3.5" />
                    <span className="text-sm">"{guestSearchQuery.trim()}" yeni misafir olarak eklenecek</span>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        <WhatsAppConsent open={open} identity={newBooking.guest_id || guestSearchQuery}
          phone={newBooking.guest_phone} value={newBooking.whatsapp_consent}
          onChange={value => setNewBooking(prev => ({ ...prev, whatsapp_consent: value, whatsapp_consent_phone: value ? prev.guest_phone : '' }))} />
        {!selectedGuest && guestSearchQuery.trim().length >= 2 && (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div>
              <Label htmlFor="new-guest-phone" className="text-xs">Telefon</Label>
              <Input
                id="new-guest-phone"
                value={newBooking.guest_phone || ''}
                onChange={e => setNewBooking(prev => ({ ...prev, guest_phone: e.target.value }))}
                placeholder="05xx..."
              />
            </div>
            <div>
              <Label htmlFor="new-guest-id" className="text-xs">T.C. / Pasaport</Label>
              <Input
                id="new-guest-id"
                value={newBooking.guest_id_number || ''}
                onChange={e => setNewBooking(prev => ({ ...prev, guest_id_number: e.target.value }))}
                placeholder="Kimlik numarası"
              />
            </div>
            <div>
              <Label htmlFor="new-guest-email" className="text-xs">E-posta</Label>
              <Input
                id="new-guest-email"
                type="email"
                value={newBooking.guest_email || ''}
                onChange={e => setNewBooking(prev => ({ ...prev, guest_email: e.target.value }))}
                placeholder="ornek@eposta.com"
              />
            </div>
            <p className="sm:col-span-3 text-[11px] text-slate-500">
              Aynı kimlik, telefon veya e-posta mevcutsa yeni kart açılmaz; kayıtlı misafir kullanılır.
            </p>
          </div>
        )}

        <div className="grid grid-cols-2 gap-4">
          <div>
            <Label>{interfaceLabel("interfaceCopy.CheckIn", "Check-in")}</Label>
            <Input
              type="date"
              value={newBooking.check_in}
              min={effectiveMinDate}
              onChange={(e) => {
                const newCi = e.target.value;
                setNewBooking((current) => {
                  const updates = {...current, check_in: newCi};
                  if (newCi && (!current.check_out || current.check_out <= newCi)) {
                    const nextDay = new Date(newCi + 'T00:00:00');
                    nextDay.setDate(nextDay.getDate() + 1);
                    updates.check_out = nextDay.toISOString().split('T')[0];
                  }
                  return recalculateNightlyTotal(updates);
                });
              }}
              required
              data-testid="new-booking-checkin"
            />
          </div>
          <div>
            <Label>{interfaceLabel("interfaceCopy.CheckOut", "Check-out")}</Label>
            <Input
              type="date"
              value={newBooking.check_out}
              min={newBooking.check_in || effectiveMinDate}
              onChange={(e) => setNewBooking((current) => recalculateNightlyTotal({...current, check_out: e.target.value}))}
              required
              data-testid="new-booking-checkout"
            />
          </div>
        </div>
        <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
          <div>
            <Label>Yetişkin</Label>
            <Input
              type="number"
              min="1"
              value={newBooking.adults}
              onChange={(e) => setNewBooking({
                ...newBooking,
                adults: Number(e.target.value),
                guests_count: Number(e.target.value) + newBooking.children
              })}
            />
          </div>
          <div>
            <Label>Çocuk</Label>
            <Input
              type="number"
              min="0"
              value={newBooking.children}
              onChange={(e) => setNewBooking({
                ...newBooking,
                children: Number(e.target.value),
                children_ages: Array.from({ length: Number(e.target.value) }, (_, index) => newBooking.children_ages?.[index] ?? ''),
                guests_count: newBooking.adults + Number(e.target.value)
              })}
            />
          </div>
          <div>
            <Label>Fiyat girişi</Label>
            <select
              className="w-full border rounded-md p-2"
              value={priceInputMode}
              onChange={(e) => {
                const nextMode = e.target.value;
                setNewBooking(prev => {
                  const next = {
                    ...prev,
                    price_input_mode: nextMode,
                    manual_price_override: nextMode !== 'total',
                    apply_occupancy_pricing: false,
                    pricing_rule_version: null,
                  };
                  return nextMode === 'nightly' ? recalculateNightlyTotal(next) : next;
                });
              }}
              data-testid="new-booking-price-input-mode"
            >
              <option value="nightly">Gecelik fiyat</option>
              <option value="total">Konaklama toplamı</option>
            </select>
          </div>
          <div>
            <Label>
              {priceInputMode === 'total'
                ? 'Konaklama toplamı'
                : newBooking.manual_price_override ? 'Gecelik nihai fiyat' : 'Gecelik taban fiyat'}
            </Label>
            <Input
              {...moneyInputProps}
              placeholder="Örn. 150,74"
              value={priceInputMode === 'total' ? newBooking.total_amount : newBooking.base_rate}
              onChange={(e) => {
                const input = e.target.value;
                setNewBooking(prev => {
                  if ((prev.price_input_mode || 'nightly') === 'total') {
                    return {
                      ...prev,
                      total_amount: input,
                      apply_occupancy_pricing: false,
                    };
                  }
                  return recalculateNightlyTotal({
                    ...prev,
                    base_rate: input,
                    manual_price_override: true,
                    apply_occupancy_pricing: false,
                    pricing_rule_version: null,
                  });
                });
              }}
              data-testid="new-booking-price-input"
            />
          </div>
        </div>
        {newBooking.children > 0 && (
          <div className="grid grid-cols-2 gap-3 rounded-md border bg-gray-50 p-3">
            {Array.from({ length: newBooking.children }).map((_, index) => (
              <div key={index}>
                <Label htmlFor={`new-booking-child-age-${index}`}>Çocuk {index + 1} yaşı (giriş tarihinde)</Label>
                <Input
                  id={`new-booking-child-age-${index}`}
                  type="number"
                  min="0"
                  max="17"
                  step="1"
                  required
                  placeholder="Yaşını girin"
                  value={newBooking.children_ages?.[index] ?? ''}
                  onChange={event => {
                    const ages = [...(newBooking.children_ages || [])];
                    ages[index] = event.target.value === '' ? '' : Number(event.target.value);
                    setNewBooking({ ...newBooking, children_ages: ages });
                  }}
                />
              </div>
            ))}
          </div>
        )}
        {occupancyQuote && (
          <div className="rounded-lg border border-blue-200 bg-blue-50 p-3 text-sm text-blue-900" data-testid="occupancy-price-breakdown">
            <div className="flex items-center justify-between gap-3">
              <div className="font-semibold">
                {newBooking.manual_price_override ? 'Kişi bazlı fiyat kuralı' : 'Kişi bazlı fiyat özeti'}
              </div>
              {newBooking.manual_price_override && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-7 border-blue-300 bg-white px-2 text-xs text-blue-800 hover:bg-blue-100"
                  onClick={() => setNewBooking(prev => ({
                    ...prev,
                    manual_price_override: false,
                    apply_occupancy_pricing: true,
                    total_amount: occupancyQuote.totalAmount,
                    pricing_rule_version: occupancyQuote.rule.pricing_version,
                  }))}
                  data-testid="apply-occupancy-price-rule"
                >
                  Kural fiyatını uygula
                </Button>
              )}
            </div>
            <div className="mt-1">
              {occupancyQuote.rule.base_occupancy} yetişkin dahil
              {occupancyQuote.extraAdults > 0 && (
                occupancyQuote.rule.extra_adult_rate_type === 'percentage'
                  ? ` · ${occupancyQuote.extraAdults} ek yetişkin × %${occupancyQuote.rule.extra_adult_rate} (${formatCurrency(occupancyQuote.adultSupplement / occupancyQuote.extraAdults, currency)})`
                  : ` · ${occupancyQuote.extraAdults} ek yetişkin × ${formatCurrency(occupancyQuote.rule.extra_adult_rate, currency)}`
              )}
              {occupancyQuote.childBreakdown?.map((child, index) => (
                <span key={`${child.age}-${index}`}>
                  {` · ${child.age} yaş ${child.rate > 0 ? formatCurrency(child.rate, currency) : 'ücretsiz'}`}
                </span>
              ))}
            </div>
            <div className="mt-1 font-medium">
              {newBooking.manual_price_override
                ? `Elle girilen gecelik ${formatCurrency(newBooking.base_rate, currency)} · Kural önerisi ${formatCurrency(occupancyQuote.nightlyTotal, currency)}`
                : `Gecelik ${formatCurrency(occupancyQuote.nightlyTotal, currency)} · ${occupancyQuote.nights} gece toplam ${formatCurrency(occupancyQuote.totalAmount, currency)}`}
            </div>
            {newBooking.manual_price_override && (
              <div className="mt-1 text-xs text-blue-700">
                Elle girilen fiyat nihai fiyat olarak kaydedilir; kişi zammı ikinci kez eklenmez.
              </div>
            )}
          </div>
        )}
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-3" data-testid="new-booking-complimentary">
          <label className="flex items-center gap-2 text-sm font-semibold text-amber-950">
            <input
              type="checkbox"
              checked={Boolean(newBooking.is_complimentary)}
              onChange={(e) => setNewBooking({
                ...newBooking,
                is_complimentary: e.target.checked,
                complimentary_scope: e.target.checked ? (newBooking.complimentary_scope || 'accommodation_only') : 'accommodation_only',
                complimentary_reason: e.target.checked ? newBooking.complimentary_reason : '',
                prepayment_enabled: e.target.checked ? false : newBooking.prepayment_enabled,
                prepayment_amount: e.target.checked ? '' : newBooking.prepayment_amount,
              })}
              data-testid="new-booking-complimentary-toggle"
            />
            <Gift className="h-4 w-4" />
            Komp rezervasyon
          </label>
          <p className="mt-1 text-xs text-amber-800">Gerçek satış değeri raporlama için korunur; misafire ücret yansıtılmaz.</p>
          {newBooking.is_complimentary && (
            <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <Label>Komp kapsamı</Label>
                <select
                  className="w-full border rounded-md p-2 bg-white"
                  value={newBooking.complimentary_scope || 'accommodation_only'}
                  onChange={(e) => setNewBooking({ ...newBooking, complimentary_scope: e.target.value })}
                  data-testid="new-booking-complimentary-scope"
                >
                  <option value="accommodation_only">Sadece Konaklama</option>
                  <option value="full">Full Comp</option>
                </select>
                <p className="mt-1 text-[11px] text-amber-700">
                  {newBooking.complimentary_scope === 'full'
                    ? 'Konaklama ve sonradan eklenen tüm ekstra hizmetler ikramdır.'
                    : 'Yalnızca oda/konaklama ikramdır; ekstra hizmetler ücretlidir.'}
                </p>
              </div>
              <div>
                <Label>Komp gerekçesi</Label>
                <Input
                  value={newBooking.complimentary_reason || ''}
                  onChange={(e) => setNewBooking({ ...newBooking, complimentary_reason: e.target.value })}
                  placeholder="Örn: Yönetim onayı / misafir memnuniyeti"
                  minLength={3}
                  maxLength={500}
                  required
                  data-testid="new-booking-complimentary-reason"
                />
              </div>
            </div>
          )}
        </div>
        <div className="rounded-lg border border-slate-200 bg-slate-50 p-3" data-testid="new-booking-prepayment">
          <label className="flex items-center gap-2 text-sm font-semibold text-slate-800">
            <input
              type="checkbox"
              checked={Boolean(newBooking.prepayment_enabled)}
              onChange={(e) => setNewBooking({ ...newBooking, prepayment_enabled: e.target.checked })}
              disabled={Boolean(newBooking.is_complimentary) || !canRecordPrepayment}
              data-testid="new-booking-prepayment-toggle"
            />
            Ön ödeme alındı
          </label>
          <p className="mt-1 text-xs text-slate-500">
            {newBooking.is_complimentary
              ? 'Komp rezervasyonda ön ödeme alınmaz.'
              : !canRecordPrepayment
                ? 'Ön ödeme kaydı için “Ödeme al” yetkisi gerekir.'
                : 'Kaydedildiğinde rezervasyonun folyosuna ön ödeme olarak işlenir.'}
          </p>
          {newBooking.prepayment_enabled && (
            <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div>
                <Label>Ön ödeme tutarı</Label>
                <Input
                  {...moneyInputProps}
                  placeholder="Örn. 150,74"
                  value={newBooking.prepayment_amount}
                  onChange={(e) => setNewBooking({ ...newBooking, prepayment_amount: e.target.value })}
                  required
                  data-testid="new-booking-prepayment-amount"
                />
              </div>
              <div>
                <Label>Ödeme yöntemi</Label>
                <select
                  className="w-full border rounded-md p-2"
                  value={newBooking.prepayment_method}
                  onChange={(e) => setNewBooking({ ...newBooking, prepayment_method: e.target.value })}
                  data-testid="new-booking-prepayment-method"
                >
                  <option value="cash">Nakit</option>
                  <option value="card">Kart</option>
                  <option value="bank_transfer">Havale / EFT</option>
                  <option value="online">Online ödeme</option>
                </select>
              </div>
              <div>
                <Label>Referans no (opsiyonel)</Label>
                <Input
                  value={newBooking.prepayment_reference}
                  onChange={(e) => setNewBooking({ ...newBooking, prepayment_reference: e.target.value })}
                  placeholder="Dekont / POS no"
                  data-testid="new-booking-prepayment-reference"
                />
              </div>
            </div>
          )}
        </div>
        <div>
          <Label>{t('cm.pages_calendar_CalendarDialogs.durum')}</Label>
          <select
            className="w-full border rounded-md p-2"
            value={newBooking.status}
            onChange={(e) => setNewBooking((current) => ({...current, status: e.target.value}))}
          >
            <option value="confirmed">{t('cm.pages_calendar_CalendarDialogs.onaylandi')}</option>
            <option value="guaranteed">Garantili</option>
            <option value="checked_in">{t('cm.pages_calendar_CalendarDialogs.giris_yapildi')}</option>
          </select>
        </div>
        <div className="flex space-x-2 pt-4">
          <Button type="submit" className="flex-1" data-testid="new-booking-submit">{t('cm.pages_calendar_CalendarDialogs.rezervasyon_olustur')}</Button>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>{t('cm.pages_calendar_CalendarDialogs.iptal')}</Button>
        </div>
      </form>
    </DialogContent>
  </Dialog>
  );
};

// Inline room-change panel used inside BookingDetailsDialog.
// Loads availability for this booking's date range, lets the user pick
// a new room (same or different type), and — when the type changes —
// asks whether to keep the current price or enter a new one.
const RoomChangePanel = ({ booking, onMoved, onClose }) => {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [available, setAvailable] = useState([]);
  const [selectedRoom, setSelectedRoom] = useState(null);
  const [keepPrice, setKeepPrice] = useState(true);
  const [newPrice, setNewPrice] = useState('');
  const [reason, setReason] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const nights = Math.max(
    1,
    Math.ceil((new Date(booking.check_out) - new Date(booking.check_in)) / (1000 * 60 * 60 * 24)),
  );
  const currentRate = booking.total_amount ? booking.total_amount / nights : 0;

  const loadAvailable = useCallback(async () => {
    setLoading(true);
    try {
      const res = await axios.get(`/bookings/${booking.id}/available-rooms`);
      const data = Array.isArray(res.data)
        ? res.data
        : (res.data?.available_rooms || res.data?.rooms || []);
      data.sort((a, b) => (b.is_same_type ? 1 : 0) - (a.is_same_type ? 1 : 0));
      setAvailable(data);
    } catch (err) {
      console.error('available-rooms error', err);
      setAvailable([]);
    } finally {
      setLoading(false);
    }
  }, [booking.id]);

  const togglePanel = () => {
    const next = !open;
    setOpen(next);
    if (next && available.length === 0 && !loading) loadAvailable();
  };

  const handleSelect = (room) => {
    setSelectedRoom(room);
    if (room.is_same_type) {
      setKeepPrice(true);
      setNewPrice('');
    } else {
      setKeepPrice(true);
      setNewPrice(String(((room.price_per_night || 0) * nights).toFixed(2)));
    }
  };

  const handleConfirm = async () => {
    if (!selectedRoom) return;
    if (!reason.trim()) { alertDialog({ message: 'Lütfen oda değişim nedenini seçin' }); return; }
    const sameType = selectedRoom.is_same_type;
    const useNewPrice = !sameType && !keepPrice;
    const payload = {
      room_id: selectedRoom.id,
      room_type: selectedRoom.room_type,
      room_change_reason: reason,
    };
    if (useNewPrice) {
      const amount = parseMoneyInput(newPrice);
      if (Number.isNaN(amount) || amount < 0) { alertDialog({ message: 'Geçerli bir fiyat girin' }); return; }
      payload.total_amount = amount;
    }
    setSubmitting(true);
    try {
      const idemKey = globalThis.crypto?.randomUUID?.() || `room-change-${Date.now()}`;
      await axios.put(`/pms/bookings/${booking.id}`, payload, {
        headers: { 'Idempotency-Key': idemKey },
      });
      await axios.post('/pms/room-move-history', {
        booking_id: booking.id,
        old_room: booking.room_number || booking.room_id,
        new_room: selectedRoom.room_number,
        to_room_id: selectedRoom.id,
        reason,
        timestamp: new Date().toISOString(),
      }).catch((e) => {
        console.warn('[CalendarDialogs] room-move-history log failed (non-critical):', e?.response?.status ?? e?.message);
      });
      if (onMoved) onMoved();
      if (onClose) onClose();
    } catch (err) {
      console.error('room change error', err);
      alertDialog({ message: err.response?.data?.detail || 'Oda değiştirilemedi' });
    } finally {
      setSubmitting(false);
    }
  };

  const sameType = available.filter((r) => r.is_same_type);
  const otherType = available.filter((r) => !r.is_same_type);

  return (
    <div className="border rounded-lg bg-amber-50 border-amber-200">
      <button
        type="button"
        onClick={togglePanel}
        className="w-full text-left px-3 py-2 text-sm font-semibold text-amber-900 flex items-center justify-between"
        data-testid="toggle-room-change"
      >
        <span>{t('cm.pages_calendar_CalendarDialogs.oda_degistir_move_room')}</span>
        <span className="text-xs">{open ? '▲' : '▼'}</span>
      </button>
      {open && (
        <div className="px-3 pb-3 space-y-3">
          {loading && <div className="text-sm text-gray-600">{t('cm.pages_calendar_CalendarDialogs.musait_odalar_yukleniyor')}</div>}
          {!loading && available.length === 0 && (
            <div className="text-sm text-gray-600">{t('cm.pages_calendar_CalendarDialogs.bu_tarih_araligi_icin_musait_oda_bulunam')}</div>
          )}
          {!loading && sameType.length > 0 && (
            <div>
              <div className="text-xs font-semibold text-gray-700 mb-1">{t('cm.pages_calendar_CalendarDialogs.ayni_oda_tipi')}</div>
              <div className="space-y-1 max-h-40 overflow-y-auto">
                {sameType.map((r) => (
                  <button
                    type="button"
                    key={r.id}
                    onClick={() => handleSelect(r)}
                    className={`w-full text-left px-2 py-1.5 text-sm rounded border ${
                      selectedRoom?.id === r.id ? 'bg-blue-100 border-blue-400' : 'bg-white border-gray-200 hover:bg-gray-50'
                    }`}
                    data-testid={`pick-room-${r.room_number}`}
                  >
                    <span className="font-semibold">{t('cm.pages_calendar_CalendarDialogs.oda_e4b47')} {r.room_number}</span>
                    <span className="text-gray-500 ml-2">{r.room_type} · Kat {r.floor}</span>
                    <span className="text-gray-500 ml-2">${r.price_per_night}/gece</span>
                  </button>
                ))}
              </div>
            </div>
          )}
          {!loading && otherType.length > 0 && (
            <div>
              <div className="text-xs font-semibold text-gray-700 mb-1">{t('cm.pages_calendar_CalendarDialogs.farkli_oda_tipi')}</div>
              <div className="space-y-1 max-h-40 overflow-y-auto">
                {otherType.map((r) => (
                  <button
                    type="button"
                    key={r.id}
                    onClick={() => handleSelect(r)}
                    className={`w-full text-left px-2 py-1.5 text-sm rounded border ${
                      selectedRoom?.id === r.id ? 'bg-blue-100 border-blue-400' : 'bg-white border-gray-200 hover:bg-gray-50'
                    }`}
                    data-testid={`pick-room-${r.room_number}`}
                  >
                    <span className="font-semibold">{t('cm.pages_calendar_CalendarDialogs.oda_e4b47')} {r.room_number}</span>
                    <span className="text-gray-500 ml-2">{r.room_type} · Kat {r.floor}</span>
                    <span className="text-gray-500 ml-2">${r.price_per_night}/gece</span>
                    {r.is_upgrade && <Badge className="ml-2 bg-indigo-100 text-indigo-800">Upgrade</Badge>}
                  </button>
                ))}
              </div>
            </div>
          )}

          {selectedRoom && !selectedRoom.is_same_type && (
            <div className="bg-white border rounded p-2 space-y-2">
              <div className="text-xs font-semibold text-gray-700">{t('cm.pages_calendar_CalendarDialogs.fiyat_degisikligi')}</div>
              <label className="flex items-center text-sm gap-2">
                <input type="radio" checked={keepPrice} onChange={() => setKeepPrice(true)} />
                {t('cm.pages_calendar_CalendarDialogs.mevcut_fiyati_koru')}{currentRate.toFixed(2)}/gece · ${booking.total_amount})
              </label>
              <label className="flex items-center text-sm gap-2">
                <input type="radio" checked={!keepPrice} onChange={() => setKeepPrice(false)} />
                {t('cm.pages_calendar_CalendarDialogs.yeni_toplam_fiyat_gir')}
              </label>
              {!keepPrice && (
                <Input
                  type="number"
                  min="0"
                  step="0.01"
                  value={newPrice}
                  onChange={(e) => setNewPrice(e.target.value)}
                  placeholder={t('cm.pages_calendar_CalendarDialogs.toplam_tutar_e5b33')}
                  data-testid="room-change-price"
                />
              )}
            </div>
          )}

          {selectedRoom && (
            <div>
              <Label className="text-xs">{t('cm.pages_calendar_CalendarDialogs.degisim_nedeni')}</Label>
              <select
                className="w-full border rounded-md p-1.5 text-sm"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                data-testid="room-change-reason"
              >
                <option value="">{t('cm.pages_calendar_CalendarDialogs.secin')}</option>
                <option value="Guest Request">{t('cm.pages_calendar_CalendarDialogs.misafir_talebi')}</option>
                <option value="Room Maintenance">{t('cm.pages_calendar_CalendarDialogs.oda_bakimi')}</option>
                <option value="Upgrade">Upgrade</option>
                <option value="Downgrade">Downgrade</option>
                <option value="Overbooking">{t('cm.pages_calendar_CalendarDialogs.overbooking_cozumu')}</option>
                <option value="VIP Guest">{t('cm.pages_calendar_CalendarDialogs.vip_misafir')}</option>
                <option value="Room Issue">{t('cm.pages_calendar_CalendarDialogs.oda_sorunu')}</option>
                <option value="Operational">Operasyonel</option>
              </select>
            </div>
          )}

          {selectedRoom && (
            <Button
              onClick={handleConfirm}
              disabled={submitting || !reason}
              className="w-full"
              data-testid="confirm-room-change"
            >
              {submitting ? 'Kaydediliyor...' : `Oda ${selectedRoom.room_number}'a Taşı`}
            </Button>
          )}
        </div>
      )}
    </div>
  );
};

// Booking Details Dialog
export const BookingDetailsDialog = ({
  open, onOpenChange, selectedBooking, rooms, onEdit, onMoved,
}) => {
  const { t } = useTranslation();
  return (
  <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent className="max-w-3xl max-h-[90vh] overflow-y-auto">
      <DialogHeader>
        <DialogTitle>{interfaceLabel("booking.bookingDetails", "Booking Details")}</DialogTitle>
      </DialogHeader>
      {selectedBooking && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-4">
            <div>
              <div className="text-sm text-gray-600">{interfaceLabel("pms.guestName", "Guest Name")}</div>
              <div className="text-lg font-semibold">{selectedBooking.guest_name}</div>
            </div>
            <div>
              <div className="text-sm text-gray-600">{interfaceLabel("common.status", "Status")}</div>
              <div className="flex items-center space-x-2">
                <Badge className={getSegmentColor(selectedBooking.market_segment)}>
                  {selectedBooking.market_segment || 'Standard'}
                </Badge>
                <Badge className={getStatusColor(selectedBooking.status)}>
                  {getStatusLabel(selectedBooking.status)}
                </Badge>
              </div>
            </div>
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div>
              <div className="text-sm text-gray-600">{interfaceLabel("interfaceCopy.CheckIn", "Check-in")}</div>
              <div className="font-semibold">{selectedBooking.check_in}</div>
            </div>
            <div>
              <div className="text-sm text-gray-600">{interfaceLabel("interfaceCopy.CheckOut", "Check-out")}</div>
              <div className="font-semibold">{selectedBooking.check_out}</div>
            </div>
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div>
              <div className="text-sm text-gray-600">{interfaceLabel("experience.room", "Room")}</div>
              <div className="font-semibold">
                {rooms.find(r => r.id === selectedBooking.room_id)?.room_number}
              </div>
            </div>
            <div>
              <div className="text-sm text-gray-600">{interfaceLabel("pms.totalAmount", "Total Amount")}</div>
              <div className="font-semibold">{formatCurrency(selectedBooking.total_amount, selectedBooking.currency || cachedTenantCurrency())}</div>
            </div>
          </div>
          <div className="bg-blue-50 border border-blue-200 rounded-lg p-3">
            <div className="text-sm font-semibold text-blue-900 mb-2">Fiyat ayrıntıları</div>
            <div className="grid grid-cols-3 gap-4 text-sm">
              <div>
                <div className="text-gray-600">Gecelik ortalama</div>
                <div className="font-bold text-lg">
                  {formatCurrency(
                    Number(selectedBooking.total_amount || 0) / Math.max(1, nightsBetween(String(selectedBooking.check_in).slice(0, 10), String(selectedBooking.check_out).slice(0, 10))),
                    selectedBooking.currency || cachedTenantCurrency(),
                  )}
                </div>
              </div>
              {selectedBooking.rate_type && (
                <div>
                  <div className="text-gray-600">Fiyat kodu</div>
                  <div className="font-semibold text-blue-600 uppercase">{selectedBooking.rate_type}</div>
                </div>
              )}
              {selectedBooking.market_segment && (
                <div>
                  <div className="text-gray-600">Segment</div>
                  <div className="font-semibold text-blue-600 capitalize">{selectedBooking.market_segment}</div>
                </div>
              )}
            </div>
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div>
              <div className="text-sm text-gray-600">{interfaceLabel("experience.booking.adults", "Adults")}</div>
              <div className="font-semibold">{selectedBooking.adults}</div>
            </div>
            <div>
              <div className="text-sm text-gray-600">{interfaceLabel("experience.booking.children", "Children")}</div>
              <div className="font-semibold">{selectedBooking.children}</div>
            </div>
          </div>
          {selectedBooking.company_name && (
            <div>
              <div className="text-sm text-gray-600">{interfaceLabel("landing.footer.companyHeading", "Company")}</div>
              <div className="font-semibold">{selectedBooking.company_name}</div>
            </div>
          )}
          <div className="border-t pt-4">
            <div className="text-sm font-semibold text-gray-700 mb-3 flex items-center">
              <Clock className="w-4 h-4 mr-2" />
              Oda değişikliği geçmişi
            </div>
            {selectedBooking.room_moves && selectedBooking.room_moves.length > 0 ? (
              <div className="space-y-2">
                {selectedBooking.room_moves.map((move, idx) => (
                  <div key={idx} className="bg-gray-50 border border-gray-200 rounded p-3 text-sm">
                    <div className="flex items-center justify-between">
                      <div>
                        <span className="font-semibold">{interfaceLabel("experience.room", "Room")} {move.old_room}</span>
                        <span className="mx-2 text-gray-400">-&gt;</span>
                        <span className="font-semibold">{interfaceLabel("experience.room", "Room")} {move.new_room}</span>
                      </div>
                      <div className="text-xs text-gray-500">
                        {formatHotelEventTimestamp(move.timestamp, { seconds: false })}
                      </div>
                    </div>
                    <div className="mt-1 text-xs text-gray-600"><strong>{interfaceLabel("mobileApprovals.fields.reason", "Reason:")}</strong> {move.reason}</div>
                    <div className="mt-1 text-xs text-gray-500">Değiştiren: {move.moved_by}</div>
                  </div>
                ))}
              </div>
            ) : (
              <div className="text-sm text-gray-500 italic">Oda değişikliği yapılmamış</div>
            )}
          </div>
          <RoomChangePanel
            booking={selectedBooking}
            onMoved={onMoved}
            onClose={() => onOpenChange(false)}
          />
          <div className="flex space-x-2 pt-4 border-t">
            <Button variant="outline" onClick={() => onOpenChange(false)}>Kapat</Button>
            <Button
              variant="outline"
              onClick={() => {
                onOpenChange(false);
                if (onEdit) onEdit(selectedBooking);
              }}
            >
              {t('cm.pages_calendar_CalendarDialogs.duzenle')}
            </Button>
          </div>
        </div>
      )}
    </DialogContent>
  </Dialog>
  );
};

// Confirm the exact dates and room before committing a drag operation.
const MOVE_REASON_CODES = ['', 'Guest Request', 'Room Maintenance', 'Upgrade', 'Downgrade', 'Overbooking', 'VIP Guest', 'Room Issue', 'Operational', 'Other'];
export const MoveReasonDialog = ({
  open, onOpenChange, moveData, moveReason, setMoveReason, onConfirmMove,
}) => (
  <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Rezervasyon taşımayı onayla</DialogTitle>
      </DialogHeader>
      {moveData && (
        <div className="space-y-4">
          <div className="bg-blue-50 border border-blue-200 rounded-lg p-4">
            <div className="text-sm text-blue-900 space-y-2">
              <div className="font-semibold">{moveData.booking.guest_name}</div>
              <div className="grid grid-cols-[auto_1fr_1fr] gap-x-4 gap-y-2" data-testid="booking-move-summary">
                <span>Oda</span><span>Önce: <strong>{moveData.oldRoom}</strong></span><span>Sonra: <strong>{moveData.newRoom}</strong></span>
                <span>Giriş</span><span>Önce: <strong>{String(moveData.oldCheckIn).slice(0, 10)}</strong></span><span>Sonra: <strong>{moveData.newCheckIn}</strong></span>
                <span>Çıkış</span><span>Önce: <strong>{String(moveData.oldCheckOut).slice(0, 10)}</strong></span><span>Sonra: <strong>{moveData.newCheckOut}</strong></span>
              </div>
            </div>
          </div>
          {moveData.requiresReason && <div>
            <Label>Oda değişikliği nedeni *</Label>
            <select
              aria-label="Oda değişikliği nedeni"
              className="w-full border rounded-md p-2 mb-2"
              value={MOVE_REASON_CODES.includes(moveReason) ? moveReason : 'Other'}
              onChange={(e) => setMoveReason(e.target.value)}
            >
              <option value="">Neden seçin...</option>
              <option value="Guest Request">Misafir talebi</option>
              <option value="Room Maintenance">Oda bakımı</option>
              <option value="Upgrade">Üst kategoriye geçiş</option>
              <option value="Downgrade">Alt kategoriye geçiş</option>
              <option value="Overbooking">Fazla rezervasyon</option>
              <option value="VIP Guest">VIP misafir</option>
              <option value="Room Issue">Oda sorunu / şikâyet</option>
              <option value="Operational">Operasyonel neden</option>
              <option value="Other">Diğer</option>
            </select>
            {(moveReason === 'Other' || (moveReason && !MOVE_REASON_CODES.includes(moveReason))) && (
              <Input
                aria-label="Diğer oda değişikliği nedeni"
                placeholder="Nedeni belirtin..."
                value={moveReason === 'Other' ? '' : moveReason}
                onChange={(e) => setMoveReason(e.target.value || 'Other')}
              />
            )}
          </div>}
          <p className="text-xs text-gray-600">Onayladığınız değişiklik rezervasyon geçmişine kaydedilir.</p>
          <div className="flex space-x-2">
            <Button onClick={onConfirmMove} className="flex-1">Taşımayı Onayla</Button>
            <Button variant="outline" onClick={() => {
              onOpenChange(false);
              setMoveReason('');
            }}>Vazgeç</Button>
          </div>
        </div>
      )}
    </DialogContent>
  </Dialog>
);

// Find Room Dialog
export const FindRoomDialog = ({
  open, onOpenChange, findRoomCriteria, setFindRoomCriteria,
  availableRooms, rooms, onFindRoom, onSelectRoom,
}) => {
  const { t } = useTranslation();
  const roomTypes = rooms ? [...new Set(rooms.map(r => r.room_type).filter(Boolean))] : [];

  return (
  <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent className="max-w-3xl max-h-[90vh] overflow-y-auto">
      <DialogHeader>
        <DialogTitle>{t('cm.pages_calendar_CalendarDialogs.musaitlik_kontrolu')}</DialogTitle>
      </DialogHeader>
      <div className="space-y-4">
        <div className="grid grid-cols-4 gap-4">
          <div>
            <Label>{interfaceLabel("interfaceCopy.CheckIn", "Check-in")}</Label>
            <Input
              type="date"
              value={findRoomCriteria.check_in}
              min={new Date().toISOString().split('T')[0]}
              onChange={(e) => {
                const newCi = e.target.value;
                const updates = { ...findRoomCriteria, check_in: newCi };
                if (newCi && (!findRoomCriteria.check_out || findRoomCriteria.check_out <= newCi)) {
                  const nextDay = new Date(newCi + 'T00:00:00');
                  nextDay.setDate(nextDay.getDate() + 1);
                  updates.check_out = nextDay.toISOString().split('T')[0];
                }
                setFindRoomCriteria(updates);
              }}
              data-testid="find-room-checkin"
            />
          </div>
          <div>
            <Label>{interfaceLabel("interfaceCopy.CheckOut", "Check-out")}</Label>
            <Input
              type="date"
              value={findRoomCriteria.check_out}
              min={findRoomCriteria.check_in || new Date().toISOString().split('T')[0]}
              onChange={(e) => setFindRoomCriteria({...findRoomCriteria, check_out: e.target.value})}
              data-testid="find-room-checkout"
            />
          </div>
          <div>
            <Label>{t('cm.pages_calendar_CalendarDialogs.oda_tipi_adb74')}</Label>
            <select
              className="w-full border rounded-md p-2"
              value={findRoomCriteria.room_type}
              onChange={(e) => setFindRoomCriteria({...findRoomCriteria, room_type: e.target.value})}
              data-testid="find-room-type"
            >
              <option value="all">{t('cm.pages_calendar_CalendarDialogs.tum_tipler')}</option>
              {roomTypes.map(t => <option key={t} value={t}>{t}</option>)}
            </select>
          </div>
          <div>
            <Label>{t('cm.pages_calendar_CalendarDialogs.misafir_sayisi')}</Label>
            <Input
              type="number"
              min="1"
              value={findRoomCriteria.guests_count}
              onChange={(e) => setFindRoomCriteria({...findRoomCriteria, guests_count: Number(e.target.value)})}
            />
          </div>
        </div>
        <Button onClick={onFindRoom} className="w-full" data-testid="find-room-search-btn">
          <Search className="w-4 h-4 mr-2" />
          {t('cm.pages_calendar_CalendarDialogs.musait_odalari_ara')}
        </Button>
        {availableRooms.length > 0 && (
          <div className="border rounded-lg p-4 max-h-96 overflow-y-auto">
            <h3 className="font-semibold mb-3 flex items-center">
              <CheckCircle className="w-5 h-5 text-green-600 mr-2" />
              {availableRooms.length} {t('cm.pages_calendar_CalendarDialogs.musait_oda')}
            </h3>
            <div className="space-y-2">
              {availableRooms.map(room => (
                <div key={room.id} className="flex items-center justify-between p-3 bg-green-50 border border-green-200 rounded">
                  <div>
                    <div className="font-semibold">{t('cm.pages_calendar_CalendarDialogs.oda_e4b47')} {room.room_number}</div>
                    <div className="text-sm text-gray-600 capitalize">
                      {room.room_type} - Kat {room.floor} - Kapasite: {room.capacity}
                    </div>
                    <div className="text-sm font-semibold text-green-600">{formatCurrency(room.base_price || 0, room.currency || cachedTenantCurrency())}/gece</div>
                  </div>
                  <Button size="sm" onClick={() => onSelectRoom(room)}>Rezerve Et</Button>
                </div>
              ))}
            </div>
          </div>
        )}
        {findRoomCriteria.check_in && findRoomCriteria.check_out && availableRooms.length === 0 && (
          <div className="text-center py-8 text-red-600">
            <AlertCircle className="w-12 h-12 mx-auto mb-3" />
            <p className="font-semibold">{t('cm.pages_calendar_CalendarDialogs.secilen_tarihler_icin_musait_oda_bulunam')}</p>
            <p className="text-sm">Farklı tarih veya oda tipi deneyin</p>
          </div>
        )}
      </div>
    </DialogContent>
  </Dialog>
  );
};
