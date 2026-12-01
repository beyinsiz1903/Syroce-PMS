import React, { useState, useEffect, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { toast } from 'sonner';

import POSTableManagement   from '../components/POSTableManagement';
import POSMenuItems         from '../components/POSMenuItems';
import POSOutletManagement  from '../components/POSOutletManagement';
import POSReports           from '../components/POSReports';
import POSPrinterSettings   from '../components/POSPrinterSettings';
import POSOperations        from '../components/POSOperations';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '../components/ui/tabs';
import {
  UtensilsCrossed, BarChart3, Sparkles, Store, LayoutGrid,
  AlertCircle, Coffee, Tablet, Printer, Menu as MenuIcon,
  TrendingUp, ShoppingBag, ArrowLeft, Monitor, SlidersHorizontal, Activity,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { PageHeader } from '@/components/ui/page-header';
import { useEntitlements } from '@/context/EntitlementContext';
import { useBusinessDate } from '@/hooks/useBusinessDate';
import { formatCurrency, cachedTenantCurrency } from '@/lib/currency';
import { canAccessPath, hasSuperAdminRole } from '@/utils/moduleAccess';

/* ── stat card ── */
function StatCard({ icon: Icon, label, value, sub, color = 'amber', loading, testId }) {
  const tone = {
    amber: 'bg-amber-500/10 text-amber-700 dark:text-amber-300',
    green: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300',
    blue: 'bg-blue-500/10 text-blue-700 dark:text-blue-300',
    purple: 'bg-indigo-500/10 text-indigo-700 dark:text-indigo-300',
  }[color];
  return (
    <Card className="flex min-w-0 items-start gap-3 p-3 shadow-sm sm:p-4">
      <div className={`grid size-9 shrink-0 place-items-center rounded-lg ${tone}`}>
        <Icon className="size-4" aria-hidden="true" />
      </div>
      <div className="min-w-0">
        <p className="text-xs font-medium text-muted-foreground">{label}</p>
        {loading ? (
          <div className="mt-1 h-6 w-12 animate-pulse rounded bg-muted" />
        ) : (
          <p className="break-words text-lg font-semibold leading-tight tabular-nums sm:text-xl" data-testid={testId}>
            {value}
          </p>
        )}
        {sub && <p className="mt-1 text-xs text-muted-foreground">{sub}</p>}
      </div>
    </Card>
  );
}

function QuickBtn({ icon: Icon, label, onClick, testId, accent = false }) {
  return (
    <Button type="button" variant={accent ? 'default' : 'outline'} data-testid={testId} onClick={onClick}>
      <Icon aria-hidden="true" />
      {label}
    </Button>
  );
}

/* ── main ── */
const POSDashboard = ({ user }) => {
  const { t } = useTranslation();
  const navigate = useNavigate();

  const [outlets,         setOutlets]         = useState([]);
  const [selectedOutletId, setSelectedOutletId] = useState('all');
  const [stats,           setStats]           = useState({ outlet_count: 0, menu_count: 0, today_orders: 0, today_revenue: 0 });
  const [loadingStats,    setLoadingStats]    = useState(true);
  const [outletsError, setOutletsError] = useState('');
  const [summaryError, setSummaryError] = useState('');
  const dashboardError = outletsError || summaryError;
  const { hasFeature, tenantId } = useEntitlements();
  const businessDate = useBusinessDate();

  /* ── data ── */
  const loadOutlets = useCallback(async () => {
    try {
      const res  = await axios.get('/pos/outlets');
      const list = Array.isArray(res.data) ? res.data : (res.data.outlets || []);
      const active = list.filter(o => o.status !== 'inactive');
      setOutlets(active);
      setOutletsError('');
      return active;
    } catch (error) {
      console.error('Satış noktaları yüklenemedi:', error);
      setOutletsError('Satış noktaları yüklenemedi. Bu durum, satış noktası olmadığı anlamına gelmez.');
      return null;
    }
  }, []);

  const loadStats = useCallback(async () => {
    try {
      setLoadingStats(true);
      const menuParams = {};
      const reportParams = { date: businessDate };
      if (selectedOutletId !== 'all') {
        menuParams.outlet_id = selectedOutletId;
        reportParams.outlet_id = selectedOutletId;
      }
      const [menuRes, zRes] = await Promise.all([
        axios.get('/pos/menu-items', { params: menuParams }),
        axios.get('/pos/z-report', { params: reportParams }),
      ]);
      const menuList = Array.isArray(menuRes.data) ? menuRes.data : (menuRes.data.menu_items || []);
      setStats(prev => ({
        ...prev,
        menu_count:    menuList.length,
        today_orders:  zRes.data.sale_count ?? zRes.data.transaction_count ?? 0,
        today_revenue: zRes.data.net_sales ?? 0,
        gross_sales: zRes.data.gross_sales ?? 0,
        discounts: zRes.data.discounts ?? 0,
        currency:      zRes.data.currency || cachedTenantCurrency(),
      }));
      setSummaryError('');
      return true;
    } catch (error) {
      console.error('POS özeti yüklenemedi:', error);
      setSummaryError('POS özeti doğrulanamadı. Lisans, yetki veya bağlantı hatası olabilir; rakamlar gösterilmedi.');
      return false;
    } finally {
      setLoadingStats(false);
    }
  }, [businessDate, selectedOutletId]);

  useEffect(() => { loadOutlets(); }, [loadOutlets]);
  useEffect(() => { setStats(prev => ({ ...prev, outlet_count: outlets.length })); }, [outlets.length]);
  useEffect(() => {
    if (selectedOutletId !== 'all' && !outlets.some(outlet => outlet.id === selectedOutletId)) {
      setSelectedOutletId('all');
    }
  }, [outlets, selectedOutletId]);
  useEffect(() => { loadStats(); }, [loadStats]);

  const handleOutletsChanged = useCallback(async () => {
    await loadOutlets();
    await loadStats();
  }, [loadOutlets, loadStats]);

  const currentOutletId = selectedOutletId === 'all' ? null : selectedOutletId;
  const shortcuts = [
    { path: '/pos/terminal', icon: Tablet, label: 'Garson Terminali', testId: 'nav-waiter-terminal', accent: true },
    { path: '/kitchen-display', icon: Monitor, label: t('fnb.kitchenDisplay', 'Mutfak Ekranı'), testId: 'nav-kitchen-display', available: hasFeature('pos_fnb', 'kds') },
    { path: '/staff/room-service', icon: Coffee, label: t('staffRoomService.title', 'Oda Servisi Siparişleri'), testId: 'nav-staff-room-service' },
  ].filter(({ path, available }) => available !== false && canAccessPath(user, path));
  const managementShortcuts = [
    { path: '/fnb-complete', icon: UtensilsCrossed, label: t('posDashboard.fnbSuite', 'Yiyecek ve İçecek Merkezi'), testId: 'nav-fnb-complete' },
    { path: '/pos-extensions', icon: SlidersHorizontal, label: 'Kampanya ve Kasa', testId: 'nav-pos-extensions' },
    { path: '/admin/features', icon: Sparkles, label: t('posDashboard.allFeatures', 'Modül Ayarları'), available: hasSuperAdminRole(user) },
    { path: '/app/dashboard', icon: ArrowLeft, label: t('nav.dashboard', 'Kontrol Paneli') },
  ].filter(({ path, available }) => available !== false && canAccessPath(user, path));

  /* ── render ── */
  return (
    <div className="min-w-0 space-y-4 p-4 sm:p-6">
      <PageHeader
        icon={UtensilsCrossed}
        title={t('posDashboard.title', 'Satış Noktası Paneli')}
        subtitle={t('posDashboard.subtitle', 'Restoran, masa, menü ve sipariş yönetimi')}
        className="mb-0"
      />
      <div className="relative flex flex-wrap items-center gap-2">
        {shortcuts.map(({ path, ...props }) => <QuickBtn key={path} {...props} onClick={() => navigate(path)} />)}
        {managementShortcuts.length > 0 && <details className="sm:relative">
          <summary className="inline-flex h-9 cursor-pointer items-center rounded-md border border-input bg-background px-3 text-sm font-medium hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
            {t("experience.posManagement", "Yönetim ve ayarlar")}
          </summary>
          <div className="absolute left-0 z-20 mt-2 flex w-60 max-w-full flex-col gap-2 rounded-xl border bg-popover p-2 shadow-lg sm:left-auto sm:right-0">
            {managementShortcuts.map(({ path, ...props }) => <QuickBtn key={path} {...props} onClick={() => navigate(path)} />)}
          </div>
        </details>}
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <StatCard
          icon={Store}       label={t('posDashboard.outletCount', 'Satış Noktası')}
          value={outletsError ? '—' : stats.outlet_count} color="amber" loading={loadingStats} testId="stat-outlets"
        />
        <StatCard
          icon={MenuIcon}    label={t('posDashboard.menuCount', 'Menü Ürünü')}
          value={summaryError ? '—' : stats.menu_count}   color="green" loading={loadingStats} testId="stat-menu"
        />
        <StatCard
          icon={ShoppingBag} label={t('posDashboard.todaysOrders', 'Bugünkü Siparişler')}
          value={summaryError ? '—' : stats.today_orders} color="purple" loading={loadingStats}
        />
        <StatCard
          icon={TrendingUp}  label={t('posDashboard.businessDayNetSales', 'İş Günü Net Satış')}
          value={summaryError ? '—' : formatCurrency(stats.today_revenue, stats.currency || cachedTenantCurrency())}
          sub={summaryError ? 'Veri doğrulanamadı' : `Brüt ${formatCurrency(stats.gross_sales, stats.currency || cachedTenantCurrency())} · İndirim ${formatCurrency(stats.discounts, stats.currency || cachedTenantCurrency())}`}
          color="blue" loading={loadingStats} testId="stat-revenue"
        />
      </div>

      {/* Outlet selector */}
      <Card className="p-3 shadow-sm">
        <div className="flex items-center gap-3 flex-wrap">
          <span className="text-xs font-semibold text-gray-500 uppercase tracking-wide">
            <Store className="w-3.5 h-3.5 inline mr-1" />
            Satış noktası:
          </span>
          <div className="flex items-center gap-1.5 flex-wrap">
            <OutletPill
              label="Tüm satış noktaları"
              active={selectedOutletId === 'all'}
              onClick={() => setSelectedOutletId('all')}
              testId="select-outlet-all"
            />
            {outlets.map(o => (
              <OutletPill
                key={o.id}
                label={o.outlet_name || o.name}
                active={selectedOutletId === o.id}
                onClick={() => setSelectedOutletId(o.id)}
                testId={`select-outlet-${o.id}`}
              />
            ))}
          </div>
          {outlets.length === 0 && !loadingStats && !outletsError && (
            <div className="flex items-center gap-1.5 text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-1.5">
              <AlertCircle className="w-3.5 h-3.5 shrink-0" />
              {t('posDashboard.noOutletsHint', 'Henüz satış noktası yok — "Satış Noktaları" sekmesinden ekleyin')}
            </div>
          )}
        </div>
      </Card>

      <div className="min-w-0">
        {dashboardError && (
          <div className="mb-4 flex items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800" role="alert">
            <span className="flex items-center gap-2"><AlertCircle className="h-4 w-4 shrink-0" />{dashboardError}</span>
            <button className="font-semibold underline underline-offset-2" onClick={async () => {
              const outletsResult = await loadOutlets();
              const statsResult = await loadStats();
              if (outletsResult !== null && statsResult) toast.success('POS bilgileri yenilendi');
            }}>Yeniden dene</button>
          </div>
        )}
        <Tabs defaultValue="operations" className="w-full">
          <div className="mb-4 max-w-full overflow-x-auto pb-1">
          <TabsList className="h-10 min-w-max justify-start gap-1">
            {[
              { value: 'outlets',  icon: Store,       label: t('posDashboard.outlets',   'Satış Noktaları'), testId: 'tab-outlets' },
              { value: 'operations', icon: Activity, label: 'Canlı Operasyon', testId: 'tab-operations' },
              { value: 'menu',     icon: MenuIcon,    label: t('posDashboard.menuItems', 'Menü Kalemleri'), testId: 'tab-menu' },
              { value: 'tables',   icon: LayoutGrid,  label: t('posDashboard.tables',    'Masalar'),         testId: 'tab-tables' },
              { value: 'reports',  icon: BarChart3,   label: t('posDashboard.reports',   'Raporlar'),        testId: 'tab-reports' },
              { value: 'printers', icon: Printer,     label: 'Yazıcılar',                                   testId: 'tab-printers' },
            ].map(({ value, icon: Icon, label, testId }) => (
              <TabsTrigger
                key={value}
                value={value}
                data-testid={testId}
                className="gap-1.5"
              >
                <Icon className="w-4 h-4" />
                {label}
              </TabsTrigger>
            ))}
          </TabsList>
          </div>

          <TabsContent value="outlets">
            <POSOutletManagement onChange={handleOutletsChanged} />
          </TabsContent>

          <TabsContent value="operations">
            <POSOperations user={user} outletId={currentOutletId} />
          </TabsContent>

          <TabsContent value="menu">
            <POSMenuItems outletId={currentOutletId} />
          </TabsContent>

          <TabsContent value="tables">
            {currentOutletId ? (
              <POSTableManagement
                outletId={currentOutletId}
                tenantId={tenantId}
                outletName={outlets.find((outlet) => outlet.id === currentOutletId)?.outlet_name || outlets.find((outlet) => outlet.id === currentOutletId)?.name}
              />
            ) : outlets.length > 0 ? (
              <EmptyTabState
                icon={LayoutGrid}
                text="Masaları yönetmek için yukarıdan bir satış noktası seçin"
              />
            ) : (
              <EmptyTabState
                icon={LayoutGrid}
                text={t('posDashboard.createOutletFirst', 'Önce bir satış noktası oluşturun')}
              />
            )}
          </TabsContent>

          <TabsContent value="reports">
            <POSReports outletId={currentOutletId} />
          </TabsContent>

          <TabsContent value="printers">
            <POSPrinterSettings />
          </TabsContent>
        </Tabs>
      </div>
    </div>
  );
};

/* ── tiny helpers ── */
function OutletPill({ label, active, onClick, testId }) {
  return (
    <Button type="button" size="sm" className="h-auto min-h-8 whitespace-normal text-left" variant={active ? 'default' : 'outline'} aria-pressed={active} data-testid={testId} onClick={onClick}>
      {label}
    </Button>
  );
}

function EmptyTabState({ icon: Icon, text }) {
  return (
    <div className="rounded-2xl border border-dashed border-gray-300 bg-white p-12 text-center">
      <Icon className="w-12 h-12 mx-auto mb-3 text-gray-300" />
      <p className="text-gray-500 text-sm">{text}</p>
    </div>
  );
}

export default POSDashboard;
