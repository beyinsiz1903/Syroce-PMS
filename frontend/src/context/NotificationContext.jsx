import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { listNotifications, logNotification, clearNotification } from '@/utils/offlineQueueDB';
import { websocket } from '@/lib/websocket';
import axios from 'axios';

const NotificationContext = createContext({
  notifications: [],
  internalMessages: [],
  internalUnreadCount: 0,
  guestRequestsUnreadCount: 0,
  canViewGuestRequests: false,
  totalUnreadCount: 0,
  unreadCount: 0,
  loading: false,
  markRead: () => {},
  clearAll: () => {},
  resetInternalUnread: () => {},
  decrementInternalUnread: () => {},
  refreshInternalUnread: async () => {},
  refreshGuestRequestsUnread: async () => {},
  syncGuestRequestsUnread: () => {},
  markAllInternalRead: async () => ({ success: false, updated_count: 0 }),
  permission: 'default',
  requestPermission: async () => 'default',
});

const isClient = typeof window !== 'undefined';
const MAX_INTERNAL_MESSAGES = 50;
const AUTH_EVENT = 'syroce:auth-changed';

const readUserFromStorage = () => {
  if (!isClient) return null;
  try {
    const raw = localStorage.getItem('user');
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
};

const isStaffUser = (user) => {
  if (!user || user.requires_password_change) return false;
  const role = user.role || (user.roles && user.roles[0]);
  return role && role !== 'guest';
};

export const NotificationProvider = ({ children }) => {
  const [notifications, setNotifications] = useState([]);
  const [loading, setLoading] = useState(true);
  const [internalMessages, setInternalMessages] = useState([]);
  const [internalUnreadCount, setInternalUnreadCount] = useState(0);
  const [guestRequestsUnreadCount, setGuestRequestsUnreadCount] = useState(0);
  const [guestRequestsAccessUser, setGuestRequestsAccessUser] = useState(null);
  const [permission, setPermission] = useState(() =>
    isClient && 'Notification' in window ? Notification.permission : 'default'
  );

  // ── Reactive auth state ──
  // The provider stays mounted across login/logout, so reading the user
  // once at mount time would leave us blind to authentication changes
  // (the bell would never wire up its socket subscription). Re-read on
  // any auth-changed signal: our own custom event after login/logout, the
  // browser `storage` event (other tabs), and a one-shot focus check.
  const [authUser, setAuthUser] = useState(() => readUserFromStorage());

  useEffect(() => {
    if (!isClient) return undefined;
    const refresh = () => {
      const next = readUserFromStorage();
      setAuthUser((previous) => JSON.stringify(previous) === JSON.stringify(next) ? previous : next);
    };

    const onStorage = (e) => {
      if (!e.key || e.key === 'user' || e.key === 'token') refresh();
    };
    const onAuthChanged = () => refresh();
    const onFocus = () => refresh();

    window.addEventListener('storage', onStorage);
    window.addEventListener(AUTH_EVENT, onAuthChanged);
    window.addEventListener('focus', onFocus);

    return () => {
      window.removeEventListener('storage', onStorage);
      window.removeEventListener(AUTH_EVENT, onAuthChanged);
      window.removeEventListener('focus', onFocus);
    };
  }, []);

  const authUserId = authUser?.id || null;
  const authUserIdRef = useRef(authUserId);
  useEffect(() => {
    authUserIdRef.current = authUserId;
  }, [authUserId]);

  // ── 1. Load persisted notifications + listen for service worker push events ──
  useEffect(() => {
    let mounted = true;

    const loadNotifications = async () => {
      try {
        const items = await listNotifications(100);
        if (mounted) {
          setNotifications(items.sort((a, b) => b.createdAt - a.createdAt));
        }
      } finally {
        if (mounted) setLoading(false);
      }
    };

    loadNotifications();

    if (!isClient || !navigator.serviceWorker) {
      return () => {
        mounted = false;
      };
    }

    const handleMessage = async (event) => {
      const { data } = event;
      if (!data) return;

      if (data.type === 'PUSH_NOTIFICATION') {
        const record = {
          ...data.payload,
          id: data.payload?.id || crypto.randomUUID(),
          createdAt: Date.now(),
          read: false,
        };
        await logNotification(record);
        setNotifications((prev) => [record, ...prev]);
      } else if (data.type === 'SYNC_NOTIFICATION_LOG') {
        const items = await listNotifications(100);
        setNotifications(items.sort((a, b) => b.createdAt - a.createdAt));
      }
    };

    navigator.serviceWorker.addEventListener('message', handleMessage);

    return () => {
      mounted = false;
      navigator.serviceWorker.removeEventListener('message', handleMessage);
    };
  }, []);

  // ── 2. Live internal-chat stream via Socket.IO ──
  // Re-runs whenever the authenticated user changes so a fresh login picks
  // up its tenant-scoped subscription without a page reload.
  useEffect(() => {
    if (!isClient) return undefined;
    if (!isStaffUser(authUser)) {
      // Logged out (or guest) → clear stale state from a previous session.
      setInternalMessages([]);
      setInternalUnreadCount(0);
      setGuestRequestsUnreadCount(0);
      return undefined;
    }

    let detached = false;
    let unsubscribe = null;

    const showOsNotification = (msg) => {
      if (!('Notification' in window)) return;
      if (Notification.permission !== 'granted') return;
      const docHidden = typeof document !== 'undefined' && document.hidden;
      // In-tab toast is unnecessary when the user is actively looking at
      // the page; only surface a system notification on hidden tabs or
      // for urgent messages so the user is not pulled away unnecessarily.
      if (!docHidden && msg.priority !== 'urgent') return;
      try {
        const title =
          msg.priority === 'urgent'
            ? `Acil mesaj — ${msg.from_user_name || 'Personel'}`
            : `Yeni mesaj — ${msg.from_user_name || 'Personel'}`;
        const body =
          (msg.message || '').length > 140
            ? `${msg.message.slice(0, 137)}…`
            : msg.message || '';
        const notif = new Notification(title, {
          body,
          tag: `internal-msg-${msg.id}`,
          icon: '/syroce-icon.svg',
          requireInteraction: msg.priority === 'urgent',
        });
        notif.onclick = () => {
          window.focus();
          notif.close();
        };
      } catch (err) {
        console.warn('[NotificationContext] OS notification failed', err);
      }
    };

    const onInternalMessage = (envelope) => {
      const msg = envelope?.message;
      if (!msg) return;
      if (msg.from_user_id && msg.from_user_id === authUserIdRef.current) return;

      setInternalMessages((prev) => {
        if (prev.some((m) => m.id === msg.id)) return prev;
        return [msg, ...prev].slice(0, MAX_INTERNAL_MESSAGES);
      });
      setInternalUnreadCount((c) => c + 1);
      showOsNotification(msg);
    };

    const init = async () => {
      try {
        await websocket.connect();
        if (detached) return;
        unsubscribe = websocket.on('internal_message', onInternalMessage);
      } catch (err) {
        console.warn('[NotificationContext] websocket subscribe failed', err);
      }
    };

    init();

    return () => {
      detached = true;
      if (unsubscribe) unsubscribe();
    };
  }, [authUser]);

  // ── 3. Initial / on-demand unread count snapshot from the inbox endpoint. ──
  const refreshInternalUnread = useCallback(async () => {
    if (!isClient || !isStaffUser(authUser)) return 0;
    try {
      const res = await axios.get('/messaging/internal/inbox', {
        params: { unread_only: true, limit: 1 },
      });
      const count = res.data?.unread_count || 0;
      setInternalUnreadCount(count);
      return count;
    } catch {
      return 0;
    }
  }, [authUser]);

  const refreshGuestRequestsUnread = useCallback(async () => {
    if (!isClient || !isStaffUser(authUser)) return 0;
    try {
      // Guest-request visibility is configurable per hotel and role. Ask the
      // non-throwing capability endpoint before fetching protected threads.
      const access = await axios.get('/messaging/guest-requests/access');
      if (!access.data?.can_view) {
        setGuestRequestsAccessUser(previous => previous === authUser ? null : previous);
        setGuestRequestsUnreadCount(0);
        return 0;
      }
      setGuestRequestsAccessUser(authUser);
      const res = await axios.get('/messaging/guest-requests/threads', {
        params: { limit: 1 },
      });
      const count = res.data?.total_unread || 0;
      setGuestRequestsUnreadCount(count);
      return count;
    } catch (err) {
      // 403 is expected for roles that are not allowed to view guest requests.
      if (err?.response?.status === 403) {
        setGuestRequestsAccessUser(previous => previous === authUser ? null : previous);
        setGuestRequestsUnreadCount(0);
      }
      return 0;
    }
  }, [authUser]);

  const syncGuestRequestsUnread = useCallback((count) => {
    setGuestRequestsUnreadCount(Math.max(0, Number(count) || 0));
  }, []);

  useEffect(() => {
    if (!isStaffUser(authUser)) return;
    refreshInternalUnread();
    refreshGuestRequestsUnread();
  }, [authUser, refreshInternalUnread, refreshGuestRequestsUnread]);

  useEffect(() => {
    if (!isClient || !isStaffUser(authUser)) return undefined;
    let detached = false;
    let unsubscribe = null;
    const init = async () => {
      try {
        await websocket.connect();
        if (detached) return;
        unsubscribe = websocket.on('guest_requests:updated', () => {
          refreshGuestRequestsUnread();
        });
      } catch {
        /* polling/next focus refresh remains the fallback */
      }
    };
    init();
    return () => {
      detached = true;
      if (unsubscribe) unsubscribe();
    };
  }, [authUser, refreshGuestRequestsUnread]);

  const markRead = useCallback(async (id) => {
    setNotifications((prev) =>
      prev.map((n) => (n.id === id ? { ...n, read: true } : n))
    );
  }, []);

  const clearAll = useCallback(async () => {
    await Promise.all(notifications.map((n) => clearNotification(n.id)));
    setNotifications([]);
  }, [notifications]);

  const resetInternalUnread = useCallback(() => {
    setInternalUnreadCount(0);
  }, []);

  const decrementInternalUnread = useCallback((n = 1) => {
    setInternalUnreadCount((c) => Math.max(0, c - n));
  }, []);

  // ── Bulk action: mark every unread internal message addressed to me as read.
  // Used by the "Tümünü okundu" buttons in the notification bell and the
  // InternalChatTab inbox header. Optimistically resets local state so the
  // counter zeroes out instantly even before the network round-trip
  // completes; then reconciles with the server response.
  const markAllInternalRead = useCallback(async () => {
    if (!isClient || !isStaffUser(authUser)) {
      return { success: false, updated_count: 0 };
    }
    setInternalMessages((prev) => prev.map((m) => ({ ...m, read: true })));
    setInternalUnreadCount(0);
    try {
      const res = await axios.post('/messaging/internal/mark-all-read');
      // Refresh from the server so we converge on the truth — covers the
      // case where new messages arrived between the optimistic update and
      // the server processing the request.
      await refreshInternalUnread();
      return {
        success: true,
        updated_count: res.data?.updated_count || 0,
      };
    } catch (err) {
      // Roll back the counter to the server's value on failure.
      await refreshInternalUnread();
      return { success: false, updated_count: 0, error: err };
    }
  }, [authUser, refreshInternalUnread]);

  const requestPermission = useCallback(async () => {
    if (!isClient || !('Notification' in window)) return 'denied';
    if (Notification.permission === 'granted' || Notification.permission === 'denied') {
      setPermission(Notification.permission);
      return Notification.permission;
    }
    const result = await Notification.requestPermission();
    setPermission(result);
    return result;
  }, []);

  const swPushUnread = notifications.filter((n) => !n.read).length;
  const canViewGuestRequests = !!authUser && guestRequestsAccessUser === authUser;

  const value = useMemo(
    () => ({
      notifications,
      internalMessages,
      internalUnreadCount,
      guestRequestsUnreadCount,
      canViewGuestRequests,
      unreadCount: swPushUnread,
      totalUnreadCount: swPushUnread + internalUnreadCount + guestRequestsUnreadCount,
      loading,
      markRead,
      clearAll,
      resetInternalUnread,
      decrementInternalUnread,
      refreshInternalUnread,
      refreshGuestRequestsUnread,
      syncGuestRequestsUnread,
      markAllInternalRead,
      permission,
      requestPermission,
    }),
    [
      notifications,
      internalMessages,
      internalUnreadCount,
      guestRequestsUnreadCount,
      canViewGuestRequests,
      swPushUnread,
      loading,
      markRead,
      clearAll,
      resetInternalUnread,
      decrementInternalUnread,
      refreshInternalUnread,
      refreshGuestRequestsUnread,
      syncGuestRequestsUnread,
      markAllInternalRead,
      permission,
      requestPermission,
    ]
  );

  return (
    <NotificationContext.Provider value={value}>
      {children}
    </NotificationContext.Provider>
  );
};

export const useNotifications = () => useContext(NotificationContext);

// Helper for non-React modules (e.g. App.jsx after login/logout) to notify
// the provider that the cached user identity may have changed. We avoid
// importing React state from outside the tree by using a window event.
export const notifyAuthChanged = () => {
  if (!isClient) return;
  try {
    window.dispatchEvent(new CustomEvent(AUTH_EVENT));
  } catch {
    /* noop */
  }
};
