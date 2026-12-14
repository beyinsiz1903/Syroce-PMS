import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import React, { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import axios from 'axios';
import { toast } from 'sonner';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { PageHeader } from '@/components/ui/page-header';
import { KpiCard } from '@/components/ui/kpi-card';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible';
import { 
  ArrowLeft, 
  Bed, 
  CheckCircle, 
  Clock, 
  Users,
  AlertCircle,
  TrendingUp,
  BarChart3,
  RefreshCw,
  Package,
  Search,
  MapPin,
  History,
  Plus,
  ChevronDown,
  ChevronRight,
  Sparkles,
  Home,
  Camera
} from 'lucide-react';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import PhotoUploadComponent from '@/components/PhotoUploadComponent';
import ArrivalQueue from '@/components/pms/ArrivalQueue';
import HousekeepingTaskInbox from '@/components/HousekeepingTaskInbox';
import { useTranslation } from 'react-i18next';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { canAccessPath, hasEffectivePermission, hasHousekeepingWorkRole } from '@/utils/moduleAccess';

const MobileHousekeeping = ({ user }) => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const canUpdateRoom = hasHousekeepingWorkRole(user);
  const canUpdateInBulk = hasEffectivePermission(user, 'system_settings');
  const canOpenHousekeeping = canAccessPath(user, '/housekeeping');
  const [loading, setLoading] = useState(true);
  const [showArrivalQueue, setShowArrivalQueue] = useState(false);
  const [roomStatus, setRoomStatus] = useState(null);
  const [dueOut, setDueOut] = useState([]);
  const [arrivals, setArrivals] = useState([]);
  const [staffPerformance, setStaffPerformance] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  const [lostFoundModalOpen, setLostFoundModalOpen] = useState(false);
  const [inventoryModalOpen, setInventoryModalOpen] = useState(false);
  const [taskAssignmentsModalOpen, setTaskAssignmentsModalOpen] = useState(false);
  const [statusLogsModalOpen, setStatusLogsModalOpen] = useState(false);
  const [lostFoundItems, setLostFoundItems] = useState([]);
  const [inventoryItems, setInventoryItems] = useState([]);
  const [taskAssignments, setTaskAssignments] = useState([]);
  const [statusLogs, setStatusLogs] = useState([]);
  const [filterStatus, setFilterStatus] = useState('all');
  const [confirmDialogOpen, setConfirmDialogOpen] = useState(false);
  const [pendingStatusChange, setPendingStatusChange] = useState(null);
  const [openCategories, setOpenCategories] = useState({
    dirty: false,
    cleaning: false,
    inspected: false,
    clean: false,
    dueOut: false,
    arrivals: false
  });
  const [selectedRooms, setSelectedRooms] = useState([]);
  const [bulkUpdateMode, setBulkUpdateMode] = useState(false);
  const [filterStaff, setFilterStaff] = useState('all');
  const [cleaningRequests, setCleaningRequests] = useState([]);
  const [cleaningRequestsExpanded, setCleaningRequestsExpanded] = useState(true);
  const [photoModalOpen, setPhotoModalOpen] = useState(false);
  const [selectedPhotoRoom, setSelectedPhotoRoom] = useState(null);
  const [photoGallery, setPhotoGallery] = useState([]);
  const [loadingPhotos, setLoadingPhotos] = useState(false);
  const allRooms = roomStatus?.rooms || [];
  const isSelectingRooms = canUpdateInBulk && bulkUpdateMode;

  useEffect(() => {
    loadData();
  }, []);

  const loadData = async (showLoading = true) => {
    if (showLoading) setLoading(true);
    const [status, departures, checkins, performance, requests] = await Promise.allSettled([
      axios.get('/pms/housekeeping/rooms'),
      axios.get('/housekeeping/due-out'),
      axios.get('/housekeeping/arrivals'),
      axios.get('/housekeeping/staff-performance-table'),
      axios.get('/housekeeping/cleaning-requests', { params: { status: 'pending' } }),
    ]);

    const statusData = status.value?.data;
    setRoomStatus(Array.isArray(statusData?.rooms) && statusData.summary ? statusData : null);
    setDueOut((departures.value?.data?.due_out_rooms || []).filter(room => room.is_today));
    setArrivals(checkins.value?.data?.arrival_rooms || []);
    setStaffPerformance(performance.value?.data || null);
    setCleaningRequests(requests.value?.data?.categories?.pending || []);
    setLoading(false);
    setRefreshing(false);
  };

  const fetchRoomPhotosForModal = async (roomId) => {
    if (!roomId) return;
    setLoadingPhotos(true);
    try {
      const res = await axios.get(`/housekeeping/room/${roomId}/photos`);
      setPhotoGallery(res.data.photos || []);
    } catch (error) {
      toast.error('Fotoğraf geçmişi yüklenemedi');
    } finally {
      setLoadingPhotos(false);
    }
  };

  const handlePhotoRoomChange = (roomId) => {
    const targetRoom = allRooms.find((room) => room.id === roomId);
    if (!targetRoom) return;
    setSelectedPhotoRoom(targetRoom);
    fetchRoomPhotosForModal(roomId);
  };

  const openPhotoModal = (room) => {
    const preferredRoom =
      room ||
      getRoomsByStatus('cleaning')[0] ||
      getRoomsByStatus('dirty')[0] ||
      allRooms[0];
    if (!preferredRoom) {
      toast.error('Oda listesi henüz hazır değil');
      return;
    }
    setSelectedPhotoRoom(preferredRoom);
    setPhotoModalOpen(true);
    fetchRoomPhotosForModal(preferredRoom.id);
  };

  const handleCleaningRequestStatus = async (requestId, newStatus) => {
    if (!canUpdateRoom) return;
    try {
      await axios.put(`/housekeeping/cleaning-request/${requestId}/status`, { status: newStatus });
      toast.success(`Talep ${newStatus === 'in_progress' ? 'başlatıldı' : 'tamamlandı'}`);
      loadData(); // Reload data
    } catch (error) {
      toast.error(t('messages.error.generic'));
    }
  };

  const getFilteredRooms = () => {
    if (filterStatus === 'all') return allRooms;
    return allRooms.filter(room => room.status === filterStatus);
  };

  const toggleCategory = (category) => {
    setOpenCategories(prev => ({
      ...prev,
      [category]: !prev[category]
    }));
  };

  const getRoomsByStatus = (status) => {
    return allRooms.filter(room => room.housekeeping_status === status);
  };

  const handleRefresh = () => {
    setRefreshing(true);
    loadData();
  };

  const loadLostFound = async () => {
    try {
      const res = await axios.get('/housekeeping/lost-found/items');
      setLostFoundItems(res.data.items || []);
      setLostFoundModalOpen(true);
    } catch (error) {
      toast.error('Kayıp Eşya');
    }
  };

  const loadInventory = async () => {
    try {
      const res = await axios.get('/housekeeping/inventory');
      setInventoryItems(res.data.inventory_items || []);
      setInventoryModalOpen(true);
    } catch (error) {
      toast.error('Envanter');
    }
  };

  const loadTaskAssignments = async () => {
    try {
      const res = await axios.get('/housekeeping/task-assignments');
      setTaskAssignments(res.data.assignments || []);
      setTaskAssignmentsModalOpen(true);
    } catch (error) {
      toast.error('Görev');
    }
  };

  const loadStatusLogs = async () => {
    try {
      const res = await axios.get('/housekeeping/status-change-logs');
      setStatusLogs(res.data.logs || []);
      setStatusLogsModalOpen(true);
    } catch (error) {
      toast.error('Kayıt');
    }
  };

  const handleCreateLostFound = async (formData) => {
    try {
      await axios.post('/housekeeping/lost-found/item', {
        item_description: formData.get('item_description'),
        location_found: formData.get('location_found'),
        found_by: formData.get('found_by'),
        category: formData.get('category'),
        room_number: formData.get('room_number'),
        notes: formData.get('notes')
      });
      toast.success('Kaydedildi');
      loadLostFound();
    } catch (error) {
      toast.error('Hata');
    }
  };

  const handleStatusChangeRequest = (roomId, roomNumber, currentStatus, newStatus) => {
    if (!canUpdateRoom) return;
    setPendingStatusChange({ roomId, roomNumber, currentStatus, newStatus });
    setConfirmDialogOpen(true);
  };

  const confirmStatusChange = async () => {
    if (!pendingStatusChange || !canUpdateRoom) return;
    
    try {
      await axios.put(`/pms/housekeeping/rooms/${pendingStatusChange.roomId}/status`, { status: pendingStatusChange.newStatus });
      toast.success(`Oda ${pendingStatusChange.roomNumber}`);
      loadData(); // Reload data
      setConfirmDialogOpen(false);
      setPendingStatusChange(null);
    } catch (error) {
      console.error('Status update error:', error);
      toast.error(displayErrorMessage(error.response?.status === 409 ? 'Oda durumu değişti. Liste yenileniyor.' : 'Oda durumu güncellenemedi.'));
      if (error.response?.status === 409) loadData();
      setConfirmDialogOpen(false);
    }
  };

  const cancelStatusChange = () => {
    setConfirmDialogOpen(false);
    setPendingStatusChange(null);
  };

  const toggleRoomSelection = (roomId) => {
    setSelectedRooms(prev => 
      prev.includes(roomId) ? prev.filter(id => id !== roomId) : [...prev, roomId]
    );
  };

  const handleBulkStatusUpdate = async (newStatus) => {
    if (!canUpdateInBulk) return;
    if (selectedRooms.length === 0) {
      toast.error('Oda seçin');
      return;
    }

    try {
      const { data } = await axios.put('/pms/housekeeping/rooms/bulk-status', null, {
        params: { room_ids: selectedRooms, status: newStatus },
      });
      const updatedCount = data?.updated_count ?? 0;
      if (data?.conflicted_room_ids?.length) {
        toast.warning(`${updatedCount} oda güncellendi. Durumu değişen odalar için listeyi kontrol edin.`);
      } else {
        toast.success(`${updatedCount} oda güncellendi`);
      }
      setSelectedRooms([]);
      setBulkUpdateMode(false);
      loadData();
    } catch (error) {
      toast.error('Toplu güncelleme hatası');
    }
  };

  const getActionText = (currentStatus, newStatus) => {
    if (currentStatus === 'dirty' && newStatus === 'cleaning') {
      return 'Başla';
    } else if (currentStatus === 'cleaning' && newStatus === 'inspected') {
      return 'Tamamla';
    } else if (currentStatus === 'inspected' && newStatus === 'clean') {
      return 'Temiz';
    } else if (currentStatus === 'clean' && newStatus === 'dirty') {
      return 'Kirli';
    }
    return 'Onayla';
  };

  const getActionDescription = (roomNumber, currentStatus, newStatus) => {
    if (currentStatus === 'clean' && newStatus === 'dirty') {
      return `${roomNumber} → Kirli`;
    } else if (currentStatus === 'dirty' && newStatus === 'cleaning') {
      return `${roomNumber} → Temizleniyor`;
    } else if (currentStatus === 'cleaning' && newStatus === 'inspected') {
      return `${roomNumber} → Kontrol`;
    } else if (currentStatus === 'inspected' && newStatus === 'clean') {
      return `${roomNumber} → Temiz`;
    }
    return `Oda ${roomNumber}`;
  };

  const getStatusColor = (status) => {
    const colors = {
      dirty: 'bg-red-100 text-red-700 border-red-300',
      cleaning: 'bg-yellow-100 text-yellow-700 border-yellow-300',
      inspected: 'bg-blue-100 text-blue-700 border-blue-300',
      available: 'bg-green-100 text-green-700 border-green-300',
      occupied: 'bg-indigo-100 text-indigo-700 border-indigo-300',
      maintenance: 'bg-amber-100 text-amber-700 border-amber-300'
    };
    return colors[status] || 'bg-gray-100 text-gray-700 border-gray-300';
  };

  const getNextStatus = (currentStatus) => {
    const statusFlow = {
      dirty: 'cleaning',
      cleaning: 'inspected',
      inspected: 'clean',
      clean: 'dirty'
    };
    return statusFlow[currentStatus];
  };

  const getStatusIcon = (status) => {
    switch(status) {
      case 'dirty': return '';
      case 'cleaning': return '';
      case 'inspected': return '';
      case 'available': return '\u2713';
      case 'occupied': return '';
      default: return '';
    }
  };

  if (loading) {
    return (
      <div className="min-h-screen bg-gray-50 flex items-center justify-center">
        <div className="text-center">
          <RefreshCw className="w-8 h-8 animate-spin text-blue-600 mx-auto mb-2" />
          <p className="text-gray-600">{t("common.loading")}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-background">
      <div className="mx-auto max-w-6xl space-y-4 px-4 pb-20 pt-4 sm:px-6">
        <PageHeader
          className="mb-0"
          icon={Bed}
          title={t('hkDashboard.mobileApp')}
          actions={<>
            {canOpenHousekeeping && <Button variant="outline" size="sm" onClick={() => navigate('/housekeeping')}>
              <ArrowLeft className="mr-1.5 size-4" />{t('hkDashboard.title')}
            </Button>}
            <Button aria-label="Ana Sayfa" variant="outline" size="sm" onClick={() => navigate('/')}>
              <Home className="size-4" />
            </Button>
            <Button variant="outline" size="sm" onClick={handleRefresh} disabled={refreshing}>
              <RefreshCw className={`mr-1.5 size-4 ${refreshing ? 'animate-spin' : ''}`} />Yenile
            </Button>
          </>}
        />

        {canUpdateRoom && <Button variant="outline" size="sm" onClick={() => setShowArrivalQueue(true)}>{t('arrivalQueue.housekeepingTitle')}</Button>}
        {showArrivalQueue && <ArrivalQueue housekeeping onClose={() => setShowArrivalQueue(false)} />}

        {user?.id && canUpdateRoom && <HousekeepingTaskInbox user={user} onRoomUpdated={() => loadData(false)} />}

        {!roomStatus && <p role="alert" className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
          Oda durumları yüklenemedi. Yenileyip tekrar deneyin.
        </p>}
        {/* Bulk Action Controls */}
        {canUpdateInBulk && roomStatus && (isSelectingRooms ? (
          <Card className="bg-indigo-50 border-indigo-200">
            <CardContent className="p-3">
              <div className="flex items-center justify-between mb-2">
                <span className="text-sm font-bold text-indigo-700">
                  {selectedRooms.length} oda seçildi
                </span>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setBulkUpdateMode(false);
                    setSelectedRooms([]);
                  }}
                  className="h-7 text-xs"
                >
                  İptal
                </Button>
              </div>
              <div className="grid grid-cols-4 gap-2">
                <Button
                  size="sm"
                  className="h-8 text-xs bg-yellow-600 hover:bg-yellow-700"
                  onClick={() => handleBulkStatusUpdate('cleaning')}
                >
                  Başla
                </Button>
                <Button
                  size="sm"
                  className="h-8 text-xs bg-blue-600 hover:bg-blue-700"
                  onClick={() => handleBulkStatusUpdate('inspected')}
                >
                  Kontrol
                </Button>
                <Button
                  size="sm"
                  className="h-8 text-xs bg-green-600 hover:bg-green-700"
                  onClick={() => handleBulkStatusUpdate('clean')}
                >
                  Temiz
                </Button>
                <Button
                  size="sm"
                  className="h-8 text-xs bg-red-600 hover:bg-red-700"
                  onClick={() => handleBulkStatusUpdate('dirty')}
                >
                   Kirli
                </Button>
              </div>
            </CardContent>
          </Card>
        ) : (
          <Button
            size="sm"
            variant="outline"
            onClick={() => setBulkUpdateMode(true)}
          >
            Toplu İşlem Modu
          </Button>
        ))}

        {/* Quick Stats */}
        {roomStatus && <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <KpiCard icon={AlertCircle} label="Kirli" value={roomStatus.summary.dirty ?? 0} intent="danger" />
          <KpiCard icon={CheckCircle} label="Temiz" value={roomStatus.summary.clean ?? 0} intent="success" />
          <KpiCard icon={Bed} label="Kontrol edildi" value={roomStatus.summary.inspected ?? 0} intent="info" />
          <KpiCard icon={Clock} label="Temizleniyor" value={roomStatus.summary.cleaning ?? 0} intent="warning" />
        </div>}

        {/* Due Out Today - Collapsible */}
        {dueOut.length > 0 && (
          <Collapsible open={openCategories.dueOut} onOpenChange={() => setOpenCategories({...openCategories, dueOut: !openCategories.dueOut})}>
            <Card>
              <CollapsibleTrigger className="w-full">
                <CardHeader className="pb-3 cursor-pointer hover:bg-gray-50 transition-colors">
                  <CardTitle className="text-lg flex items-center justify-between">
                    <div className="flex items-center">
                      <AlertCircle className="w-5 h-5 mr-2 text-amber-600" />
                      Bugün Çıkış Yapacaklar ({dueOut.filter(r => r.is_today).length})
                    </div>
                    {openCategories.dueOut ? (
                      <ChevronDown className="w-5 h-5 text-gray-400" />
                    ) : (
                      <ChevronRight className="w-5 h-5 text-gray-400" />
                    )}
                  </CardTitle>
                </CardHeader>
              </CollapsibleTrigger>
              <CollapsibleContent>
                <CardContent className="space-y-2">
                  {dueOut.filter(r => r.is_today).map((room) => (
                    <div key={room.booking_id} className="flex items-center justify-between p-3 bg-amber-50 rounded-lg border border-amber-200">
                      <div>
                        <p className="font-bold text-gray-900">Oda {room.room_number}</p>
                        <p className="text-sm text-gray-600">{room.guest_name}</p>
                      </div>
                      <Badge variant="outline" className="bg-white">
                        {new Date(room.checkout_date).toLocaleTimeString('tr-TR', { hour: '2-digit', minute: '2-digit' })}
                      </Badge>
                    </div>
                  ))}
                </CardContent>
              </CollapsibleContent>
            </Card>
          </Collapsible>
        )}

        {/* Arrivals Today - Collapsible */}
        {arrivals.length > 0 && (
          <Collapsible open={openCategories.arrivals} onOpenChange={() => setOpenCategories({...openCategories, arrivals: !openCategories.arrivals})}>
            <Card>
              <CollapsibleTrigger className="w-full">
                <CardHeader className="pb-3 cursor-pointer hover:bg-gray-50 transition-colors">
                  <CardTitle className="text-lg flex items-center justify-between">
                    <div className="flex items-center">
                      <Users className="w-5 h-5 mr-2 text-green-600" />
                      Bugün Gelenler - Hazır Odalar ({arrivals.filter(r => r.ready).length}/{arrivals.length})
                    </div>
                    {openCategories.arrivals ? (
                      <ChevronDown className="w-5 h-5 text-gray-400" />
                    ) : (
                      <ChevronRight className="w-5 h-5 text-gray-400" />
                    )}
                  </CardTitle>
                </CardHeader>
              </CollapsibleTrigger>
              <CollapsibleContent>
                <CardContent className="space-y-2">
                  {arrivals.map((room) => (
                    <div key={room.booking_id} className={`flex items-center justify-between p-3 rounded-lg border ${
                      room.ready ? 'bg-green-50 border-green-200' : 'bg-red-50 border-red-200'
                    }`}>
                      <div>
                        <p className="font-bold text-gray-900">Oda {room.room_number}</p>
                        <p className="text-sm text-gray-600">{room.guest_name}</p>
                      </div>
                      <Badge className={room.ready ? 'bg-green-500' : 'bg-red-500'}>
                        {room.ready ? 'Hazır' : 'Hazır Değil'}
                      </Badge>
                    </div>
                  ))}
                </CardContent>
              </CollapsibleContent>
            </Card>
          </Collapsible>
        )}

        {/* Cleaning Requests - New Feature */}
        {cleaningRequests.length > 0 && (
          <Collapsible open={cleaningRequestsExpanded} onOpenChange={() => setCleaningRequestsExpanded(!cleaningRequestsExpanded)}>
            <Card className="border-2 border-teal-200 bg-teal-50">
              <CollapsibleTrigger className="w-full">
                <CardHeader className="pb-3 cursor-pointer hover:bg-teal-100 transition-colors">
                  <CardTitle className="text-lg flex items-center justify-between">
                    <div className="flex items-center">
                      <Sparkles className="w-5 h-5 mr-2 text-teal-600" />
                      Misafir Temizlik Talepleri ({cleaningRequests.length})
                    </div>
                    {cleaningRequestsExpanded ? (
                      <ChevronDown className="w-5 h-5 text-gray-400" />
                    ) : (
                      <ChevronRight className="w-5 h-5 text-gray-400" />
                    )}
                  </CardTitle>
                </CardHeader>
              </CollapsibleTrigger>
              <CollapsibleContent>
                <CardContent className="space-y-2">
                  {cleaningRequests.map((request) => (
                    <div key={request.id} className="p-3 bg-white rounded-lg border border-teal-200">
                      <div className="flex items-center justify-between mb-2">
                        <div className="flex items-center gap-2">
                          <Bed className="w-4 h-4 text-teal-600" />
                          <span className="font-bold text-gray-900">Oda {request.room_number}</span>
                          {request.priority === 'urgent' && (
                            <span className="text-xs px-2 py-1 bg-red-100 text-red-700 rounded">ACİL</span>
                          )}
                        </div>
                        <span className="text-xs text-gray-500">
                          {new Date(request.requested_at).toLocaleTimeString('tr-TR', { hour: '2-digit', minute: '2-digit' })}
                        </span>
                      </div>
                      <p className="text-sm text-gray-600 mb-2">{request.guest_name}</p>
                      {request.notes && (
                        <p className="text-xs text-gray-500 italic mb-2">"{request.notes}"</p>
                      )}
                      {canUpdateRoom && <div className="flex gap-2">
                        <Button
                          size="sm"
                          onClick={() => handleCleaningRequestStatus(request.id, 'in_progress')}
                          className="flex-1 bg-blue-600 hover:bg-blue-700 text-xs"
                        >
                          Başlat
                        </Button>
                        <Button 
                          size="sm" 
                          onClick={() => handleCleaningRequestStatus(request.id, 'completed')}
                          className="flex-1 bg-green-600 hover:bg-green-700 text-xs"
                        >
                          Tamamla
                        </Button>
                      </div>}
                    </div>
                  ))}
                </CardContent>
              </CollapsibleContent>
            </Card>
          </Collapsible>
        )}

        <div className="space-y-3">
          {[
            { status: 'dirty', label: 'Kirli Odalar', action: 'Başla' },
            { status: 'cleaning', label: t('housekeeping.cleaning'), action: 'Temizlendi' },
            { status: 'inspected', label: 'Kontrol Edildi', action: 'Temiz Olarak İşaretle' },
            { status: 'clean', label: 'Temiz Odalar', action: 'Kirli' },
          ].map(({ status, label, action }) => {
            const rooms = getRoomsByStatus(status);
            if (!rooms.length) return null;
            const isOpen = openCategories[status];
            return (
              <Collapsible key={status} open={isOpen} onOpenChange={() => toggleCategory(status)}>
                <Card>
                  <CollapsibleTrigger className="w-full">
                    <CardHeader className="flex flex-row items-center justify-between space-y-0 py-3 text-left">
                      <div>
                        <p className="font-semibold text-foreground">{label}</p>
                        <p className="text-xs text-muted-foreground">{rooms.length} oda</p>
                      </div>
                      {isOpen ? <ChevronDown className="size-5" /> : <ChevronRight className="size-5" />}
                    </CardHeader>
                  </CollapsibleTrigger>
                  <CollapsibleContent>
                    <CardContent className="space-y-2 pt-0">
                      {rooms.map(room => (
                        <div key={room.id} className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/30 p-3">
                          {isSelectingRooms && <input
                            aria-label={`${room.room_number} numaralı odayı seç`}
                            type="checkbox"
                            className="size-5 shrink-0"
                            checked={selectedRooms.includes(room.id)}
                            onChange={() => toggleRoomSelection(room.id)}
                          />}
                          <div className="min-w-0 flex-1">
                            <p className="text-sm font-semibold">Oda {room.room_number}</p>
                            <p className="text-xs text-muted-foreground">{room.room_type}</p>
                          </div>
                          {canUpdateRoom && !isSelectingRooms && <Button
                            size="sm"
                            variant="outline"
                            onClick={() => handleStatusChangeRequest(room.id, room.room_number, status, getNextStatus(status))}
                          >
                            {action}
                          </Button>}
                        </div>
                      ))}
                    </CardContent>
                  </CollapsibleContent>
                </Card>
              </Collapsible>
            );
          })}
        </div>

        {/* Staff Performance */}
        {staffPerformance?.staff_performance && staffPerformance.staff_performance.length > 0 && (
          <Card>
            <CardHeader className="pb-3">
              <CardTitle className="text-lg flex items-center">
                <TrendingUp className="w-5 h-5 mr-2 text-blue-600" />
                Personel Performansı
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-2">
              {staffPerformance.staff_performance.slice(0, 5).map((staff, idx) => (
                <div key={idx} className="flex items-center justify-between p-3 bg-blue-50 rounded-lg border border-blue-200">
                  <div className="flex-1">
                    <p className="font-bold text-gray-900">{staff.staff_name}</p>
                    <p className="text-sm text-gray-600">
                      {staff.tasks_completed} görev · Ortalama {staff.avg_duration_minutes} dk
                    </p>
                  </div>
                </div>
              ))}
            </CardContent>
          </Card>
        )}

        {/* Quick Actions - Compact */}
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Button
            size="sm"
            variant="outline"
            className="h-14 min-w-0 gap-2 whitespace-normal"
            onClick={() => openPhotoModal()}
            disabled={!allRooms.length}
          >
            <Camera className="size-4 shrink-0" />
            <span>Fotoğraf</span>
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="h-14 min-w-0 gap-2 whitespace-normal"
            onClick={loadLostFound}
          >
            <Search className="size-4 shrink-0" />
            <span>Kayıp Eşya</span>
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="h-14 min-w-0 gap-2 whitespace-normal"
            onClick={loadInventory}
          >
            <Package className="size-4 shrink-0" />
            <span>Envanter</span>
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="h-14 min-w-0 gap-2 whitespace-normal"
            onClick={loadTaskAssignments}
          >
            <MapPin className="size-4 shrink-0" />
            <span>Görev</span>
          </Button>
        </div>
      </div>

      {/* Photo Upload Modal */}
      <Dialog open={photoModalOpen} onOpenChange={setPhotoModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Fotoğraf & Kalite Kontrol</DialogTitle>
          </DialogHeader>
          {selectedPhotoRoom ? (
            <div className="space-y-4">
              <div>
                <Label htmlFor="housekeeping-photo-room" className="text-xs text-gray-600">Oda Seç</Label>
                <select
                  id="housekeeping-photo-room"
                  value={selectedPhotoRoom?.id}
                  onChange={(e) => handlePhotoRoomChange(e.target.value)}
                  className="w-full p-2 border rounded mt-1"
                >
                  {allRooms.map((room) => (
                    <option key={room.id} value={room.id}>
                      Oda {room.room_number} • {t(`pmsComponents.housekeeping.statusLabels.${room.housekeeping_status || room.status}`, 'Durum bilinmiyor')}
                    </option>
                  ))}
                </select>
              </div>
              <div className="grid gap-3">
                <PhotoUploadComponent
                  roomId={selectedPhotoRoom.id}
                  roomNumber={selectedPhotoRoom.room_number}
                  photoType="before"
                  showNotes={false}
                  onUploadComplete={() => fetchRoomPhotosForModal(selectedPhotoRoom.id)}
                />
                <PhotoUploadComponent
                  roomId={selectedPhotoRoom.id}
                  roomNumber={selectedPhotoRoom.room_number}
                  photoType="after"
                  onUploadComplete={() => fetchRoomPhotosForModal(selectedPhotoRoom.id)}
                />
              </div>
              <div className="space-y-2">
                <p className="text-xs font-semibold text-gray-600">
                  Son Fotoğraflar
                </p>
                {loadingPhotos ? (
                  <div className="flex items-center justify-center py-6 text-gray-500 text-sm">
                    <RefreshCw className="w-4 h-4 mr-2 animate-spin" />
                    Yükleniyor
                  </div>
                ) : photoGallery.length ? (
                  <div className="grid grid-cols-2 gap-2">
                    {photoGallery.slice(0, 6).map((photo) => (
                      <div key={photo.id} className="border rounded-lg overflow-hidden">
                        {photo.inline_preview ? (
                          <img
                            src={photo.inline_preview}
                            alt={photo.photo_type}
                            className="h-32 w-full object-cover"
                          />
                        ) : (
                          <div className="h-32 flex items-center justify-center text-[11px] text-gray-500">
                            Görsel yok
                          </div>
                        )}
                        <div className="p-2 text-[11px] space-y-1">
                          <p className="font-semibold capitalize">{photo.photo_type}</p>
                          {photo.quality_score && (
                            <p className="text-blue-600 font-bold">{photo.quality_score}/10</p>
                          )}
                          <p className="text-gray-500">
                            {new Date(photo.uploaded_at).toLocaleString('tr-TR')}
                          </p>
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="text-xs text-gray-500 py-4 text-center">
                    Bu oda için henüz fotoğraf yok
                  </div>
                )}
              </div>
            </div>
          ) : (
            <p className="text-sm text-gray-600">Oda bilgisi yükleniyor...</p>
          )}
        </DialogContent>
      </Dialog>

      {/* Lost & Found Modal */}
      <Dialog open={lostFoundModalOpen} onOpenChange={setLostFoundModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center justify-between">
              <span>Kayıp Eşya ({lostFoundItems.length})</span>
              <Dialog>
                <DialogTrigger asChild>
                  <Button size="sm" className="bg-amber-600">
                    <Plus className="w-4 h-4 mr-1" />
                    Yeni Kayıt
                  </Button>
                </DialogTrigger>
                <DialogContent>
                  <DialogHeader>
                    <DialogTitle>Kayıp Eşya Kaydı</DialogTitle>
                  </DialogHeader>
                  <form onSubmit={(e) => {
                    e.preventDefault();
                    handleCreateLostFound(new FormData(e.target));
                  }}>
                    <div className="space-y-3">
                      <div>
                        <Label>Eşya Tanımı *</Label>
                        <Input name="item_description" required />
                      </div>
                      <div>
                        <Label>Bulunduğu Yer *</Label>
                        <Input name="location_found" required />
                      </div>
                      <div>
                        <Label>Bulan Kişi *</Label>
                        <Input name="found_by" required />
                      </div>
                      <div>
                        <Label>Kategori</Label>
                        <select name="category" className="w-full p-2 border rounded">
                          <option value="electronics">Elektronik</option>
                          <option value="jewelry">Takı</option>
                          <option value="clothing">Giysi</option>
                          <option value="documents">Evrak</option>
                          <option value="other">Diğer</option>
                        </select>
                      </div>
                      <div>
                        <Label>Oda Numarası</Label>
                        <Input name="room_number" />
                      </div>
                      <div>
                        <Label>Notlar</Label>
                        <Textarea name="notes" rows={3} />
                      </div>
                      <Button type="submit" className="w-full">{t("common.save")}</Button>
                    </div>
                  </form>
                </DialogContent>
              </Dialog>
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-2">
            {lostFoundItems.map((item) => (
              <Card key={item.id} className="border">
                <CardContent className="p-3">
                  <div className="flex items-start justify-between">
                    <div className="flex-1">
                      <p className="font-bold text-gray-900">{item.item_description}</p>
                      <p className="text-sm text-gray-600">
                        {item.location_found} • Oda {item.room_number || 'N/A'}
                      </p>
                      <p className="text-xs text-gray-500">
                        Bulan: {item.found_by}
                        {Number.isFinite(Date.parse(item.found_date)) && ` • ${new Date(item.found_date).toLocaleDateString('tr-TR')}`}
                      </p>
                    </div>
                    <Badge className={
                      item.status === 'unclaimed' ? 'bg-amber-500' :
                      item.status === 'claimed' ? 'bg-green-500' :
                      item.status === 'disposed' ? 'bg-gray-500' : 'bg-gray-500'
                    }>
                      {item.status}
                    </Badge>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        </DialogContent>
      </Dialog>

      {/* Inventory Modal */}
      <Dialog open={inventoryModalOpen} onOpenChange={setInventoryModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Envanter ({inventoryItems.length})</DialogTitle>
          </DialogHeader>
          <div className="space-y-2">
            {inventoryItems.map((item) => (
              <Card key={item.id} className={`border ${item.is_low_stock ? 'border-red-300 bg-red-50' : ''}`}>
                <CardContent className="p-3">
                  <div className="flex items-center justify-between mb-2">
                    <p className="font-bold text-gray-900">{item.name}</p>
                    <Badge>{item.category}</Badge>
                  </div>
                  <div className="grid grid-cols-3 gap-2 text-sm">
                    <div>
                      <p className="text-gray-600">Stok:</p>
                      <p className={`font-bold ${item.is_low_stock ? 'text-red-600' : 'text-green-600'}`}>
                        {item.current_stock} {item.unit}
                      </p>
                    </div>
                    <div>
                      <p className="text-gray-600">Minimum:</p>
                      <p className="font-bold">{item.minimum_stock}</p>
                    </div>
                    <div>
                      <p className="text-gray-600">Birim Fiyat:</p>
                      <p className="font-bold">{formatCurrency(item.unit_cost, item.currency || cachedTenantCurrency())}</p>
                    </div>
                  </div>
                  {item.is_low_stock && (
                    <div className="mt-2 p-2 bg-red-100 rounded text-xs text-red-700">
                      Düşük stok uyarısı! Yeniden sipariş gerekli.
                    </div>
                  )}
                </CardContent>
              </Card>
            ))}
          </div>
        </DialogContent>
      </Dialog>

      {/* Task Assignments Modal */}
      <Dialog open={taskAssignmentsModalOpen} onOpenChange={setTaskAssignmentsModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Görev Dağılımı ({taskAssignments.length} Personel)</DialogTitle>
          </DialogHeader>
          <div className="space-y-3">
            {taskAssignments.map((staff, idx) => (
              <Card key={idx} className="border">
                <CardContent className="p-3">
                  <div className="flex items-center justify-between mb-2">
                    <p className="font-bold text-gray-900">{staff.staff_name}</p>
                    <div className="flex space-x-2">
                      <Badge className="bg-green-500">{staff.completed}</Badge>
                      <Badge className="bg-yellow-500">{staff.in_progress} </Badge>
                      <Badge className="bg-gray-500">{staff.pending}</Badge>
                    </div>
                  </div>
                  <div className="text-xs text-gray-600 mb-2">
                    Rota: {staff.route.join(' → ')}
                  </div>
                  <div className="space-y-1">
                    {staff.tasks.slice(0, 3).map((task, tidx) => (
                      <div key={tidx} className="flex items-center justify-between text-xs p-1 bg-gray-50 rounded">
                        <span>Oda {task.room_number}</span>
                        <Badge variant="outline" className="text-xs">{task.status}</Badge>
                      </div>
                    ))}
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        </DialogContent>
      </Dialog>

      {/* Status Change Logs Modal */}
      <Dialog open={statusLogsModalOpen} onOpenChange={setStatusLogsModalOpen}>
        <DialogContent className="max-w-full w-[95vw] max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Durum Değişim Kayıtları ({statusLogs.length})</DialogTitle>
          </DialogHeader>
          <div className="space-y-2">
            {statusLogs.map((log) => (
              <Card key={log.log_id} className="border">
                <CardContent className="p-3">
                  <div className="flex items-center justify-between mb-1">
                    <p className="font-bold text-gray-900">Oda {log.room_number}</p>
                    <p className="text-xs text-gray-500">{new Date(log.timestamp).toLocaleString('tr-TR')}</p>
                  </div>
                  <div className="flex items-center space-x-2 text-sm">
                    <Badge variant="outline">{log.old_status}</Badge>
                    <span>→</span>
                    <Badge className="bg-blue-500">{log.new_status}</Badge>
                  </div>
                  <p className="text-xs text-gray-600 mt-1">
                    Değiştiren: {log.changed_by}
                  </p>
                </CardContent>
              </Card>
            ))}
          </div>
        </DialogContent>
      </Dialog>

      {/* Confirmation Dialog - Compact Mobile Design */}
      <AlertDialog open={canUpdateRoom && confirmDialogOpen} onOpenChange={setConfirmDialogOpen}>
        <AlertDialogContent className="max-w-[85vw] p-4">
          <AlertDialogHeader className="space-y-2">
            <AlertDialogTitle className="text-base font-bold flex items-center space-x-2">
              <span className="text-2xl">
                {pendingStatusChange && (
                  pendingStatusChange.currentStatus === 'dirty' ? '' :
                  pendingStatusChange.currentStatus === 'cleaning' ? '' :
                  pendingStatusChange.currentStatus === 'inspected' ? '' : ''
                )}
              </span>
              <span>
                {pendingStatusChange && getActionText(
                  pendingStatusChange.currentStatus, 
                  pendingStatusChange.newStatus
                )}
              </span>
            </AlertDialogTitle>
            <AlertDialogDescription className="text-sm font-medium text-gray-700">
              {pendingStatusChange && getActionDescription(
                pendingStatusChange.roomNumber,
                pendingStatusChange.currentStatus,
                pendingStatusChange.newStatus
              )}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter className="flex flex-row space-x-2 mt-4">
            <AlertDialogCancel 
              onClick={cancelStatusChange} 
              className="flex-1 h-10 bg-gray-100 hover:bg-gray-200 text-gray-700 font-medium"
            >
              İptal
            </AlertDialogCancel>
            <AlertDialogAction 
              onClick={confirmStatusChange}
              className="flex-1 h-10 bg-green-600 hover:bg-green-700 text-white font-medium"
            >
              Onayla
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
};

export default MobileHousekeeping;
