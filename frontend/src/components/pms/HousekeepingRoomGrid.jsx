import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';
import { Card, CardContent } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Input } from '@/components/ui/input';
import {
  Bed, CheckCircle, AlertTriangle, Wrench, Search as SearchIcon,
  Eye, Filter, RefreshCw, ChevronDown, Ellipsis, Sparkles
} from 'lucide-react';
import EmptyState from '@/components/EmptyState';
import { performRoomStatusUpdate } from '@/utils/offlineRoomStatus';
import { hasEffectivePermission, hasHousekeepingWorkRole } from '@/utils/moduleAccess';
import { websocket } from '@/lib/websocket';

export const withOptimisticHousekeepingStatus = (rooms, roomIds, status) => {
  const ids = new Set(Array.isArray(roomIds) ? roomIds : [roomIds]);
  return rooms.map((room) => ids.has(room.id)
    ? { ...room, housekeeping_status: status }
    : room);
};

const HousekeepingRoomGrid = ({ embedded = false, onChange, user }) => {
  const canUpdateRoom = hasHousekeepingWorkRole(user);
  const canUpdateInBulk = hasEffectivePermission(user, 'system_settings');
  const { t } = useTranslation();
  const tg = (k) => t(`pmsComponents.housekeeping.roomGrid.${k}`);
  const ts = (k) => t(`pmsComponents.housekeeping.roomGrid.statuses.${k}`);

  const STATUS_CONFIG = useMemo(() => ({
    clean: { label: ts('clean'), color: 'bg-emerald-100 text-emerald-700 border-emerald-200', icon: CheckCircle, dot: 'bg-emerald-500' },
    dirty: { label: ts('dirty'), color: 'bg-red-100 text-red-700 border-red-200', icon: AlertTriangle, dot: 'bg-red-500' },
    cleaning: { label: ts('cleaning'), color: 'bg-yellow-100 text-yellow-800 border-yellow-300', icon: Sparkles, dot: 'bg-yellow-500' },
    inspected: { label: ts('inspected'), color: 'bg-blue-100 text-blue-700 border-blue-200', icon: Eye, dot: 'bg-blue-500' },
    maintenance: { label: ts('maintenance'), color: 'bg-amber-100 text-amber-700 border-amber-200', icon: Wrench, dot: 'bg-amber-500' },
    out_of_order: { label: ts('out_of_order'), color: 'bg-gray-200 text-gray-700 border-gray-300', icon: AlertTriangle, dot: 'bg-gray-500' },
  // eslint-disable-next-line react-hooks/exhaustive-deps -- mevcut davranış korunuyor; toplu temizlik turunda eklendi, niyet inceleme bekliyor
  }), [t]);

  const [rooms, setRooms] = useState([]);
  const [summary, setSummary] = useState({});
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [filter, setFilter] = useState('all');
  const [search, setSearch] = useState('');
  const [selectedRooms, setSelectedRooms] = useState([]);
  const [bulkMenuOpen, setBulkMenuOpen] = useState(false);
  const filterRef = useRef(filter);

  const loadRooms = useCallback(async () => {
    try {
      const params = {};
      if (filter !== 'all') params.status_filter = filter;
      const res = await axios.get(`/pms/housekeeping/rooms`, { params });
      setRooms(res.data?.rooms || []);
      setSummary(res.data?.summary || {});
      setLoadError('');
    } catch (e) {
      console.error('Failed to load rooms', e);
      // Yükleme hatası "henüz oda yok" kurulum ekranı gibi görünmesin.
      setLoadError(displayErrorMessage(e?.response?.data?.detail || 'Odalar yüklenemedi.'));
    } finally {
      setLoading(false);
    }
  }, [filter]);

  useEffect(() => { loadRooms(); }, [loadRooms]);

  // filterRef: WS dinleyicisi yeniden abone olmadan guncel filtreyi okur.
  useEffect(() => { filterRef.current = filter; }, [filter]);

  // Canli oda-durumu: WS 'room_status_update' olayinda ilgili oda kartini
  // aninda yamar (Enterprise GET 120s cache'li -> refetch bayat kalabilir).
  // Filtre aktifken sunucu sorgusu otoritedir; yalniz 'all' gorunumde yamariz.
  useEffect(() => {
    let unsub = null;
    let cancelled = false;
    (async () => {
      try {
        await websocket.connect();
      } catch {
        return; // WS yoksa grid manuel/refetch ile calismaya devam eder
      }
      if (cancelled) return;
      unsub = websocket.on('room_status_update', (data) => {
        if (!data?.room_id) return;
        if (filterRef.current !== 'all') return;
        setRooms((prev) => {
          const idx = prev.findIndex((r) => r.id === data.room_id);
          if (idx === -1) return prev;
          if ((prev[idx].housekeeping_status || 'clean') === data.status) return prev;
          const next = prev.slice();
          next[idx] = { ...prev[idx], housekeeping_status: data.status };
          return next;
        });
      });
    })();
    return () => { cancelled = true; if (unsub) unsub(); };
  }, []);

  // 'all' gorunumde summary kartlarini yamali oda listesinden turet (tam liste
  // mevcut). Filtre aktifken sunucu summary'si (tam sayimlar) korunur.
  useEffect(() => {
    if (filter !== 'all') return;
    const counts = {};
    for (const r of rooms) {
      const s = r.housekeeping_status || 'clean';
      counts[s] = (counts[s] || 0) + 1;
    }
    setSummary(counts);
  }, [rooms, filter]);

  const updateStatus = async (roomId, newStatus) => {
    try {
      const result = await performRoomStatusUpdate(roomId, newStatus, {
        onlineRequest: () => axios.put(`/pms/housekeeping/rooms/${roomId}/status`, { status: newStatus }),
      });
      if (result?.offlineQueued) {
        // Çevrimdışı: ağ-öncelikli denendi, başarısız → kuyruğa alındı. loadRooms
        // ağa gideceği için optimistik yerel güncelleme yapıyoruz; internet
        // gelince SW kuyruğu idempotent PUT ile eşitler.
        setRooms((prev) => withOptimisticHousekeepingStatus(prev, roomId, newStatus));
        toast.success('Çevrimdışı: oda durumu kuyruğa alındı, internet gelince eşitlenecek');
      } else {
        toast.success(tg('statusUpdated').replace('{label}', STATUS_CONFIG[newStatus]?.label || newStatus));
        // Oda açık arıza yüzünden bakımda kaldıysa nedenini göster.
        if (result?.data?.room_status_note) toast.info(result.data.room_status_note);
        loadRooms();
      }
      if (onChange) onChange();
    } catch (e) {
      toast.error(displayErrorMessage(tg('updateFailed') + ': ' + (e.response?.data?.detail || e.message)));
    }
  };

  const bulkUpdate = async (newStatus) => {
    if (selectedRooms.length === 0) { toast.error(tg('selectRoom')); return; }
    // Çevrimdışı: toplu uç tek bir çağrıdır; her odayı tek tek kuyruğa al
    // (her biri kendi coalesce anahtarına yazar). İnternet gelince SW idempotent
    // PUT ile eşitler. Çevrimiçi hot-path (tek bulk çağrısı) DEĞİŞMEZ.
    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      try {
        for (const roomId of selectedRooms) {
          await performRoomStatusUpdate(roomId, newStatus);
        }
        setRooms((prev) => withOptimisticHousekeepingStatus(prev, selectedRooms, newStatus));
        toast.success(
          `Çevrimdışı: ${selectedRooms.length} oda durumu kuyruğa alındı, internet gelince eşitlenecek`
        );
        setSelectedRooms([]);
        setBulkMenuOpen(false);
        if (onChange) onChange();
      } catch (e) {
        toast.error(tg('bulkFailed'));
      }
      return;
    }
    try {
      const response = await axios.put(`/pms/housekeeping/rooms/bulk-status`, null, {
        params: { room_ids: selectedRooms, status: newStatus }
      });
      const conflicts = response.data?.conflicted_room_ids || [];
      if (conflicts.length) toast.warning(`${response.data.updated_count || 0} oda güncellendi. ${conflicts.length} odanın durumu değişti; listeyi kontrol edin.`);
      else toast.success(
        tg('bulkUpdated')
          .replace('{count}', String(response.data?.updated_count ?? selectedRooms.length))
          .replace('{label}', STATUS_CONFIG[newStatus]?.label || newStatus)
      );
      setSelectedRooms([]);
      setBulkMenuOpen(false);
      loadRooms();
      if (onChange) onChange();
    } catch (e) {
      toast.error(tg('bulkFailed'));
    }
  };

  const toggleRoom = (id) => {
    setSelectedRooms(prev => prev.includes(id) ? prev.filter(r => r !== id) : [...prev, id]);
  };

  const filteredRooms = rooms.filter(r => {
    if (!search) return true;
    const s = search.toLowerCase();
    return (r.room_number || '').toLowerCase().includes(s) ||
           (r.room_type || '').toLowerCase().includes(s) ||
           (r.current_booking?.guest_name || '').toLowerCase().includes(s);
  });

  return (
    <div className={embedded ? 'space-y-5' : 'p-4 md:p-6 space-y-5 max-w-7xl mx-auto'} data-testid="housekeeping-room-grid">
      {!embedded && (
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h1 className="text-2xl font-bold text-gray-900 flex items-center gap-2">
              <Bed className="w-6 h-6 text-blue-600" />
              {tg('title')}
            </h1>
            <p className="text-sm text-gray-500 mt-1">{tg('subtitle')}</p>
          </div>
          <Button variant="outline" size="sm" onClick={() => { setLoading(true); loadRooms(); }} data-testid="refresh-btn">
            <RefreshCw className="w-4 h-4 mr-1" /> {tg('refresh')}
          </Button>
        </div>
      )}

      {/* Summary Cards */}
      <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-6 gap-3">
        {Object.entries(STATUS_CONFIG).map(([key, cfg]) => {
          const count = summary[key] || 0;
          return (
            <Card
              key={key}
              className={`cursor-pointer transition-all hover:shadow-md ${filter === key ? 'ring-2 ring-blue-400' : ''}`}
              onClick={() => setFilter(filter === key ? 'all' : key)}
              data-testid={`filter-${key}`}
            >
              <CardContent className="p-3 flex items-center gap-3">
                <div className={`w-3 h-3 rounded-full ${cfg.dot}`} />
                <div>
                  <div className="text-xl font-bold">{count}</div>
                  <div className="text-xs text-gray-500">{cfg.label}</div>
                </div>
              </CardContent>
            </Card>
          );
        })}
      </div>

      {/* Actions Bar */}
      <div className="flex flex-col sm:flex-row gap-3 items-start sm:items-center">
        <div className="relative flex-1 max-w-sm">
          <SearchIcon className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400" />
          <Input
            value={search}
            onChange={e => setSearch(e.target.value)}
            placeholder={tg('searchPlaceholder')}
            className="pl-9 h-9"
            data-testid="search-rooms"
          />
        </div>

        {embedded && (
          <Button variant="outline" size="sm" onClick={() => { setLoading(true); loadRooms(); }} data-testid="refresh-btn-embedded">
            <RefreshCw className="w-4 h-4 mr-1" /> {tg('refresh')}
          </Button>
        )}

        {canUpdateInBulk && selectedRooms.length > 0 && (
          <div className="relative">
            <Button size="sm" variant="outline" onClick={() => setBulkMenuOpen(!bulkMenuOpen)} data-testid="bulk-update-btn">
              <Filter className="w-4 h-4 mr-1" /> {tg('bulkUpdate')} ({selectedRooms.length})
              <ChevronDown className="w-3 h-3 ml-1" />
            </Button>
            {bulkMenuOpen && (
              <div className="absolute top-full left-0 mt-1 bg-white border rounded-lg shadow-lg z-20 min-w-[180px]">
                {Object.entries(STATUS_CONFIG).map(([key, cfg]) => (
                  <button
                    key={key}
                    onClick={() => bulkUpdate(key)}
                    className="w-full text-left px-4 py-2 text-sm hover:bg-gray-50 flex items-center gap-2"
                  >
                    <div className={`w-2 h-2 rounded-full ${cfg.dot}`} /> {cfg.label}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {filter !== 'all' && (
          <Button size="sm" variant="ghost" onClick={() => setFilter('all')}>
            {tg('clearFilter')}
          </Button>
        )}
      </div>

      {/* Room Grid */}
      {loading ? (
        <div className="text-center py-12 text-gray-400">{tg('loading')}</div>
      ) : loadError && rooms.length === 0 ? (
        <div className="text-center py-12 space-y-3" data-testid="hk-rooms-load-error">
          <p className="text-red-600">{loadError}</p>
          <Button variant="outline" size="sm" onClick={() => { setLoading(true); loadRooms(); }}>
            Tekrar dene
          </Button>
        </div>
      ) : filteredRooms.length === 0 ? (
        rooms.length === 0 ? (
          <EmptyState
            icon={Bed}
            setupRequired
            title={t('emptyStates.housekeeping.title')}
            description={t('emptyStates.housekeeping.desc')}
          />
        ) : (
          <EmptyState
            icon={SearchIcon}
            title={t('emptyStates.housekeeping.noResultsTitle')}
            description={t('emptyStates.housekeeping.noResultsDesc')}
          />
        )
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4 gap-3">
          {filteredRooms.map(room => {
            const st = room.housekeeping_status || 'clean';
            const cfg = STATUS_CONFIG[st] || STATUS_CONFIG.clean;
            const isSelected = selectedRooms.includes(room.id);
            const guestName = room.current_booking?.guest_name;
            const roomType = /^[a-f0-9-]{24,}$/i.test(room.room_type || '')
              ? t('experience.unspecified', 'Belirtilmedi')
              : room.room_type || tg('standardType');
            const otherActions = t('experience.hk.other', 'Diğer durum işlemleri');
            const nextStatus = { dirty: 'cleaning', cleaning: 'clean', clean: 'inspected' }[st];
            const nextLabel = { dirty: t('experience.hk.start', 'Temizliğe başla'), cleaning: t('experience.hk.clean', 'Temizliği tamamla'), clean: t('experience.hk.inspect', 'Kontrolü tamamla') }[st];

            return (
              <div
                key={room.id}
                data-testid={`room-card-${room.room_number}`}
                className={`flex min-w-0 flex-col gap-3 rounded-xl border p-4 transition-shadow hover:shadow-sm ${
                  isSelected ? 'bg-blue-50/30 ring-2 ring-blue-500' : 'bg-card text-card-foreground'
                }`}
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="flex min-w-0 items-center gap-2.5">
                    <Bed aria-hidden="true" className="size-5 shrink-0 text-muted-foreground" />
                    <div className="min-w-0">
                      <div className="truncate text-lg font-semibold leading-6" title={room.room_number}>{room.room_number}</div>
                      <div className="truncate text-xs text-muted-foreground" title={roomType}>{roomType}</div>
                    </div>
                  </div>
                  {canUpdateInBulk && (
                    <input
                      type="checkbox"
                      aria-label={t('experience.selectRoom', { defaultValue: '{{room}} numaralı odayı seç', room: room.room_number })}
                      checked={isSelected}
                      onChange={() => toggleRoom(room.id)}
                      className="mt-1 size-4 shrink-0 rounded border-gray-300"
                    />
                  )}
                </div>

                <div className="flex min-h-7 min-w-0 items-center gap-2">
                  <Badge className={`shrink-0 text-xs ${cfg.color}`}>{cfg.label}</Badge>
                  {guestName && (
                    <span className="min-w-0 truncate text-xs text-muted-foreground" title={guestName}>{guestName}</span>
                  )}
                </div>
                {room.booking_conflict && (
                  <div role="status" className="rounded bg-amber-50 p-1.5 text-xs text-amber-800">
                    Konaklama eşleşmesi kontrol edilmeli
                  </div>
                )}

                {canUpdateRoom && (
                  <div className="mt-auto flex min-w-0 items-stretch gap-2 border-t pt-3">
                    {nextStatus && (
                      <Button
                        className="h-auto min-h-11 min-w-0 flex-1 whitespace-normal px-2"
                        onClick={() => updateStatus(room.id, nextStatus)}
                        data-testid={`next-status-${room.room_number}`}
                      >
                        {nextLabel}
                      </Button>
                    )}
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <Button
                          type="button"
                          variant="outline"
                          className="ml-auto size-11 shrink-0 p-0"
                          aria-label={`${room.room_number} · ${otherActions}`}
                          title={otherActions}
                        >
                          <Ellipsis aria-hidden="true" className="size-4" />
                        </Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        {Object.entries(STATUS_CONFIG).filter(([key]) => key !== st).map(([key, config]) => (
                          <DropdownMenuItem
                            key={key}
                            onSelect={() => updateStatus(room.id, key)}
                            data-testid={`status-btn-${room.room_number}-${key}`}
                            className="min-h-10"
                          >
                            <span aria-hidden="true" className={`size-2 shrink-0 rounded-full ${config.dot}`} />
                            {config.label}
                          </DropdownMenuItem>
                        ))}
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};

export default HousekeepingRoomGrid;
