import { useEffect, useState, lazy, Suspense } from 'react';
import { useNavigate } from 'react-router-dom';
import HousekeepingWorkPlan from '@/components/HousekeepingWorkPlan';
import axios from 'axios';

// Ağır alt-componentler lazy yüklenir — sayfa header + KPI kartları
// API yanıtını beklemeden render olur; alt-paneller görünür hale geldikçe
// kendi fetch'lerini başlatır. Eski sürümde 3 alt-component eager mount
// olup ek API çağrılarını ilk paint'ten önce tetikliyordu.
const StaffAssignment = lazy(() => import('../components/StaffAssignment'));
const HousekeepingDetailedReports = lazy(() => import('../components/HousekeepingDetailedReports'));
const HousekeepingQualityPanel = lazy(() => import('../components/HousekeepingQualityPanel'));
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import { Button } from '../components/ui/button';
import { PageHeader } from '@/components/ui/page-header';
import { KpiCard } from '@/components/ui/kpi-card';
import { Bed, ArrowLeft, Smartphone, ClipboardList, Wrench, BedDouble, Sparkles, Brush, AlertOctagon } from 'lucide-react';
import { Skeleton } from '../components/ui/skeleton';
import { useTranslation } from 'react-i18next';
import { useEntitlements } from '@/context/EntitlementContext';
import { canAccessPath } from '@/utils/moduleAccess';

const HousekeepingDashboard = ({ user, tenant, onLogout }) => {
  const { t } = useTranslation();
  const { entitlements, hasModule } = useEntitlements();
  const hasAdvancedReporting = entitlements?.housekeeping?.features?.includes('advanced_reporting');
  const hasQualityControl = entitlements?.housekeeping?.features?.includes('quality_control');
  const hasMobileApp = entitlements?.housekeeping?.features?.includes('mobile_app');
  const shortcuts = [
    { path: '/housekeeping-status', testId: 'hk-quick-room-status', icon: ClipboardList, color: 'text-blue-600', label: t('hkDashboard.roomStatus') },
    { path: '/maintenance/work-orders', testId: 'hk-quick-maintenance', icon: Wrench, color: 'text-amber-600', label: t('hkDashboard.taskList') },
    ...(hasMobileApp && hasModule('mobile_housekeeping') ? [
      { path: '/mobile/housekeeping', testId: 'hk-quick-mobile', icon: Smartphone, color: 'text-indigo-600', label: t('hkDashboard.mobileApp') },
    ] : []),
  ].filter(({ path }) => canAccessPath(user, path));

  const navigate = useNavigate();
  const [roomStatus, setRoomStatus] = useState(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    const loadHK = async () => {
      try {
        const statusRes = await axios.get('/housekeeping/room-status');
        if (!cancelled) setRoomStatus(statusRes.data || null);
      } catch (err) {
        console.error('Failed to load housekeeping room status', err);
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    loadHK();
    return () => { cancelled = true; };
  }, []);

  const counts = roomStatus?.status_counts;
  const summary = roomStatus?.summary;
  const totalRooms = summary?.total_rooms ?? roomStatus?.total_rooms ?? '-';
  const vacantClean = summary?.vacant_clean ?? (counts ? (counts.available ?? 0) + (counts.inspected ?? 0) : '-');
  const vacantDirty = summary?.vacant_dirty ?? counts?.dirty ?? '-';
  const oooCount = (summary?.out_of_order ?? counts?.out_of_order ?? 0)
    + (summary?.out_of_service ?? (counts?.maintenance ?? 0) + (counts?.out_of_service ?? 0));

  return (
    <>
      <div className="p-6 space-y-6" data-testid="page-housekeeping">
        {/* Header */}
        <PageHeader
          icon={Bed}
          title={t('hkDashboard.title')}
          subtitle={t('hkDashboard.subtitle')}
          actions={
            <Button onClick={() => navigate('/')} variant="outline" size="sm">
              <ArrowLeft className="w-4 h-4 mr-1.5" />
              {t('nav.dashboard')}
            </Button>
          }
        />

        {/* Today Snapshot — KPI Cards */}
        {loading ? (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
            <Skeleton className="h-20" />
            <Skeleton className="h-20" />
            <Skeleton className="h-20" />
            <Skeleton className="h-20" />
          </div>
        ) : (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
            <KpiCard icon={BedDouble} intent="info" label={t('hkDashboard.roomsTotal')} value={totalRooms} />
            <KpiCard icon={Sparkles} intent="success" label={t('hkDashboard.vacantClean')} value={vacantClean} />
            <KpiCard icon={Brush} intent="warning" label={t('hkDashboard.vacantDirty')} value={vacantDirty} />
            <KpiCard icon={AlertOctagon} intent="danger" label={t('hkDashboard.outOfOrderService')} value={oooCount} />
          </div>
        )}

        {/* Detailed Reports */}
        {hasAdvancedReporting && (
          <Card>
            <CardHeader>
              <CardTitle>{t('hkDashboard.detailedReports')}</CardTitle>
            </CardHeader>
            <CardContent>
              <Suspense fallback={<Skeleton className="h-32" />}>
                <HousekeepingDetailedReports />
              </Suspense>
            </CardContent>
          </Card>
        )}

        {/* Quality Control — yalnızca oda verisi varsa */}
        {hasQualityControl && roomStatus?.rooms?.length ? (
          <Suspense fallback={<Skeleton className="h-32" />}>
            <HousekeepingQualityPanel rooms={roomStatus.rooms} />
          </Suspense>
        ) : null}

        {['admin', 'super_admin', 'supervisor'].includes(user?.role) && <HousekeepingWorkPlan />}

        {/* Staff Assignment */}
        <Suspense fallback={<Skeleton className="h-32" />}>
          <StaffAssignment />
        </Suspense>

        {/* Quick Actions — gerçek hedeflere yönlendiriyor */}
        {shortcuts.length > 0 && <Card>
          <CardHeader>
            <CardTitle>{t('hkDashboard.quickActions')}</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-2 md:grid-cols-3 gap-4">
              {shortcuts.map(({ path, testId, icon: Icon, color, label }) => (
                <Button key={path} variant="outline" className="h-20 flex flex-col items-center justify-center gap-1"
                  onClick={() => navigate(path)} data-testid={testId}>
                  <Icon className={`w-5 h-5 ${color}`} />
                  <span className="text-sm">{label}</span>
                </Button>
              ))}
            </div>
          </CardContent>
        </Card>}
      </div>
    </>
  );
};

export default HousekeepingDashboard;
