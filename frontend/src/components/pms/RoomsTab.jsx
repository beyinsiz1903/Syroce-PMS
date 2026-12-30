import { interfaceLabel } from '@/utils/interfaceLabel';
import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import React, { useState, useMemo, useCallback, useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import WhatsAppConsent from './WhatsAppConsent';
import { toast } from 'sonner';
import { Card, CardContent } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '@/components/ui/dialog';
import { Checkbox } from '@/components/ui/checkbox';
import { BedDouble, User, LogIn, LogOut, CreditCard, AlertTriangle, SprayCan, ExternalLink, Banknote, Building2, Wallet, Plus, CalendarPlus, Search, UserCheck, UserPlus, Calendar, Clock, AlertOctagon, UserCircle2, Wrench } from 'lucide-react';
import BookingConflictDialog from '@/components/pms/BookingConflictDialog';
import RoomBlockDialog from '@/components/pms/RoomBlockDialog';
import { parseBookingConflict } from '@/lib/bookingConflict';
import { classifyGuestPayment } from '@/utils/paymentClassification';
import { deduplicateGuestSearchResults, maskGuestDocument } from '@/pages/calendar/guestIdentity';
import { getRoomBlockForDate, normalizeRoomBlocksResponse } from '@/pages/calendar/calendarHelpers';
import { bookingFinancials } from '@/lib/bookingFinancials';
import { formatCurrency } from '@/lib/currency';
import { moneyInputProps, parseMoneyInput } from '@/lib/moneyInput';
import { roomPriceTotal } from '@/lib/bookingAutoPrice';
import { matchLocalGuests } from '@/lib/guestSearch';
import { nightsBetween } from '@/utils/occupancyPricing';

export const formatCleaningDuration = (minutes) => {
  const roundedMinutes = Math.round(Number(minutes));
  if (!Number.isFinite(roundedMinutes) || roundedMinutes < 0) return null;

  if (roundedMinutes >= 24 * 60) {
    return `${Math.floor(roundedMinutes / (24 * 60))} gün`;
  }

  if (roundedMinutes >= 60) {
    const hours = Math.floor(roundedMinutes / 60);
    const remainder = roundedMinutes % 60;
    return remainder ? `${hours} sa ${remainder} dk` : `${hours} sa`;
  }

  return `${roundedMinutes} dk`;
};

const ROOM_ATTRIBUTE_LABELS = {
  standard: 'Standart', deluxe: 'Delüks', suite: 'Süit', family: 'Aile odası',
  city: 'Şehir', garden: 'Bahçe', sea: 'Deniz', pool: 'Havuz', mountain: 'Dağ',
  twin: 'İki tek kişilik', queen: 'Queen yatak', king: 'King yatak', double: 'Çift kişilik',
  single: 'Tek kişilik', sofa: 'Çekyat',
};

export const formatRoomAttribute = value => {
  if (!value) return '';
  const normalized = String(value).trim().toLowerCase().replace(/[\s-]+/g, '_');
  return ROOM_ATTRIBUTE_LABELS[normalized] || String(value);
};

// Only explicitly identified folio data may be labelled as posted folio debt.
// Legacy booking-only estimates retain their separate reservation scope.
export const roomBalanceScope = booking => booking?.folio_balance != null
  && ['number', 'string'].includes(typeof booking.folio_balance)
  && String(booking.folio_balance).trim() !== '' && Number.isFinite(Number(booking.folio_balance))
  ? 'folio' : 'reservation';
const roomBalanceLabel = guest => guest.balance_scope === 'folio' ? 'Folyo borcu' : 'Rezervasyon bakiyesi';
const roomBalanceExplanation = guest => guest.balance_scope === 'folio'
  ? 'Yalnız folyoya işlenmiş borç. Henüz işlenmemiş oda bedeli dahil toplam kalan ödeme için rezervasyon detayını açın.'
  : 'Rezervasyon listesindeki hesaplanan bakiye. Güncel toplam kalan ödeme için rezervasyon detayını açın.';

const RoomsTab = ({
  rooms,
  bookings = [],
  guests = [],
  businessDate,
  handleCheckIn,
  handleCheckOut,
  onPayment,
  onGuestClick,
  onBookingDoubleClick,
  onDataRefresh,
  onAddRoom,
  onBulkAddRooms,
}) => {
  const { t } = useTranslation();
  const [typeFilter, setTypeFilter] = useState('all');
  const [sortMode, setSortMode] = useState('number');
  const [viewFilter, setViewFilter] = useState('all');
  const [amenityFilter, setAmenityFilter] = useState('all');

  // Checkout confirmation dialog state
  const [checkoutDialog, setCheckoutDialog] = useState(false);
  const [checkoutBooking, setCheckoutBooking] = useState(null);

  // Dirty room check-in dialog state
  const [dirtyRoomDialog, setDirtyRoomDialog] = useState(false);
  const [dirtyRoomInfo, setDirtyRoomInfo] = useState(null);

  // Quick payment dialog state
  const [paymentDialog, setPaymentDialog] = useState(false);
  const [paymentTarget, setPaymentTarget] = useState(null);

  // Booking conflict (structured 409) dialog state
  const [bookingConflict, setBookingConflict] = useState(null);

  // ── Canlı HK senkronizasyonu ──
  // Mobil HK uygulaması "Temizliğe Başla" / "Tamamla" çağırdığında oda
  // belgesi anında güncellenir; bu polling ile maks 30sn içinde kart
  // üzerinde de görünür (refresh butonuna gerek kalmaz). Tab gizliyken
  // uyutulur (visibilitychange).
  const refreshRef = useRef(onDataRefresh);
  const refreshPendingRef = useRef(false);
  const hasActiveCleaning = (rooms || []).some(r => r.status === 'dirty' || r.status === 'cleaning');
  const canRefresh = typeof onDataRefresh === 'function';
  useEffect(() => { refreshRef.current = onDataRefresh; }, [onDataRefresh]);
  useEffect(() => {
    if (!canRefresh || !hasActiveCleaning) return;
    const id = setInterval(async () => {
      if (document.visibilityState !== 'visible' || refreshPendingRef.current) return;
      refreshPendingRef.current = true;
      try {
        await refreshRef.current();
      } catch {
        // The parent reports refresh errors inline; retry on the next tick.
      } finally { refreshPendingRef.current = false; }
    }, 30000);
    return () => clearInterval(id);
  }, [canRefresh, hasActiveCleaning]);
  const [paymentAmount, setPaymentAmount] = useState('');
  const [paymentMethod, setPaymentMethod] = useState('cash');
  const [paymentLoading, setPaymentLoading] = useState(false);

  // Currency Converter state
  const [useCurrencyConverter, setUseCurrencyConverter] = useState(false);
  const [foreignCurrency, setForeignCurrency] = useState('TL');
  const [foreignAmount, setForeignAmount] = useState('');
  const [exchangeRate, setExchangeRate] = useState('');
  const [tcmbRates, setTcmbRates] = useState({});

  // Quick reservation dialog state
  const [quickResDialog, setQuickResDialog] = useState(false);
  const [quickResRoom, setQuickResRoom] = useState(null);
  const [quickResForm, setQuickResForm] = useState({
    guest_name: '', guest_email: '', guest_phone: '', guest_id_number: '',
    check_in: '', check_out: '', total_amount: '',
  });
  const [quickResLoading, setQuickResLoading] = useState(false);
  const [markingCleanRoomId, setMarkingCleanRoomId] = useState(null);
  const [roomBlockDialog, setRoomBlockDialog] = useState(false);
  const [roomToBlock, setRoomToBlock] = useState(null);
  const [roomBlocks, setRoomBlocks] = useState([]);
  const [roomContextMenu, setRoomContextMenu] = useState(null);

  // Guest search state
  const [guestSearchQuery, setGuestSearchQuery] = useState('');
  const [guestSearchResults, setGuestSearchResults] = useState([]);
  const [guestSearchLoading, setGuestSearchLoading] = useState(false);
  const [selectedGuest, setSelectedGuest] = useState(null);
  const [showGuestDropdown, setShowGuestDropdown] = useState(false);
  const guestSearchTimerRef = React.useRef(null);

  const calendarToday = useMemo(() => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().split('T')[0], []);
  const today = businessDate || calendarToday;
  const tomorrow = useMemo(() => {
    const d = new Date(`${today}T12:00:00Z`);
    d.setUTCDate(d.getUTCDate() + 1);
    return d.toISOString().split('T')[0];
  }, [today]);

  const loadRoomBlocks = useCallback(async () => {
    try {
      const response = await axios.get('/pms/room-blocks?status=active');
      setRoomBlocks(normalizeRoomBlocksResponse(response.data));
    } catch {
      // A temporary block-read failure must not make an operational room card
      // look blocked indefinitely; the next refresh retries the request.
      setRoomBlocks([]);
    }
  }, []);

  useEffect(() => {
    loadRoomBlocks();
  }, [loadRoomBlocks]);

  // Odalar ekranındaki kartlar da takvimdeki gibi operasyonel hızlı işlemler
  // sunar. Scroll veya sayfa tıklaması menüyü güvenle kapatır.
  useEffect(() => {
    const close = () => setRoomContextMenu(null);
    window.addEventListener('click', close);
    window.addEventListener('scroll', close, true);
    return () => {
      window.removeEventListener('click', close);
      window.removeEventListener('scroll', close, true);
    };
  }, []);

  const handleRoomBlockChanged = useCallback(async () => {
    await Promise.all([
      loadRoomBlocks(),
      Promise.resolve(onDataRefresh?.()),
    ]);
  }, [loadRoomBlocks, onDataRefresh]);

  // Build a map of room_number -> current guest info from active bookings
  const roomGuestMap = useMemo(() => {
    const map = {};
    const activeStatuses = ['confirmed', 'checked_in', 'guaranteed'];
    for (const b of bookings) {
      if (!activeStatuses.includes(b.status)) continue;
      if (!b.room_number) continue;
      const ci = (b.check_in || '').slice(0, 10);
      const co = (b.check_out || '').slice(0, 10);
      if (ci <= today && co > today) {
        const financials = bookingFinancials(b);
        // Determine guest category
        let category = 'pending_checkin'; // confirmed/guaranteed but not checked in
        if (b.status === 'checked_in') {
          category = co === tomorrow ? 'departing_tomorrow' : 'in_house';
        }
        map[String(b.room_number)] = {
          booking_id: b.id,
          guest_id: b.guest_id,
          guest_name: b.guest_name || 'Misafir',
          check_in: ci,
          check_out: co,
          status: b.status,
          total_amount: financials.total,
          paid_amount: financials.paid,
          balance: financials.balance,
          balance_scope: roomBalanceScope(b),
          currency: financials.currency,
          isCheckInToday: ci === today,
          isCheckOutToday: co === today,
          category,
        };
      }
      // Also handle check-out today for checked_in guests whose co == today
      if (b.status === 'checked_in' && co === today && !map[String(b.room_number)]) {
        const financials = bookingFinancials(b);
        map[String(b.room_number)] = {
          booking_id: b.id,
          guest_id: b.guest_id,
          guest_name: b.guest_name || 'Misafir',
          check_in: ci,
          check_out: co,
          status: b.status,
          total_amount: financials.total,
          paid_amount: financials.paid,
          balance: financials.balance,
          balance_scope: roomBalanceScope(b),
          currency: financials.currency,
          isCheckInToday: ci === today,
          isCheckOutToday: true,
          category: 'departing_today',
        };
      }
    }
    return map;
  }, [bookings, today, tomorrow]);

  const filteredRooms = useMemo(() => {
    let result = rooms.filter(r => {
      if (typeFilter !== 'all' && r.room_type !== typeFilter) return false;
      if (viewFilter !== 'all' && r.view !== viewFilter) return false;
      if (amenityFilter !== 'all' && !(r.amenities || []).includes(amenityFilter)) return false;
      return true;
    });
    result.sort((a, b) => {
      if (sortMode === 'type') {
        const typeCmp = (a.room_type || '').localeCompare(b.room_type || '');
        if (typeCmp !== 0) return typeCmp;
      }
      const numA = parseInt(a.room_number, 10);
      const numB = parseInt(b.room_number, 10);
      if (!isNaN(numA) && !isNaN(numB)) {
        if (numA !== numB) return numA - numB;
      }
      return String(a.room_number).localeCompare(String(b.room_number));
    });
    return result;
  }, [rooms, typeFilter, viewFilter, amenityFilter, sortMode]);

  const allTypes = [...new Set(rooms.map(r => r.room_type).filter(Boolean))];
  const allViews = [...new Set(rooms.map(r => r.view).filter(Boolean))];
  const allAmenities = [...new Set(rooms.flatMap(r => r.amenities || []))];

  // Kart kategori stilleri — palet: emerald (içeride) / rose (bugün çıkış) /
  // amber (yarın çıkış) / sky (giriş bekleniyor). Mor ve turuncu kaldırıldı.
  const categoryStyles = {
    in_house: 'border-l-4 border-l-emerald-500 bg-emerald-50/40',
    departing_today: 'border-l-4 border-l-rose-500 bg-rose-50/40',
    departing_tomorrow: 'border-l-4 border-l-amber-500 bg-amber-50/40',
    pending_checkin: 'border-l-4 border-l-sky-500 bg-sky-50/40',
  };

  const categoryLabels = {
    in_house: { text: 'İçeride', cls: 'bg-emerald-100 text-emerald-700 border-emerald-200' },
    departing_today: { text: 'Bugün Çıkış', cls: 'bg-rose-100 text-rose-700 border-rose-200' },
    departing_tomorrow: { text: 'Yarın Çıkış', cls: 'bg-amber-100 text-amber-700 border-amber-200' },
    pending_checkin: { text: 'Giriş Bekleniyor', cls: 'bg-sky-100 text-sky-700 border-sky-200' },
  };

  const guestSectionStyles = {
    in_house: 'bg-emerald-50 border-emerald-200',
    departing_today: 'bg-rose-50 border-rose-200',
    departing_tomorrow: 'bg-amber-50 border-amber-200',
    pending_checkin: 'bg-sky-50 border-sky-200',
  };

  const guestTextStyles = {
    in_house: { icon: 'text-emerald-600', name: 'text-emerald-800', date: 'text-emerald-600/70', link: 'text-emerald-400', hoverBg: 'hover:bg-emerald-100' },
    departing_today: { icon: 'text-rose-600', name: 'text-rose-800', date: 'text-rose-600/70', link: 'text-rose-400', hoverBg: 'hover:bg-rose-100' },
    departing_tomorrow: { icon: 'text-amber-600', name: 'text-amber-800', date: 'text-amber-600/70', link: 'text-amber-400', hoverBg: 'hover:bg-amber-100' },
    pending_checkin: { icon: 'text-sky-600', name: 'text-sky-800', date: 'text-sky-600/70', link: 'text-sky-400', hoverBg: 'hover:bg-sky-100' },
  };

  // Handle guest name click -> open reservation detail modal (same as calendar double-click)
  const handleGuestNameClick = useCallback((e, guestInfo) => {
    e.stopPropagation();
    if (!guestInfo.booking_id) return;
    const booking = bookings.find(b => b.id === guestInfo.booking_id);
    if (booking && onBookingDoubleClick) {
      onBookingDoubleClick(booking);
    }
  }, [bookings, onBookingDoubleClick]);

  // Handle check-in click with dirty room check
  const handleCheckInClick = useCallback((e, room, guestInfo) => {
    e.stopPropagation();
    if (room.status === 'dirty' || room.status === 'cleaning') {
      setDirtyRoomInfo({ room, guestInfo });
      setDirtyRoomDialog(true);
    } else {
      handleCheckIn?.(guestInfo.booking_id);
    }
  }, [handleCheckIn]);

  // Fiziksel oda hazırlığı ile rezervasyon uygunluğu farklı kavramlardır.
  // Operatör kirli odayı tek tıkla temiz/boş duruma alabilir; bu işlem
  // herhangi bir rezervasyon ya da check-in kaydını değiştirmez.
  const handleMarkRoomClean = useCallback(async (event, room) => {
    event.stopPropagation();
    setMarkingCleanRoomId(room.id);
    try {
      await axios.put(`/housekeeping/room/${room.id}/status`, null, {
        params: { new_status: 'available' },
      });
      toast.success(`Oda ${room.room_number} temiz olarak işaretlendi`);
      onDataRefresh?.();
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || 'Oda durumu güncellenemedi'));
    } finally {
      setMarkingCleanRoomId(null);
    }
  }, [onDataRefresh]);

  const handleRoomHousekeepingStatus = useCallback(async (room, newStatus) => {
    setRoomContextMenu(null);
    setMarkingCleanRoomId(room.id);
    try {
      await axios.put(`/housekeeping/room/${room.id}/status`, null, {
        params: { new_status: newStatus },
      });
      toast.success(`Oda ${room.room_number} ${newStatus === 'dirty' ? 'kirli' : 'temiz'} olarak işaretlendi`);
      await Promise.resolve(onDataRefresh?.());
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || 'Oda durumu güncellenemedi'));
    } finally {
      setMarkingCleanRoomId(null);
    }
  }, [onDataRefresh]);

  // Handle checkout with balance check
  const handleCheckOutClick = useCallback(async (e, guestInfo) => {
    e.stopPropagation();
    if (guestInfo.balance_scope !== 'folio') {
      if (onPayment) onPayment(guestInfo.booking_id);
      else if (onBookingDoubleClick) {
        const booking = bookings.find(b => b.id === guestInfo.booking_id);
        if (booking) onBookingDoubleClick(booking);
      } else toast.error('Çıkıştan önce güncel hesabı rezervasyon detayından kontrol edin.');
      return;
    }
    if (guestInfo.balance > 0.01) {
      setCheckoutBooking(guestInfo);
      setCheckoutDialog(true);
    } else {
      handleCheckOut?.(guestInfo.booking_id);
    }
  }, [handleCheckOut, onPayment, onBookingDoubleClick, bookings]);

  // Open quick payment dialog
  const handlePaymentClick = useCallback((e, guestInfo) => {
    e.stopPropagation();
    if (!guestInfo?.booking_id) {
      toast.error('Rezervasyon bilgisi yüklenemedi. Sayfayı yenileyip tekrar deneyin.');
      return;
    }
    // Verify the current account in the guest card, not the list snapshot.
    if (onPayment) {
      onPayment(guestInfo.booking_id);
      return;
    }
    if (guestInfo.balance_scope !== 'folio') {
      toast.error('Güncel ödeme tutarı için rezervasyon hesabını açın.');
      return;
    }
    setPaymentTarget(guestInfo);
    setPaymentAmount(guestInfo.balance > 0 ? String(guestInfo.balance) : '');
    setPaymentMethod('cash');
    setPaymentDialog(true);
  }, [onPayment]);

  const fetchExchangeRates = async () => {
    try {
      const res = await axios.get('/exchange-rates', { timeout: 10000 });
      if (res.data?.rates) {
        setTcmbRates(res.data.rates);
      }
    } catch (e) {
      console.error('Failed to fetch exchange rates', e);
    }
  };

  useEffect(() => {
    if (useCurrencyConverter && Object.keys(tcmbRates).length === 0) {
      fetchExchangeRates();
    }
  }, [useCurrencyConverter, tcmbRates]);

  // Record payment
  const handlePaymentSubmit = useCallback(async () => {
    if (!paymentTarget) return;
    if (!paymentTarget.booking_id) {
      toast.error('Rezervasyon bilgisi bulunamadı. Lütfen sayfayı yenileyip tekrar deneyin.');
      return;
    }
    const amount = parseMoneyInput(paymentAmount);
    if (!amount || amount <= 0) {
      toast.error('Lutfen geçerli bir tutar giriniz');
      return;
    }
    setPaymentLoading(true);
    try {
      const payload = {
        amount,
        method: paymentMethod,
        payment_type: classifyGuestPayment(amount, paymentTarget.balance),
        currency: String(paymentTarget.currency || 'TRY').toUpperCase() === 'TL' ? 'TRY' : String(paymentTarget.currency || 'TRY').toUpperCase(),
      };
      
      if (useCurrencyConverter && foreignAmount && exchangeRate) {
        payload.received_currency = String(foreignCurrency || 'TRY').toUpperCase() === 'TL' ? 'TRY' : String(foreignCurrency || 'TRY').toUpperCase();
        payload.received_amount = parseMoneyInput(foreignAmount);
        payload.exchange_rate = parseMoneyInput(exchangeRate);
        payload.notes = `[Döviz Çevirici] ${foreignAmount} ${foreignCurrency} tahsil edildi. Kur: ${exchangeRate}`;
      } else {
        payload.received_currency = payload.currency;
        payload.received_amount = amount;
        payload.exchange_rate = 1;
      }

      // Keep the room-card payment flow on the canonical folio endpoint.  The
      // former reservations/{id}/record-payment route was retired, so using it
      // here caused a misleading 404 after the operator confirmed a payment.
      await axios.post(`/frontdesk/folio/${paymentTarget.booking_id}/payment`, payload);
      toast.success(`${amount.toLocaleString('tr-TR', { minimumFractionDigits: 2 })} ödeme başarıyla alindi`);
      setPaymentDialog(false);
      setPaymentTarget(null);
      onDataRefresh?.();
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || 'Ödeme işlemi başarısız'));
    } finally {
      setPaymentLoading(false);
    }
  }, [paymentTarget, paymentAmount, paymentMethod, onDataRefresh, useCurrencyConverter, foreignAmount, foreignCurrency, exchangeRate]);

  // Offer the room's own nightly price until the operator types an amount.
  useEffect(() => {
    if (!quickResDialog || !quickResRoom) return;
    setQuickResForm(form => {
      if (form.price_edited) return form;
      const total = roomPriceTotal(quickResRoom, nightsBetween(form.check_in, form.check_out));
      const suggested = total === null ? '' : String(total).replace('.', ',');
      return form.total_amount === suggested ? form : { ...form, total_amount: suggested };
    });
  }, [quickResDialog, quickResRoom, quickResForm.check_in, quickResForm.check_out, quickResForm.price_edited]);

  // Open quick reservation dialog for an empty room
  const handleQuickResOpen = useCallback((e, room) => {
    e?.stopPropagation?.();
    setQuickResRoom(room);
    setQuickResForm({
      guest_name: '', guest_email: '', guest_phone: '', guest_id_number: '',
      check_in: today, check_out: tomorrow, total_amount: '',
    });
    setSelectedGuest(null);
    setGuestSearchQuery('');
    setGuestSearchResults([]);
    setShowGuestDropdown(false);
    setQuickResDialog(true);
  }, [today, tomorrow]);

  // Guest search with debounce
  const handleGuestSearch = useCallback((query) => {
    setGuestSearchQuery(query);
    setQuickResForm(f => ({ ...f, guest_name: query }));
    setSelectedGuest(null);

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
        const known = matchLocalGuests(guests, query, 8);
        setGuestSearchResults(known);
        setShowGuestDropdown(known.length > 0);
        toast.error('Misafir araması tamamlanamadı; tekrar deneyin.');
      } finally {
        setGuestSearchLoading(false);
      }
    }, 300);
  }, [guests]);

  // Select an existing guest from search results
  const handleSelectGuest = useCallback((guest) => {
    setSelectedGuest(guest);
    setGuestSearchQuery(guest.name);
    setQuickResForm(f => ({
      ...f,
      guest_name: guest.name,
      guest_email: guest.email || '',
      guest_phone: guest.phone || '',
      guest_id_number: guest.id_number || '',
    }));
    setShowGuestDropdown(false);
    setGuestSearchResults([]);
  }, []);

  // Clear selected guest
  const handleClearGuest = useCallback(() => {
    setSelectedGuest(null);
    setGuestSearchQuery('');
    setQuickResForm(f => ({
      ...f,
      guest_name: '',
      guest_email: '',
      guest_phone: '',
      guest_id_number: '',
    }));
    setGuestSearchResults([]);
    setShowGuestDropdown(false);
  }, []);

  // Submit quick reservation
  const handleQuickResSubmit = useCallback(async () => {
    if (!quickResRoom) return;
    const { guest_name, check_in, check_out, total_amount } = quickResForm;
    if (!guest_name.trim()) { toast.error('Misafir adı giriniz'); return; }
    if (!check_in || !check_out) { toast.error("Tarih seçiniz"); return; }
    if (check_in >= check_out) { toast.error('Çıkış tarihi girişten sonra olmalıdır'); return; }
    const amount = parseMoneyInput(total_amount);
    if (!amount || amount <= 0) { toast.error('Geçerli bir fiyat giriniz'); return; }

    setQuickResLoading(true);
    try {
      const idempotencyKey = globalThis.crypto?.randomUUID?.() || `quick-booking-${Date.now()}-${Math.random()}`;
      const payload = {
        guest_name: guest_name.trim(),
        guest_email: quickResForm.guest_email?.trim() || undefined,
        guest_phone: quickResForm.guest_phone?.trim() || undefined,
        whatsapp_consent: quickResForm.whatsapp_consent === true,
        whatsapp_consent_phone: quickResForm.whatsapp_consent_phone || '',
        guest_id_number: quickResForm.guest_id_number?.trim() || undefined,
        room_id: quickResRoom.id,
        check_in: check_in + 'T14:00:00+00:00',
        check_out: check_out + 'T11:00:00+00:00',
        total_amount: amount,
      };
      if (selectedGuest?.id) {
        payload.guest_id = selectedGuest.id;
      }
      await axios.post('/pms/quick-booking', payload, { headers: { 'Idempotency-Key': idempotencyKey } });
      toast.success(`Oda ${quickResRoom.room_number} için rezervasyon oluşturuldu`);
      setQuickResDialog(false);
      setQuickResRoom(null);
      onDataRefresh?.();
    } catch (error) {
      const conflict = parseBookingConflict(error);
      if (conflict) {
        setBookingConflict(conflict);
      } else {
        const detail = error.response?.data?.detail;
        toast.error(displayErrorMessage(typeof detail === 'string' ? detail : (detail?.message || 'Rezervasyon oluşturulamadı')));
      }
    } finally {
      setQuickResLoading(false);
    }
  }, [quickResRoom, quickResForm, selectedGuest, onDataRefresh]);



  const hasActiveFilter = typeFilter !== 'all' || viewFilter !== 'all' || amenityFilter !== 'all';
  const clearFilters = () => { setTypeFilter('all'); setViewFilter('all'); setAmenityFilter('all'); };

  return (
    <div className="space-y-4">
      {/* Header — başlık + filtreli/toplam sayım rozetleri */}
      <div className="flex justify-between items-center flex-wrap gap-2">
        <div className="flex items-center gap-3">
          <h2 className="text-2xl font-semibold text-slate-900">{t('pms.rooms')}</h2>
          <Badge className="bg-slate-100 text-slate-700 border-slate-200">{filteredRooms.length} / {rooms.length}</Badge>
        </div>
      </div>

      {/* Filtreler — kompakt, sticky değil ama hizalı */}
      <div className="flex gap-2 flex-wrap items-center bg-white border border-slate-200 rounded-lg p-2.5">
        <Select value={sortMode} onValueChange={setSortMode}>
          <SelectTrigger className="w-40 h-9"><SelectValue placeholder="Sıralama" /></SelectTrigger>
          <SelectContent>
            <SelectItem value="number">Oda No'ya Göre</SelectItem>
            <SelectItem value="type">Oda Tipine Göre</SelectItem>
          </SelectContent>
        </Select>
        <div className="w-px h-6 bg-slate-200 mx-1"></div>
        <Select value={typeFilter} onValueChange={setTypeFilter}>
          <SelectTrigger className="w-40 h-9"><SelectValue placeholder={t('pms.roomType')} /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">{t('pms.roomActions.allTypes', 'Tüm Tipler')}</SelectItem>
            {allTypes.map(t2 => <SelectItem key={t2} value={t2}>{t2}</SelectItem>)}
          </SelectContent>
        </Select>
        <Select value={viewFilter} onValueChange={setViewFilter}>
          <SelectTrigger className="w-40 h-9"><SelectValue placeholder={t('common.view')} /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">{t('pms.roomActions.allViews', 'Tüm Manzaralar')}</SelectItem>
            {allViews.map(v => <SelectItem key={v} value={v}>{v}</SelectItem>)}
          </SelectContent>
        </Select>
        <Select value={amenityFilter} onValueChange={setAmenityFilter}>
          <SelectTrigger className="w-40 h-9"><SelectValue placeholder="Özellik" /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">{t('pms.roomActions.allFeatures', 'Tüm Özellikler')}</SelectItem>
            {allAmenities.map(a => <SelectItem key={a} value={a}>{a}</SelectItem>)}
          </SelectContent>
        </Select>
        {hasActiveFilter && (
          <Button variant="ghost" size="sm" className="h-9 text-xs text-slate-600 hover:text-slate-900" onClick={clearFilters}>
            Filtreleri Temizle
          </Button>
        )}
      </div>

      {(onAddRoom || onBulkAddRooms) && (
        <div className="flex flex-wrap gap-2 px-1">
          {onAddRoom && <Button size="sm" variant="outline" onClick={onAddRoom} data-testid="rooms-add-room"><Plus className="mr-1 h-4 w-4" />Oda ekle</Button>}
          {onBulkAddRooms && <Button size="sm" variant="outline" onClick={onBulkAddRooms} data-testid="rooms-bulk-add">Toplu oda ekle</Button>}
        </div>
      )}

      {/* Lejant — palet uyumlu, kompakt tek satır */}
      <div className="flex gap-3 flex-wrap text-xs text-slate-600 px-1">
        <div className="flex items-center gap-1.5"><span className="w-2.5 h-2.5 rounded-sm bg-emerald-500" /> İçeride</div>
        <div className="flex items-center gap-1.5"><span className="w-2.5 h-2.5 rounded-sm bg-amber-500" /> Yarın Çıkış</div>
        <div className="flex items-center gap-1.5"><span className="w-2.5 h-2.5 rounded-sm bg-rose-500" /> Bugün Çıkış</div>
        <div className="flex items-center gap-1.5"><span className="w-2.5 h-2.5 rounded-sm bg-sky-500" /> Giriş Bekleniyor</div>
        <div className="flex items-center gap-1.5"><span className="w-2.5 h-2.5 rounded-sm bg-amber-300" /> Kirli/Temizleniyor</div>
        <div className="flex items-center gap-1.5"><span className="w-2.5 h-2.5 rounded-sm bg-slate-300" /> Boş</div>
      </div>

      {/* Boş durum */}
      {filteredRooms.length === 0 && (
        <div className="text-center py-16 border border-dashed border-slate-200 rounded-lg bg-slate-50/50">
          <BedDouble className="w-10 h-10 mx-auto text-slate-300 mb-2" />
          <p className="text-sm text-slate-500 mb-3">{(rooms || []).length === 0 ? 'Henüz oda eklenmemiş' : 'Seçili filtreye uygun oda bulunamadı'}</p>
          {hasActiveFilter && (
            <Button variant="outline" size="sm" onClick={clearFilters}>Filtreleri Temizle</Button>
          )}
        </div>
      )}
      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-3">
        {filteredRooms.map(room => {
          const guestInfo = roomGuestMap[String(room.room_number)];
          const roomBlock = getRoomBlockForDate(room.id, today, roomBlocks);
          const showCheckIn = guestInfo && guestInfo.isCheckInToday && (guestInfo.status === 'confirmed' || guestInfo.status === 'guaranteed');
          const showCheckOut = guestInfo && guestInfo.isCheckOutToday && guestInfo.status === 'checked_in';
          const hasBalance = guestInfo && guestInfo.balance_scope === 'folio' && guestInfo.balance > 0.01;
          const isOccupied = guestInfo && guestInfo.status === 'checked_in';
          const cat = guestInfo?.category;
          const cardExtra = roomBlock ? 'border-l-4 border-l-slate-500 bg-slate-100/70' : cat ? categoryStyles[cat] : (room.status === 'dirty' || room.status === 'cleaning') ? 'border-l-4 border-l-amber-400' : '';
          const catLabel = cat ? categoryLabels[cat] : null;
          const guestBg = cat ? guestSectionStyles[cat] : 'bg-slate-50 border-slate-200';
          const gText = cat ? guestTextStyles[cat] : { icon: 'text-slate-600', name: 'text-slate-800', date: 'text-slate-500', link: 'text-slate-400', hoverBg: 'hover:bg-slate-100' };
          // Kirli/temizleniyor olması gelecekteki rezervasyonu engellemez;
          // yalnızca check-in sırasında oda hazır olmalıdır.
          const canCreateReservation = !guestInfo && !roomBlock && ['available', 'inspected', 'dirty', 'cleaning'].includes(room.status);

          const statusColors = {
            available: 'bg-emerald-100 text-emerald-800 border-emerald-200',
            occupied: 'bg-sky-100 text-sky-800 border-sky-200',
            dirty: 'bg-amber-100 text-amber-800 border-amber-200',
            cleaning: 'bg-amber-200 text-amber-900 border-amber-300',
            maintenance: 'bg-rose-100 text-rose-800 border-rose-200',
            out_of_order: 'bg-slate-200 text-slate-700 border-slate-300',
            inspected: 'bg-sky-100 text-sky-800 border-sky-200',
          };
          const statusLabelsTr = {
            available: t('pms.roomActions.statusEmpty', 'Boş'), occupied: t('pms.roomActions.statusOccupied', 'Dolu'), dirty: t('pms.roomActions.statusDirty', 'Kirli'), cleaning: t('pms.roomActions.statusCleaning', 'Temizleniyor'),
            maintenance: 'Bakım', out_of_order: 'Hizmet Dışı', inspected: 'Kontrol Edildi',
          };

          return (
            <Card
              key={room.id}
              className={`hover:shadow-md transition-all h-full flex flex-col ${cardExtra}`}
              data-testid={`room-card-${room.room_number}`}
              onContextMenu={(event) => {
                event.preventDefault();
                event.stopPropagation();
                setRoomContextMenu({
                  room,
                  roomBlock,
                  canCreateReservation,
                  isOccupied,
                  x: Math.min(event.clientX, window.innerWidth - 224),
                  y: Math.min(event.clientY, window.innerHeight - 280),
                });
              }}
            >
              <CardContent className="p-3 flex flex-col flex-1">
                <div className="flex justify-between items-start mb-2 gap-2">
                  <span className="text-lg font-bold shrink-0 leading-none" style={{ fontFamily: 'Manrope' }}>{room.room_number}</span>
                  <div className="flex flex-wrap justify-end gap-1">
                    {roomBlock && <Badge className="text-[10px] px-1.5 py-0 h-4 min-h-[16px] leading-tight shrink-0 whitespace-nowrap border bg-slate-200 text-slate-800 border-slate-300">Satışa kapalı</Badge>}
                    {catLabel && <Badge className={`text-[10px] px-1.5 py-0 h-4 min-h-[16px] leading-tight shrink-0 whitespace-nowrap border ${catLabel.cls}`}>{catLabel.text}</Badge>}
                    {room.status === 'dirty' ? <button
                      type="button"
                      className={`text-[10px] px-1.5 py-0 h-4 min-h-[16px] leading-tight shrink-0 whitespace-nowrap border rounded-md ${statusColors.dirty} hover:bg-amber-200 disabled:opacity-60`}
                      onClick={event => handleMarkRoomClean(event, room)}
                      disabled={markingCleanRoomId === room.id}
                      title="Temiz olarak işaretle"
                      data-testid={`mark-room-clean-${room.room_number}`}
                    >
                      {markingCleanRoomId === room.id ? 'Güncelleniyor…' : t('pms.roomActions.makeClean', 'Kirli · Temiz yap')}
                    </button> : <Badge className={`text-[10px] px-1.5 py-0 h-4 min-h-[16px] leading-tight shrink-0 whitespace-nowrap border ${statusColors[room.status] || 'bg-slate-100 text-slate-700 border-slate-200'}`}>{statusLabelsTr[room.status] || room.status}</Badge>}
                  </div>
                </div>
                <p className="text-sm text-slate-600">{formatRoomAttribute(room.room_type)}</p>
                <p className="text-xs text-slate-400">Kat {room.floor} &bull; {room.capacity} kişi</p>

                {/* Live cleaning indicator for dirty/cleaning rooms */}
                {(room.status === 'dirty' || room.status === 'cleaning') && (() => {
                  const hk = room.housekeeping || {};
                  // Room state is the operational source of truth. A delayed
                  // housekeeping-task sync must not make one card say both
                  // “Temizleniyor” and “Temizlik bekliyor”.
                  const isInProgress = room.status === 'cleaning' || hk.state === 'in_progress';
                  const estimated = hk.estimated_minutes;
                  const elapsed = hk.elapsed_minutes;
                  const elapsedLabel = formatCleaningDuration(elapsed);
                  const isStaleCleaning = isInProgress && Number(elapsed) >= 24 * 60;
                  const remaining = (estimated != null && elapsed != null)
                    ? Math.max(0, Math.round(estimated - elapsed))
                    : null;
                  const progressPct = hk.progress_pct;
                  const showSeparate = isInProgress && elapsedLabel != null && remaining != null;
                  const sizeLabel = !isInProgress && estimated != null
                    ? `~${estimated} dk`
                    : null;
                  return (
                    <div className="mt-2 bg-amber-50 border border-amber-200 rounded-md px-2 py-1.5" data-testid={`room-cleaning-${room.room_number}`}>
                      <div className="flex items-center justify-between text-[10px] text-amber-700 mb-1">
                        <span className="flex items-center gap-1">
                          <span className={`w-1.5 h-1.5 rounded-full ${isInProgress ? 'bg-amber-500 animate-pulse' : 'bg-amber-300'}`} />
                          {isInProgress ? t('pms.roomActions.statusCleaning', 'Temizleniyor') : t('pms.roomActions.awaitingCleaning', 'Temizlik bekliyor')}
                        </span>
                        {showSeparate ? (
                          <span
                            className="font-medium tabular-nums"
                            aria-label={isStaleCleaning ? `Temizlik görevi ${elapsedLabel} boyunca açık` : undefined}
                          >
                            {isStaleCleaning ? `${elapsedLabel} açık` : `${elapsedLabel} / ${estimated} dk`}
                          </span>
                        ) : sizeLabel && (
                          <span className="font-medium">{sizeLabel}</span>
                        )}
                      </div>
                      {hk.assigned_to_name && (
                        <div className="text-[10px] text-amber-800/80 mb-1 truncate flex items-center gap-1" title={hk.assigned_to_name}>
                          <UserCircle2 className="w-3 h-3 flex-shrink-0" />
                          <span className="truncate">{hk.assigned_to_name}</span>
                        </div>
                      )}
                      {isInProgress && progressPct != null && (
                        <div className="w-full h-1 bg-amber-200 rounded-full overflow-hidden" title={`${progressPct}%${remaining != null ? ` • ${remaining} dk kaldı` : ''}`}>
                          <div
                            className={`h-full rounded-full transition-all duration-500 ${progressPct >= 100 ? 'bg-rose-500 animate-pulse' : 'bg-amber-500'}`}
                            style={{ width: `${Math.min(100, Math.max(2, progressPct))}%` }}
                          />
                        </div>
                      )}
                      {isInProgress && progressPct != null && progressPct >= 100 && (
                        <div className="text-[10px] text-rose-700 mt-0.5 flex items-center gap-1">
                          <AlertOctagon className="w-3 h-3" /> {isStaleCleaning ? '24 saati aşan görev' : 'Süreyi aştı'}
                        </div>
                      )}
                      {isInProgress && remaining != null && progressPct != null && progressPct < 100 && (
                        <div className="text-[10px] text-amber-700/80 mt-0.5 flex items-center gap-1">
                          <Clock className="w-3 h-3" /> ~{remaining} dk kaldı
                        </div>
                      )}
                    </div>
                  );
                })()}

                {/* Next check-in indicator for available rooms with arrivals */}
                {room.status === 'available' && guestInfo && guestInfo.isCheckInToday && (
                  <div className="mt-2 bg-emerald-50 border border-emerald-200 rounded-md px-2 py-1" data-testid={`room-checkin-eta-${room.room_number}`}>
                    <span className="text-[10px] text-emerald-700 flex items-center gap-1">
                      <Calendar className="w-3 h-3" /> Giriş bekleniyor
                    </span>
                  </div>
                )}

                {/* Misafir bilgi alanı */}
                {guestInfo && (
                  <div
                    className={`mt-2 p-2 rounded-md border ${guestBg}`}
                    data-testid={`room-guest-${room.room_number}`}
                    onDoubleClick={(e) => handleGuestNameClick(e, guestInfo)}
                    title="Tikla: Rezervasyon detayı"
                  >
                    <div
                      className={`flex items-center gap-1.5 cursor-pointer ${gText.hoverBg} rounded px-1 -mx-1 transition-colors`}
                      onClick={(e) => handleGuestNameClick(e, guestInfo)}
                      data-testid={`guest-name-click-${room.room_number}`}
                      title="Tikla: Rezervasyon detayı"
                    >
                      <User className={`w-3.5 h-3.5 ${gText.icon} flex-shrink-0`} />
                      <span className={`text-sm font-medium ${gText.name} truncate underline decoration-dotted underline-offset-2`}>
                        {guestInfo.guest_name}
                      </span>
                      <ExternalLink className={`w-3 h-3 ${gText.link} flex-shrink-0`} />
                    </div>
                    <p className={`text-[10px] ${gText.date} mt-0.5`}>
                      {guestInfo.check_in} &rarr; {guestInfo.check_out}
                    </p>

                    {/* Balance display */}
                    {hasBalance && (
                      <div className="mt-1" data-testid={`room-balance-${room.room_number}`}>
                        <div className="flex items-center gap-1">
                          <AlertTriangle className="w-3 h-3 text-amber-600" />
                          <span className="text-[11px] font-semibold text-amber-700">
                            {roomBalanceLabel(guestInfo)}: {formatCurrency(guestInfo.balance, guestInfo.currency, { decimals: 2 })}
                          </span>
                        </div>
                        <p className="mt-1 text-[11px] leading-4 text-amber-800">
                          {guestInfo.balance_scope === 'folio' ? 'İşlenmemiş oda bedeli hariç.' : 'Güncel toplam için rezervasyonu açın.'}
                        </p>
                      </div>
                    )}

                    {guestInfo.balance_scope !== 'folio' && (
                      <p className="mt-1 text-[11px] leading-4 text-slate-600" data-testid={`room-balance-unverified-${room.room_number}`}>
                        Güncel hesap için rezervasyonu açın.
                      </p>
                    )}

                    {/* Quick action buttons */}
                    <div className="flex gap-1.5 mt-2 flex-wrap">
                      {showCheckIn && (
                        <Button
                          size="sm"
                          className="h-7 text-xs bg-emerald-600 hover:bg-emerald-700 text-white px-2"
                          onClick={(e) => handleCheckInClick(e, room, guestInfo)}
                          data-testid={`room-checkin-btn-${room.room_number}`}
                        >
                          <LogIn className="w-3 h-3 mr-1" />
                          Giriş
                        </Button>
                      )}
                      {showCheckOut && (
                        <Button
                          size="sm"
                          className={`h-7 text-xs px-2 ${hasBalance ? 'bg-amber-600 hover:bg-amber-700' : 'bg-rose-600 hover:bg-rose-700'} text-white`}
                          onClick={(e) => handleCheckOutClick(e, guestInfo)}
                          data-testid={`room-checkout-btn-${room.room_number}`}
                        >
                          <LogOut className="w-3 h-3 mr-1" />
                          Çıkış
                        </Button>
                      )}
                      {isOccupied && (
                        <Button
                          size="sm"
                          variant="outline"
                          className="h-7 text-xs px-2"
                          onClick={(e) => handlePaymentClick(e, guestInfo)}
                          data-testid={`room-payment-btn-${room.room_number}`}
                        >
                          <CreditCard className="w-3 h-3 mr-1" />
                          Ödeme
                        </Button>
                      )}
                    </div>
                  </div>
                )}

                
                <div className="mt-auto pt-2">
                  <div className="flex gap-1 flex-wrap">
                    {room.view && <Badge variant="outline" className="text-[10px]">{formatRoomAttribute(room.view)}</Badge>}
                    {room.bed_type && <Badge variant="outline" className="text-[10px]"><BedDouble className="w-3 h-3 mr-0.5" />{formatRoomAttribute(room.bed_type)}</Badge>}
                  </div>

                  {/* Boş oda için hızlı rezervasyon */}
                  {canCreateReservation && (
                    <Button
                      size="sm"
                      className="w-full mt-2 h-8 text-xs pms-primary-action bg-amber-600 hover:bg-amber-700 text-white"
                      onClick={(e) => handleQuickResOpen(e, room)}
                      data-testid={`quick-res-btn-${room.room_number}`}
                    >
                      <Plus className="w-3.5 h-3.5 mr-1" />
                      {t('pms.roomActions.makeBooking', 'Rezervasyon Yap')}
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="outline"
                    className="w-full mt-2 h-8 text-xs border-rose-200 text-rose-700 hover:bg-rose-50"
                    onClick={(e) => { e.stopPropagation(); setRoomToBlock(room); setRoomBlockDialog(true); }}
                    data-testid={`room-block-btn-${room.room_number}`}
                  >
                    <Wrench className="w-3.5 h-3.5 mr-1" />
                    {t('pms.roomActions.blockFault', 'Arıza / Blokla')}
                  </Button>
                </div>
              </CardContent>
            </Card>
          );
        })}
      </div>

      {roomContextMenu && (
        <div
          role="menu"
          aria-label="Oda hızlı işlemleri"
          className="fixed z-[100] w-56 overflow-hidden rounded-lg border border-slate-200 bg-white py-1 shadow-xl"
          style={{ left: `${roomContextMenu.x}px`, top: `${roomContextMenu.y}px` }}
          onClick={(event) => event.stopPropagation()}
        >
          <div className="border-b border-slate-100 px-3 py-2 text-xs text-slate-500">
            <span className="block font-semibold text-slate-700">Oda {roomContextMenu.room.room_number}</span>
            {roomContextMenu.room.room_type}
          </div>
          {roomContextMenu.canCreateReservation && (
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setRoomContextMenu(null);
                handleQuickResOpen(null, roomContextMenu.room);
              }}
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-slate-700 hover:bg-slate-50"
            >
              <Plus className="h-4 w-4 text-amber-600" /> Rezervasyon oluştur
            </button>
          )}
          {!roomContextMenu.isOccupied && roomContextMenu.room.status !== 'dirty' && roomContextMenu.room.status !== 'cleaning' && (
            <button
              type="button"
              role="menuitem"
              onClick={() => handleRoomHousekeepingStatus(roomContextMenu.room, 'dirty')}
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-amber-800 hover:bg-amber-50"
            >
              <SprayCan className="h-4 w-4" /> Kirli olarak işaretle
            </button>
          )}
          {!roomContextMenu.isOccupied && ['dirty', 'cleaning'].includes(roomContextMenu.room.status) && (
            <button
              type="button"
              role="menuitem"
              onClick={() => handleRoomHousekeepingStatus(roomContextMenu.room, 'available')}
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-emerald-700 hover:bg-emerald-50"
            >
              <UserCheck className="h-4 w-4" /> Temiz / hazır olarak işaretle
            </button>
          )}
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              const selectedRoom = roomContextMenu.room;
              setRoomContextMenu(null);
              setRoomToBlock(selectedRoom);
              setRoomBlockDialog(true);
            }}
            className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-slate-700 hover:bg-slate-50"
          >
            <Wrench className="h-4 w-4 text-rose-600" /> Odayı blokla / arıza bildir
          </button>
          {roomContextMenu.roomBlock && (
            <div className="mx-3 mb-2 rounded bg-amber-50 px-2 py-1.5 text-xs text-amber-800">
              Aktif blok: {roomContextMenu.roomBlock.reason || roomContextMenu.roomBlock.type}
            </div>
          )}
        </div>
      )}

      <RoomBlockDialog
        open={roomBlockDialog}
        onOpenChange={setRoomBlockDialog}
        rooms={rooms}
        defaultRoomId={roomToBlock?.id || ''}
        businessDate={today}
        onChanged={handleRoomBlockChanged}
      />

      {/* Checkout Balance Warning Dialog */}
      <Dialog open={checkoutDialog} onOpenChange={(o) => !o && setCheckoutDialog(false)}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-amber-700">
              <AlertTriangle className="w-5 h-5" />
              Açık Bakiye Uyarısı
            </DialogTitle>
            <DialogDescription>
              Misafirin açık bakiyesi bulunmaktadır
            </DialogDescription>
          </DialogHeader>
          {checkoutBooking && (
            <div className="space-y-4">
              <div className="bg-amber-50 border border-amber-200 rounded-lg p-3">
                <p className="text-sm font-medium text-amber-900">{checkoutBooking.guest_name}</p>
                <div className="mt-2 space-y-1 text-sm">
                  <div className="flex justify-between">
                    <span className="text-gray-600">Listelenen hesap tutarı:</span>
                    <span className="font-medium">{formatCurrency(checkoutBooking.total_amount, checkoutBooking.currency, { decimals: 2 })}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-gray-600">Ödenen:</span>
                    <span className="font-medium text-green-700">{formatCurrency(checkoutBooking.paid_amount, checkoutBooking.currency, { decimals: 2 })}</span>
                  </div>
                  <div className="flex justify-between border-t pt-1">
                    <span className="text-amber-800 font-semibold">{roomBalanceLabel(checkoutBooking)}:</span>
                    <span className="font-bold text-amber-800">{formatCurrency(checkoutBooking.balance, checkoutBooking.currency, { decimals: 2 })}</span>
                  </div>
                </div>
                <p className="mt-2 text-xs text-amber-800">{roomBalanceExplanation(checkoutBooking)}</p>
              </div>
              <p className="text-sm text-gray-600">
                Bakiye sıfırlanmadan çıkış yapılamaz. Lütfen önce ödeme alınız.
              </p>
              <div className="flex gap-2">
                <Button
                  className="flex-1"
                  onClick={() => {
                    setCheckoutDialog(false);
                    handlePaymentClick({ stopPropagation: () => {} }, checkoutBooking);
                  }}
                  data-testid="checkout-pay-btn"
                >
                  <CreditCard className="w-4 h-4 mr-1" />
                  Ödeme Al
                </Button>
                <Button
                  variant="outline"
                  onClick={() => setCheckoutDialog(false)}
                >
                  Kapat
                </Button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Dirty Room — Smart Decision Dialog */}
      <Dialog open={dirtyRoomDialog} onOpenChange={(o) => !o && setDirtyRoomDialog(false)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-amber-700" style={{ fontFamily: 'Manrope' }}>
              <SprayCan className="w-5 h-5" />
              {t('pms.roomActions.dirtyRoomPanel', 'Kirli Oda — Karar Paneli')}
            </DialogTitle>
            <DialogDescription>
              Misafir check-in bekliyor, oda henüz hazir değil
            </DialogDescription>
          </DialogHeader>
          {dirtyRoomInfo && (
            <DirtyRoomDecision
              room={dirtyRoomInfo.room}
              guestInfo={dirtyRoomInfo.guestInfo}
              allRooms={rooms}
              onForceCheckIn={() => {
                setDirtyRoomDialog(false);
                handleCheckIn?.(dirtyRoomInfo.guestInfo.booking_id, true);
              }}
              onAssignAlternative={(altRoom) => {
                setDirtyRoomDialog(false);
                // For now, force check-in to dirty room with clean flag
                // In future: reassign room via API
                handleCheckIn?.(dirtyRoomInfo.guestInfo.booking_id, true);
                toast.info(`Alternatif oda ${altRoom.room_number} önerisi not edildi`);
              }}
              onCancel={() => setDirtyRoomDialog(false)}
            />
          )}
        </DialogContent>
      </Dialog>

      {/* Quick Payment Dialog */}
      <Dialog open={paymentDialog} onOpenChange={(o) => !o && setPaymentDialog(false)}>
        <DialogContent className="max-w-sm max-h-[90vh] overflow-y-auto overflow-x-hidden">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Wallet className="w-5 h-5 text-amber-600" />
              Hızlı Ödeme
            </DialogTitle>
            <DialogDescription>
              Ödeme bilgilerini girin
            </DialogDescription>
          </DialogHeader>
          {paymentTarget && (
            <div className="space-y-4">
              {/* Guest & balance info */}
              <div className="bg-sky-50 border border-sky-200 rounded-lg p-3">
                <p className="text-sm font-medium text-sky-900">{paymentTarget.guest_name}</p>
                <div className="mt-2 space-y-1 text-sm">
                  <div className="flex justify-between">
                    <span className="text-gray-600">Listelenen hesap tutarı:</span>
                    <span className="font-medium">{formatCurrency(paymentTarget.total_amount, paymentTarget.currency, { decimals: 2 })}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-gray-600">Ödenen:</span>
                    <span className="font-medium text-green-700">{formatCurrency(paymentTarget.paid_amount, paymentTarget.currency, { decimals: 2 })}</span>
                  </div>
                  <div className="flex justify-between border-t pt-1">
                    <span className="text-sky-800 font-semibold">{roomBalanceLabel(paymentTarget)}:</span>
                    <span className="font-bold text-sky-800">{formatCurrency(paymentTarget.balance, paymentTarget.currency, { decimals: 2 })}</span>
                  </div>
                </div>
                <p className="mt-2 text-xs text-sky-800">{roomBalanceExplanation(paymentTarget)}</p>
              </div>

              {/* Payment amount */}
              <div>
                <Label className="text-sm font-medium">Ödeme Tutarı ({paymentTarget.currency})</Label>
                <div className="flex gap-2 mt-1">
                  <Input
                    {...moneyInputProps}
                    placeholder="Örn. 150,74"
                    value={paymentAmount}
                    onChange={(e) => {
                      setPaymentAmount(e.target.value);
                      if (useCurrencyConverter && exchangeRate) {
                        const baseAmt = parseMoneyInput(e.target.value);
                        if (!isNaN(baseAmt)) {
                          setForeignAmount((baseAmt * parseMoneyInput(exchangeRate)).toFixed(2));
                        } else {
                          setForeignAmount('');
                        }
                      }
                    }}
                    placeholder="0.00"
                    className="flex-1"
                    data-testid="quick-payment-amount"
                  />
                  {paymentTarget.balance > 0 && (
                    <Button
                      variant="outline"
                      size="sm"
                      className="text-xs whitespace-nowrap"
                      onClick={() => {
                        setPaymentAmount(String(paymentTarget.balance));
                        if (useCurrencyConverter && exchangeRate) {
                          setForeignAmount((paymentTarget.balance * parseMoneyInput(exchangeRate)).toFixed(2));
                        }
                      }}
                      data-testid="quick-payment-fill-balance"
                    >
                      Tamamini Al
                    </Button>
                  )}
                </div>
              </div>

              {/* Currency Converter */}
              <div className="mt-4 border-t pt-3 border-slate-100">
                <div className="flex items-center space-x-2">
                  <Checkbox 
                    id="useConverter" 
                    checked={useCurrencyConverter} 
                    onCheckedChange={(checked) => {
                      setUseCurrencyConverter(checked);
                      if (checked && foreignCurrency && tcmbRates[foreignCurrency]) {
                        const newRate = exchangeRate || tcmbRates[foreignCurrency].toFixed(4);
                        if (!exchangeRate) setExchangeRate(newRate);
                        
                        const baseAmt = parseMoneyInput(paymentAmount) || (paymentTarget ? paymentTarget.balance : 0);
                        if (baseAmt > 0) {
                          setForeignAmount((baseAmt * parseMoneyInput(newRate)).toFixed(2));
                          if (!paymentAmount) setPaymentAmount(String(baseAmt));
                        }
                      }
                    }} 
                  />
                  <label htmlFor="useConverter" className="text-sm font-medium text-slate-700 cursor-pointer">
                    Farklı Döviz ile Hesapla (Kur Çevirici)
                  </label>
                </div>
                
                {useCurrencyConverter && (
                  <div className="bg-slate-50 border border-slate-200 rounded p-3 mt-3 space-y-3">
                    <div className="grid grid-cols-2 gap-3">
                      <div>
                        <Label className="text-xs">Alınan Döviz Cinsi</Label>
                        <Select 
                          value={foreignCurrency} 
                          onValueChange={(val) => {
                            setForeignCurrency(val);
                            if (tcmbRates[val]) {
                              const newRate = tcmbRates[val].toFixed(4);
                              setExchangeRate(newRate);
                              
                              const baseAmt = parseMoneyInput(paymentAmount) || (paymentTarget ? paymentTarget.balance : 0);
                              if (baseAmt > 0) {
                              setForeignAmount((baseAmt * parseMoneyInput(newRate)).toFixed(2));
                                if (!paymentAmount) setPaymentAmount(String(baseAmt));
                              }
                            }
                          }}
                        >
                          <SelectTrigger className="mt-1 h-8 text-sm"><SelectValue /></SelectTrigger>
                          <SelectContent>
                            <SelectItem value="TL">TL (Türk Lirası)</SelectItem>
                            <SelectItem value="USD">USD (Dolar)</SelectItem>
                            <SelectItem value="EUR">EUR (Euro)</SelectItem>
                            <SelectItem value="GBP">GBP (Sterlin)</SelectItem>
                          </SelectContent>
                        </Select>
                      </div>
                      <div>
                        <Label className="text-xs">
                          Kur {tcmbRates[foreignCurrency] ? <span className="text-[10px] text-green-600 ml-1">(TCMB: {tcmbRates[foreignCurrency].toFixed(4)})</span> : null}
                        </Label>
                        <Input
                          {...moneyInputProps} placeholder="Örn: 35,00"
                          className="mt-1 h-8 text-sm"
                          value={exchangeRate}
                          onChange={(e) => {
                             setExchangeRate(e.target.value);
                             const rate = parseMoneyInput(e.target.value);
                             const baseAmt = parseMoneyInput(paymentAmount);
                             if (rate > 0 && !isNaN(baseAmt)) {
                                 setForeignAmount((baseAmt * rate).toFixed(2));
                             }
                          }}
                        />
                      </div>
                    </div>
                    <div>
                      <Label className="text-xs">Misafirden Alınan Tutar</Label>
                      <Input
                        {...moneyInputProps} placeholder="Örn: 7.500,00"
                        className="mt-1 h-8 text-sm"
                        value={foreignAmount}
                        onChange={(e) => {
                            setForeignAmount(e.target.value);
                            const famt = parseMoneyInput(e.target.value);
                            const rate = parseMoneyInput(exchangeRate);
                            if (rate > 0 && famt > 0) {
                                setPaymentAmount((famt / rate).toFixed(2));
                            }
                        }}
                      />
                    </div>
                    <p className="text-[11px] text-slate-500 italic">
                      Hesaplanan tutar otomatik olarak "{paymentTarget.currency}" kutusuna yansıtılır. İşlem açıklamasına kur notu düşülür.
                    </p>
                  </div>
                )}
              </div>

              {/* Payment method */}
              <div>
                <Label className="text-sm font-medium">Ödeme Yontemi</Label>
                <div className="grid grid-cols-3 gap-2 mt-1">
                  <Button
                    variant={paymentMethod === 'cash' ? 'default' : 'outline'}
                    className={`h-14 flex-col gap-1 ${paymentMethod === 'cash' ? 'bg-emerald-600 hover:bg-emerald-700 text-white' : ''}`}
                    onClick={() => setPaymentMethod('cash')}
                    data-testid="quick-payment-method-cash"
                  >
                    <Banknote className="w-5 h-5" />
                    <span className="text-xs">Nakit</span>
                  </Button>
                  <Button
                    variant={paymentMethod === 'card' ? 'default' : 'outline'}
                    className={`h-14 flex-col gap-1 ${paymentMethod === 'card' ? 'bg-sky-600 hover:bg-sky-700 text-white' : ''}`}
                    onClick={() => setPaymentMethod('card')}
                    data-testid="quick-payment-method-card"
                  >
                    <CreditCard className="w-5 h-5" />
                    <span className="text-xs">Kart</span>
                  </Button>
                  <Button
                    variant={paymentMethod === 'bank_transfer' ? 'default' : 'outline'}
                    className={`h-14 flex-col gap-1 ${paymentMethod === 'bank_transfer' ? 'bg-slate-700 hover:bg-slate-800 text-white' : ''}`}
                    onClick={() => setPaymentMethod('bank_transfer')}
                    data-testid="quick-payment-method-transfer"
                  >
                    <Building2 className="w-5 h-5" />
                    <span className="text-xs">Havale</span>
                  </Button>
                </div>
              </div>

              {/* Onay */}
              <Button
                className="w-full pms-primary-action bg-amber-600 hover:bg-amber-700 text-white"
                onClick={handlePaymentSubmit}
                disabled={paymentLoading || !paymentAmount || parseMoneyInput(paymentAmount) <= 0}
                data-testid="quick-payment-submit"
              >
                {paymentLoading ? (
                  <span className="flex items-center gap-2">
                    <span className="w-4 h-4 border-2 border-white border-t-transparent rounded-full animate-spin" />
                    İşleniyor...
                  </span>
                ) : (
                  <span className="flex items-center gap-2">
                    <Wallet className="w-4 h-4" />
                    Ödeme Al
                  </span>
                )}
              </Button>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Quick Reservation Dialog */}
      <Dialog open={quickResDialog} onOpenChange={(o) => { if (!o) { setQuickResDialog(false); setShowGuestDropdown(false); } }}>
        <DialogContent className="max-w-lg max-h-[90vh] overflow-y-auto overflow-x-hidden">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <CalendarPlus className="w-5 h-5 text-amber-600" />
              Hızlı Rezervasyon
            </DialogTitle>
            <DialogDescription>
              {quickResRoom ? `Oda ${quickResRoom.room_number} - ${quickResRoom.room_type}` : 'Oda bilgisi'}
            </DialogDescription>
          </DialogHeader>
          {quickResRoom && (
            <div className="space-y-4">
              {/* Guest search field */}
              <div>
                <Label className="text-sm font-medium">Misafir *</Label>
                {selectedGuest ? (
                  <div className="mt-1 flex items-center gap-2 bg-sky-50 border border-sky-200 rounded-md p-2.5" data-testid="quick-res-selected-guest">
                    <UserCheck className="w-4 h-4 text-sky-600 flex-shrink-0" />
                    <div className="flex-1 min-w-0">
                      <p className="text-sm font-medium text-sky-900 truncate">{selectedGuest.name}</p>
                      <p className="text-xs text-sky-600 truncate">
                        {selectedGuest.email && !selectedGuest.email.includes('placeholder') ? selectedGuest.email : ''}
                        {selectedGuest.phone ? (selectedGuest.email && !selectedGuest.email.includes('placeholder') ? ' | ' : '') + selectedGuest.phone : ''}
                        {selectedGuest.total_stays > 0 && ` | ${selectedGuest.total_stays} konaklama`}
                      </p>
                    </div>
                    <Button
                      variant="ghost"
                      size="sm"
                      className="h-6 w-6 p-0 text-sky-400 hover:text-sky-600 hover:bg-sky-100"
                      onClick={handleClearGuest}
                      data-testid="quick-res-clear-guest"
                    >
                      &times;
                    </Button>
                  </div>
                ) : (
                  <div className="relative mt-1">
                    <div className="relative">
                      <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-4 h-4 text-slate-400" />
                      <Input
                        value={guestSearchQuery}
                        onChange={(e) => handleGuestSearch(e.target.value)}
                        onFocus={() => { if (guestSearchResults.length > 0) setShowGuestDropdown(true); }}
                        placeholder="Misafir ara veya yeni isim gir..."
                        className="pl-9"
                        autoFocus
                        data-testid="quick-res-guest-search"
                      />
                      {guestSearchLoading && (
                        <span className="absolute right-2.5 top-1/2 -translate-y-1/2 w-4 h-4 border-2 border-amber-500 border-t-transparent rounded-full animate-spin" />
                      )}
                    </div>

                    {/* Search results dropdown */}
                    {showGuestDropdown && guestSearchResults.length > 0 && (
                      <div
                        className="absolute z-50 w-full mt-1 bg-white border border-gray-200 rounded-md shadow-lg max-h-48 overflow-y-auto"
                        data-testid="quick-res-guest-dropdown"
                      >
                        {guestSearchResults.map((g) => (
                          <button
                            key={g.id}
                            type="button"
                            className="w-full text-left px-3 py-2 hover:bg-amber-50 border-b border-slate-50 last:border-b-0 transition-colors"
                            onClick={() => handleSelectGuest(g)}
                            data-testid={`quick-res-guest-option-${g.id}`}
                          >
                            <div className="flex items-center gap-2">
                              <UserCheck className="w-3.5 h-3.5 text-sky-500 flex-shrink-0" />
                              <div className="min-w-0">
                                <p className="text-sm font-medium text-slate-900 truncate">
                                  {g.name}
                                  {g.vip_status && <span className="ml-1 text-amber-500 text-xs">VIP</span>}
                                </p>
                                <p className="text-xs text-slate-500 truncate">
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
                        <div className="flex items-center gap-2 text-slate-500">
                          <UserPlus className="w-3.5 h-3.5" />
                          <span className="text-sm">"{guestSearchQuery.trim()}" yeni misafir olarak eklenecek</span>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>

              <WhatsAppConsent open={quickResDialog} identity={selectedGuest?.id || guestSearchQuery}
                phone={quickResForm.guest_phone} value={quickResForm.whatsapp_consent}
                onChange={value => setQuickResForm(prev => ({ ...prev, whatsapp_consent: value, whatsapp_consent_phone: value ? prev.guest_phone : '' }))} />
              {!selectedGuest && guestSearchQuery.trim().length >= 2 && (
                <div className="grid grid-cols-2 gap-3 rounded-lg border border-slate-200 bg-slate-50 p-3">
                  <div>
                    <Label htmlFor="quick-res-phone" className="text-xs">Telefon</Label>
                    <Input
                      id="quick-res-phone"
                      value={quickResForm.guest_phone || ''}
                      onChange={e => setQuickResForm(f => ({ ...f, guest_phone: e.target.value }))}
                      placeholder="05xx..."
                    />
                  </div>
                  <div>
                    <Label htmlFor="quick-res-id-number" className="text-xs">T.C. / Pasaport</Label>
                    <Input
                      id="quick-res-id-number"
                      value={quickResForm.guest_id_number || ''}
                      onChange={e => setQuickResForm(f => ({ ...f, guest_id_number: e.target.value }))}
                      placeholder="Kimlik numarası"
                    />
                  </div>
                  <div className="col-span-2">
                    <Label htmlFor="quick-res-email" className="text-xs">E-posta</Label>
                    <Input
                      id="quick-res-email"
                      type="email"
                      value={quickResForm.guest_email || ''}
                      onChange={e => setQuickResForm(f => ({ ...f, guest_email: e.target.value }))}
                      placeholder="ornek@eposta.com"
                    />
                  </div>
                  <p className="col-span-2 text-[11px] text-slate-500">
                    Aynı kimlik, telefon veya e-posta varsa mevcut misafir kartı kullanılır.
                  </p>
                </div>
              )}

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <Label className="text-sm font-medium">Giriş Tarihi *</Label>
                  <Input
                    type="date"
                    value={quickResForm.check_in}
                    onChange={(e) => setQuickResForm(f => ({ ...f, check_in: e.target.value }))}
                    className="mt-1"
                    data-testid="quick-res-check-in"
                  />
                </div>
                <div>
                  <Label className="text-sm font-medium">Çıkış Tarihi *</Label>
                  <Input
                    type="date"
                    value={quickResForm.check_out}
                    onChange={(e) => setQuickResForm(f => ({ ...f, check_out: e.target.value }))}
                    className="mt-1"
                    data-testid="quick-res-check-out"
                  />
                </div>
              </div>
              <div>
                <Label className="text-sm font-medium">Toplam Fiyat *</Label>
                <Input
                  {...moneyInputProps}
                  value={quickResForm.total_amount}
                  onChange={(e) => setQuickResForm(f => ({ ...f, total_amount: e.target.value, price_edited: true }))}
                  placeholder="Örn. 150,74"
                  className="mt-1"
                  data-testid="quick-res-total-amount"
                />
                {!quickResForm.price_edited && quickResForm.total_amount && <p className="mt-1 text-xs text-slate-500">Odanın kayıtlı gecelik fiyatından hesaplandı; değiştirebilirsiniz.</p>}
              </div>
              <Button
                className="w-full pms-primary-action bg-amber-600 hover:bg-amber-700 text-white"
                onClick={handleQuickResSubmit}
                disabled={quickResLoading}
                data-testid="quick-res-submit"
              >
                {quickResLoading ? (
                  <span className="flex items-center gap-2">
                    <span className="w-4 h-4 border-2 border-white border-t-transparent rounded-full animate-spin" />
                    Oluşturuluyor…
                  </span>
                ) : (
                  <span className="flex items-center gap-2">
                    <CalendarPlus className="w-4 h-4" />
                    {interfaceLabel("cm.components_calendar_CalendarDialogs.rezervasyon_olustur", "Rezervasyon Olustur")}
                  </span>
                )}
              </Button>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {bookingConflict && (
        <BookingConflictDialog
          conflict={bookingConflict}
          open={!!bookingConflict}
          onClose={() => setBookingConflict(null)}
          onPickAlternative={(room) => {
            setQuickResRoom(room);
            setBookingConflict(null);
            toast.info(`Oda ${room.room_number} seçildi. Rezervasyonu yeniden onaylayın.`);
          }}
        />
      )}
    </div>
  );
};

export default RoomsTab;

/** Smart Dirty Room Decision sub-component */
function DirtyRoomDecision({ room, guestInfo, allRooms, onForceCheckIn, onAssignAlternative, onCancel }) {
  const { t } = useTranslation();
  const sameTypeClean = (allRooms || []).filter(
    r => r.status === 'available' && r.room_type === room.room_type && String(r.room_number) !== String(room.room_number)
  );
  const estimatedCleanMin = room.status === 'cleaning' ? 8 : 15;

  return (
    <div className="space-y-4" data-testid="dirty-room-decision">
      {/* Current situation */}
      <div className="bg-amber-50 border border-amber-200 rounded-lg p-3">
        <div className="flex justify-between items-center mb-1.5">
          <span className="text-sm font-bold text-amber-900">Oda {room.room_number}</span>
          <Badge className="bg-amber-100 text-amber-800 border border-amber-200 text-[10px]">{room.status === 'cleaning' ? t('pms.roomActions.statusCleaning', 'Temizleniyor') : t('pms.roomActions.statusDirty', 'Kirli')}</Badge>
        </div>
        <p className="text-sm text-amber-700">{guestInfo.guest_name}</p>
        <div className="mt-2 flex items-center gap-2 text-xs text-amber-600">
          <span className="flex items-center gap-1">
            <span className="w-2 h-2 rounded-full bg-amber-400 animate-pulse" />
            Tahmini temizlik: ~{estimatedCleanMin} dk
          </span>
        </div>
      </div>

      {/* Alternative rooms */}
      {sameTypeClean.length > 0 && (
        <div className="space-y-2">
          <p className="text-xs font-semibold text-slate-600 uppercase tracking-wider">Alternatif Odalar ({room.room_type})</p>
          <div className="space-y-1.5">
            {sameTypeClean.slice(0, 3).map(alt => (
              <div
                key={alt.id}
                className="flex items-center justify-between bg-emerald-50 border border-emerald-200 rounded-lg px-3 py-2 hover:bg-emerald-100 transition-colors"
                data-testid={`alt-room-${alt.room_number}`}
              >
                <div className="flex items-center gap-2">
                  <div className="w-8 h-8 rounded-md bg-emerald-100 flex items-center justify-center">
                    <BedDouble className="w-4 h-4 text-emerald-700" />
                  </div>
                  <div>
                    <span className="text-sm font-semibold text-emerald-800">Oda {alt.room_number}</span>
                    <span className="text-[10px] text-emerald-600 ml-2">Kat {alt.floor}</span>
                  </div>
                </div>
                <Button
                  size="sm"
                  className="h-7 text-xs bg-emerald-600 hover:bg-emerald-700 text-white"
                  onClick={() => onAssignAlternative(alt)}
                  data-testid={`assign-alt-${alt.room_number}`}
                >
                  Bu Odaya Ata
                </Button>
              </div>
            ))}
          </div>
        </div>
      )}

      {sameTypeClean.length === 0 && (
        <div className="bg-slate-50 border border-slate-200 rounded-lg p-3 text-center">
          <p className="text-xs text-slate-500">Aynı tipte boş oda yok. Bekle ve temizle seçeneğini kullanın.</p>
        </div>
      )}

      {/* Actions */}
      <div className="flex gap-2 pt-1">
        <Button
          className="flex-1 bg-amber-600 hover:bg-amber-700 text-white"
          onClick={onForceCheckIn}
          data-testid="dirty-room-checkin-btn"
        >
          <SprayCan className="w-4 h-4 mr-1" />
          Temizle ve Giriş Yap
        </Button>
        <Button variant="outline" onClick={onCancel} data-testid="dirty-room-cancel-btn">
          Bekle
        </Button>
      </div>
    </div>
  );
}
