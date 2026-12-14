import { interfaceLabel } from '@/utils/interfaceLabel';
import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import React, { Suspense, lazy, useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import axios from 'axios';
import { toast } from 'sonner';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { performCheckin } from '@/utils/offlineCheckin';
import { performCheckout } from '@/utils/offlineCheckout';
import { RESERVATION_EDIT_LOCK_HEADER, withReservationEditLock } from '@/lib/reservationEditLockManager';
import { getCheckoutErrorMessage } from '@/utils/pmsCheckout';
import { bookingRef } from '@/pages/reservation-detail/helpers';
import { 
  ArrowLeft, 
  Users, 
  CheckCircle, 
  XCircle,
  Clock,
  Bed,
  RefreshCw,
  UserPlus,
  Calendar,
  Search,
  AlertCircle,
  DollarSign,
  Filter,
  Star,
  Home,
  Camera,
  CreditCard,
  QrCode,
  Key,
  ChevronDown,
  ChevronUp
} from 'lucide-react';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import useMediaCapture from '@/hooks/useMediaCapture';
import { useTranslation } from 'react-i18next';

import { confirmDialog } from '@/lib/dialogs';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { hasEffectivePermission } from '@/utils/moduleAccess';
import ArrivalPreparation from '@/components/pms/ArrivalPreparation';
import ArrivalQueue from '@/components/pms/ArrivalQueue';

const ReservationDetailModal = lazy(() => import('@/pages/ReservationDetailModal'));

const MobileFrontDesk = ({ user }) => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [loading, setLoading] = useState(true);
  const [arrivalsView, setArrivalsView] = useState('');
  const [reservationId, setReservationId] = useState(null);
  const [businessDay, setBusinessDay] = useState(null);
  const [inHouse, setInHouse] = useState(null);
  const [bookingPicker, setBookingPicker] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  const [reservationsModalOpen, setReservationsModalOpen] = useState(false);
  const [roomStatusModalOpen, setRoomStatusModalOpen] = useState(false);
  const [allBookings, setAllBookings] = useState(null);
  const [allRooms, setAllRooms] = useState([]);
  const [guestAlertsModalOpen, setGuestAlertsModalOpen] = useState(false);
  const [feeCalculatorModalOpen, setFeeCalculatorModalOpen] = useState(false);
  const [roomFilterModalOpen, setRoomFilterModalOpen] = useState(false);
  const [guestAlerts, setGuestAlerts] = useState([]);
  const [selectedBookingForFee, setSelectedBookingForFee] = useState(null);
  const [calculatedFees, setCalculatedFees] = useState(null);
  const [roomFilters, setRoomFilters] = useState({ bed_type: '', floor: '', status: '' });
  const [filteredRooms, setFilteredRooms] = useState([]);
  
  // NEW FEATURES STATE
  const [searchModalOpen, setSearchModalOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState([]);
  const [roomAssignModalOpen, setRoomAssignModalOpen] = useState(false);
  const [selectedBookingForRoom, setSelectedBookingForRoom] = useState(null);
  const [availableRooms, setAvailableRooms] = useState([]);
  const [assigningRoom, setAssigningRoom] = useState(false);
  const [passportScanModalOpen, setPassportScanModalOpen] = useState(false);
  const [selectedBookingForPassport, setSelectedBookingForPassport] = useState(null);
  const [passportPreview, setPassportPreview] = useState(null);
  const [passportFile, setPassportFile] = useState(null);
  const [passportBase64, setPassportBase64] = useState(null);
  const [passportProcessing, setPassportProcessing] = useState(false);
  const [keycardModalOpen, setKeycardModalOpen] = useState(false);
  const [selectedBookingForKeycard, setSelectedBookingForKeycard] = useState(null);
  const [keycardType, setKeycardType] = useState('physical');

  const { uploadMedia: uploadDocument, uploading: passportUploading } = useMediaCapture();
  
  // COLLAPSIBLE STATE
  const [arrivalsExpanded, setArrivalsExpanded] = useState(false);
  const [departuresExpanded, setDeparturesExpanded] = useState(false);
  const todayArrivals = businessDay?.arrivals ?? [];
  const todayDepartures = businessDay?.departures ?? [];

  useEffect(() => {
    loadData();
  }, []);

  const loadData = async () => {
    try {
      setLoading(true);
      
      const [businessDayRes, inHouseRes, roomsRes, bookingsRes] = await Promise.all([
        axios.get('/frontdesk/business-day').catch(() => null),
        axios.get('/unified/in-house').catch(() => null),
        axios.get('/housekeeping/room-status').catch(() => null),
        axios.get('/pms/bookings').catch(() => null)
      ]);

      const bookings = bookingsRes?.data;
      const rows = Array.isArray(bookings) ? bookings : bookings?.bookings;
      // The default historical page can be filled by far-future test stays.
      // Always retain the server's current operation context, without refetching or duplicating bookings.
      const currentRows = [...(inHouseRes?.data?.in_house || []),
        ...(businessDayRes?.data?.arrivals || []), ...(businessDayRes?.data?.departures || [])];
      const current = new Map();
      for (const row of [...currentRows, ...(Array.isArray(rows) ? rows : [])]) {
        if (row.id) current.set(row.id, { ...row, ...(current.get(row.id) || {}) });
      }
      setAllBookings(Array.isArray(rows) ? [...current.values()] : null);
      
      const snapshot = businessDayRes?.data;
      setBusinessDay(snapshot?.business_date ? snapshot : null);
      setInHouse(inHouseRes?.data ?? null);
      setAllRooms(roomsRes?.data?.rooms ?? []);
      if (!roomsRes) toast.error('Oda durumları yüklenemedi');
    } catch (error) {
      console.error('Failed to load front desk data:', error);
      toast.error('Yükleme');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  const handleRefresh = () => {
    setRefreshing(true);
    loadData();
  };

  const chooseBooking = (title, bookings, onSelect) => {
    setBookingPicker({ title, bookings, onSelect });
  };

  const handleCheckIn = async (bookingId) => {
    try {
      const result = await performCheckin(bookingId, {
        onlineRequest: () => withReservationEditLock(bookingId, (lock) => axios.post(
          `/frontdesk/checkin/${bookingId}`, null,
          { headers: { [RESERVATION_EDIT_LOCK_HEADER]: lock.lockId } },
        )),
      });
      if (result.offlineQueued) {
        toast.info("Cevrimdisi: check-in kuyruga alındı, bağlantı gelince gonderilecek.");
      } else {
        toast.success("Check-in tamamlandı");
      }
      loadData();
    } catch (error) {
      toast.error(getCheckoutErrorMessage(error, 'Giriş yapılamadı.'));
    }
  };

  const handleCheckOut = async (bookingId) => {
    try {
      // Mobil liste görünümünde bakiye alanı yok → bilinmeyen bakiye güvenli
      // tarafta "açık" sayılır: çevrimdışı çıkış kuyruğa ALINMAZ (ödeme asla
      // çevrimdışı). Çevrimiçi çıkış davranışı aynen korunur; backend 402 guard.
      const result = await performCheckout(bookingId, {
        onlineRequest: () => withReservationEditLock(bookingId, (lock) => axios.post(
          `/frontdesk/checkout/${bookingId}`, null,
          { headers: { [RESERVATION_EDIT_LOCK_HEADER]: lock.lockId } },
        )),
      });
      if (result.blocked) {
        toast.error('Çevrimdışı çıkış yapılamıyor: bakiye doğrulanamadı. Lütfen bağlantı sağlayın.');
        return;
      }
      toast.success(interfaceLabel("interfaceCopy.CheckOut", "Check-out"));
      loadData();
    } catch (error) {
      if (error.response?.status === 402) {
        toast.error('Açık bakiye var. Lütfen önce ödeme alınız.');
      } else {
        toast.error(getCheckoutErrorMessage(error, 'Çıkış yapılamadı.'));
      }
    }
  };

  const handleNoShow = async (booking) => {
    const guestLabel = booking.guest_name || `Rezervasyon ${booking.id.slice(0, 8)}`;
    if (!await confirmDialog({ message: `"${guestLabel}" no-show olarak işaretlensin mi?`, variant: 'danger' })) return;
    try {
      const { data } = await axios.post('/frontdesk/mobile/process-no-show', { booking_id: booking.id });
      const fee = data?.no_show_fee;
      toast.success(fee > 0
        ? `No-show işlendi • ücret: ${formatCurrency(fee, booking.currency || cachedTenantCurrency())}`
        : 'No-show işlendi');
      loadData();
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || 'No-show işlenemedi'));
    }
  };

  const loadGuestAlerts = async () => {
    try {
      const res = await axios.get('/frontdesk/guest-alerts');
      setGuestAlerts(res.data.alerts || []);
      setGuestAlertsModalOpen(true);
    } catch (error) {
      toast.error('Uyarılar');
    }
  };

  const calculateFees = async (booking, earlyTime, lateTime) => {
    try {
      const res = await axios.post('/frontdesk/calculate-early-late-fees', {
        booking_id: booking.id,
        early_checkin_time: earlyTime,
        late_checkout_time: lateTime
      });
      setCalculatedFees(res.data);
    } catch (error) {
      toast.error('Hesaplama');
    }
  };

  const loadFilteredRooms = async (filters) => {
    try {
      const params = new URLSearchParams();
      if (filters.bed_type) params.append('bed_type', filters.bed_type);
      if (filters.floor) params.append('floor', filters.floor);
      if (filters.status) params.append('status', filters.status);
      
      const res = await axios.get(`/frontdesk/rooms-with-filters?${params.toString()}`);
      setFilteredRooms(res.data.rooms || []);
    } catch (error) {
      toast.error('Filtre');
    }
  };

  // NEW FEATURE 1: RESERVATION SEARCH
  const handleSearch = async () => {
    try {
      const exactReference = searchQuery.trim().toUpperCase();
      const localMatches = (allBookings || []).filter(row => bookingRef(row).toUpperCase() === exactReference);
      if (exactReference && localMatches.length) {
        setSearchResults(localMatches);
        toast.success(`${localMatches.length} rezervasyon bulundu`);
        return;
      }
      const params = new URLSearchParams();
      if (searchQuery) params.append('query', searchQuery);
      
      const res = await axios.get(`/reservations/search?${params.toString()}`);
      setSearchResults(res.data.bookings || []);
      toast.success(`${res.data.count} rezervasyon bulundu`);
    } catch (error) {
      toast.error('Arama başarısız');
    }
  };

  // NEW FEATURE 2: ROOM ASSIGNMENT
  const openRoomAssignment = async (booking) => {
    try {
      const { data } = await axios.get(`/bookings/${booking.id}/available-rooms`);
      setSelectedBookingForRoom(booking);
      setAvailableRooms((data.available_rooms ?? []).filter(room => room.is_same_type));
      setRoomAssignModalOpen(true);
    } catch (error) {
      toast.error('Müsait odalar yüklenemedi');
    }
  };

  const assignRoom = async (room) => {
    setAssigningRoom(true);
    try {
      const idempotencyKey = globalThis.crypto?.randomUUID?.() || `mobile-room-${selectedBookingForRoom.id}-${room.id}-${Date.now()}`;
      await axios.put(`/pms/bookings/${selectedBookingForRoom.id}`, {
        room_id: room.id,
      }, {
        headers: { 'Idempotency-Key': idempotencyKey }
      });
      toast.success('Oda atandı');
      setRoomAssignModalOpen(false);
      loadData();
    } catch (error) {
      const detail = error.response?.data?.detail;
      toast.error(displayErrorMessage((typeof detail === 'object' && detail?.message) || (typeof detail === 'string' ? detail : 'Oda atanamadı')));
    } finally {
      setAssigningRoom(false);
    }
  };

  // NEW FEATURE 3: PASSPORT SCAN
  const openPassportScan = (booking) => {
    resetPassportCaptureState();
    setSelectedBookingForPassport(booking);
    setPassportScanModalOpen(true);
  };

  const resetPassportCaptureState = () => {
    setPassportPreview(null);
    setPassportFile(null);
    setPassportBase64(null);
    setPassportProcessing(false);
  };

  const handlePassportModalChange = (open) => {
    setPassportScanModalOpen(open);
    if (!open) {
      resetPassportCaptureState();
      setSelectedBookingForPassport(null);
    }
  };

  const handlePassportScan = async () => {
    if (!passportFile || !passportBase64 || !selectedBookingForPassport) {
      toast.error('Lütfen kimlik fotoğrafı ekleyin');
      return;
    }

    try {
      setPassportProcessing(true);
      const metadata = {
        booking_id: selectedBookingForPassport.id,
        guest_name: selectedBookingForPassport.guest_name,
        document_type: 'passport',
        captured_at: new Date().toISOString()
      };

      const result = await uploadDocument({
        file: passportFile,
        module: 'frontdesk',
        entityId: selectedBookingForPassport.id,
        mediaType: 'document',
        qaRequired: true,
        metadata
      });

      if (result.offlineQueued) {
        toast.message('Kimlik fotoğrafı sıraya alındı', {
          description: 'Bağlantı sağlandığında otomatik yüklenecek.'
        });
        setPassportScanModalOpen(false);
        return;
      }

      const res = await axios.post('/frontdesk/passport-scan', {
        booking_id: selectedBookingForPassport.id,
        image_data: passportBase64
      });

      toast.success('Kimlik okundu');
      if (res.data.extracted_data) {
        toast.info(
          `${res.data.extracted_data.name || ''} ${res.data.extracted_data.surname || ''}`.trim()
        );
      }

      setPassportScanModalOpen(false);
    } catch (error) {
      console.error('Passport scan failed', error);
      toast.error('Kimlik okunamadı');
    } finally {
      setPassportProcessing(false);
    }
  };

  const handlePassportFileChange = (e) => {
    const file = e.target.files[0];
    if (!file) {
      resetPassportCaptureState();
      return;
    }

    setPassportFile(file);
    const reader = new FileReader();
    reader.onloadend = () => {
      setPassportPreview(reader.result);
      const base64String = reader.result?.split(',')[1];
      setPassportBase64(base64String || null);
    };
    reader.readAsDataURL(file);
  };

  // NEW FEATURE 4: KEYCARD ISSUE
  const openKeycardModal = (booking) => {
    setSelectedBookingForKeycard(booking);
    setKeycardModalOpen(true);
  };

  const issueKeycard = async () => {
    try {
      const res = await axios.post('/keycard/issue', {
        booking_id: selectedBookingForKeycard.id,
        card_type: keycardType,
        validity_hours: 48
      });
      toast.success(`${keycardType === 'physical' ? 'Fiziksel' : keycardType === 'mobile' ? 'Mobil' : 'QR'} kart basıldı`);
      toast.info(`Kart No: ${res.data.card_data}`);
      setKeycardModalOpen(false);
    } catch (error) {
      toast.error('Kart basılamadı');
    }
  };

  if (loading) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center">
        <div className="text-center">
          <RefreshCw className="w-8 h-8 animate-spin text-green-600 mx-auto mb-2" />
          <p className="text-gray-600">{t("common.loading")}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-background pb-20">
      {/* Header */}
      <div className="mobile-module-header p-4 sticky top-0 z-50">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center space-x-3">
            <Button
              aria-label="Geri"
              title="Geri"
              variant="ghost"
              size="sm"
              onClick={() => navigate('/mobile')}
              className="text-foreground hover:bg-accent p-2"
            >
              <ArrowLeft className="w-5 h-5" />
            </Button>
            <div>
              <h1 className="text-xl font-bold">{t("nav.frontDesk")}</h1>
              <p className="text-xs text-muted-foreground">Front Desk Dashboard</p>
            </div>
          </div>
          <div className="flex items-center space-x-2">
            <Button
              aria-label="Ana Sayfa"
              variant="ghost"
              size="sm"
              onClick={() => navigate('/')}
              className="text-foreground hover:bg-accent p-2"
              title="Ana Sayfa"
            >
              <Home className="w-5 h-5" />
            </Button>
            <Button
              aria-label="Yenile"
              title="Yenile"
              variant="ghost"
              size="sm"
              onClick={handleRefresh}
              disabled={refreshing}
              className="text-foreground hover:bg-accent p-2"
            >
              <RefreshCw className={`w-5 h-5 ${refreshing ? 'animate-spin' : ''}`} />
            </Button>
          </div>
        </div>
      </div>

      <div className="p-4 space-y-4">
        {businessDay ? (
          <p className="text-sm text-gray-600">PMS iş günü · {businessDay.business_date.split('-').reverse().join('.')}</p>
        ) : (
          <p role="alert" className="text-sm text-amber-800">İş günü bilgileri yüklenemedi. Yenileyip tekrar deneyin.</p>
        )}
        {businessDay && hasEffectivePermission(user, 'checkin') && <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={() => setArrivalsView('preparation')}>{t('arrivalPreparation.title')}</Button>
          <Button variant="outline" size="sm" onClick={() => setArrivalsView('queue')}>{t('arrivalQueue.title')}</Button>
        </div>}
        {arrivalsView === 'preparation' && <ArrivalPreparation initialDay={businessDay?.business_date}
          onClose={() => setArrivalsView('')} onOpenQueue={() => setArrivalsView('queue')}
          onOpenBooking={id => { setArrivalsView(''); setReservationId(id); }} />}
        {arrivalsView === 'queue' && <ArrivalQueue
          onClose={() => setArrivalsView('')} onOpenBooking={id => { setArrivalsView(''); setReservationId(id); }} />}
        {reservationId && <Suspense fallback={null}>
          <ReservationDetailModal bookingId={reservationId} allBookings={allBookings || []}
            onClose={() => setReservationId(null)} onOperationComplete={loadData} />
        </Suspense>}
        {/* Quick Action Buttons - Row 1 */}
        <div className="grid grid-cols-4 gap-2">
          <Button
            size="sm"
            className="h-16 flex flex-col items-center justify-center bg-green-600 hover:bg-green-700 text-white p-1"
            disabled={!businessDay}
            onClick={() => chooseBooking('Giriş yapılacak rezervasyonu seçin', todayArrivals, booking => handleCheckIn(booking.id))}
          >
            <CheckCircle className="w-5 h-5 mb-1" />
            <span className="text-[10px] font-medium">Check-In</span>
          </Button>
          
          <Button
            size="sm"
            className="h-16 flex flex-col items-center justify-center bg-amber-600 hover:bg-amber-700 text-white p-1"
            disabled={!businessDay}
            onClick={() => chooseBooking('Çıkış yapılacak rezervasyonu seçin', todayDepartures, booking => handleCheckOut(booking.id))}
          >
            <XCircle className="w-5 h-5 mb-1" />
            <span className="text-[10px] font-medium">Check-Out</span>
          </Button>
          
          <Button
            size="sm"
            className="h-16 flex flex-col items-center justify-center bg-blue-600 hover:bg-blue-700 text-white p-1"
            onClick={() => navigate('/walkin')}
          >
            <UserPlus className="w-5 h-5 mb-1" />
            <span className="text-[10px] font-medium">{interfaceLabel("pms.walkIn", "Walk-In")}</span>
          </Button>
          
          <Button
            size="sm"
            className="h-16 flex flex-col items-center justify-center bg-red-600 hover:bg-red-700 text-white p-1"
            disabled={!businessDay}
            onClick={() => chooseBooking('No-show işaretlenecek rezervasyonu seçin',
              todayArrivals.filter(booking => booking.status === 'confirmed'), handleNoShow)}
          >
            <AlertCircle className="w-5 h-5 mb-1" />
            <span className="text-[10px] font-medium">{interfaceLabel("interfaceCopy.NoShow", "No-Show")}</span>
          </Button>
        </div>

        {/* NEW FEATURES - Row 2 */}
        <div className="grid grid-cols-4 gap-2">
          <Button
            size="sm"
            className="h-16 flex flex-col items-center justify-center bg-indigo-600 hover:bg-indigo-700 text-white p-1"
            onClick={() => setSearchModalOpen(true)}
          >
            <Search className="w-5 h-5 mb-1" />
            <span className="text-[10px] font-medium">Arama</span>
          </Button>
          
          <Button
            size="sm"
            className="h-16 flex flex-col items-center justify-center bg-indigo-600 hover:bg-indigo-700 text-white p-1"
            disabled={!businessDay}
            onClick={() => chooseBooking('Oda atanacak rezervasyonu seçin', todayArrivals, openRoomAssignment)}
          >
            <Home className="w-5 h-5 mb-1" />
            <span className="text-[10px] font-medium">Oda Ata</span>
          </Button>
          
          <Button
            size="sm"
            className="h-16 flex flex-col items-center justify-center bg-teal-600 hover:bg-teal-700 text-white p-1"
            disabled={!businessDay}
            onClick={() => chooseBooking('Kimliği alınacak rezervasyonu seçin', todayArrivals, openPassportScan)}
          >
            <Camera className="w-5 h-5 mb-1" />
            <span className="text-[10px] font-medium">Kimlik</span>
          </Button>
          
          <Button
            size="sm"
            className="h-16 flex flex-col items-center justify-center bg-cyan-600 hover:bg-cyan-700 text-white p-1"
            onClick={() => {
              if (Array.isArray(inHouse?.in_house)) chooseBooking('Kart basılacak rezervasyonu seçin', inHouse.in_house, openKeycardModal);
              else toast.error('Konaklayan misafirler yüklenemedi. Yenileyip tekrar deneyin.');
            }}
          >
            <Key className="w-5 h-5 mb-1" />
            <span className="text-[10px] font-medium">Kart Bas</span>
          </Button>
        </div>

        {/* Quick Stats */}
        <div className="grid grid-cols-2 gap-3">
          <Card className="bg-gradient-to-br from-blue-50 to-blue-100 border-blue-200">
            <CardContent className="p-4">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-xs text-blue-600 font-medium">İŞ GÜNÜ GELİŞ</p>
                  <p className="text-3xl font-bold text-blue-700">{businessDay?.today_checkins ?? '—'}</p>
                </div>
                <UserPlus className="w-10 h-10 text-blue-300" />
              </div>
            </CardContent>
          </Card>

          <Card className="bg-gradient-to-br from-amber-50 to-amber-100 border-amber-200">
            <CardContent className="p-4">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-xs text-amber-600 font-medium">İŞ GÜNÜ ÇIKIŞ</p>
                  <p className="text-3xl font-bold text-amber-700">{businessDay?.today_checkouts ?? '—'}</p>
                </div>
                <XCircle className="w-10 h-10 text-amber-300" />
              </div>
            </CardContent>
          </Card>

          <Card className="bg-gradient-to-br from-green-50 to-green-100 border-green-200">
            <CardContent className="p-4">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-xs text-green-600 font-medium">KONAKLAYANLAR</p>
                  <p className="text-3xl font-bold text-green-700">{inHouse?.count ?? '—'}</p>
                </div>
                <Users className="w-10 h-10 text-green-300" />
              </div>
            </CardContent>
          </Card>

          <Card className="bg-gradient-to-br from-indigo-50 to-indigo-100 border-indigo-200">
            <CardContent className="p-4">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-xs text-indigo-600 font-medium">BOŞ ODALAR</p>
                  <p className="text-3xl font-bold text-indigo-700">{businessDay?.available_rooms ?? '—'}</p>
                </div>
                <Bed className="w-10 h-10 text-indigo-300" />
              </div>
            </CardContent>
          </Card>
        </div>

        {/* Today's Arrivals - Collapsible */}
        <Card>
          <CardHeader 
            className="pb-3 cursor-pointer hover:bg-gray-50 transition-colors"
            onClick={() => setArrivalsExpanded(!arrivalsExpanded)}
          >
            <CardTitle className="text-lg flex items-center justify-between">
              <div className="flex items-center">
                <UserPlus className="w-5 h-5 mr-2 text-blue-600" />
                Giriş Bekleyenler {businessDay && `(${todayArrivals.length})`}
              </div>
              {arrivalsExpanded ? (
                <ChevronUp className="w-5 h-5 text-gray-400" />
              ) : (
                <ChevronDown className="w-5 h-5 text-gray-400" />
              )}
            </CardTitle>
          </CardHeader>
          {arrivalsExpanded && (
            <CardContent className="space-y-2">
              {todayArrivals.length === 0 ? (
                <p className="text-gray-500 text-center py-4">{businessDay ? 'Giriş bekleyen rezervasyon yok' : 'Giriş listesi yüklenemedi'}</p>
              ) : (
                todayArrivals.map((booking) => (
                  <div key={booking.id} className="flex items-center justify-between p-3 bg-blue-50 rounded-lg border border-blue-200">
                    <div className="flex-1">
                      <p className="font-bold text-gray-900">{booking.guest_name || 'Misafir'}</p>
                      <p className="text-sm text-gray-600">Oda {booking.room_number || 'TBA'}</p>
                      <p className="text-xs text-gray-500">
                        {booking.guests_count || 1} kişi • {booking.check_out}
                      </p>
                    </div>
                    <div className="flex flex-col items-end space-y-2">
                      {booking.source && <Badge className="bg-blue-500 text-xs">{booking.source}</Badge>}
                      <Button
                        size="sm"
                        onClick={() => handleCheckIn(booking.id)}
                        className="bg-green-600 hover:bg-green-700 text-xs px-2 py-1"
                      >
                        <CheckCircle className="w-3 h-3 mr-1" />
                        Check-In
                      </Button>
                    </div>
                  </div>
                ))
              )}
            </CardContent>
          )}
        </Card>

        {/* Today's Departures - Collapsible */}
        <Card>
          <CardHeader 
            className="pb-3 cursor-pointer hover:bg-gray-50 transition-colors"
            onClick={() => setDeparturesExpanded(!departuresExpanded)}
          >
            <CardTitle className="text-lg flex items-center justify-between">
              <div className="flex items-center">
                <XCircle className="w-5 h-5 mr-2 text-amber-600" />
                Çıkış Bekleyenler {businessDay && `(${todayDepartures.length})`}
              </div>
              {departuresExpanded ? (
                <ChevronUp className="w-5 h-5 text-gray-400" />
              ) : (
                <ChevronDown className="w-5 h-5 text-gray-400" />
              )}
            </CardTitle>
          </CardHeader>
          {departuresExpanded && (
            <CardContent className="space-y-2">
              {todayDepartures.length === 0 ? (
                <p className="text-gray-500 text-center py-4">{businessDay ? 'Çıkış bekleyen rezervasyon yok' : 'Çıkış listesi yüklenemedi'}</p>
              ) : (
                todayDepartures.map((booking) => (
                  <div key={booking.id} className="flex items-center justify-between p-3 bg-amber-50 rounded-lg border border-amber-200">
                    <div className="flex-1">
                      <p className="font-bold text-gray-900">{booking.guest_name || 'Misafir'}</p>
                      <p className="text-sm text-gray-600">Oda {booking.room_number || 'N/A'}</p>
                      <p className="text-xs text-gray-500">
                        {booking.guests_count || 1} kişi • {formatCurrency(booking.total_amount, booking.currency || cachedTenantCurrency())}
                      </p>
                    </div>
                    <div className="flex flex-col items-end space-y-2">
                      <Badge className="bg-amber-500 text-xs">Konaklıyor</Badge>
                      <Button
                        size="sm"
                        onClick={() => handleCheckOut(booking.id)}
                        className="bg-red-600 hover:bg-red-700 text-xs px-2 py-1"
                      >
                        <CheckCircle className="w-3 h-3 mr-1" />
                        Check-Out
                      </Button>
                    </div>
                  </div>
                ))
              )}
            </CardContent>
          )}
        </Card>

        {/* Quick Actions */}
        <Card className="bg-gradient-to-r from-green-50 to-blue-50">
          <CardContent className="p-4">
            <div className="grid grid-cols-2 gap-3">
              <Button
                className="h-20 flex flex-col items-center justify-center bg-green-600 hover:bg-green-700"
                onClick={() => setReservationsModalOpen(true)}
              >
                <Calendar className="w-6 h-6 mb-1" />
                <span className="text-xs">{t("pms.bookings")}</span>
              </Button>
              <Button
                className="h-20 flex flex-col items-center justify-center"
                variant="outline"
                onClick={() => setRoomStatusModalOpen(true)}
              >
                <Bed className="w-6 h-6 mb-1" />
                <span className="text-xs">Oda Durumu</span>
              </Button>
              <Button
                className="h-20 flex flex-col items-center justify-center bg-amber-600 hover:bg-amber-700"
                onClick={loadGuestAlerts}
              >
                <Star className="w-6 h-6 mb-1" />
                <span className="text-xs">Misafir Uyarıları</span>
              </Button>
              <Button
                className="h-20 flex flex-col items-center justify-center bg-blue-600 hover:bg-blue-700"
                onClick={() => setFeeCalculatorModalOpen(true)}
              >
                <DollarSign className="w-6 h-6 mb-1" />
                <span className="text-xs">Ücret Hesapla</span>
              </Button>
              <Button
                className="h-20 flex flex-col items-center justify-center bg-indigo-600 hover:bg-indigo-700"
                onClick={() => {
                  setRoomFilterModalOpen(true);
                  loadFilteredRooms(roomFilters);
                }}
              >
                <Filter className="w-6 h-6 mb-1" />
                <span className="text-xs">Oda Filtrele</span>
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Reservations Modal */}
      <Dialog open={Boolean(bookingPicker)} onOpenChange={(open) => !open && setBookingPicker(null)}>
        <DialogContent className="w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{bookingPicker?.title}</DialogTitle>
            <DialogDescription>Misafir adını, oda numarasını ve rezervasyon numarasını kontrol edin.</DialogDescription>
          </DialogHeader>
          {bookingPicker?.bookings.length === 0 && <p className="text-sm text-gray-600">Bu işlem için uygun rezervasyon yok.</p>}
          {bookingPicker?.bookings.map(booking => (
            <Button
              key={booking.id}
              variant="outline"
              className="h-auto min-w-0 flex-col items-start gap-1 whitespace-normal py-2 text-left"
              onClick={() => {
                setBookingPicker(null);
                bookingPicker.onSelect(booking);
              }}
            >
              <span>{booking.guest_name || 'Misafir'}</span>
              <span className="text-xs text-gray-600">
                {booking.room_number ? `Oda ${booking.room_number}` : 'Oda atanmamış'} · {booking.booking_number || booking.confirmation_code || booking.id.slice(0, 8)}
              </span>
            </Button>
          ))}
        </DialogContent>
      </Dialog>

      <Dialog open={reservationsModalOpen} onOpenChange={setReservationsModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center">
              <Calendar className="w-5 h-5 mr-2" />
              Rezervasyonlar{allBookings && ` (${allBookings.length})`}
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-2">
            <p className="text-xs text-slate-600">Güncel konaklayanlar, iş günü giriş/çıkışları ve son yüklenen rezervasyon sayfası. Tüm geçmiş değildir; diğer kayıtlar için Arama'yı kullanın.</p>
            {!allBookings && <p role="alert" className="text-sm text-amber-800">Rezervasyonlar yüklenemedi. Ana ekrandan yenileyip tekrar deneyin.</p>}
            {allBookings?.length === 0 && <p className="text-sm text-slate-600">Rezervasyon bulunamadı.</p>}
            {allBookings?.map((booking) => (
              <div key={booking.id} className="p-3 bg-gray-50 rounded-lg border">
                <div className="flex items-center justify-between mb-2">
                  <p className="font-bold text-gray-900">{booking.guest_name}</p>
                  <Badge className={{
                    'confirmed': 'bg-blue-500',
                    'checked_in': 'bg-green-500',
                    'checked_out': 'bg-gray-500',
                    'cancelled': 'bg-red-500'
                  }[booking.status] || 'bg-gray-500'}>
                    {booking.status}
                  </Badge>
                </div>
                <div className="text-sm text-gray-600">
                  <p>Oda: {booking.room_number || 'TBA'}</p>
                  <p>Giriş: {booking.check_in ? new Date(booking.check_in).toLocaleDateString('tr-TR') : 'N/A'}</p>
                  <p>Çıkış: {booking.check_out ? new Date(booking.check_out).toLocaleDateString('tr-TR') : 'N/A'}</p>
                  <p>Tutar: {formatCurrency(booking.total_amount, booking.currency || cachedTenantCurrency())}</p>
                </div>
              </div>
            ))}
          </div>
        </DialogContent>
      </Dialog>

      {/* Room Status Modal */}
      <Dialog open={roomStatusModalOpen} onOpenChange={setRoomStatusModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center">
              <Bed className="w-5 h-5 mr-2" />
              Oda Durumu ({allRooms.length})
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-2">
            {allRooms.map((room) => (
              <div key={room.id} className="p-3 bg-gray-50 rounded-lg border">
                <div className="flex items-center justify-between">
                  <div>
                    <p className="font-bold text-gray-900">Oda {room.room_number}</p>
                    <p className="text-sm text-gray-600">{room.room_type}</p>
                  </div>
                  <Badge className={{
                    'available': 'bg-green-500',
                    'occupied': 'bg-blue-500',
                    'dirty': 'bg-red-500',
                    'cleaning': 'bg-yellow-500',
                    'inspected': 'bg-indigo-500',
                    'maintenance': 'bg-amber-500'
                  }[room.status] || 'bg-gray-500'}>
                    {room.status}
                  </Badge>
                </div>
              </div>
            ))}
          </div>
        </DialogContent>
      </Dialog>

      {/* Guest Alerts Modal */}
      <Dialog open={guestAlertsModalOpen} onOpenChange={setGuestAlertsModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Misafir Uyarıları ({guestAlerts.length})</DialogTitle>
          </DialogHeader>
          <div className="space-y-2">
            {guestAlerts.length === 0 ? (
              <p className="text-center text-gray-500 py-8">Uyarı yok</p>
            ) : (
              guestAlerts.map((alert, idx) => (
                <Card key={idx} className={`border-2 ${
                  alert.priority === 'high' ? 'border-red-300 bg-red-50' :
                  alert.priority === 'medium' ? 'border-yellow-300 bg-yellow-50' :
                  'border-blue-300 bg-blue-50'
                }`}>
                  <CardContent className="p-3">
                    <div className="flex items-start space-x-2">
                      <span className="text-2xl">{alert.icon}</span>
                      <div className="flex-1">
                        <div className="flex items-center justify-between mb-1">
                          <p className="font-bold text-gray-900">{alert.guest_name}</p>
                          <Badge>{alert.type}</Badge>
                        </div>
                        <p className="text-sm text-gray-700 mb-1">{alert.message}</p>
                        <p className="text-xs text-gray-600">Oda: {alert.room_number}</p>
                      </div>
                    </div>
                  </CardContent>
                </Card>
              ))
            )}
          </div>
        </DialogContent>
      </Dialog>

      {/* Fee Calculator Modal */}
      <Dialog open={feeCalculatorModalOpen} onOpenChange={setFeeCalculatorModalOpen}>
        <DialogContent className="max-w-full w-[95vw]">
          <DialogHeader>
            <DialogTitle>Ücret Hesaplayıcı</DialogTitle>
          </DialogHeader>
          <div className="space-y-4">
            <div>
              <Label>Rezervasyon Seçin</Label>
              <select 
                className="w-full p-2 border rounded mt-1"
                onChange={(e) => {
                  const booking = [...todayArrivals, ...todayDepartures].find(b => b.id === e.target.value);
                  setSelectedBookingForFee(booking);
                  setCalculatedFees(null);
                }}
              >
                <option value="">Seçin...</option>
                {[...todayArrivals, ...todayDepartures].map(booking => (
                  <option key={booking.id} value={booking.id}>
                    {booking.guest_name} - Oda {booking.room_number}
                  </option>
                ))}
              </select>
            </div>

            {selectedBookingForFee && (
              <>
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <Label>Erken Check-in Saati</Label>
                    <Input 
                      type="time" 
                      onChange={(e) => calculateFees(selectedBookingForFee, e.target.value, null)}
                    />
                  </div>
                  <div>
                    <Label>Geç Check-out Saati</Label>
                    <Input 
                      type="time" 
                      onChange={(e) => calculateFees(selectedBookingForFee, null, e.target.value)}
                    />
                  </div>
                </div>

                {calculatedFees && (
                  <Card className="bg-green-50 border-green-200">
                    <CardContent className="p-4">
                      <p className="font-bold text-lg mb-2">Hesaplanan Ücretler:</p>
                      {calculatedFees.early_checkin_fee > 0 && (
                        <div className="mb-2">
                          <p className="text-sm text-gray-700">Erken Check-in:</p>
                          <p className="text-lg font-bold text-green-700">{formatCurrency(calculatedFees.early_checkin_fee, calculatedFees.currency || selectedBookingForFee?.currency || cachedTenantCurrency())}</p>
                          <p className="text-xs text-gray-600">{calculatedFees.early_checkin_reason}</p>
                        </div>
                      )}
                      {calculatedFees.late_checkout_fee > 0 && (
                        <div className="mb-2">
                          <p className="text-sm text-gray-700">Geç Check-out:</p>
                          <p className="text-lg font-bold text-green-700">{formatCurrency(calculatedFees.late_checkout_fee, calculatedFees.currency || selectedBookingForFee?.currency || cachedTenantCurrency())}</p>
                          <p className="text-xs text-gray-600">{calculatedFees.late_checkout_reason}</p>
                        </div>
                      )}
                      <div className="border-t pt-2 mt-2">
                        <p className="text-sm text-gray-700">Toplam Ek Ücret:</p>
                        <p className="text-2xl font-bold text-green-700">{formatCurrency(calculatedFees.total_additional_fees, calculatedFees.currency || selectedBookingForFee?.currency || cachedTenantCurrency())}</p>
                      </div>
                    </CardContent>
                  </Card>
                )}
              </>
            )}
          </div>
        </DialogContent>
      </Dialog>

      {/* Room Filter Modal */}
      <Dialog open={roomFilterModalOpen} onOpenChange={setRoomFilterModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Oda Filtrele</DialogTitle>
          </DialogHeader>
          <div className="space-y-4">
            <div className="grid grid-cols-3 gap-3">
              <div>
                <Label>Yatak Tipi</Label>
                <select 
                  className="w-full p-2 border rounded mt-1"
                  value={roomFilters.bed_type}
                  onChange={(e) => {
                    const newFilters = {...roomFilters, bed_type: e.target.value};
                    setRoomFilters(newFilters);
                    loadFilteredRooms(newFilters);
                  }}
                >
                  <option value="">{t("common.all")}</option>
                  <option value="single">Tek</option>
                  <option value="double">Çift</option>
                  <option value="twin">İkiz</option>
                  <option value="king">King</option>
                  <option value="queen">Queen</option>
                </select>
              </div>
              <div>
                <Label>Kat</Label>
                <Input 
                  type="number"
                  value={roomFilters.floor}
                  onChange={(e) => {
                    const newFilters = {...roomFilters, floor: e.target.value};
                    setRoomFilters(newFilters);
                    loadFilteredRooms(newFilters);
                  }}
                />
              </div>
              <div>
                <Label>Durum</Label>
                <select 
                  className="w-full p-2 border rounded mt-1"
                  value={roomFilters.status}
                  onChange={(e) => {
                    const newFilters = {...roomFilters, status: e.target.value};
                    setRoomFilters(newFilters);
                    loadFilteredRooms(newFilters);
                  }}
                >
                  <option value="">{t("common.all")}</option>
                  <option value="available">{t("housekeeping.available")}</option>
                  <option value="occupied">{t("housekeeping.occupied")}</option>
                  <option value="dirty">{t("housekeeping.dirty")}</option>
                  <option value="cleaning">{t("housekeeping.cleaning")}</option>
                </select>
              </div>
            </div>

            <div className="space-y-2">
              <p className="font-bold">Sonuçlar ({filteredRooms.length})</p>
              {filteredRooms.map((room) => (
                <div key={room.id} className="p-3 bg-gray-50 rounded-lg border">
                  <div className="flex items-center justify-between">
                    <div>
                      <p className="font-bold text-gray-900">Oda {room.room_number}</p>
                      <p className="text-sm text-gray-600">{room.room_type} • {room.bed_type} • Kat {room.floor}</p>
                    </div>
                    <Badge className={{
                      'available': 'bg-green-500',
                      'occupied': 'bg-blue-500',
                      'dirty': 'bg-red-500',
                      'cleaning': 'bg-yellow-500'
                    }[room.status] || 'bg-gray-500'}>
                      {room.status}
                    </Badge>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* NEW FEATURE 1: SEARCH MODAL */}
      <Dialog open={searchModalOpen} onOpenChange={setSearchModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Rezervasyon Ara</DialogTitle>
          </DialogHeader>
          <div className="space-y-4">
            <div className="flex gap-2">
              <Input
                placeholder="Ad, Soyad, Tel, Email veya Rezervasyon No"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onKeyPress={(e) => e.key === 'Enter' && handleSearch()}
              />
              <Button aria-label="Ara" title="Ara" onClick={handleSearch} className="bg-indigo-600">
                <Search className="w-4 h-4" />
              </Button>
            </div>
            
            <p className="text-xs text-slate-600">Kısa RES numarası güncel listedeki kaydı bulur. Eski rezervasyonlar için misafir adı veya kanal rezervasyon numarasıyla arayın.</p>
            <div className="space-y-2">
              {searchResults.length === 0 ? (
                <p className="text-center text-gray-500 py-4">Arama yapın veya sonuç bulunamadı</p>
              ) : (
                searchResults.map(booking => (
                  <Card key={booking.id} className="border-l-4 border-indigo-500">
                    <CardContent className="p-3">
                      <div className="flex justify-between items-start">
                        <div>
                          <p className="font-bold">{booking.guest_name}</p>
                          <p className="text-sm text-gray-600">
                            {booking.check_in} - {booking.check_out}
                          </p>
                          <p className="text-xs text-gray-500">
                            {booking.guest_phone} • {booking.guest_email}
                          </p>
                        </div>
                        <Badge className={
                          booking.status === 'checked_in' ? 'bg-green-500' :
                          booking.status === 'confirmed' ? 'bg-blue-500' :
                          'bg-gray-500'
                        }>
                          {booking.status}
                        </Badge>
                      </div>
                      <div className="flex gap-2 mt-2">
                        {booking.status === 'confirmed' && (
                          <>
                            <Button size="sm" onClick={() => {openRoomAssignment(booking); setSearchModalOpen(false);}}>
                              Oda Ata
                            </Button>
                            <Button size="sm" onClick={() => {openPassportScan(booking); setSearchModalOpen(false);}}>
                              Kimlik Oku
                            </Button>
                          </>
                        )}
                        {booking.status === 'checked_in' && (
                          <Button size="sm" onClick={() => {openKeycardModal(booking); setSearchModalOpen(false);}}>
                            Kart Bas
                          </Button>
                        )}
                      </div>
                    </CardContent>
                  </Card>
                ))
              )}
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* NEW FEATURE 2: ROOM ASSIGNMENT MODAL */}
      <Dialog open={roomAssignModalOpen} onOpenChange={setRoomAssignModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Oda Atama</DialogTitle>
            <DialogDescription>Rezervasyonun fiyatı korunur. Aynı oda tipinden bir oda seçin.</DialogDescription>
          </DialogHeader>
          {selectedBookingForRoom && (
            <div className="space-y-4">
              <Card className="bg-blue-50">
                <CardContent className="p-3">
                  <p className="font-bold">{selectedBookingForRoom.guest_name}</p>
                  <p className="text-sm text-gray-600">
                    {selectedBookingForRoom.check_in} - {selectedBookingForRoom.check_out}
                  </p>
                </CardContent>
              </Card>
              
              <div className="space-y-2">
                <p className="font-semibold">Müsait Odalar:</p>
                {availableRooms.length === 0 ? (
                  <p className="text-center text-gray-500 py-4">Rezervasyonun oda tipinde müsait oda bulunamadı.</p>
                ) : (
                  availableRooms.map(room => (
                    <Button key={room.id} variant="outline" className="w-full h-auto justify-between gap-2 py-3 text-left"
                      disabled={assigningRoom} onClick={() => assignRoom(room)}>
                      <span className="font-bold">Oda {room.room_number}</span>
                      <span className="text-sm text-gray-600">{room.room_type} · {room.floor}. Kat</span>
                    </Button>
                  ))
                )}
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* NEW FEATURE 3: PASSPORT SCAN MODAL */}
      <Dialog open={passportScanModalOpen} onOpenChange={handlePassportModalChange}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Kimlik Okuma</DialogTitle>
          </DialogHeader>
          {selectedBookingForPassport && (
            <div className="space-y-4">
              <Card className="bg-teal-50">
                <CardContent className="p-3">
                  <p className="font-bold">{selectedBookingForPassport.guest_name}</p>
                  <p className="text-sm text-gray-600">
                    {selectedBookingForPassport.check_in}
                  </p>
                </CardContent>
              </Card>
              
              <div className="space-y-3">
                <Label>Kimlik/Pasaport Fotoğrafı</Label>
                <Input 
                  type="file" 
                  accept="image/*" 
                  capture="environment"
                  onChange={handlePassportFileChange}
                  className="cursor-pointer"
                />
                
                {passportPreview && (
                  <div className="relative">
                    <img 
                      src={passportPreview} 
                      alt="Passport" 
                      className="w-full rounded border"
                    />
                  </div>
                )}
                
                <Button 
                  className="w-full bg-teal-600 hover:bg-teal-700"
                  disabled={!passportFile || !passportBase64 || passportProcessing || passportUploading}
                  onClick={handlePassportScan}
                >
                  {(passportProcessing || passportUploading) ? (
                    <RefreshCw className="w-4 h-4 mr-2 animate-spin" />
                  ) : (
                    <Camera className="w-4 h-4 mr-2" />
                  )}
                  Kimlik Oku
                </Button>
                
                <p className="text-xs text-gray-500 text-center">
                  * OCR teknolojisi ile otomatik bilgi çıkarma
                </p>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* NEW FEATURE 4: KEYCARD MODAL */}
      <Dialog open={keycardModalOpen} onOpenChange={setKeycardModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Kart Basma</DialogTitle>
          </DialogHeader>
          {selectedBookingForKeycard && (
            <div className="space-y-4">
              <Card className="bg-cyan-50">
                <CardContent className="p-3">
                  <p className="font-bold">{selectedBookingForKeycard.guest_name}</p>
                  <p className="text-sm text-gray-600">
                    Oda: {selectedBookingForKeycard.room_number || 'Atanmadı'}
                  </p>
                </CardContent>
              </Card>
              
              <div className="space-y-3">
                <Label>Kart Tipi Seçin</Label>
                <div className="grid grid-cols-3 gap-2">
                  <Card 
                    className={`cursor-pointer border-2 ${keycardType === 'physical' ? 'border-cyan-600 bg-cyan-50' : 'border-gray-200'}`}
                    onClick={() => setKeycardType('physical')}
                  >
                    <CardContent className="p-4 text-center">
                      <CreditCard className="w-8 h-8 mx-auto mb-2 text-cyan-600" />
                      <p className="text-sm font-semibold">Fiziksel Kart</p>
                      <p className="text-xs text-gray-500">RFID</p>
                    </CardContent>
                  </Card>
                  
                  <Card 
                    className={`cursor-pointer border-2 ${keycardType === 'mobile' ? 'border-cyan-600 bg-cyan-50' : 'border-gray-200'}`}
                    onClick={() => setKeycardType('mobile')}
                  >
                    <CardContent className="p-4 text-center">
                      <Key className="w-8 h-8 mx-auto mb-2 text-cyan-600" />
                      <p className="text-sm font-semibold">Mobil Anahtar</p>
                      <p className="text-xs text-gray-500">Bluetooth</p>
                    </CardContent>
                  </Card>
                  
                  <Card 
                    className={`cursor-pointer border-2 ${keycardType === 'qr' ? 'border-cyan-600 bg-cyan-50' : 'border-gray-200'}`}
                    onClick={() => setKeycardType('qr')}
                  >
                    <CardContent className="p-4 text-center">
                      <QrCode className="w-8 h-8 mx-auto mb-2 text-cyan-600" />
                      <p className="text-sm font-semibold">QR Kod</p>
                      <p className="text-xs text-gray-500">Geçici</p>
                    </CardContent>
                  </Card>
                </div>
                
                <Button 
                  className="w-full bg-cyan-600 hover:bg-cyan-700"
                  onClick={issueKeycard}
                >
                  <Key className="w-4 h-4 mr-2" />
                  Kart Bas (48 saat geçerli)
                </Button>
                
                <div className="bg-yellow-50 border border-yellow-200 rounded p-3">
                  <p className="text-xs text-yellow-800">
                    <strong>Not:</strong> Kartlar otomatik olarak check-out zamanına kadar geçerlidir. 
                    Erken çıkış durumunda kart manuel olarak iptal edilmelidir.
                  </p>
                </div>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
};

export default MobileFrontDesk;
