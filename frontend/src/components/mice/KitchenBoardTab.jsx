import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect, useCallback, useRef } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Card, CardContent } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { StatusBadge } from '@/components/ui/status-badge';
import { ChefHat, RefreshCw, Check, CheckCheck } from 'lucide-react';
import { Info } from './_shared';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import FnbSnapshot from './FnbSnapshot';
import { promptDialog } from '@/lib/dialogs';
import { useTranslation } from 'react-i18next';

// Lifecycle: sent → acknowledged → completed (mirrors backend transitions).
const ORDER_STATUS_META = {
  sent: { intent: 'warning', label: 'Gönderildi' },
  acknowledged: { intent: 'info', label: 'Onaylandı' },
  completed: { intent: 'success', label: 'Tamamlandı' },
  cancel_requested: { intent: 'warning', label: 'İptal onayı bekliyor' },
  cancelled: { intent: 'neutral', label: 'İptal edildi' },
};

// Auto-refresh interval for the live kitchen board (ms).
const AUTO_REFRESH_MS = 30000;

const KitchenBoardTab = ({ canManage = true, active = true }) => {
  const { t } = useTranslation();
  const [orders, setOrders] = useState([]);
  const [publications, setPublications] = useState([]);
  const [loading, setLoading] = useState(true);
  const [transitioningId, setTransitioningId] = useState(null);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const loadedOnce = useRef(false);

  const loadOrders = useCallback(async (showSpinner = true) => {
    if (showSpinner) setLoading(true);
    try {
      const r = await axios.get('/mice/fnb-orders/open');
      setOrders(r.data.orders || []);
      setPublications(r.data.publications || []);
    } catch (err) {
      toast.error(displayErrorMessage(err?.response?.data?.detail || 'Açık siparişler alınamadı'));
    } finally {
      if (showSpinner) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (loadedOnce.current) return;
    loadedOnce.current = true;
    loadOrders();
  }, [loadOrders]);

  useEffect(() => {
    if (!autoRefresh || !active) return undefined;
    const id = setInterval(() => { if (!document.hidden) loadOrders(false); }, AUTO_REFRESH_MS);
    return () => clearInterval(id);
  }, [autoRefresh, active, loadOrders]);

  const cancelOrder = async order => {
    const reason = await promptDialog({ title: 'Üretim iptal talebi', message: 'Mutfak iptali ayrıca kabul edecek. En az 10 karakter gerekçe girin.' });
    if (!reason) return;
    setTransitioningId(order.id);
    try { await axios.post(`/mice/events/${order.event_id}/fnb-orders/${order.id}/cancel`, { reason }); await loadOrders(false); }
    catch (error) { toast.error(displayErrorMessage(error.response?.data?.detail || 'İptal talebi kaydedilemedi')); }
    finally { setTransitioningId(null); }
  };

  const transitionOrder = async (order, target, successMsg) => {
    try {
      setTransitioningId(order.id);
      await axios.post(
        `/mice/events/${order.event_id}/fnb-orders/${order.id}/transition`,
        { status: target },
      );
      toast.success(successMsg);
      await loadOrders(false);
    } catch (err) {
      // 409 = invalid lifecycle transition (e.g. another user already
      // advanced it); surface the backend's Turkish message and refresh
      // so the buttons reflect the real current state.
      toast.error(displayErrorMessage(err?.response?.data?.detail || 'Sipariş durumu güncellenemedi'));
      if (err?.response?.status === 409) await loadOrders(false);
    } finally {
      setTransitioningId(null);
    }
  };

  const acknowledge = (order) => transitionOrder(
    order, 'acknowledged', 'Sipariş onaylandı (mutfak teslim aldı)',
  );
  const complete = (order) => transitionOrder(
    order, 'completed', 'Sipariş tamamlandı',
  );

  const sentCount = orders.filter((o) => o.status === 'sent').length;
  const ackCount = orders.filter((o) => o.status === 'acknowledged').length;

  return (
    <div className="space-y-4 text-sm">
      <Card><CardContent className="p-3 grid grid-cols-3 gap-2 text-xs">
        <Info l="Açık Sipariş" v={orders.length} />
        <Info l="Bekleyen (Gönderildi)" v={sentCount} />
        <Info l="Hazırlanıyor (Onaylandı)" v={ackCount} />
      </CardContent></Card>

      <div className="flex items-center justify-between gap-2 flex-wrap">
        <h3 className="font-semibold flex items-center gap-2">
          <ChefHat className="w-4 h-4 text-amber-600" /> Mutfak Panosu
        </h3>
        <div className="flex items-center gap-2">
          <label className="flex items-center gap-1 text-xs text-gray-500 cursor-pointer">
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.target.checked)}
            />
            Otomatik yenile (30sn)
          </label>
          <Button
            size="sm"
            variant="outline"
            onClick={() => loadOrders()}
            disabled={loading}
          >
            <RefreshCw className={`w-4 h-4 mr-1 ${loading ? 'animate-spin' : ''}`} />
            Yenile
          </Button>
        </div>
      </div>

      {publications.length > 0 && <section className="space-y-2 rounded-md border p-3">
        <h4 className="font-semibold">{t('miceRelease.kitchenPlans')}</h4>
        {publications.map(({ order, document_id, number, stale }) => (
          <details key={document_id} className="rounded border px-3 py-2">
            <summary className="cursor-pointer font-medium">{order.name} · {t('miceRelease.version', { number })}</summary>
            {stale && <p role="status" className="mt-2">{t('miceRelease.pendingRevision')}</p>}
            <ul className="my-2 space-y-1">
              {order.spaces.map((space, index) => <li key={index}>
                {space.space_name} · {space.starts_at.slice(0, 16).replace('T', ' ')}–{space.ends_at.slice(11, 16)} · {t('miceRelease.guests', { count: space.expected_pax ?? order.pax })}
              </li>)}
            </ul>
            <ul className="grid gap-1 sm:grid-cols-2">
              {order.resources.filter(line => line.type === 'fb').map((line, index) => <li key={index}>
                {line.name} · {line.quantity} {line.unit}{line.space_name ? ` · ${line.space_name}` : ''}
                {line.notes && <p className="text-muted-foreground">{line.notes}</p>}
                {line.menu_snapshot?.allergens?.length > 0 && <p>{t('miceRelease.allergens')} {line.menu_snapshot.allergens.join(', ')}</p>}
              </li>)}
            </ul>
          </details>
        ))}
      </section>}

      {loading ? (
        <p className="text-center text-gray-500 p-4">Yükleniyor…</p>
      ) : orders.length === 0 ? (
        <p className="text-center text-gray-500 p-6">
          Açık mutfak siparişi yok.
        </p>
      ) : (
        <div className="grid md:grid-cols-2 gap-2">
          {orders.map((o) => {
            const meta = ORDER_STATUS_META[o.status]
              || { intent: 'neutral', label: o.status };
            const busy = transitioningId === o.id;
            return (
              <Card key={o.id}>
                <CardContent className="p-3 space-y-2">
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <div className="flex items-center gap-2">
                      <StatusBadge intent={meta.intent}>{meta.label}</StatusBadge>
                      <span className="text-xs text-gray-500">→ {o.target}</span>
                    </div>
                    <span className="font-semibold">
                      {formatCurrency(o.total, o.currency || cachedTenantCurrency())}
                    </span>
                  </div>
                  <div className="font-semibold text-sm">{o.event_name || '—'}{o.document_number ? ` · BEO v${o.document_number}` : ''}</div>
                  <div className="grid grid-cols-3 gap-2 text-xs">
                    <Info l="Satır" v={(o.lines || []).length} />
                    <Info l="Pax" v={o.expected_pax} />
                    <Info l="Gönderen" v={o.sent_by} />
                  </div>
                  <div className="text-xs text-gray-500">
                    {o.sent_at?.slice(0, 16)?.replace('T', ' ') || '—'}
                    {o.note ? ` · ${o.note}` : ''}
                  </div>
                  {o.acknowledged_at && (
                    <div className="text-xs text-gray-500">
                      Onaylayan: {o.acknowledged_by || '—'} ·{' '}
                      {o.acknowledged_at.slice(0, 16).replace('T', ' ')}
                    </div>
                  )}
                  <FnbSnapshot order={o} />
                  <div className="flex justify-end gap-2 pt-1">
                    {(o.can_transition ?? canManage) && o.status === 'sent' && (
                      <Button size="sm" onClick={() => acknowledge(o)} disabled={transitioningId != null || Boolean(o.needs_review && o.event_fingerprint)}>
                        {busy
                          ? <RefreshCw className="w-4 h-4 mr-1 animate-spin" />
                          : <Check className="w-4 h-4 mr-1" />}
                        Onayla
                      </Button>
                    )}
                    {(o.can_transition ?? canManage) && o.status === 'acknowledged' && (
                      <Button size="sm" onClick={() => complete(o)} disabled={transitioningId != null || Boolean(o.needs_review && o.event_fingerprint)}>
                        {busy
                          ? <RefreshCw className="w-4 h-4 mr-1 animate-spin" />
                          : <CheckCheck className="w-4 h-4 mr-1" />}
                        Tamamla
                      </Button>
                    )}
                    {canManage && ['sent', 'acknowledged'].includes(o.status) && <Button size="sm" variant="outline" disabled={transitioningId != null} onClick={() => cancelOrder(o)}>İptal talebi</Button>}
                    {(o.can_transition ?? canManage) && o.status === 'cancel_requested' && <Button size="sm" disabled={transitioningId != null} onClick={() => transitionOrder(o, 'cancelled', 'Mutfak iptali kabul etti')}>İptali kabul et</Button>}
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
};

export default KitchenBoardTab;
