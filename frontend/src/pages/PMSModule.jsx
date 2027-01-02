import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect, useMemo, useCallback, useRef, Suspense, memo } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { getCheckoutErrorMessage, normalizeCheckoutResponse } from '@/utils/pmsCheckout';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import {
  RESERVATION_EDIT_LOCK_HEADER,
  withReservationEditLock,
} from '@/lib/reservationEditLockManager';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { lazyWithPreload as lazy } from '@/routes/lazyWithPreload';
import Layout from '@/components/Layout';
import GlobalSearch from '@/components/GlobalSearch';
import { canAccessPmsTab, hasEffectivePermission } from '@/utils/moduleAccess';
import { applyRoomPrice, isManualPrice } from '@/lib/bookingAutoPrice';
import { calculateOccupancyPrice, findOccupancyRule, nightsBetween } from '@/utils/occupancyPricing';
import { calculateBookingStats } from '@/lib/bookingStats';
import { usePmsBookingHistory } from '@/hooks/usePmsBookingHistory';
// Tur 5: Bundle code-split — tab içerikleri ve büyük dialog'lar lazy.
// İlk yüklemede sadece varsayılan 'frontdesk' tab'ı indirilir; kullanıcı
// diğer sekmelere geçince ilgili chunk talep üzerine yüklenir.
// Perf fix (2026-05): aktif-only mount (bkz. activeTab guard'ları) ile
// arka planda paralel polling yapan eski sticky-mount kaldırıldı; lazy
// chunk'lar browser/HTTP cache sayesinde geri dönüşlerde anında render.
const FrontdeskTab = lazy(() => import('@/components/pms/FrontdeskTab'));
const HousekeepingTab = lazy(() => import('@/components/pms/HousekeepingTab'));
const BookingsTab = lazy(() => import('@/components/pms/BookingsTab'));
const RoomsTab = lazy(() => import('@/components/pms/RoomsTab'));
const GuestsTab = lazy(() => import('@/components/pms/GuestsTab'));
const CashierTab = lazy(() => import('@/components/pms/CashierTab'));
const GuestExtraRequests = lazy(() => import('@/components/pms/GuestExtraRequests'));
const UpsellTab = lazy(() => import('@/components/pms/UpsellTab'));
const ReportsTab = lazy(() => import('@/components/pms/ReportsTab'));
const FlashReportContent = lazy(() => import('@/components/pms/FlashReportContent'));
const LaundryTab = lazy(() => import('@/components/pms/LaundryTab'));
const POSTab = lazy(() => import('@/components/pms/POSTab'));
// Büyük dialog'lar (>500 satır) — açılmadığı sürece chunk indirilmez.
const BookingDialog = lazy(() => import('@/components/pms/BookingDialog'));
const BookingConflictDialog = lazy(() => import('@/components/pms/BookingConflictDialog'));
const FolioViewDialog = lazy(() => import('@/components/pms/FolioViewDialog'));
const Guest360Dialog = lazy(() => import('@/components/pms/Guest360Dialog'));
// Modal flow — her zaman opt-in, ekstra split.
const ReservationDetailModal = lazy(() => import('@/pages/ReservationDetailModal'));
// Küçük/sık dialog'lar statik kalsın (split overhead'i değmez).
import LeadTimeCurve from '@/components/LeadTimeCurve';
import RevenueDashboard from '@/components/RevenueDashboard';
import AIActivityLog from '@/components/AIActivityLog';
// These are independent operational workspaces, not front-desk dependencies.
// Keep them outside the PMS shell so the default tab does not parse their
// tables, form logic and network clients before the operator asks for them.
const StaffTaskManager = lazy(() => import('@/components/StaffTaskManager'));
const FeedbackSystem = lazy(() => import('@/components/FeedbackSystem'));
const AllotmentGrid = lazy(() => import('@/components/AllotmentGrid'));
import GroupRevenueByCompany from '@/components/GroupRevenueByCompany';
import PickupPaceReport from '@/components/PickupPaceReport';
import BookingDetailDialog from '@/components/pms/BookingDetailDialog';
import { parseBookingConflict } from '@/lib/bookingConflict';
import { saveReservationWaitlistDraft } from '@/lib/reservationWaitlistDraft';
import BulkRoomsDialog from '@/components/pms/BulkRoomsDialog';
import CompanyDialog from '@/components/pms/CompanyDialog';
import FindRoomDialog from '@/components/pms/FindRoomDialog';
import HKTaskDialog from '@/components/pms/HKTaskDialog';
import MaintenanceDialog from '@/components/pms/MaintenanceDialog';
import { RoomBlockCreateDialog, RoomBlockViewDialog } from '@/components/pms/RoomBlockDialogs';
import GuestInfoDialog from '@/components/pms/GuestInfoDialog';
import PaymentDialog from '@/components/pms/PaymentDialog';
import { printRegistrationCard } from '@/components/pms/PrintTemplates';
import RoomFeaturesPanel from '@/components/pms/RoomFeaturesPanel';
import GuestPreferences from '@/components/pms/GuestPreferences';
import RoutingInstructions from '@/components/pms/RoutingInstructions';
// Tab içerikleri — Suspense parent (line ~785) zaten sarıyor; lazy chunk'a çıkarıldılar.
const ConciergeDesk = lazy(() => import('@/components/pms/ConciergeDesk'));
const ManagerDailyReport = lazy(() => import('@/components/pms/ManagerDailyReport'));
const KBSNotification = lazy(() => import('@/components/pms/KBSNotification'));
const KVKKManager = lazy(() => import('@/components/pms/KVKKManager'));
const RevenueControls = lazy(() => import('@/components/pms/RevenueControls'));
import FolioDialog from '@/components/pms/FolioDialog';
import RoomCreateDialog from '@/components/pms/RoomCreateDialog';
import RoomImageUploadDialog from '@/components/pms/RoomImageUploadDialog';
import GuestCreateDialog from '@/components/pms/GuestCreateDialog';
import BulkDeleteRoomsDialog from '@/components/pms/BulkDeleteRoomsDialog';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Badge } from '@/components/ui/badge';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { 
  BedDouble, Users, Calendar, Plus, CheckCircle, DollarSign, 
  ClipboardList, BarChart3, TrendingUp, UserCheck, LogIn, LogOut, Home, FileText, 
  Star, Send, UserPlus, ArrowRight, RefreshCw, User, Search, CheckSquare, Download, Clock, Crown,
  Wallet, Wrench, ThumbsUp, Building2, UtensilsCrossed, Shirt,
  MapPin, Shield, Lock, Heart
} from 'lucide-react';
import FloatingActionButton from '@/components/FloatingActionButton';
import { useSetupStatus } from '@/hooks/useSetupStatus';
import LiteSetupBanner from '@/components/LiteSetupBanner';
import { BUSINESS_DATE_CHANGED_EVENT } from '@/lib/businessDateEvents';

const PMSModule = ({ user, tenant, onLogout }) => {
  const { t, i18n } = useTranslation();
  const plan =
    tenant?.subscription_plan ||
    tenant?.plan ||
    tenant?.subscription_tier ||
    'core_small_hotel';
  const isLite = plan === 'pms_lite';
  const canCreateBooking = hasEffectivePermission(user, 'create_booking');
  const canViewBookings = hasEffectivePermission(user, 'view_bookings') 
    && (canAccessPmsTab(user, 'bookings') || canAccessPmsTab(user, 'upsell'));

  const { data: setup } = useSetupStatus({ enabled: isLite });
  const roomsCount = setup?.rooms_count ?? 0;
  const [rooms, setRooms] = useState([]);
  const [guests, setGuests] = useState([]);
  const [groupedBookings, setGroupedBookings] = useState([]);

  const [bookings, setBookings] = useState([]);
  const [companies, setCompanies] = useState([]);
  const [arrivals, setArrivals] = useState([]);
  const [departures, setDepartures] = useState([]);
  const [inhouse, setInhouse] = useState([]);
  const [housekeepingTasks, setHousekeepingTasks] = useState([]);
  const [roomStatusBoard, setRoomStatusBoard] = useState(null);
  const [dueOutRooms, setDueOutRooms] = useState([]);
  const [stayoverRooms, setStayoverRooms] = useState([]);
  const [arrivalRooms, setArrivalRooms] = useState([]);
  const [businessDate, setBusinessDate] = useState(null);
  const businessDateRef = useRef(null);
  const frontdeskRequestRef = useRef(0);
  const [auditLogs, setAuditLogs] = useState([]);
  const [userPermissions, setUserPermissions] = useState({});
  const [otaReservations, setOtaReservations] = useState([]);
  const [rmsSuggestions, setRmsSuggestions] = useState([]);
  const [exceptions, setExceptions] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const initialDataLoadedRef = useRef(false);
  const dataRequestRef = useRef(0);
  const [loadError, setLoadError] = useState(null);
  const [fdLoading, setFdLoading] = useState(false);
  const [fdError, setFdError] = useState(null);
  const [hkLoading, setHkLoading] = useState(false);
  const [aiPrediction, setAiPrediction] = useState(null);
  const [aiPatterns, setAiPatterns] = useState(null);
  const [openDialog, setOpenDialog] = useState(null);
  // Guest/company forms opened from inside the reservation form. They stack on
  // top of it, so what was already typed in the reservation is kept.
  const [bookingChildDialog, setBookingChildDialog] = useState(null);
  const [selectedBooking, setSelectedBooking] = useState(null);
  const [selectedCompany, setSelectedCompany] = useState(null);
  const [selectedGuest, setSelectedGuest] = useState(null);

  const [folio, setFolio] = useState(null);
  const [folios, setFolios] = useState([]);
  const [folioLoading, setFolioLoading] = useState(false);
  const [selectedFolio, setSelectedFolio] = useState(null);
  const folioReqIdRef = useRef(null);
  const [folioCharges, setFolioCharges] = useState([]);
  const [folioPayments, setFolioPayments] = useState([]);
  const [roomBlocks, setRoomBlocks] = useState([]);
  const [selectedRoom, setSelectedRoom] = useState(null);
  const [newRoomBlock, setNewRoomBlock] = useState({
    type: 'out_of_order', reason: '', details: '', start_date: '', end_date: '', allow_sell: false
  });

  const navigate = useNavigate();
  const [globalSearchQuery, setGlobalSearchQuery] = useState('');
  const [quickFilters, setQuickFilters] = useState({
    roomType: '', bookingStatus: '', paymentStatus: '', roomView: '', amenity: ''
  });
  
  const [selectedRooms, setSelectedRooms] = useState([]);
  const [bulkRoomMode, setBulkRoomMode] = useState(false);

  const [selectedGuest360, setSelectedGuest360] = useState(null);
  const [guest360Data, setGuest360Data] = useState(null);
  const [loadingGuest360, setLoadingGuest360] = useState(false);
  const [guest360Error, setGuest360Error] = useState(null);
  const guest360RequestRef = useRef(0);
  const [guest360InitialSection, setGuest360InitialSection] = useState('profile');
  const [selectedBookingDetail, setSelectedBookingDetail] = useState(null);
  const [reservationDetailId, setReservationDetailId] = useState(null);
  const [guestTag, setGuestTag] = useState('');
  const [guestNote, setGuestNote] = useState('');

  useEffect(() => () => { guest360RequestRef.current += 1; }, []);
  
  const [findRoomCriteria, setFindRoomCriteria] = useState({
    check_in: '', check_out: '', room_type: '', guests: 1
  });

  const [maintenanceDialogOpen, setMaintenanceDialogOpen] = useState(false);
  const [maintenanceForm, setMaintenanceForm] = useState({
    room_id: null, room_number: '', issue_type: 'housekeeping_damage', priority: 'normal', description: ''
  });

  // Tur 5: lazy dialog'lar için sticky-visited pattern.
  // Bir kez açıldığında DOM'da kalır → kapanış animasyonu kaybolmaz,
  // ikinci açılışta chunk yeniden indirilmez. open prop tek source-of-truth.
  const [visitedDialogs, setVisitedDialogs] = useState(() => new Set());
  useEffect(() => {
    if (!openDialog) return;
    setVisitedDialogs((prev) => (prev.has(openDialog) ? prev : new Set([...prev, openDialog])));
  }, [openDialog]);

  const LITE_TABS = new Set(['frontdesk', 'housekeeping', 'rooms', 'guests', 'bookings', 'reports']);

  const ALL_TABS = [
    { key: 'frontdesk', labelKey: 'pms.frontdesk', labelText: 'Ön Büro', icon: UserCheck, testId: 'tab-frontdesk' },
    { key: 'housekeeping', labelKey: 'pms.housekeeping', labelText: 'Kat Hizmetleri', icon: ClipboardList, testId: 'tab-housekeeping' },
    { key: 'rooms', labelKey: 'pms.rooms', labelText: 'Odalar', icon: BedDouble, testId: 'tab-rooms' },
    { key: 'guests', labelKey: 'pms.guests', labelText: 'Misafirler', icon: Users, testId: 'tab-guests' },
    { key: 'bookings', labelKey: 'pms.bookings', labelText: 'Rezervasyonlar', icon: Calendar, testId: 'tab-bookings' },
    { key: 'cashier', labelKey: 'pms.cashier', labelText: 'Kasa', icon: Wallet, testId: 'tab-cashier' },
    { key: 'upsell', labelKey: 'pms.upsell', labelText: 'Upsell', icon: TrendingUp, testId: 'tab-upsell' },
    { key: 'reports', labelKey: 'pms.reports', labelText: 'Raporlar', icon: FileText, testId: 'tab-reports' },
    { key: 'flash', labelKey: 'pms.flashReport', labelText: 'Flash Rapor', icon: BarChart3, testId: 'tab-flash' },
    { key: 'tasks', labelKey: 'pms.tasks', labelText: 'Görevler', icon: Wrench, testId: 'tab-tasks' },
    { key: 'feedback', labelKey: 'pms.feedback', labelText: 'Geri Bildirim', icon: ThumbsUp, testId: 'tab-feedback' },
    { key: 'allotment', labelKey: 'pms.allotment', labelText: 'Kontenjan', icon: Building2, testId: 'tab-allotment' },
    { key: 'pos', labelKey: 'pms.pos', labelText: 'POS', icon: UtensilsCrossed, testId: 'tab-pos' },
    { key: 'laundry', labelKey: 'pms.laundry', labelText: 'Çamaşırhane', icon: Shirt, testId: 'tab-laundry' },
    { key: 'concierge', labelKey: 'pms.concierge', labelText: 'Concierge', icon: MapPin, testId: 'tab-concierge' },
    { key: 'revenue', labelKey: 'pms.revenueControls', labelText: 'Gelir Kontrol', icon: TrendingUp, testId: 'tab-revenue' },
    { key: 'manager_report', labelKey: 'pms.managerReport', labelText: 'Müdür Raporu', icon: FileText, testId: 'tab-manager-report' },
    { key: 'kbs', labelKey: 'pms.kbsNotification', labelText: 'KBS / GİKS', icon: Shield, testId: 'tab-kbs' },
    { key: 'kvkk', labelKey: 'pms.kvkk', labelText: 'KVKK', icon: Lock, testId: 'tab-kvkk' },
  ];

  // Per-tenant sub-tab entitlement: tenant.modules['pms.<key>'] === false
  // hides that tab. Missing/undefined = visible (backward compatible).
  // Always keeps `frontdesk` visible so the tab strip is never empty.
  const tenantModulesMap = useMemo(() => tenant?.modules || {}, [tenant?.modules]);
  const isPmsSubTabEnabled = useCallback((tabKey) => {
    if (tabKey === 'frontdesk') return true;
    return tenantModulesMap[`pms.${tabKey}`] !== false;
  }, [tenantModulesMap]);

  const visibleTabs = useMemo(() => {
    const base = isLite ? ALL_TABS.filter((tab) => LITE_TABS.has(tab.key)) : ALL_TABS;
    return base.filter((tab) => isPmsSubTabEnabled(tab.key) && canAccessPmsTab(user, tab.key));
  // eslint-disable-next-line react-hooks/exhaustive-deps -- ALL_TABS / LITE_TABS modül scope sabitleri
  }, [isLite, isPmsSubTabEnabled, user]);

  const validTabKeys = useMemo(() => new Set(visibleTabs.map((t) => t.key)), [visibleTabs]);
  const canCreatePmsBooking = validTabKeys.has('bookings') && canCreateBooking;
  const canCreatePmsGuest = validTabKeys.has('guests') && canCreateBooking;
  const canCreatePmsRoom = validTabKeys.has('rooms') && hasEffectivePermission(user, 'manage_rooms');
  const hasFrontDeskWorkspace = validTabKeys.has('frontdesk');

  const [activeTab, setActiveTab] = useState(() => {
    const requested = new URLSearchParams(window.location.search).get('tab') || window.location.hash.replace('#', '');
    return validTabKeys.has(requested) ? requested : visibleTabs[0]?.key || '';
  });
  const currentTab = visibleTabs.find(tab => tab.key === activeTab);
  const workspaceTitle = !hasFrontDeskWorkspace && currentTab
    ? t(currentTab.labelKey, currentTab.labelText)
    : t('pms.title');

  // Active-only mount (perf fix): önceki sticky-lazy `visitedTabs` modeli
  // bir sekme bir kez ziyaret edildiğinde MOUNT halinde tutuyordu. Global
  // `tabs.jsx` forceMount yaptığı için ziyaret edilmiş 5-6 ağır panel arka
  // planda paralel çalışıyor (TanStack Query subscriptions, polling, socket
  // listener'lar) ve her tab geçişinde hepsinin reconciliation maliyeti
  // ödeniyordu → sekme geçişi gözle görülür yavaşlıyordu. Artık yalnız
  // aktif sekme mount edilir; TanStack Query cache geri dönüşlerde
  // veriyi anında yeniden hidrate eder, kullanıcı için kesinti olmadan.

  useEffect(() => {
    const onHashChange = () => {
      const hash = window.location.hash.replace('#', '');
      if (hash && !validTabKeys.has(hash)) {
        setActiveTab(visibleTabs[0]?.key || '');
        return;
      }
      setActiveTab(hash || visibleTabs[0]?.key || '');
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, [validTabKeys, visibleTabs]);

  useEffect(() => {
    const hash = window.location.hash.replace('#', '');
    if (!validTabKeys.has(activeTab)) {
      setActiveTab(visibleTabs[0]?.key || '');
    }
  }, [validTabKeys, visibleTabs, activeTab]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.localStorage === 'undefined') return;
    const tenantId = tenant?.id || tenant?._id || tenant?.tenant_id || 'unknown';
    const key = `pms_open_dialog_once:${tenantId}`;
    const val = window.localStorage.getItem(key);
    if (val && activeTab === 'rooms') {
      setOpenDialog(val);
      window.localStorage.removeItem(key);
    }
  }, [tenant, activeTab]);

  // Auto-open booking detail when navigated with ?edit=<id>
  // (used by ReservationCalendar "Düzenle" → /app/pms?edit=ID#bookings).
  // The full booking object is passed via sessionStorage so this works
  // even when the booking is outside the PMS module's loaded date range.
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const params = new URLSearchParams(window.location.search);
    const editId = params.get('edit');
    if (!editId) return;
    let target = null;
    try {
      const stored = window.sessionStorage?.getItem('pms_edit_booking');
      if (stored) {
        const parsed = JSON.parse(stored);
        if (parsed?.id === editId) target = parsed;
      }
    } catch { /* ignore sessionStorage parse errors */ }
    if (!target && bookings && bookings.length > 0) {
      target = bookings.find((b) => b.id === editId) || null;
    }
    // Consume the param + stashed object so re-runs / refresh do not re-open.
    const consumeEditParam = () => {
      try { window.sessionStorage?.removeItem('pms_edit_booking'); } catch { /* ignore */ }
      params.delete('edit');
      const newSearch = params.toString();
      const newUrl = window.location.pathname + (newSearch ? `?${newSearch}` : '') + window.location.hash;
      window.history.replaceState(null, '', newUrl);
    };
    if (target) {
      setSelectedBookingDetail(target);
      setOpenDialog('bookingDetail');
      consumeEditParam();
      return;
    }
    // Not stashed and outside the loaded date window. Wait for the initial load
    // to settle, then fetch by id so deep-links to out-of-range reservations
    // (e.g. TÜİK missing-nationality records with a past check-in) still open.
    if (loading) return;
    consumeEditParam();
    axios.get(`/pms/bookings/${encodeURIComponent(editId)}`)
      .then((res) => {
        if (res?.data) {
          setSelectedBookingDetail(res.data);
          setOpenDialog('bookingDetail');
        } else {
          toast.error('Rezervasyon bulunamadı');
        }
      })
      .catch(() => toast.error('Rezervasyon yüklenemedi'));
  }, [bookings, loading]);

  useEffect(() => {
    if (!isLite || openDialog !== 'booking') return;
    if (typeof window === 'undefined' || typeof window.localStorage === 'undefined') return;
    const tenantId = tenant?.id || tenant?._id || tenant?.tenant_id || 'unknown';
    const key = `pms_booking_prefill:${tenantId}`;
    const raw = window.localStorage.getItem(key);
    if (!raw) return;
    try {
      const p = JSON.parse(raw);
      if (p.mode && p.mode !== 'lite_first_booking') return;
      const today = new Date();
      const tomorrow = new Date();
      tomorrow.setDate(today.getDate() + 1);
      const fmt = (d) => d.toISOString().split('T')[0];
      setNewBooking((prev) => ({ ...prev, check_in: fmt(today), check_out: fmt(tomorrow), adults: prev?.adults || 2 }));
      window.localStorage.removeItem(key);
    } catch (e) {
      console.warn('Failed to apply booking prefill', e);
    }
  }, [isLite, tenant, openDialog]);

  const [newBooking, setNewBooking] = useState({
    guest_id: '', room_id: '', check_in: '', check_out: '',
    adults: 1, children: 0, children_ages: [], guests_count: 1,
    total_amount: 0, base_rate: 0, channel: 'direct', company_id: '',
    contracted_rate: '', rate_type: '', market_segment: '',
    cancellation_policy: '', billing_address: '', billing_tax_number: '',
    billing_contact_person: '', override_reason: '', currency: cachedTenantCurrency()
  });

  const [availabilityVersion, setAvailabilityVersion] = useState(0);
  const [multiRoomBooking, setMultiRoomBooking] = useState([
    { room_id: '', adults: 1, children: 0, children_ages: [], total_amount: 0, base_rate: 0, rate_plan: '', package_code: null }
  ]);
  const [occupancyPricingRules, setOccupancyPricingRules] = useState({});

  useEffect(() => {
    const nights = nightsBetween(newBooking.check_in, newBooking.check_out);
    setMultiRoomBooking(prev => {
      let changed = false;
      const next = prev.map(original => {
        let line = original;
        const source = line.revenue_quote_snapshot;
        if (source) {
          const valid = source.room_id === line.room_id && source.check_in === newBooking.check_in
            && source.check_out === newBooking.check_out && source.currency === newBooking.currency;
          if (!valid && !line.revenue_quote_stale) { changed = true; return { ...line, apply_revenue_pricing: false, revenue_quote_hash: null, revenue_quote_stale: true }; }
          if (line.apply_revenue_pricing || line.revenue_quote_stale) return line;
        }
        const room = rooms.find(item => item.id === line.room_id)
          || (line.room_profile?.id === line.room_id ? line.room_profile : undefined);
        const rule = findOccupancyRule(occupancyPricingRules, room);
        line = applyRoomPrice(line, { room, nights, currency: newBooking.currency, tenantCurrency: cachedTenantCurrency(), perPerson: rule?.pricing_type === 'per_person' });
        if (line !== original) changed = true;
        const quote = rule?.pricing_type === 'per_person'
          ? calculateOccupancyPrice({
              baseNightlyRate: line.base_rate,
              nights,
              adults: Number(line.adults || 1),
              childrenAges: line.children_ages || [],
              rule,
            })
          : null;
        const updated = quote
          ? {
              ...line,
              total_amount: quote.totalAmount,
              apply_occupancy_pricing: true,
              pricing_rule_version: quote.rule.pricing_version,
            }
          : { ...line, apply_occupancy_pricing: false, pricing_rule_version: null };
        if (
          updated.total_amount !== line.total_amount
          || updated.apply_occupancy_pricing !== line.apply_occupancy_pricing
          || updated.pricing_rule_version !== line.pricing_rule_version
        ) changed = true;
        return updated;
      });
      return changed ? next : prev;
    });
  }, [newBooking.check_in, newBooking.check_out, newBooking.currency, multiRoomBooking, rooms, occupancyPricingRules]);

  const [bookingConflict, setBookingConflict] = useState(null);

  const [newCompany, setNewCompany] = useState({
    name: '', corporate_code: '', tax_number: '', billing_address: '',
    contact_person: '', contact_email: '', contact_phone: '',
    contracted_rate: '', default_rate_type: '', default_market_segment: '',
    default_cancellation_policy: '', payment_terms: '', status: 'pending'
  });

  const bookingHistory = usePmsBookingHistory({
    enabled: activeTab === 'bookings' && validTabKeys.has('bookings'),
    scopeKey: `${tenant?.id || user?.tenant_id || ''}:${user?.id || ''}`,
  });
  const bookingListRows = useMemo(() => bookingHistory.rows || [], [bookingHistory.rows]);
  const bookingStats = useMemo(() => calculateBookingStats(bookingListRows), [bookingListRows]);

  const [newCharge, setNewCharge] = useState({ charge_type: 'food', description: '', amount: 0, quantity: 1 });
  const [newPayment, setNewPayment] = useState({ amount: 0, method: 'card', reference: '', notes: '' });
  const [newHKTask, setNewHKTask] = useState({ room_id: '', task_type: 'cleaning', priority: 'normal', notes: '' });
  const [paymentForm, setPaymentForm] = useState({ amount: 0, method: 'card', payment_type: 'interim', reference: '', notes: '' });

  const addRoomToMultiBooking = () => {
    setMultiRoomBooking(prev => [...prev, { room_id: '', adults: 1, children: 0, children_ages: [], total_amount: 0, base_rate: 0, rate_plan: '', package_code: null }]);
  };

  const removeRoomFromMultiBooking = (index) => {
    setMultiRoomBooking(prev => prev.length === 1 ? prev : prev.filter((_, i) => i !== index));
  };

  const updateMultiRoomField = (index, field, value, roomProfile) => {
    setMultiRoomBooking(prev => prev.map((room, i) => {
      if (i !== index) return room;
      if (field === 'revenue_quote') return value ? { ...room, total_amount: value.total_amount, base_rate: 0, price_source: 'manual',
        apply_revenue_pricing: true, revenue_quote_hash: value.quote_hash, revenue_quote_snapshot: value,
        revenue_quote_stale: false, apply_occupancy_pricing: false } : { ...room, apply_revenue_pricing: false,
        revenue_quote_hash: null, revenue_quote_snapshot: null, revenue_quote_stale: false };
      if (field === 'adults' || field === 'children' || field === 'base_rate' || field === 'total_amount') {
        const numeric = field === 'base_rate' || field === 'total_amount' ? parseFloat(value) || 0 : parseInt(value) || 0;
        return field === 'base_rate' || field === 'total_amount'
          ? { ...room, [field]: numeric, price_source: field === 'base_rate' && !isManualPrice(room) ? 'nightly' : 'manual' }
          : { ...room, [field]: numeric };
      }
      if (field === 'room_id') return { ...room, room_id: value, room_profile: roomProfile || null };
      return { ...room, [field]: value };
    }));
  };

  const updateMultiRoomChildrenAges = (index, childrenCount) => {
    setMultiRoomBooking(prev => prev.map((room, i) => {
      if (i !== index) return room;
      const count = parseInt(childrenCount) || 0;
      let ages = room.children_ages || [];
      if (count > ages.length) ages = [...ages, ...Array(count - ages.length).fill(0)];
      else ages = ages.slice(0, count);
      return { ...room, children: count, children_ages: ages };
    }));
  };

  const updateMultiRoomChildAge = (roomIndex, ageIndex, age) => {
    setMultiRoomBooking(prev => prev.map((room, i) => {
      if (i !== roomIndex) return room;
      const ages = [...(room.children_ages || [])];
      ages[ageIndex] = parseInt(age) || 0;
      return { ...room, children_ages: ages };
    }));
  };

  const [hasLoadedFrontdesk, setHasLoadedFrontdesk] = useState(false);
  const [hasLoadedHousekeeping, setHasLoadedHousekeeping] = useState(false);
  const [ratePlans, setRatePlans] = useState([]);
  const [packages, setPackages] = useState([]);
  const rateDataRequestRef = useRef(0);

  // Initial load: kritik verileri (rooms/guests/bookings/companies) hemen çek;
  // ikincil veriler (audit log + channel manager pending items) initial paint
  // sonrasına ertele. requestIdleCallback varsa ana iş parçacığı boştayken
  // yüklenir; yoksa 3 sn fallback timeout. Eskiden 1 sn timeout idi → ilk
  // mount'ta 6+ paralel çağrı kullanıcının ilk paint deneyimini yavaşlatıyordu.
  useEffect(() => {
    loadData();
    const idleFn = () => { loadAuditLogs(); loadChannelManagerData(); };
    if (typeof window !== 'undefined' && typeof window.requestIdleCallback === 'function') {
      const id = window.requestIdleCallback(idleFn, { timeout: 4000 });
      return () => { dataRequestRef.current += 1; frontdeskRequestRef.current += 1; window.cancelIdleCallback?.(id); };
    }
    const t = setTimeout(idleFn, 3000);
    return () => { dataRequestRef.current += 1; frontdeskRequestRef.current += 1; clearTimeout(t); };
  // eslint-disable-next-line react-hooks/exhaustive-deps -- Bootstrap once; subsequent refreshes use callbacks and business-date events.
  }, []);

  useEffect(() => {
    const handleBusinessDateChanged = (event) => {
      const nextBusinessDate = event?.detail?.businessDate;
      if (!nextBusinessDate) return;
      businessDateRef.current = nextBusinessDate;
      setBusinessDate(nextBusinessDate);
      loadData(nextBusinessDate);
      if (hasLoadedFrontdesk) loadFrontDeskData(nextBusinessDate);
      if (hasLoadedHousekeeping) loadHousekeepingData();
    };
    window.addEventListener(BUSINESS_DATE_CHANGED_EVENT, handleBusinessDateChanged);
    return () => window.removeEventListener(BUSINESS_DATE_CHANGED_EVENT, handleBusinessDateChanged);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- event handler reloads the current operational board
  }, [hasLoadedFrontdesk, hasLoadedHousekeeping]);

  useEffect(() => {
    if (!validTabKeys.has(activeTab)) return;
    if (activeTab === 'frontdesk' && !hasLoadedFrontdesk) { loadFrontDeskData(); setHasLoadedFrontdesk(true); }
    else if (activeTab === 'housekeeping' && !hasLoadedHousekeeping) { loadHousekeepingData(); setHasLoadedHousekeeping(true); }
  // eslint-disable-next-line react-hooks/exhaustive-deps -- mevcut davranış korunuyor; toplu temizlik turunda eklendi, niyet inceleme bekliyor
  }, [activeTab, hasLoadedFrontdesk, hasLoadedHousekeeping]);

  const loadData = async (businessDateOverride = null) => {
    const requestId = ++dataRequestRef.current;
    if (initialDataLoadedRef.current) bookingHistory.refreshIfRequested();
    // Replacing the workspace with the initial loader unmounts RoomsTab and
    // destroys its filters, context menu and open reservation/payment drafts.
    // Once data exists, all refreshes must hydrate the mounted workspace.
    if (!initialDataLoadedRef.current) {
      setLoading(true);
      setLoadError(null);
    } else {
      setRefreshing(true);
    }
    try {
      let operationalDate = businessDateOverride || businessDateRef.current;
      if (!operationalDate && (user?.effective_permissions || []).includes('view_bookings')) {
        const businessDateResponse = await axios.get('/night-audit/business-date', { timeout: 8000 });
        if (requestId !== dataRequestRef.current) return;
        operationalDate = businessDateResponse?.data?.business_date;
        if (operationalDate) { businessDateRef.current = operationalDate; setBusinessDate(operationalDate); }
      }
      const today = operationalDate || new Date().toISOString().split('T')[0];
      // Initial fetch range 90gün → 30gün, limit 200 → 120: ilk render için
      // yeterli (KPI + arrival/departure pencereleri 30 gün içine düşer).
      // Bookings sekmesine girildiğinde tam tarih aralığı zaten ayrı fetch
      // ile genişletilebilir. Backend cache hit oranı da yükseliyor.
      const futureDate = new Date(`${today}T12:00:00Z`); futureDate.setUTCDate(futureDate.getUTCDate() + 30);
      const futureDateStr = futureDate.toISOString().split('T')[0];
      // Odalar ve rezervasyonlar ilk görünen PMS yüzeyi için kritiktir.
      // Misafir, şirket ve fiyatlandırma verileri yalnızca ikincil
      // kontrolleri besler; yavaş bir servis bütün ekranı bloke etmesin.
      const secondaryDataPromise = Promise.allSettled([
        axios.get('/pms/guests?limit=100', { timeout: 8000 }),
        axios.get('/companies?limit=50', { timeout: 8000 }),
        axios.get('/channel-manager/unified-rate-manager/pricing-settings', { timeout: 8000 })
      ]);
      const criticalResults = await Promise.allSettled([
        axios.get('/pms/rooms?limit=100', { timeout: 8000 }),
        // A forbidden dataset is not a partial network failure. Leave it empty
        // rather than fetching reservation records for a housekeeping-only user.
        canViewBookings
          ? axios.get(`/pms/bookings?start_date=${today}&end_date=${futureDateStr}&limit=120`, { timeout: 8000 })
          : Promise.resolve({ data: [] })
      ]);
      if (requestId !== dataRequestRef.current) return;
      // The same holds for the rooms list: a waiter or therapist opens this page
      // for its tasks tab and must not see a data warning that never clears.
      const [roomsRes, bookingsRes] = criticalResults.map((r) => (r.status === 'fulfilled' ? r.value
        : r.reason?.response?.status === 403 ? { data: [] } : null));
      criticalResults.forEach((r, idx) => { if (r.status === 'rejected') console.warn('PMS critical data partial failure:', idx, r.reason); });
      if (!roomsRes && !bookingsRes) {
        setLoadError('PMS verileri zamanında alınamadı. Bağlantıyı kontrol edip yeniden deneyin.');
        return;
      }
      setLoadError(!roomsRes || !bookingsRes
        ? 'PMS verilerinin bir bölümü alınamadı. Görünen bilgiler eksik olabilir.' : null);
      if (bookingsRes) {
        const rawBookings = bookingsRes.data || [];
        const grouped = [];
        const seenGroupIds = new Set();
        rawBookings.filter(b => b.group_booking_id).forEach(b => {
          if (seenGroupIds.has(b.group_booking_id)) return;
          const sameGroup = rawBookings.filter(x => x.group_booking_id === b.group_booking_id);
          seenGroupIds.add(b.group_booking_id);
          grouped.push({ type: 'group', group_booking_id: b.group_booking_id, master_booking: b, bookings: sameGroup });
        });
        rawBookings.filter(b => !b.group_booking_id).forEach(b => { grouped.push({ type: 'single', booking: b }); });
        setGroupedBookings(grouped);
        setBookings(rawBookings);
      }
      if (roomsRes) setRooms(roomsRes.data || []);
      initialDataLoadedRef.current = true;
      setLoading(false);

      void secondaryDataPromise.then((secondaryResults) => {
        if (requestId !== dataRequestRef.current) return;
        const [guestsRes, companiesRes, pricingRes] = secondaryResults.map((r) => (r.status === 'fulfilled' ? r.value : null));
        secondaryResults.forEach((r, idx) => { if (r.status === 'rejected') console.warn('PMS secondary data partial failure:', idx, r.reason); });
        if (guestsRes) setGuests(guestsRes.data || []);
        if (companiesRes) setCompanies(companiesRes.data || []);
        if (pricingRes) setOccupancyPricingRules(pricingRes.data?.rules || {});
      });
    } catch (error) {
      if (requestId !== dataRequestRef.current) return;
      setLoadError('PMS verileri yüklenemedi. Bağlantıyı kontrol edip yeniden deneyin.');
      if (!initialDataLoadedRef.current) toast.error('PMS verileri yüklenemedi');
      console.error('PMS data load error:', error);
    } finally {
      if (requestId === dataRequestRef.current) { setLoading(false); setRefreshing(false); }
    }
  };

  // After a reservation, room or folio changes, every loaded list must follow;
  // reloading only the bookings left the arrivals and in-house boards stale.
  const refreshWorkspace = () => Promise.all([
    loadData(),
    ...(hasLoadedFrontdesk ? [loadFrontDeskData()] : []),
    ...(hasLoadedHousekeeping ? [loadHousekeepingData()] : []),
  ]);

  const closeReservationDetail = () => {
    if (!reservationDetailId) return;
    setReservationDetailId(null);
    void refreshWorkspace();
  };

  const loadFrontDeskData = async (businessDateOverride = null) => {
    const requestId = ++frontdeskRequestRef.current;
    setFdLoading(true); setFdError(null);
    try {
      let operationalDate = businessDateOverride || businessDateRef.current;
      if (!operationalDate) {
        const response = await axios.get('/night-audit/business-date', { timeout: 8000 });
        if (requestId !== frontdeskRequestRef.current) return;
        operationalDate = response?.data?.business_date;
        if (!operationalDate) throw new Error('İş günü bilgisi alınamadı');
        businessDateRef.current = operationalDate;
        setBusinessDate(operationalDate);
      }
      const dateQuery = `?date=${encodeURIComponent(operationalDate)}`;
      const [arrivalsRes, departuresRes, inhouseRes] = await Promise.all([
        axios.get(`/frontdesk/arrivals${dateQuery}`), axios.get(`/frontdesk/departures${dateQuery}`), axios.get('/frontdesk/inhouse')
      ]);
      if (requestId !== frontdeskRequestRef.current) return;
      setArrivals(arrivalsRes.data); setDepartures(departuresRes.data); setInhouse(inhouseRes.data);
      // AI insights ana frontdesk render'ını blokemeli — idle'da yüklensin.
      // Eskiden render hemen ardından 2 ek AI çağrısı yapıyordu (occupancy
      // prediction + guest patterns); ikisi de yavaş, ana panel için kritik
      // değil (sadece secondary insight kartları).
      const idle = (fn) =>
        (typeof window !== 'undefined' && typeof window.requestIdleCallback === 'function')
          ? window.requestIdleCallback(fn, { timeout: 5000 })
          : setTimeout(fn, 1500);
      idle(() => loadAIInsights());
    } catch (error) {
      if (requestId !== frontdeskRequestRef.current) return;
      const msg = error?.response?.data?.detail || error.message || 'Ön büro verileri yüklenemedi';
      setFdError(msg); toast.error('Ön büro verileri yüklenemedi');
    } finally { if (requestId === frontdeskRequestRef.current) setFdLoading(false); }
  };

  const loadAIInsights = async () => {
    try {
      const [predictionRes, patternsRes] = await Promise.all([
        axios.get('/ai/pms/occupancy-prediction').catch(() => null),
        axios.get('/ai/pms/guest-patterns').catch(() => null)
      ]);
      if (predictionRes) {
        const raw = predictionRes.data || {};
        setAiPrediction({ current_occupancy: typeof raw.current_occupancy === 'number' ? raw.current_occupancy : 0, upcoming_bookings: typeof raw.upcoming_bookings === 'number' ? raw.upcoming_bookings : 0, prediction: raw.prediction });
      }
      if (patternsRes) {
        const rawPatterns = patternsRes.data || {};
        const insights = Array.isArray(rawPatterns.insights) ? rawPatterns.insights.map((item) => typeof item === 'string' ? item : JSON.stringify(item)) : [];
        setAiPatterns({ insights });
      }
    } catch (error) { console.error('AI insights not available'); toast.error('AI içgörüleri yüklenemedi'); }
  };

  const loadHousekeepingData = async () => {
    setHkLoading(true);
    try {
      const [tasksRes, boardRes] = await Promise.all([axios.get('/housekeeping/tasks'), axios.get('/housekeeping/room-status')]);
      setHousekeepingTasks(tasksRes.data); setRoomStatusBoard(boardRes.data);
      setTimeout(async () => {
        try {
          const [dueOutRes, stayoverRes, arrivalsRes, blocksRes] = await Promise.all([
            axios.get('/housekeeping/due-out'), axios.get('/housekeeping/stayovers'),
            axios.get('/housekeeping/arrivals'), axios.get('/pms/room-blocks?status=active')
          ]);
          setDueOutRooms(dueOutRes.data.due_out_rooms || []); setStayoverRooms(stayoverRes.data.stayover_rooms || []);
          setArrivalRooms(arrivalsRes.data.arrival_rooms || []); setRoomBlocks(blocksRes.data.blocks || []);
        } catch (error) { console.error('Failed to load additional housekeeping data:', error); toast.error('Ek kat hizmetleri verileri yüklenemedi'); }
      }, 500);
    } catch (error) { toast.error('Kat hizmetleri verileri yüklenemedi');
    } finally { setHkLoading(false); }
  };

  const loadRateData = async (channel, companyId, stayDate) => {
    const requestId = ++rateDataRequestRef.current;
    try {
      const params = {};
      if (channel) params.channel = channel; if (companyId) params.company_id = companyId; if (stayDate) params.stay_date = stayDate;
      const [rpRes, pkgRes] = await Promise.all([axios.get('/rates/rate-plans', { params }), axios.get('/rates/packages')]);
      if (requestId !== rateDataRequestRef.current) return;
      setRatePlans(rpRes.data || []); setPackages(pkgRes.data || []);
    } catch (error) {
      if (requestId !== rateDataRequestRef.current) return;
      console.error('Failed to load rate plans/packages', error); toast.error('Fiyat planları yüklenemedi');
    }
  };

  // Fiyat planı ve paket seçenekleri kayıt düğmesine basıldıktan sonra değil,
  // rezervasyon formu açılır açılmaz ve fiyat bağlamı değiştiğinde hazır olmalı.
  // Gönderim yalnızca bu görünüm verisini yenilemek için beklemez; backend
  // fiyatı yine işlem anında doğrular. Eski yanıtların yeni bağlamı ezmesini
  // request id ile engelleriz.
  useEffect(() => {
    if (openDialog !== 'booking') return;
    loadRateData(newBooking.channel, newBooking.company_id, newBooking.check_in);
  }, [openDialog, newBooking.channel, newBooking.company_id, newBooking.check_in]);

  const loadAuditLogs = async () => {
    try { const response = await axios.get('/audit-logs?limit=20'); setAuditLogs(response.data.logs || []);
    } catch (error) { if (error.response?.status !== 403) console.error('Failed to load audit logs:', error); }
  };

  const loadChannelManagerData = async () => {
    try {
      const [otaRes, suggestionsRes, exceptionsRes] = await Promise.all([
        axios.get('/channel-manager/ota-reservations?status=pending'),
        axios.get('/rms/suggestions?status=pending'),
        axios.get('/channel-manager/exceptions?status=pending')
      ]);
      setOtaReservations(otaRes.data.reservations || []); setRmsSuggestions(suggestionsRes.data.suggestions || []);
      setExceptions(exceptionsRes.data.exceptions || []);
    } catch (error) { if (error.response?.status !== 403) { console.error('Failed to load channel manager data:', error); toast.error('Kanal yöneticisi verileri yüklenemedi'); } }
  };

  const handleImportOTA = async (otaId) => {
    try {
      const response = await axios.post(`/channel-manager/import-reservation/${otaId}`);
      toast.success(`${response.data.message} · Oda ${response.data.room_number}`);
      loadChannelManagerData(); loadData();
    } catch (error) { toast.error(displayErrorMessage(error.response?.data?.detail || 'Rezervasyon içe aktarılamadı')); }
  };

  const handleApplyRMSSuggestion = async (suggestionId) => {
    try { const response = await axios.post(`/rms/apply-suggestion/${suggestionId}`); toast.success(response.data.message); loadChannelManagerData();
    } catch (error) { toast.error(displayErrorMessage(error.response?.data?.detail || 'Öneri uygulanamadı')); }
  };

  const handleGenerateRMSSuggestions = async () => {
    try {
      const today = new Date().toISOString().split('T')[0];
      const nextWeek = new Date(Date.now() + 7 * 24 * 60 * 60 * 1000).toISOString().split('T')[0];
      const response = await axios.post(`/rms/generate-suggestions?start_date=${today}&end_date=${nextWeek}`);
      toast.success(response.data.message); loadChannelManagerData();
    } catch (error) { toast.error('Öneriler oluşturulamadı'); }
  };

  const handleCheckIn = async (bookingId, forceClean = false) => {
    try {
      const { data: readiness } = await axios.get(`/kbs/booking/${encodeURIComponent(bookingId)}/readiness`);
      if (!readiness?.ready) {
        setReservationDetailId(bookingId);
        throw new Error('Girişten önce tüm konaklayanları ve KBS kimlik bilgilerini tamamlayın.');
      }
      const params = new URLSearchParams({ create_folio: 'true' });
      if (forceClean) params.append('force_clean', 'true');
      const response = await withReservationEditLock(bookingId, (lock) => axios.post(
        `/frontdesk/checkin/${bookingId}?${params}`,
        null,
        { headers: { [RESERVATION_EDIT_LOCK_HEADER]: lock.lockId } },
      ));
      toast.success(`${response.data.message} · Oda ${response.data.room_number}`);
      await Promise.allSettled([refreshWorkspace()]);
    } catch (error) {
      toast.error(getCheckoutErrorMessage(error, 'Giriş yapılamadı'));
    }
  };

  const handleCheckOut = async (bookingId) => {
    try {
      const response = await withReservationEditLock(bookingId, (lock) => axios.post(
        `/frontdesk/checkout/${bookingId}?auto_close_folios=true`,
        null,
        { headers: { [RESERVATION_EDIT_LOCK_HEADER]: lock.lockId } },
      ));
      const result = normalizeCheckoutResponse(response);
      if (result.totalBalance > 0.01) {
        toast.warning(`Çıkışta açık bakiye: ${formatCurrency(result.totalBalance, result.currency || cachedTenantCurrency())}`);
      } else {
        toast.success(result.foliosClosed > 0
          ? `${result.message} · ${result.foliosClosed} folyo kapatıldı`
          : result.message);
      }

      // Çıkış sunucuda tamamlandıktan sonra yardımcı ekranlardan biri geçici olarak
      // yenilenemese bile başarılı işlemi hata/boş ekran gibi göstermeyelim.
      await Promise.allSettled([loadData(), loadFrontDeskData(), loadHousekeepingData()]);
      return true;
    } catch (error) {
      toast.error(getCheckoutErrorMessage(error));
      return false;
    }
  };

  const loadFolio = async (bookingId) => {
    try { const response = await axios.get(`/frontdesk/folio/${bookingId}`); setFolio(response.data); setSelectedBooking(bookingId); setOpenDialog('folio');
    } catch (error) { toast.error('Folyo yüklenemedi'); }
  };

  // Reload an open folio after a charge or payment. Unlike loadFolio it never
  // reopens a dialog that was closed meanwhile, and a failure is reported by
  // the dialog, which knows that the write itself succeeded.
  const refreshFolio = async (bookingId) => {
    const response = await axios.get(`/frontdesk/folio/${bookingId}`, { _forceRefresh: true });
    setFolio(response.data);
    void refreshWorkspace();
  };

  const handleCreateHKTask = async (e) => {
    e.preventDefault();
    try { await axios.post('/housekeeping/tasks', newHKTask); toast.success('Görev oluşturuldu'); setOpenDialog(null); loadHousekeepingData(); setNewHKTask({ room_id: '', task_type: 'cleaning', priority: 'normal', notes: '' });
    } catch (error) { toast.error('Görev oluşturulamadı'); }
  };

  const handleAssignHKTask = async (taskId, userId) => {
    try {
      await axios.put(`/housekeeping/tasks/${taskId}`, null, { params: { assigned_to_user_id: userId } });
      toast.success('Görev atandı');
      loadHousekeepingData();
    } catch (error) { toast.error(displayErrorMessage(error.response?.data?.detail || 'Atama başarısız')); }
  };

  const handleUpdateHKTask = async (taskId, status) => {
    try { await axios.put(`/housekeeping/tasks/${taskId}`, null, { params: { status } }); toast.success('Görev güncellendi'); loadHousekeepingData(); loadData();
    } catch (error) { toast.error('Görev güncellenemedi'); }
  };

  const handleCreateCompany = async (e) => {
    e.preventDefault();
    try {
      await axios.post('/companies', newCompany);
      // Quick-created companies intentionally start pending, so they cannot be
      // attached to a reservation until their approval is complete.
      toast.success('Şirket oluşturuldu; onaylandıktan sonra rezervasyona bağlayabilirsiniz.');
      setBookingChildDialog(null);
      setOpenDialog('booking');
      loadData();
      setNewCompany({ name: '', corporate_code: '', tax_number: '', billing_address: '', contact_person: '', contact_email: '', contact_phone: '', contracted_rate: '', default_rate_type: '', default_market_segment: '', default_cancellation_policy: '', payment_terms: '', status: 'pending' });
    } catch (error) { toast.error('Şirket oluşturulamadı'); }
  };

  const handleCompanySelect = (companyId) => {
    if (companyId === "none") {
      setSelectedCompany(null);
      setNewBooking({ ...newBooking, company_id: null, contracted_rate: '', rate_type: '', market_segment: '', cancellation_policy: '', billing_address: '', billing_tax_number: '', billing_contact_person: '' });
      return;
    }
    const company = companies.find(c => c.id === companyId);
    if (company) {
      setSelectedCompany(company);
      setNewBooking({ ...newBooking, company_id: companyId, contracted_rate: company.contracted_rate || '', rate_type: company.default_rate_type || '', market_segment: company.default_market_segment || '', cancellation_policy: company.default_cancellation_policy || '', billing_address: company.billing_address || '', billing_tax_number: company.tax_number || '', billing_contact_person: company.contact_person || '' });
    }
  };

  const handleContractedRateSelect = (contractedRate) => {
    const rateMapping = {
      'corp_std': { rate_type: 'corporate', market_segment: 'corporate', cancellation_policy: 'h48' },
      'corp_pref': { rate_type: 'corporate', market_segment: 'corporate', cancellation_policy: 'flexible' },
      'gov': { rate_type: 'government', market_segment: 'government', cancellation_policy: 'h24' },
      'ta': { rate_type: 'wholesale', market_segment: 'wholesale', cancellation_policy: 'd7' },
      'crew': { rate_type: 'corporate', market_segment: 'crew', cancellation_policy: 'same_day' },
      'mice': { rate_type: 'package', market_segment: 'mice', cancellation_policy: 'd14' },
      'lts': { rate_type: 'long_stay', market_segment: 'long_stay', cancellation_policy: 'flexible' },
      'tou': { rate_type: 'wholesale', market_segment: 'wholesale', cancellation_policy: 'd14' }
    };
    const mapping = rateMapping[contractedRate];
    if (mapping) setNewBooking({ ...newBooking, contracted_rate: contractedRate, rate_type: mapping.rate_type, market_segment: mapping.market_segment, cancellation_policy: mapping.cancellation_policy });
  };

  const handleChildrenChange = (count) => {
    const childrenCount = parseInt(count) || 0;
    let newAges = [...newBooking.children_ages];
    if (childrenCount > newAges.length) newAges = [...newAges, ...Array(childrenCount - newAges.length).fill(0)];
    else newAges = newAges.slice(0, childrenCount);
    setNewBooking({ ...newBooking, children: childrenCount, children_ages: newAges, guests_count: newBooking.adults + childrenCount });
  };

  const handleChildAgeChange = (index, age) => {
    const newAges = [...newBooking.children_ages]; newAges[index] = parseInt(age) || 0;
    setNewBooking({ ...newBooking, children_ages: newAges });
  };

  const handleCreateBooking = async (e, inlineGuestName, guestIdentity) => {
    e?.preventDefault();
    if (newBooking.base_rate > 0 && newBooking.base_rate !== newBooking.total_amount && !newBooking.override_reason) { toast.error('Fiyat değişikliği için açıklama girin'); return; }
    if (!newBooking.guest_id && !inlineGuestName) { toast.error('Misafir seçin veya misafir adını yazın'); return; }
    if (!newBooking.check_in || !newBooking.check_out) { toast.error('Giriş ve çıkış tarihlerini seçin'); return; }
    if (!multiRoomBooking || multiRoomBooking.length === 0) { toast.error('En az bir oda ekleyin'); return; }
    if (multiRoomBooking.find(r => !r.room_id)) { toast.error('Her satır için oda seçin'); return; }
    if (multiRoomBooking.some(room => room.revenue_quote_stale)) { toast.error('Değişen gelir planını yeniden hesaplayın veya manuel fiyata dönün'); return; }
    try {
      const roomsPayload = multiRoomBooking.map(room => ({
        room_id: room.room_id, adults: room.adults, children: room.children, children_ages: room.children_ages || [],
        total_amount: room.total_amount, base_rate: room.base_rate,
        apply_occupancy_pricing: room.apply_occupancy_pricing === true,
        pricing_rule_version: room.pricing_rule_version || null,
        apply_revenue_pricing: room.apply_revenue_pricing === true,
        revenue_quote_hash: room.revenue_quote_hash || null,
        rate_plan: room.rate_plan || newBooking.rate_type || 'Standard', package_code: room.package_code || null
      }));
      const payload = {
        arrival_date: newBooking.check_in, departure_date: newBooking.check_out,
        rooms: roomsPayload, company_id: newBooking.company_id || null, channel: newBooking.channel || 'direct',
        currency: newBooking.currency || cachedTenantCurrency(),
        whatsapp_consent: newBooking.whatsapp_consent === true,
        whatsapp_consent_phone: newBooking.whatsapp_consent_phone || ''
      };
      if (newBooking.guest_id) {
        payload.guest_id = newBooking.guest_id;
      } else {
        payload.guest = { name: inlineGuestName, phone: newBooking.guest_phone || '', ...(guestIdentity || {}) };
      }
      await axios.post('/pms/bookings/multi-room', payload);
      toast.success('Rezervasyon oluşturuldu'); setOpenDialog(null); loadData(); setSelectedCompany(null);
      setNewBooking({ guest_id: '', room_id: '', check_in: '', check_out: '', adults: 1, children: 0, children_ages: [], guests_count: 1, total_amount: 0, base_rate: 0, channel: 'direct', company_id: '', contracted_rate: '', rate_type: '', market_segment: '', cancellation_policy: '', billing_address: '', billing_tax_number: '', billing_contact_person: '', override_reason: '', currency: cachedTenantCurrency() });
      setMultiRoomBooking([{ room_id: '', adults: 1, children: 0, children_ages: [], total_amount: 0, base_rate: 0, rate_plan: '', package_code: null }]);
    } catch (error) {
      const conflict = parseBookingConflict(error);
      const errorText = String(error?.response?.data?.detail?.message || error?.response?.data?.detail || '').toLocaleLowerCase('tr-TR');
      const availabilityFailure = Boolean(conflict) || error?.response?.status === 409 || /(müsait|uygun oda|availability|overbook|çakış)/.test(errorText);
      // Someone else may have just sold this room while others are still free:
      // the waiting list is only for a hotel that is really full.
      if (conflict) {
        const roomsLeft = await axios.get('/pms/rooms/availability', { params: { check_in: newBooking.check_in, check_out: newBooking.check_out } })
          .then(({ data }) => Array.isArray(data) && data.some((room) => room.available === true && !room.is_virtual && !multiRoomBooking.some((row) => row.room_id === room.id)))
          .catch(() => false);
        if (roomsLeft) {
          setAvailabilityVersion((version) => version + 1);
          const soldRoom = conflict.conflictWindow?.room_id;
          setMultiRoomBooking((rows) => rows.map((row) => (row.room_id === soldRoom ? { ...row, room_id: '' } : row)));
          toast.error('Seçtiğiniz oda bu arada doldu. Listeden başka bir oda seçin.');
          return;
        }
      }
      if (availabilityFailure) {
        const selectedRoom = rooms.find((room) => room.id === multiRoomBooking[0]?.room_id);
        saveReservationWaitlistDraft({
          guest_name: guests.find((guest) => guest.id === newBooking.guest_id)?.name || inlineGuestName || '',
          room_type: selectedRoom?.room_type || selectedRoom?.type || '',
          check_in: newBooking.check_in,
          check_out: newBooking.check_out,
          adults: newBooking.adults || 1,
          children: newBooking.children || 0,
          notes: 'Müsaitlik bulunamadığı için rezervasyon ekranından aktarıldı.',
        });
        toast.info('Müsait oda bulunamadı. Bilgiler bekleme listesine hazırlandı.');
        setOpenDialog(null);
        navigate('/reservation-waitlist');
        return;
      }
      const detail = error.response?.data?.detail;
      toast.error(displayErrorMessage(typeof detail === 'string' ? detail : (detail?.message || 'Rezervasyon oluşturulamadı')));
    }
  };

  const loadBookingFolios = async (bookingId) => {
    // 1) Önce dialog'u AÇ ve önceki state'i temizle — kullanıcı tıkladığında
    //    anında geri bildirim görsün; veri arkadan dolar (yavaş açılma fix).
    setSelectedFolio(null);
    setFolioCharges([]);
    setFolioPayments([]);
    setFolios([]);
    setSelectedBooking(bookingId);
    setOpenDialog('folio-view');
    setFolioLoading(true);
    // 2) Race-guard: A→B hızlı tıklamalarda A'nın geç gelen yanıtı
    //    B'nin state'ini ezmesin. selectedBookingRef'in en son istek
    //    olduğunu doğrula.
    folioReqIdRef.current = bookingId;
    try {
      const response = await axios.get(`/folio/booking/${bookingId}`);
      if (folioReqIdRef.current !== bookingId) return; // stale yanıt
      const list = Array.isArray(response.data)
        ? response.data
        : (response.data?.folios || []);
      setFolios(list);
      
      if (list.length > 0) {
        const guestFolio = list.find(f => f.folio_type === 'guest') || list[0];
        if (guestFolio?.id) loadFolioDetails(guestFolio.id);
      }
    } catch (error) {
      if (folioReqIdRef.current !== bookingId) return; // stale yanıt
      toast.error(displayErrorMessage('Folyo yüklenemedi: ' + (error.response?.data?.detail || error.message)));
    } finally {
      if (folioReqIdRef.current === bookingId) {
        setFolioLoading(false);
      }
    }
  };

  const loadFolioDetails = async (folioId) => {
    try {
      const response = await axios.get(`/folio/${folioId}`);
      setSelectedFolio(response.data.folio); setFolioCharges(response.data.charges || []); setFolioPayments(response.data.payments || []);
    } catch (error) { toast.error('Folyo ayrıntıları yüklenemedi'); }
  };

  const updateRoomStatus = async (roomId, newStatus) => {
    try { await axios.put(`/pms/rooms/${roomId}`, { status: newStatus }); toast.success('Oda durumu güncellendi'); loadData(); loadHousekeepingData();
    } catch (error) { toast.error('Oda durumu güncellenemedi'); }
  };

  const quickUpdateRoomStatus = async (roomId, newStatus) => {
    try { const response = await axios.put(`/housekeeping/room/${roomId}/status?new_status=${newStatus}`); toast.success(response.data.message); loadHousekeepingData(); loadData();
    } catch (error) { toast.error(displayErrorMessage(error.response?.data?.detail || 'Oda durumu güncellenemedi')); }
  };

  const createRoomBlock = async () => {
    if (!selectedRoom) { toast.error('Bir oda seçin'); return; }
    if (!newRoomBlock.reason || !newRoomBlock.start_date) { toast.error('Zorunlu alanları doldurun'); return; }
    try {
      const idempotencyKey = window.crypto?.randomUUID?.() || `room-block-create-${Date.now()}-${Math.random()}`;
      const response = await axios.post('/pms/room-blocks', { room_id: selectedRoom.id, ...newRoomBlock }, { headers: { 'Idempotency-Key': idempotencyKey } });
      if (response.data.warnings?.length > 0) response.data.warnings.forEach(w => toast.warning(w.message));
      toast.success(response.data.message); setOpenDialog(null); setSelectedRoom(null);
      setNewRoomBlock({ type: 'out_of_order', reason: '', details: '', start_date: '', end_date: '', allow_sell: false });
      loadHousekeepingData(); loadData();
    } catch (error) { toast.error(displayErrorMessage(error.response?.data?.detail || 'Oda blokajı oluşturulamadı')); }
  };

  const cancelRoomBlock = async (blockId) => {
    try {
      const idempotencyKey = window.crypto?.randomUUID?.() || `room-block-release-${Date.now()}-${Math.random()}`;
      await axios.post(`/pms/room-blocks/${blockId}/cancel`, null, { headers: { 'Idempotency-Key': idempotencyKey } });
      toast.success('Oda blokajı kaldırıldı'); loadHousekeepingData(); loadData();
    } catch (error) { toast.error(displayErrorMessage(error.response?.data?.detail || 'Oda blokajı kaldırılamadı')); }
  };

  const loadGuest360 = async (guestId, initialSection = 'profile') => {
    const requestId = ++guest360RequestRef.current;
    setSelectedGuest360(guestId);
    setGuest360Data(null);
    setGuest360Error(null);
    setLoadingGuest360(true);
    setGuest360InitialSection(initialSection);
    setOpenDialog('guest360');
    try {
      const response = await axios.get(`/crm/guest/${encodeURIComponent(guestId)}`, { timeout: 15000 });
      if (requestId !== guest360RequestRef.current) return;
      if (response.data?.guest?.id !== guestId) throw new Error('Unexpected guest profile');
      setGuest360Data(response.data);
    } catch (error) {
      if (requestId !== guest360RequestRef.current) return;
      setGuest360Error(error.code === 'ECONNABORTED'
        ? 'İstek zaman aşımına uğradı; misafir profilini yeniden yükleyebilirsiniz.'
        : 'Misafir profili yüklenemedi. Kayıt kaldırılmış veya erişiminiz kısıtlanmış olabilir.');
    } finally {
      if (requestId === guest360RequestRef.current) setLoadingGuest360(false);
    }
  };

  const closeGuest360 = () => {
    guest360RequestRef.current += 1;
    setOpenDialog(null);
    setGuest360Data(null);
    setGuest360Error(null);
    setLoadingGuest360(false);
  };

  const handleSearchResult = (result) => {
    if (result?.type === 'page' && result.data?.path) {
      navigate(result.data.path);
      return;
    }
    const tab = { guest: 'guests', booking: 'bookings', room: 'rooms' }[result?.type];
    if (!tab || !result.data?.id) {
      toast.error('Arama sonucu açılamadı. Lütfen yeniden arayın.');
      return;
    }
    if (!validTabKeys.has(tab)) {
      toast.error('Bu ekrana erişim yetkiniz yok.');
      return;
    }
    // Open the actual entity, even outside the initial 30-day / 100-guest
    // bootstrap. A tab change alone is not a successful entity navigation.
    setActiveTab(tab);
    window.location.hash = tab;
    if (result.type === 'guest') void loadGuest360(result.data.id);
    else if (result.type === 'booking') setReservationDetailId(result.data.id);
    else setSelectedRoom(result.data);
  };

  const addGuestTag = async () => {
    if (!guestTag || !selectedGuest360) return;
    try { await axios.post(`/crm/guest/add-tag?guest_id=${selectedGuest360}&tag=${guestTag}`); toast.success('Etiket eklendi'); setGuestTag(''); loadGuest360(selectedGuest360);
    } catch (error) { toast.error('Etiket eklenemedi'); }
  };

  const addGuestNote = async () => {
    if (!guestNote || !selectedGuest360) return;
    try { await axios.post(`/crm/guest/note?guest_id=${selectedGuest360}&note=${guestNote}`); toast.success('Not eklendi'); setGuestNote(''); loadGuest360(selectedGuest360);
    } catch (error) { toast.error('Not eklenemedi'); }
  };

  if (loading) {
    return (
      <Layout user={user} tenant={tenant} onLogout={onLogout} currentModule="pms" fullWidth>
        <div className="flex items-center justify-center h-screen">
          <div className="text-center">
            <RefreshCw className="w-12 h-12 animate-spin text-slate-700 mx-auto mb-4" />
            <p className="text-lg font-medium text-gray-700">PMS verileri yükleniyor…</p>
            <p className="text-sm text-gray-500 mt-2">Lütfen bekleyin</p>
          </div>
        </div>
      </Layout>
    );
  }

  return (
    <Layout user={user} tenant={tenant} onLogout={onLogout} currentModule="pms" fullWidth>
      <div className="p-3 sm:p-6 space-y-4" aria-busy={refreshing}>
        <div role="status" className="flex h-4 items-center gap-2 text-xs text-slate-500">{refreshing && <><RefreshCw className="h-3.5 w-3.5 animate-spin" />Veriler arka planda güncelleniyor…</>}</div>
        {loadError && <div role="alert" className="flex flex-col gap-3 rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900 sm:flex-row sm:items-center sm:justify-between">
          <span>{loadError}</span>
          <Button variant="outline" size="sm" onClick={() => refreshWorkspace()} disabled={loading || refreshing}>Yeniden dene</Button>
        </div>}
        <div className="flex flex-col justify-between gap-3 lg:flex-row lg:items-start">
          <div>
            <h1 className="text-2xl font-bold mb-2">{workspaceTitle}</h1>
            {hasFrontDeskWorkspace && <p className="text-gray-600">{t('pms.subtitle')}</p>}
          </div>
          <div className="w-full lg:w-96 lg:shrink-0">
            <GlobalSearch user={user} onSelectResult={handleSearchResult} />
          </div>
        </div>

        <Tabs value={activeTab} className="w-full" onValueChange={(v) => { closeReservationDetail(); setActiveTab(v); window.location.hash = v; }}>
          <div className="flex flex-col gap-4" data-testid="pms-full-width-workspace">
            {/* Full-width actions and horizontal module tabs */}
            <div className="w-full min-w-0 space-y-3">
              <Card className="border-slate-200 bg-white shadow-sm">
                <CardContent className="p-3">
                  <div className="sr-only">
                    {t('pms.quickActionsTitle', 'Hızlı İşlemler')}
                  </div>
                  <div className="flex flex-wrap items-center gap-2" data-testid="pms-quick-actions">
                    {canCreatePmsBooking && <Button size="sm" className="justify-start" onClick={() => setOpenDialog('booking')}>
                      <Plus className="w-4 h-4 mr-2.5 text-slate-500" />{t('pms.newBooking', 'Yeni Rezervasyon')}
                    </Button>}
                    {canCreatePmsGuest && <Button size="sm" variant="outline" className="justify-start bg-slate-50 hover:bg-slate-100 border-slate-200 text-slate-700" onClick={() => setOpenDialog('guest')}>
                      <UserPlus className="w-4 h-4 mr-2.5 text-slate-500" />{t('pms.newGuest', 'Yeni Misafir')}
                    </Button>}
                    {validTabKeys.has('reports') && <Button size="sm" variant="outline" className="justify-start bg-slate-50 hover:bg-slate-100 border-slate-200 text-slate-700" onClick={async () => {
                      try { const response = await axios.get('/reports/daily-flash'); if (response.data) { toast.success('Flash rapor hazır'); setActiveTab('reports'); } else { toast.info('Flash rapor verisi yok'); }
                      } catch (error) { toast.error('Rapor oluşturulamadı'); }
                    }}>
                      <FileText className="w-4 h-4 mr-2.5 text-slate-500" />{t('pms.flashReport', 'Flash Rapor')}
                    </Button>}
                    <Button size="sm" variant="outline" className="justify-start bg-slate-50 hover:bg-slate-100 border-slate-200 text-slate-700" onClick={() => refreshWorkspace()}>
                      <RefreshCw className="w-4 h-4 mr-2.5 text-slate-500" />{t('common.refresh', 'Yenile')}
                    </Button>
                  </div>
                </CardContent>
              </Card>

              <Card className="border-slate-200 bg-white shadow-sm">
                <CardContent className="p-2">
                  <div className="sr-only">
                    {t('pms.modulesTitle', 'Modüller')}
                  </div>
                  <TabsList aria-label={t("pms.modulesTitle", "Modüller")} data-testid="pms-module-tabs" className="flex flex-nowrap sm:flex-wrap overflow-x-auto h-auto bg-transparent w-full gap-1 p-0 justify-start">
                    {visibleTabs.map((tab) => {
                      const Icon = tab.icon;
                      const label = tab.labelKey ? t(tab.labelKey) : tab.labelText;
                      return (
                        <TabsTrigger 
                          key={tab.key} 
                          value={tab.key} 
                          data-testid={tab.testId}
                          className="shrink-0 justify-start px-3 py-2 data-[state=active]:bg-blue-50 data-[state=active]:text-blue-700 data-[state=active]:shadow-none hover:bg-slate-100 rounded-md font-medium text-sm text-slate-600 transition-colors"
                        >
                          {Icon ? <Icon className="w-4 h-4 mr-2 opacity-70" /> : null}{label}
                        </TabsTrigger>
                      );
                    })}
                  </TabsList>
                </CardContent>
              </Card>
            </div>

            {/* Full-width active workspace */}
            <div className="flex-1 min-w-0 w-full bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden p-0 sm:p-4">

          {/* Perf fix: yalnız aktif sekme mount. Lazy chunk ilk ziyarette
              indirilir; sonra browser/HTTP cache. TanStack Query cache veriyi
              re-mount sırasında anında geri hidrate eder. Önceki "sticky-mount
              + forceMount" modeli ziyaret edilmiş tüm panelleri arka planda
              canlı tuttuğu için tab geçişi yavaşlıyordu. */}
          {validTabKeys.has(activeTab) && <Suspense fallback={<div className="p-6 text-sm text-slate-500">Yükleniyor…</div>}>
          {activeTab === 'frontdesk' && <div className="mt-4"><GuestExtraRequests /></div>}
          {activeTab === 'frontdesk' && (
            <FrontdeskTab user={user} t={t} arrivals={arrivals} departures={departures} inhouse={inhouse} bookings={bookings} rooms={rooms} guests={guests} businessDate={businessDate} aiPrediction={aiPrediction} aiPatterns={aiPatterns} handleCheckIn={handleCheckIn} handleCheckOut={handleCheckOut} loadFolio={loadFolio} loadFrontDeskData={loadFrontDeskData} loadData={loadData} loading={fdLoading} error={fdError} tenant={tenant} setReservationDetailId={setReservationDetailId} />
          )}
          {activeTab === 'housekeeping' && (
            <HousekeepingTab user={user} roomBlocks={roomBlocks} roomStatusBoard={roomStatusBoard} dueOutRooms={dueOutRooms} stayoverRooms={stayoverRooms} arrivalRooms={arrivalRooms} housekeepingTasks={housekeepingTasks} quickUpdateRoomStatus={quickUpdateRoomStatus} setOpenDialog={setOpenDialog} setSelectedRoom={setSelectedRoom} setNewBooking={setNewBooking} setMaintenanceForm={setMaintenanceForm} setMaintenanceDialogOpen={setMaintenanceDialogOpen} handleUpdateHKTask={handleUpdateHKTask} handleAssignHKTask={handleAssignHKTask} currentUserName={user?.name} currentUserId={user?.id} loadHousekeepingData={loadHousekeepingData} onBookingCardClick={async (bookingId) => {
              setReservationDetailId(bookingId);
            }} toast={toast} loading={hkLoading} />
          )}
          {activeTab === 'rooms' && (
            <TabsContent value="rooms" className="space-y-4">
              <RoomsTab rooms={rooms} bookings={bookings} guests={guests} businessDate={businessDate} handleCheckIn={handleCheckIn} handleCheckOut={handleCheckOut} onPayment={(bookingId) => { setReservationDetailId(bookingId); }} onGuestClick={(guestId) => { const guest = guests.find(g => g.id === guestId); if (guest) { setSelectedGuest(guest); setOpenDialog('guestInfo'); } }} onBookingDoubleClick={(booking) => setReservationDetailId(booking.id)} onDataRefresh={refreshWorkspace} onAddRoom={canCreatePmsRoom ? () => setOpenDialog('room') : undefined} onBulkAddRooms={canCreatePmsRoom ? () => setOpenDialog('bulk-rooms') : undefined} />
              {selectedRoom && <RoomFeaturesPanel room={selectedRoom} onUpdate={loadData} />}
            </TabsContent>
          )}
          {activeTab === 'guests' && (
            <GuestsTab guests={guests} setOpenDialog={setOpenDialog} setSelectedGuest360={setSelectedGuest360} loadGuest360={loadGuest360} setNewBooking={setNewBooking} onGuestsChanged={loadData} t={t} />
          )}
          {activeTab === 'bookings' && (
            <BookingsTab user={user} bookingStats={bookingStats} bookings={bookingListRows} businessDate={businessDate} historyLoading={bookingHistory.loading} historyError={bookingHistory.error} retryHistory={bookingHistory.refresh} groupedBookings={groupedBookings} guests={guests} rooms={rooms} companies={companies} handleCheckIn={handleCheckIn} handleCheckOut={handleCheckOut} loadBookingFolios={loadBookingFolios} loadGuest360={loadGuest360} setSelectedGuest360={setSelectedGuest360} setOpenDialog={setOpenDialog} setSelectedBooking={setSelectedBooking} setSelectedBookingDetail={setSelectedBookingDetail} setReservationDetailId={setReservationDetailId} toast={toast} isLite={isLite} roomsCount={roomsCount} activeTab={activeTab} />
          )}
          {activeTab === 'cashier' && <TabsContent value="cashier" className="space-y-4"><CashierTab user={user} /></TabsContent>}
          {activeTab === 'upsell' && <TabsContent value="upsell" className="space-y-4"><UpsellTab bookings={bookings} /></TabsContent>}
          {activeTab === 'reports' && <TabsContent value="reports" className="space-y-4"><ReportsTab /></TabsContent>}
          {activeTab === 'flash' && <TabsContent value="flash" className="space-y-4"><FlashReportContent rooms={rooms} bookings={bookings} arrivals={arrivals} departures={departures} inhouse={inhouse} /></TabsContent>}
          {activeTab === 'tasks' && <TabsContent value="tasks" className="space-y-4"><StaffTaskManager currentUser={user} /></TabsContent>}
          {activeTab === 'feedback' && <TabsContent value="feedback" className="space-y-4"><FeedbackSystem /></TabsContent>}
          {activeTab === 'allotment' && <TabsContent value="allotment" className="space-y-4"><AllotmentGrid rooms={rooms} /></TabsContent>}
          {activeTab === 'pos' && <TabsContent value="pos" className="space-y-4"><POSTab businessDate={businessDate} user={user} /></TabsContent>}
          {activeTab === 'laundry' && <TabsContent value="laundry" className="space-y-4"><LaundryTab /></TabsContent>}
          {activeTab === 'concierge' && <TabsContent value="concierge" className="space-y-4"><ConciergeDesk /></TabsContent>}
          {activeTab === 'revenue' && <TabsContent value="revenue" className="space-y-4"><RevenueControls rooms={rooms} /></TabsContent>}
          {activeTab === 'manager_report' && <TabsContent value="manager_report" className="space-y-4"><ManagerDailyReport businessDate={businessDate} rooms={rooms} bookings={bookings} /></TabsContent>}
          {activeTab === 'kbs' && <TabsContent value="kbs" className="space-y-4"><KBSNotification tenantId={tenant?.id || tenant?._id || tenant?.tenant_id} bookings={bookings} guests={guests} /></TabsContent>}
          {activeTab === 'kvkk' && <TabsContent value="kvkk" className="space-y-4"><KVKKManager /></TabsContent>}
          </Suspense>}
            </div>
          </div>
        </Tabs>

        {/* Dialogs */}
        <FolioDialog user={user} open={openDialog === 'folio'} onClose={() => setOpenDialog(null)} folio={folio} bookingId={selectedBooking} onFolioUpdated={() => refreshFolio(selectedBooking)} />
        <RoomCreateDialog open={openDialog === 'room'} onClose={() => setOpenDialog(null)} onRoomCreated={loadData} />
        <RoomImageUploadDialog open={openDialog === 'room-images'} onClose={() => setOpenDialog(null)} selectedRoom={selectedRoom} setSelectedRoom={setSelectedRoom} onDataRefresh={loadData} />
        <BulkDeleteRoomsDialog open={openDialog === 'bulk-delete-rooms'} onClose={() => setOpenDialog(null)} selectedRooms={selectedRooms} rooms={rooms} onDeleted={() => { setSelectedRooms([]); setBulkRoomMode(false); loadData(); }} />
        <BulkRoomsDialog open={openDialog === 'bulk-rooms'} onClose={() => setOpenDialog(null)} onRoomsCreated={loadData} user={user} />
        <GuestCreateDialog open={openDialog === 'guest' || (openDialog === 'booking' && bookingChildDialog === 'guest')} onClose={() => { if (openDialog === 'booking') setBookingChildDialog(null); else setOpenDialog(null); }} onGuestCreated={(guest) => {
          if (openDialog === 'booking' && guest?.id) setNewBooking((current) => ({ ...current, guest_id: guest.id, guest_profile: guest, guest_phone: guest.phone || '' }));
          loadData();
        }} />
        {/* Tur 5: Büyük dialog'lar lazy + sticky-visited.
            Bir kez açıldıktan sonra DOM'da kalır (visitedDialogs Set),
            chunk yeniden indirilmez, kapanış animasyonu çalışır.
            open prop her zaman gerçek koşulu yansıtır → modal davranışı korunur. */}
        {visitedDialogs.has('booking') && (
          <Suspense fallback={null}>
            <BookingDialog availabilityVersion={availabilityVersion} open={openDialog === 'booking'} onClose={() => { setBookingChildDialog(null); setOpenDialog(null); }} guests={guests} rooms={rooms} companies={companies} ratePlans={ratePlans} packages={packages} newBooking={newBooking} setNewBooking={setNewBooking} multiRoomBooking={multiRoomBooking} occupancyPricingRules={occupancyPricingRules} handleCreateBooking={handleCreateBooking} handleCompanySelect={handleCompanySelect} handleContractedRateSelect={handleContractedRateSelect} handleChildrenChange={handleChildrenChange} handleChildAgeChange={handleChildAgeChange} addRoomToMultiBooking={addRoomToMultiBooking} removeRoomFromMultiBooking={removeRoomFromMultiBooking} updateMultiRoomField={updateMultiRoomField} updateMultiRoomChildrenAges={updateMultiRoomChildrenAges} updateMultiRoomChildAge={updateMultiRoomChildAge} isLite={isLite} setOpenDialog={(name) => (name === 'guest' || name === 'company' ? setBookingChildDialog(name) : setOpenDialog(name))} />
          </Suspense>
        )}
        <CompanyDialog open={openDialog === 'company' || (openDialog === 'booking' && bookingChildDialog === 'company')} onClose={() => { if (openDialog === 'booking') setBookingChildDialog(null); else setOpenDialog(null); }} newCompany={newCompany} setNewCompany={setNewCompany} onSubmit={handleCreateCompany} />
        {visitedDialogs.has('folio-view') && (
          <Suspense fallback={null}>
            <FolioViewDialog open={openDialog === 'folio-view'} onClose={() => setOpenDialog(null)} selectedFolio={selectedFolio} folios={folios} folioCharges={folioCharges} folioPayments={folioPayments} guests={guests} bookings={bookings} onChargePosted={(folioId) => { loadFolioDetails(folioId); void refreshWorkspace(); }} onPaymentPosted={(folioId) => { loadFolioDetails(folioId); void refreshWorkspace(); }} onPickFolio={(folioId) => loadFolioDetails(folioId)} isLoading={folioLoading} />
          </Suspense>
        )}
        <HKTaskDialog open={openDialog === 'hktask'} onClose={() => setOpenDialog(null)} rooms={rooms} newHKTask={newHKTask} setNewHKTask={setNewHKTask} onSubmit={handleCreateHKTask} />
        <RoomBlockCreateDialog open={openDialog === 'roomblock'} onClose={() => { setOpenDialog(null); setSelectedRoom(null); }} rooms={rooms} selectedRoom={selectedRoom} setSelectedRoom={setSelectedRoom} newRoomBlock={newRoomBlock} setNewRoomBlock={setNewRoomBlock} onSubmit={createRoomBlock} />
        <RoomBlockViewDialog open={openDialog === 'roomblock-view'} onClose={() => setOpenDialog(null)} roomBlocks={roomBlocks} onCancel={cancelRoomBlock} />
        <FindRoomDialog rooms={rooms} open={openDialog === 'findroom'} onClose={() => setOpenDialog(null)} findRoomCriteria={findRoomCriteria} setFindRoomCriteria={setFindRoomCriteria} businessDate={businessDate} onRoomSelected={canCreateBooking ? (room) => {
          const adults = Math.max(1, Number(findRoomCriteria.guests) || 1);
          setNewBooking((current) => ({ ...current, check_in: findRoomCriteria.check_in, check_out: findRoomCriteria.check_out, room_id: room.id, adults, children: 0, children_ages: [], guests_count: adults }));
          setMultiRoomBooking([{ room_id: room.id, adults, children: 0, children_ages: [], total_amount: 0, base_rate: 0, rate_plan: '', package_code: null }]);
          setOpenDialog('booking');
        } : undefined} />
        <PaymentDialog
          open={openDialog === 'payment'}
          onClose={() => setOpenDialog(null)}
          paymentForm={paymentForm}
          setPaymentForm={setPaymentForm}
          selectedBooking={bookings.find((booking) => booking.id === selectedBooking) || null}
          onPaymentDone={() => { void refreshWorkspace(); }}
        />

        {selectedBookingDetail && (
          <BookingDetailDialog
            open={openDialog === 'bookingDetail'}
            onClose={() => { setOpenDialog(null); setSelectedBookingDetail(null); }}
            booking={selectedBookingDetail}
            guests={guests}
            rooms={rooms}
            companies={companies}
            onCheckIn={handleCheckIn}
            onCheckOut={handleCheckOut}
            onViewFolio={loadBookingFolios}
            onBookingUpdated={refreshWorkspace}
          />
        )}

        {selectedGuest && (
          <GuestInfoDialog
            open={openDialog === 'guestInfo'}
            onClose={() => { setOpenDialog(null); setSelectedGuest(null); }}
            guest={selectedGuest}
          />
        )}

        {visitedDialogs.has('guest360') && (
          <Suspense fallback={null}>
            <Guest360Dialog
              open={openDialog === 'guest360'}
              onClose={closeGuest360}
              guest360Data={guest360Data}
              loadingGuest360={loadingGuest360}
              error={guest360Error}
              selectedGuest360={selectedGuest360}
              loadGuest360={loadGuest360}
              initialSection={guest360InitialSection}
              guestTag={guestTag}
              setGuestTag={setGuestTag}
              guestNote={guestNote}
              setGuestNote={setGuestNote}
              addGuestTag={addGuestTag}
              addGuestNote={addGuestNote}
            />
          </Suspense>
        )}

        <MaintenanceDialog
          open={maintenanceDialogOpen}
          onClose={() => setMaintenanceDialogOpen(false)}
          maintenanceForm={maintenanceForm}
          setMaintenanceForm={setMaintenanceForm}
          onSuccess={() => { loadHousekeepingData(); loadData(); }}
        />

        {reservationDetailId && (
          <Suspense fallback={null}>
            <ReservationDetailModal
              bookingId={reservationDetailId}
              property={tenant}
              onClose={closeReservationDetail}
              onOperationComplete={() => { void refreshWorkspace(); }}
              allBookings={bookings}
            />
          </Suspense>
        )}

        {bookingConflict && (
          <Suspense fallback={null}>
            <BookingConflictDialog
              conflict={bookingConflict}
              open={!!bookingConflict}
              onClose={() => setBookingConflict(null)}
              onPickAlternative={(room) => {
                setMultiRoomBooking((prev) => {
                  if (!prev || prev.length === 0) return prev;
                  const copy = [...prev];
                  copy[0] = { ...copy[0], room_id: room.id, room_profile: room };
                  return copy;
                });
                setBookingConflict(null);
                toast.info(`Oda ${room.room_number} ilk satıra atandı. Lütfen rezervasyonu tekrar kaydedin.`);
              }}
            />
          </Suspense>
        )}

        <FloatingActionButton
          actions={[
            canCreatePmsBooking && { label: t('pms.newBooking', 'Yeni Rezervasyon'), icon: Calendar, onClick: () => setOpenDialog('booking') },
            canCreatePmsGuest && { label: t('pms.newGuest', 'Yeni Misafir'), icon: UserPlus, onClick: () => setOpenDialog('guest') },
            canCreatePmsRoom && { label: t('pms.newRoom', 'Yeni Oda'), icon: BedDouble, onClick: () => setOpenDialog('room') },
          ].filter(Boolean)}
        />
      </div>
    </Layout>
  );
};

export default PMSModule;
