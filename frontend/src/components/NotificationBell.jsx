import BanquetDeliveryDialog from '@/components/mice/BanquetDeliveryDialog';
import ReservationChanges from '@/components/ReservationChanges';
import React, { useState, useEffect, useMemo, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Bell, AlertCircle, Info, CheckCircle, AlertTriangle } from 'lucide-react';
import { useModuleSalesInbox } from '@/hooks/useModuleSalesInbox';
import { MODULE_SALES_PATH } from '@/lib/moduleSalesRequests';
const API = "";

// SessionStorage cache: Layout her sayfa geçişinde remount oluyor (ProtectedRoute Layout sarmıyor).
// Cache user_id ile scope edilir — aynı tab'da hesap değişiminde başka kullanıcının
// notification'ı sızmaz. Auth değişince App.clearAuthStorage cache key'i temizler.
const CACHE_KEY = 'notif_cache_v1';
const currentUserId = () => {
  try {
    const u = JSON.parse(localStorage.getItem('user') || 'null');
    return u?.id || u?._id || null;
  } catch {
    return null;
  }
};
const readCache = () => {
  try {
    const raw = sessionStorage.getItem(CACHE_KEY);
    if (!raw) return null;
    const c = JSON.parse(raw);
    if (Date.now() - (c.t || 0) > 30000) return null; // 30sn stale
    if (c.uid && c.uid !== currentUserId()) return null; // user mismatch
    return c;
  } catch {
    return null;
  }
};
const NotificationBell = ({ user } = {}) => {
  const navigate = useNavigate();
  const cached = readCache();
  const [notifications, setNotifications] = useState(cached?.notifications || []);
  const [unreadCount, setUnreadCount] = useState(cached?.unread_count || 0);
  const [isOpen, setIsOpen] = useState(false);
  const [deliveryId, setDeliveryId] = useState(null);
  const markingRef = useRef(false);
  const sales = useModuleSalesInbox(user);
  const markingSalesRef = useRef(false);
  const [salesReadError, setSalesReadError] = useState('');
  const salesRows = sales.data?.notifications;
  const salesNotifications = salesRows || [];
  const salesUnreadIds = useMemo(() => (salesRows || []).filter(item => !item.read).map(item => item.request_id), [salesRows]);
  const acknowledgeSales = sales.acknowledge;
  const totalUnread = unreadCount + (sales.data?.unread_count || 0);
  const visibleNotifications = [...salesNotifications, ...notifications].sort((left, right) => (new Date(right.created_at).getTime() || 0) - (new Date(left.created_at).getTime() || 0));
  useEffect(() => {
    const refreshVisible = () => {
      if (document.visibilityState === 'visible') loadNotifications();
    };
    if (!cached) refreshVisible();
    // Live messaging uses its socket stream; this general notification list
    // only needs a visible-tab fallback, not a background 15-second poll.
    const interval = setInterval(refreshVisible, 60000);
    document.addEventListener('visibilitychange', refreshVisible);
    return () => {
      clearInterval(interval);
      document.removeEventListener('visibilitychange', refreshVisible);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Auto-mark all as read when dialog opens
  useEffect(() => {
    if (isOpen && unreadCount > 0 && !markingRef.current) {
      markingRef.current = true;
      markAllAsRead().finally(() => {
        markingRef.current = false;
      });
    }
  }, [isOpen, unreadCount]);
  useEffect(() => {
    if (!isOpen || !salesUnreadIds.length || markingSalesRef.current) return;
    markingSalesRef.current = true;
    setSalesReadError('');
    acknowledgeSales(salesUnreadIds)
      .catch(() => setSalesReadError('Satış bildirimleri okundu olarak kaydedilemedi. Talep kuyruğu etkilenmedi.'))
      .finally(() => { markingSalesRef.current = false; });
  }, [isOpen, salesUnreadIds, acknowledgeSales]);
  const loadNotifications = async () => {
    try {
      const response = await axios.get(`/notifications/list?limit=20`, {
        headers: {}
      });
      const list = response.data.notifications || [];
      const unread = response.data.unread_count || 0;
      setNotifications(list);
      setUnreadCount(unread);
      try {
        sessionStorage.setItem(CACHE_KEY, JSON.stringify({
          notifications: list,
          unread_count: unread,
          uid: currentUserId(),
          t: Date.now()
        }));
      } catch {/* sessionStorage quota / private mode — ignore */}
    } catch (error) {
      console.error('Failed to load notifications:', error);
    }
  };
  const markAllAsRead = async () => {
    try {
      await axios.put(`/notifications/mark-all-read`, {}, {
        headers: {}
      });
      setNotifications(prev => prev.map(n => ({
        ...n,
        read: true
      })));
      setUnreadCount(0);
    } catch (error) {
      console.error('Failed to mark all as read:', error);
    }
  };
  const getNotificationIcon = type => {
    switch (type) {
      case 'reservation_cancelled':
        return <AlertCircle className="w-5 h-5 text-red-500" />;
      case 'warning':
        return <AlertTriangle className="w-5 h-5 text-amber-500" />;
      case 'success':
        return <CheckCircle className="w-5 h-5 text-green-500" />;
      case 'reservation_modified':
        return <Info className="w-5 h-5 text-blue-500" />;
      case 'ops_event':
        return <AlertTriangle className="w-5 h-5 text-amber-500" />;
      default:
        return <Info className="w-5 h-5 text-blue-500" />;
    }
  };
  const getPriorityColor = priority => {
    switch (priority) {
      case 'critical':
        return 'border-l-4 border-red-500 bg-red-50';
      case 'high':
        return 'border-l-4 border-amber-500 bg-amber-50';
      case 'normal':
        return 'border-l-4 border-blue-500 bg-blue-50';
      case 'low':
        return 'border-l-4 border-gray-500 bg-gray-50';
      default:
        return 'border-l-4 border-gray-300';
    }
  };
  const getRelatedBookingId = notification => {
    const metadata = notification?.metadata || {};
    // Overbooking uyarısında operatörün açması gereken kayıt, reddedilen
    // istekten önce odada bulunan çakışan rezervasyondur.
    return metadata.conflicting_booking_id
      || metadata.conflict_booking_id
      || (notification?.related_entity === 'booking' ? notification.related_id : null)
      || metadata.booking_id
      || null;
  };
  const handleNotificationClick = notification => {
    if (notification.type === 'mice_document') {
      setIsOpen(false);
      setDeliveryId(notification.id);
      return;
    }
    const bookingId = getRelatedBookingId(notification);
    if (bookingId) {
      setIsOpen(false);
      navigate('/app/reservation-calendar', { state: { openBookingId: bookingId } });
      return;
    }
    if (notification.action_url?.startsWith('/')) {
      setIsOpen(false);
      navigate(notification.action_url);
    }
  };
  return <>
      <div className="relative">
        <Button
          variant="ghost"
          size="sm"
          onClick={() => { loadNotifications(); setIsOpen(true); }}
          className="relative p-2 hover:bg-white/20 dark:text-gray-100"
          data-testid="notification-bell-button"
          aria-label={totalUnread > 0 ? `Bildirimler: ${totalUnread} okunmamış` : 'Bildirimleri aç'}
        >
          <Bell className="w-5 h-5" />
          {totalUnread > 0 && <Badge className="absolute -top-1 -right-1 h-5 w-5 flex items-center justify-center p-0 bg-red-500 text-white text-xs">
              {totalUnread > 9 ? '9+' : totalUnread}
            </Badge>}
        </Button>
      </div>

      {deliveryId && <BanquetDeliveryDialog key={deliveryId} notificationId={deliveryId} onClose={() => setDeliveryId(null)}
        onOpenKitchen={() => { setDeliveryId(null); navigate('/app/mice/kitchen'); }} />}
      <Dialog open={isOpen} onOpenChange={setIsOpen}>
        <DialogContent className="max-w-md max-h-[80vh] overflow-y-auto" data-testid="notification-dialog">
          <DialogHeader>
            <DialogTitle className="flex items-center">
              <Bell className="w-5 h-5 mr-2" />
              Bildirimler
            </DialogTitle>
          </DialogHeader>
          {sales.enabled && <div className="space-y-2">
            <Button variant="outline" size="sm" onClick={() => { setIsOpen(false); navigate(MODULE_SALES_PATH); }}>Satış ve modül taleplerini aç{sales.data ? ` (${sales.data.open_count} açık)` : ''}</Button>
            {sales.error && <p role="alert" className="text-xs text-red-600">{sales.error} <button className="underline" onClick={sales.refresh}>Yeniden dene</button></p>}
            {salesReadError && <p role="alert" className="text-xs text-red-600">{salesReadError}</p>}
          </div>}

          <div className="space-y-2">
            {visibleNotifications.length === 0 ? <div className="text-center py-8 text-gray-500" data-testid="notification-empty">
                <Bell className="w-12 h-12 mx-auto mb-2 opacity-50" />
                <p className="text-sm">Bildirim yok</p>
              </div> : visibleNotifications.map(notif => {
              const relatedBookingId = getRelatedBookingId(notif);
              const canOpen = Boolean(notif.type === 'mice_document' || relatedBookingId || notif.action_url?.startsWith('/'));
              return <div key={notif.id} className={`p-3 rounded-lg transition-all ${notif.read ? 'bg-gray-50' : getPriorityColor(notif.priority)} ${canOpen ? 'cursor-pointer hover:shadow-sm focus-within:ring-2 focus-within:ring-blue-400' : ''}`} data-testid={`notification-item-${notif.id}`} role={canOpen ? 'button' : undefined} tabIndex={canOpen ? 0 : undefined} onClick={() => canOpen && handleNotificationClick(notif)} onKeyDown={event => {
                if (canOpen && (event.key === 'Enter' || event.key === ' ')) {
                  event.preventDefault();
                  handleNotificationClick(notif);
                }
              }}>
                  <div className="flex items-start space-x-3">
                    <div className="flex-shrink-0 mt-1">
                      {getNotificationIcon(notif.type)}
                    </div>
                    <div className="flex-1 min-w-0">
                      <h4 className={`text-sm font-medium ${notif.read ? 'text-gray-700' : 'text-gray-900'}`}>
                        {notif.title || 'Bildirim'}
                      </h4>
                      <p className={`text-xs mt-1 ${notif.read ? 'text-gray-500' : 'text-gray-700'}`}>
                        {notif.message}
                      </p>
                      {notif.metadata?.provider === 'exely' && ['reservation_modified', 'reservation_cancelled'].includes(notif.type) && (
                        <ReservationChanges changes={notif.metadata.changes} recorded={notif.metadata.changes_recorded} limit={4} />
                      )}
                      <div className="flex items-center justify-between mt-2">
                        <span className="text-xs text-gray-400">
                          {notif.created_at ? new Date(notif.created_at).toLocaleString('tr-TR', {
                      day: 'numeric',
                      month: 'short',
                      hour: '2-digit',
                      minute: '2-digit'
                    }) : ''}
                        </span>
                        {notif.category && <Badge variant="outline" className="text-xs">
                            {notif.category}
                          </Badge>}
                      </div>
                      {relatedBookingId && <div className="mt-2 text-xs font-medium text-blue-700">
                        {notif.metadata?.conflicting_booking_id ? 'Çakışan rezervasyonu aç' : 'Rezervasyonu aç'} →
                      </div>}
                    </div>
                  </div>
                </div>;
            })}
          </div>
        </DialogContent>
      </Dialog>
    </>;
};
export default NotificationBell;
