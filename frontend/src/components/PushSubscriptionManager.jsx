import { interfaceLabel } from '@/utils/interfaceLabel';
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Switch } from '@/components/ui/switch';
import {
  Popover,
  PopoverTrigger,
  PopoverContent
} from '@/components/ui/popover';
import { BellRing, ShieldCheck, WifiOff } from 'lucide-react';

const CHANNEL_OPTIONS = [
  { id: 'arrivals', label: 'Front Desk & Arrivals' },
  { id: 'housekeeping', label: 'Housekeeping Tasks' },
  { id: 'maintenance', label: 'Maintenance / Engineering' },
  { id: 'finance', label: 'Finance & Payments' },
  { id: 'executive', label: 'Executive Briefings' },
];

const DEVICE_ID_STORAGE_KEY = 'syroce_push_device_id';
const STATUS_CACHE_KEY = 'push_status_cache_v1';
const STATUS_CACHE_TTL_MS = 60000;

const currentUserId = () => {
  try {
    const user = JSON.parse(localStorage.getItem('user') || 'null');
    return user?.id || user?._id || null;
  } catch {
    return null;
  }
};

export const readPushStatusCache = () => {
  try {
    const raw = sessionStorage.getItem(STATUS_CACHE_KEY);
    if (!raw) return null;
    const cached = JSON.parse(raw);
    if (Date.now() - (cached.cached_at || 0) > STATUS_CACHE_TTL_MS) return null;
    if (cached.user_id && cached.user_id !== currentUserId()) return null;
    return cached.data || null;
  } catch {
    return null;
  }
};

const writePushStatusCache = (data) => {
  try {
    sessionStorage.setItem(STATUS_CACHE_KEY, JSON.stringify({
      user_id: currentUserId(),
      cached_at: Date.now(),
      data,
    }));
  } catch {
    // Private mode or storage quota: the status can still be used in memory.
  }
};

const getDeviceId = () => {
  if (typeof window === 'undefined') return 'server';
  let existing = localStorage.getItem(DEVICE_ID_STORAGE_KEY);
  if (!existing) {
    existing = crypto.randomUUID
      ? crypto.randomUUID()
      : `device_${Date.now().toString(36)}`;
    localStorage.setItem(DEVICE_ID_STORAGE_KEY, existing);
  }
  return existing;
};

const PushSubscriptionManager = () => {
  const { t } = useTranslation();
  const [status, setStatus] = useState('loading'); // loading | enabled | disabled | unsupported
  const [subscriptions, setSubscriptions] = useState(CHANNEL_OPTIONS.map((c) => c.id));
  const [devices, setDevices] = useState([]);
  const [saving, setSaving] = useState(false);
  const [registering, setRegistering] = useState(false);

  const supportPush = useMemo(() => {
    if (typeof window === 'undefined') return false;
    return 'Notification' in window && 'serviceWorker' in navigator;
  }, []);

  const applyStatus = useCallback((data) => {
    setDevices(data.devices || []);
    setSubscriptions(data.subscriptions || CHANNEL_OPTIONS.map((c) => c.id));
    setStatus(data.enabled ? 'enabled' : 'disabled');
  }, []);

  const loadStatus = useCallback(async ({ force = false } = {}) => {
    if (!supportPush) {
      setStatus('unsupported');
      return;
    }
    const cached = !force ? readPushStatusCache() : null;
    if (cached) {
      applyStatus(cached);
      return;
    }
    try {
      const res = await axios.get('/notifications/push-status');
      writePushStatusCache(res.data);
      applyStatus(res.data);
    } catch {
      setStatus('error');
    }
  }, [applyStatus, supportPush]);

  useEffect(() => {
    loadStatus();
  }, [loadStatus]);

  const handleRequestPermission = async () => {
    if (!supportPush) {
      toast.error(t('push.notSupported'));
      return;
    }

    try {
      setRegistering(true);
      const permission = await Notification.requestPermission();
      if (permission !== 'granted') {
        toast.error('Bildirim izni verilmedi');
        setRegistering(false);
        return;
      }

      const deviceId = getDeviceId();
      const tokenSource = btoa(`${deviceId}:${Date.now()}:${navigator.userAgent}`);
      const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;

      await axios.post('/notifications/push/register', {
        device_id: deviceId,
        device_name: navigator.userAgent,
        platform: 'web',
        push_token: tokenSource,
        user_agent: navigator.userAgent,
        timezone,
        subscriptions,
        capabilities: {
          notification_permission: permission,
          service_worker: true
        }
      });

      toast.success('Push bildirimleri aktif edildi');
      await loadStatus({ force: true });
    } catch {
      toast.error(t('push.registerFailed'));
    } finally {
      setRegistering(false);
    }
  };

  const handleToggleChannel = async (channelId) => {
    const next = subscriptions.includes(channelId)
      ? subscriptions.filter((c) => c !== channelId)
      : [...subscriptions, channelId];

    setSubscriptions(next);
    try {
      setSaving(true);
      await axios.post('/notifications/push/subscriptions', { channels: next });
      writePushStatusCache({ enabled: status === 'enabled', devices, subscriptions: next });
      toast.success(t('push.prefsUpdated'));
    } catch {
      toast.error(t('push.prefsFailed'));
    } finally {
      setSaving(false);
    }
  };

  const statusLabel = useMemo(() => {
    switch (status) {
      case 'enabled':
        return t('push.enabled');
      case 'disabled':
        return t('push.disabled');
      case 'unsupported':
        return t('push.unsupported');
      case 'error':
        return t('push.error');
      default:
        return t('push.checking');
    }
  }, [status, t]);

  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          className={`hidden md:flex items-center gap-2 ${
            status === 'enabled' ? 'text-green-600 dark:text-green-400' : 'text-gray-500 dark:text-gray-300'
          }`}
        >
          {supportPush ? (
            <BellRing className="w-4 h-4" />
          ) : (
            <WifiOff className="w-4 h-4" />
          )}
          <span className="text-xs font-medium">{statusLabel}</span>
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-80 space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <p className="text-sm font-semibold">{interfaceLabel("settings.pushNotifications", "Push Notifications")}</p>
            <p className="text-xs text-gray-500">
              Mobil ekipler için gerçek zamanlı uyarılar
            </p>
          </div>
          <Badge variant={status === 'enabled' ? 'default' : 'secondary'}>
            {status === 'enabled' ? t('push.active') : t('push.inactive')}
          </Badge>
        </div>

        {devices.length > 0 && (
          <div className="rounded-md border bg-gray-50 p-3 text-xs space-y-1">
            <p className="font-medium text-gray-700">Kayıtlı Cihazlar</p>
            {devices.map((device) => (
              <div key={device.device_id} className="flex items-center justify-between">
                <span>{device.platform || 'web'}</span>
                <span className="text-gray-500">
                  {new Date(device.updated_at).toLocaleTimeString('tr-TR', {
                    hour: '2-digit',
                    minute: '2-digit'
                  })}
                </span>
              </div>
            ))}
          </div>
        )}

        <div className="space-y-2">
          <p className="text-xs font-semibold text-gray-600">Kanal Tercihleri</p>
          <div className="space-y-2">
            {CHANNEL_OPTIONS.map((channel) => (
              <div
                key={channel.id}
                className="flex items-center justify-between text-xs py-1"
              >
                <div className="flex items-center gap-2">
                  <ShieldCheck className="w-3.5 h-3.5 text-blue-500" />
                  <span>{channel.label}</span>
                </div>
                <Switch
                  checked={subscriptions.includes(channel.id)}
                  onCheckedChange={() => handleToggleChannel(channel.id)}
                  disabled={saving}
                />
              </div>
            ))}
          </div>
        </div>

        <Button
          className="w-full"
          onClick={handleRequestPermission}
          disabled={!supportPush || registering}
        >
          {status === 'enabled' ? t('push.refreshDevice') : t('push.enablePush')}
        </Button>
        {!supportPush && (
          <p className="text-[11px] text-red-500">
            Tarayıcı push bildirimlerini desteklemiyor veya servis worker aktif değil.
          </p>
        )}
      </PopoverContent>
    </Popover>
  );
};

export default PushSubscriptionManager;
