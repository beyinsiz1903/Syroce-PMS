import { useState, useEffect, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { toast } from 'sonner';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { KpiCard } from '@/components/ui/kpi-card';
import {
  UtensilsCrossed, RefreshCw, ShoppingCart, CreditCard, TrendingUp, Clock,
  Plus, Monitor, AlertCircle, ExternalLink,
} from 'lucide-react';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { HOTEL_EVENT_TIME_ZONE_LABEL, formatHotelEventTimestamp, hotelEventDay } from '@/lib/hotelEventTime';
import { useOptionalEntitlements } from '@/context/EntitlementContext';
import { canAccessPath } from '@/utils/moduleAccess';

const todayIso = () => hotelEventDay();
const posMoney = (value, code) => /^[A-Z]{3}$/.test(code || '') ? formatCurrency(value, code, { decimals: 2 }) : `${Number(value).toLocaleString('tr-TR')} (para birimi bilinmiyor)`;

const POSTab = ({ businessDate, user }) => {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const entitlements = useOptionalEntitlements();
  const canOpenKitchen = entitlements?.hasFeature('pos_fnb', 'kds') && canAccessPath(user, '/kitchen-display');
  const tc = useCallback((k) => t(`pmsComponents.pos.${k}`), [t]);
  const currency = cachedTenantCurrency();
  const money = (value, code = currency) => posMoney(value, code);

  const STATUS_MAP = {
    completed: { label: t('pmsComponents.housekeeping.completed'), color: 'bg-green-100 text-green-700' },
    closed: { label: 'Kapalı', color: 'bg-green-100 text-green-700' },
    paid: { label: 'Ödendi', color: 'bg-green-100 text-green-700' },
    settled: { label: 'Hesap kapandı', color: 'bg-green-100 text-green-700' },
    merged: { label: 'Birleştirildi', color: 'bg-slate-100 text-slate-700' },
    refunded: { label: 'İade edildi', color: 'bg-amber-100 text-amber-700' },
    pending:   { label: t('pmsComponents.housekeeping.waiting'),   color: 'bg-yellow-100 text-yellow-700' },
    preparing: { label: tc('preparing'),                            color: 'bg-amber-100 text-amber-700' },
    ready:     { label: tc('ready'),                                color: 'bg-blue-100 text-blue-700' },
    served:    { label: tc('served'),                               color: 'bg-emerald-100 text-emerald-700' },
    cancelled: { label: t('pmsComponents.common.cancel'),           color: 'bg-red-100 text-red-700' },
    in_progress: { label: t('pmsComponents.housekeeping.ongoing'),  color: 'bg-blue-100 text-blue-700' },
  };

  const [orders, setOrders] = useState([]);
  const [activeOrders, setActiveOrders] = useState([]);
  const [delayedCount, setDelayedCount] = useState(0);
  const [summary, setSummary] = useState(null);
  const [loadErrors, setLoadErrors] = useState([]);
  const [loading, setLoading] = useState(true);

  const loadData = useCallback(async () => {
    setLoading(true);
    const today = businessDate || todayIso();
    try {
      const [breakdownRes, historyRes, activeRes] = await Promise.allSettled([
        axios.get(`/pos/outlet-sales-breakdown?start_date=${today}&end_date=${today}`),
        axios.get(`/pos/mobile/order-history?start_date=${today}&end_date=${today}&limit=20`),
        axios.get('/pos/mobile/active-orders'),
      ]);
      setLoadErrors([breakdownRes, historyRes, activeRes].map((r, i) => r.status === 'rejected' ? ['Satış özeti', 'Sipariş listesi', 'Aktif siparişler'][i] : null).filter(Boolean));

      // Daily summary'yi outlet breakdown'dan türet
      if (breakdownRes.status === 'fulfilled') {
        const data = breakdownRes.value.data || {};
        const outlets = data.outlets || {};
        const totalSales = data.total_sales || 0;
        const totalOrders = Object.values(outlets).reduce((acc, o) => acc + (o.orders || 0), 0);
        setSummary({
          total_sales: totalSales,
          transaction_count: totalOrders,
          average_transaction: totalOrders > 0 ? totalSales / totalOrders : 0,
          byCurrency: data.total_sales_by_currency || { [data.currency || 'UNKNOWN']: totalSales },
          counts: data.orders_by_currency || {},
        });
      } else setSummary(null);

      if (historyRes.status === 'fulfilled') {
        setOrders(historyRes.value.data?.orders || []);
      } else setOrders([]);

      if (activeRes.status === 'fulfilled') {
        const ad = activeRes.value.data || {};
        setActiveOrders(ad.orders || []);
        setDelayedCount(ad.delayed_count || 0);
      }

      const anyOk = [breakdownRes, historyRes, activeRes].some(r => r.status === 'fulfilled');
      if (!anyOk) toast.error(tc('dataLoadFailed'));
    } catch {
      toast.error(tc('dataLoadFailed'));
    }
    setLoading(false);
  }, [businessDate, tc]);

  useEffect(() => { loadData(); }, [loadData, i18n.language]);

  const activeCount = activeOrders.length;
  const currencyRows = Object.entries(summary?.byCurrency || {});
  const missing = loading ? '…' : 'Alınamadı';

  return (
    <div className="space-y-6">
      {loadErrors.length > 0 && <p role="alert" className="text-sm text-red-700">Alınamayan veriler: {loadErrors.join(', ')}. Bunları sıfır sonuç olarak değerlendirmeyin.</p>}
      <div className="flex justify-between items-center flex-wrap gap-3">
        <div>
          <h2 className="text-2xl font-semibold flex items-center gap-2">
            <UtensilsCrossed className="w-6 h-6" /> {tc('title')}
          </h2>
          <p className="text-sm text-gray-600">{tc('subtitle')}</p>
        </div>
        <div className="flex items-center gap-2">
          {canOpenKitchen && <Button variant="outline" size="sm" onClick={() => navigate('/kitchen-display')} data-testid="btn-pos-kitchen">
            <Monitor className="w-4 h-4 mr-1.5" /> {tc('kitchenDisplay')}
          </Button>}
          {canAccessPath(user, '/fnb-complete') && <Button variant="outline" size="sm" onClick={() => navigate('/fnb-complete')} data-testid="btn-pos-fnb">
            <ExternalLink className="w-4 h-4 mr-1.5" /> {tc('openFnB')}
          </Button>}
          {canAccessPath(user, '/pos/terminal') && <Button size="sm" onClick={() => navigate('/pos/terminal')} data-testid="btn-pos-new-order">
            <Plus className="w-4 h-4 mr-1.5" /> {tc('newOrder')}
          </Button>}
          <Button variant="outline" size="sm" onClick={loadData} disabled={loading}>
            <RefreshCw className={`w-4 h-4 mr-1.5 ${loading ? 'animate-spin' : ''}`} />
            {tc('refresh')}
          </Button>
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        <KpiCard
          icon={CreditCard}
          intent="success"
          label={tc('totalSales')}
          value={<div className="text-sm space-y-1">{!summary ? missing : !currencyRows.length ? money(0) : currencyRows.map(([code, amount]) => <div key={code}>{money(amount, code)}</div>)}</div>}
          sub={`İş günü: ${businessDate || todayIso()}`}
        />
        <KpiCard
          icon={ShoppingCart}
          intent="info"
          label={tc('transactionCount')}
          value={summary?.transaction_count ?? missing}
          sub={tc('today')}
        />
        <KpiCard
          icon={TrendingUp}
          intent="default"
          label={tc('avgTransaction')}
          value={<div className="text-sm space-y-1">{!summary ? missing : !currencyRows.length ? money(0) : currencyRows.map(([code, amount]) => <div key={code}>{summary.counts[code] ? money(amount / summary.counts[code], code) : 'Ortalama için döviz bazlı işlem sayısı yok'}</div>)}</div>}
          sub={tc('perOrder')}
        />
        <KpiCard
          icon={Clock}
          intent={delayedCount > 0 ? 'danger' : (activeCount > 0 ? 'warning' : 'neutral')}
          label={tc('activeOrders')}
          value={activeCount}
          sub={delayedCount > 0 ? tc('delayedCount').replace('{n}', delayedCount) : tc('inProgress')}
          onClick={canOpenKitchen ? () => navigate('/kitchen-display') : undefined}
        />
      </div>

      {delayedCount > 0 && (
        <Card className="border-rose-200 bg-rose-50">
          <CardContent className="p-3 flex items-center gap-2 text-sm text-rose-700">
            <AlertCircle className="w-4 h-4" />
            <span>{tc('delayedWarning').replace('{n}', delayedCount)}</span>
            {canOpenKitchen && <Button variant="link" size="sm" className="ml-auto text-rose-700" onClick={() => navigate('/kitchen-display')}>
              {tc('viewKitchen')}
            </Button>}
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle className="text-lg flex items-center gap-2">
            <Clock className="w-5 h-5" /> {tc('recentOrders')}
            {orders.length > 0 && <Badge variant="secondary">{orders.length}</Badge>}
          </CardTitle>
          <CardDescription>{tc('dailyTransactions')}</CardDescription>
        </CardHeader>
        <CardContent>
          {orders.length === 0 ? (
            <div className="text-center py-10 text-gray-500">
              <UtensilsCrossed className="w-12 h-12 mx-auto mb-3 text-gray-300" />
              <p className="font-medium">{tc('noOrders')}</p>
              <p className="text-sm mt-1 mb-4">{tc('ordersWillAppear')}</p>
              <Button onClick={() => navigate('/fnb-complete')} data-testid="btn-pos-empty-new-order">
                <Plus className="w-4 h-4 mr-1.5" /> {tc('newOrder')}
              </Button>
            </div>
          ) : (
            <div className="space-y-2">
              {orders.slice(0, 20).map((order) => {
                const st = STATUS_MAP[order.status] || { label: 'Durum doğrulanamadı', color: 'bg-slate-100 text-slate-700' };
                return (
                  <div key={order.id} className="flex justify-between items-center p-3 border rounded-lg hover:shadow-sm transition">
                    <div className="min-w-0">
                      <div className="font-semibold">{tc('orderNo')} #{order.order_number || (order.id || '').slice(0, 8)}</div>
                      <div className="text-sm text-gray-600 truncate">
                        {order.outlet_name || t('pmsComponents.concierge.restaurant')}
                        {order.table_number && order.table_number !== 'N/A' ? ` • ${tc('table')} ${order.table_number}` : ''}
                        {order.guest_name ? ` • ${order.guest_name}` : ''}
                      </div>
                      <div className="text-xs text-gray-400">
                        <span title={HOTEL_EVENT_TIME_ZONE_LABEL}>{order.created_at ? formatHotelEventTimestamp(order.created_at) : '—'}</span>
                        {order.items_count != null ? ` • ${order.items_count} ${tc('items')}` : ''}
                      </div>
                      {order.status === 'merged' && <p className="text-xs text-slate-500">Satış toplamına tekrar eklenmez.</p>}
                    </div>
                    <div className="text-right ml-3 flex-shrink-0">
                      <div className="font-bold">{money(order.grand_total ?? order.total_amount, order.currency || 'UNKNOWN')}</div>
                      <Badge className={st.color}>{st.label}</Badge>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
};

export default POSTab;
