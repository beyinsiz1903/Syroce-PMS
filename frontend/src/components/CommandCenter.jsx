import { useState, useEffect, useCallback } from 'react';
import axios from 'axios';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { formatCurrency } from '@/lib/currency';
import { canAccessPath, canAccessPmsTab, hasEffectivePermission } from '@/utils/moduleAccess';
import { Card, CardContent } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { AlertTriangle, CreditCard, Star, LogOut, ArrowRight, BedDouble, Users, Calendar, Loader2, SprayCan, RefreshCw } from 'lucide-react';
const SEVERITY_STYLES = {
  high: {
    bg: 'bg-red-50',
    border: 'border-red-200',
    icon: 'text-red-600',
    badge: 'bg-red-100 text-red-700'
  },
  medium: {
    bg: 'bg-amber-50',
    border: 'border-amber-200',
    icon: 'text-amber-600',
    badge: 'bg-amber-100 text-amber-700'
  },
  info: {
    bg: 'bg-blue-50',
    border: 'border-blue-200',
    icon: 'text-blue-600',
    badge: 'bg-blue-100 text-blue-700'
  }
};
const ALERT_ICONS = {
  dirty_rooms_blocking: SprayCan,
  pending_payments: CreditCard,
  vip_arrivals: Star,
  departures_with_balance: LogOut
};
export const CommandCenter = ({
  user,
  className = ''
}) => {
  const navigate = useNavigate();
  const {
    t
  } = useTranslation();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const canUseFrontDesk = canAccessPmsTab(user, 'frontdesk');
  const canUseHousekeeping = canAccessPath(user, '/housekeeping');
  const canViewBalances = canUseFrontDesk && hasEffectivePermission(user, 'view_folio');
  const showCommandCenter = canUseFrontDesk || canUseHousekeeping;
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await axios.get('/pms/operational-alerts');
      setData(res.data);
      setLoadError(false);
    } catch (e) {
      setData(null);
      setLoadError(true);
      console.error('operational-alerts fail:', e);
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    if (showCommandCenter) load();
  }, [load, showCommandCenter]);
  if (!showCommandCenter) return null;
  if (loading) {
    return <Card className={`${className}`}>
        <CardContent className="flex items-center justify-center py-8">
          <Loader2 className="w-5 h-5 animate-spin text-muted-foreground mr-2" />
          <span className="text-sm text-muted-foreground">{t('commandCenter.loadingStatus')}</span>
        </CardContent>
      </Card>;
  }
  if (loadError) return <Card className={className} role="alert">
      <CardContent className="flex flex-wrap items-center justify-between gap-3 py-5">
        <p className="text-sm text-amber-800">{t('commandCenter.loadError', { defaultValue: 'Güncel operasyon bilgileri alınamadı. Bakiyeleri kontrol etmek için yeniden deneyin.' })}</p>
        <Button variant="outline" size="sm" onClick={load}>{t('commandCenter.retry', { defaultValue: 'Yeniden dene' })}</Button>
      </CardContent>
    </Card>;
  if (!data) return null;
  const { summary } = data;
  const alerts = (data.alerts || []).filter(alert => {
    if (alert.action === 'payments' || alert.type === 'departures_with_balance') return canViewBalances;
    if (alert.action === 'housekeeping') return canUseHousekeeping || canUseFrontDesk;
    return canUseFrontDesk;
  });
  const getAlertDestination = alert => {
    if (alert.action === 'housekeeping') return canUseHousekeeping ? '/housekeeping' : null;
    if (alert.type === 'departures_with_balance') return '/app/pms?frontdesk_view=departures#frontdesk';
    if (alert.action === 'payments') return '/app/pms?frontdesk_view=inhouse#frontdesk';
    if (alert.action === 'frontdesk') return '/app/pms?frontdesk_view=arrivals#frontdesk';
    return null;
  };
  const getAlertTitle = alert => {
    const key = `commandCenter.alerts.${alert.type}.title`;
    const translated = t(key, {
      count: alert.count || 0
    });
    return translated !== key ? translated : alert.title;
  };
  const getAlertDescription = alert => {
    const currencyTotals = Object.entries(alert.totals_by_currency || {});
    const formattedTotal = currencyTotals.length
      ? currencyTotals.map(([currency, amount]) => formatCurrency(amount, currency, { decimals: 2 })).join(' · ')
      : alert.total_amount != null && alert.currency ? formatCurrency(alert.total_amount, alert.currency, { decimals: 2 }) : '';
    const key = `commandCenter.alerts.${alert.type}.description`;
    const translated = t(key, {
      amount: formattedTotal
    });
    if (translated !== key) return translated;
    if (alert.type === 'pending_payments' && formattedTotal) {
      return `Toplam ${formattedTotal} tahsil edilmedi`;
    }
    return alert.description;
  };
  const getAlertActionLabel = alert => {
    const key = `commandCenter.alerts.${alert.type}.action`;
    const translated = t(key);
    return translated !== key ? translated : alert.action_label;
  };
  return <div className={`space-y-4 ${className}`} data-testid="command-center">
      {/* Summary Stats Row */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {canUseFrontDesk && <><Card className="bg-white border border-slate-100 shadow-sm hover:shadow-md transition-all" data-testid="cc-arrivals">
          <CardContent className="p-4">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-lg bg-emerald-50 flex items-center justify-center flex-shrink-0">
                <Calendar className="w-5 h-5 text-emerald-600" />
              </div>
              <div>
                <div className="text-2xl font-bold text-slate-900" style={{
                fontFamily: 'Manrope'
              }}>{summary?.arrivals_today || 0}</div>
                <div className="text-xs text-muted-foreground">{t('commandCenter.todayArrivals')}</div>
              </div>
            </div>
          </CardContent>
        </Card>
        <Card className="bg-white border border-slate-100 shadow-sm hover:shadow-md transition-all" data-testid="cc-departures">
          <CardContent className="p-4">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-lg bg-blue-50 flex items-center justify-center flex-shrink-0">
                <LogOut className="w-5 h-5 text-blue-600" />
              </div>
              <div>
                <div className="text-2xl font-bold text-slate-900" style={{
                fontFamily: 'Manrope'
              }}>{summary?.departures_today || 0}</div>
                <div className="text-xs text-muted-foreground">{t('commandCenter.todayDepartures')}</div>
              </div>
            </div>
          </CardContent>
        </Card>
        <Card className="bg-white border border-slate-100 shadow-sm hover:shadow-md transition-all" data-testid="cc-inhouse">
          <CardContent className="p-4">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-lg bg-indigo-50 flex items-center justify-center flex-shrink-0">
                <Users className="w-5 h-5 text-indigo-600" />
              </div>
              <div>
                <div className="text-2xl font-bold text-slate-900" style={{
                fontFamily: 'Manrope'
              }}>{summary?.inhouse || 0}</div>
                <div className="text-xs text-muted-foreground">{t('commandCenter.inHouse')}</div>
              </div>
            </div>
          </CardContent>
        </Card>
        </>}
        <Card className="bg-white border border-slate-100 shadow-sm hover:shadow-md transition-all" data-testid="cc-dirty">
          <CardContent className="p-4">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-lg bg-amber-50 flex items-center justify-center flex-shrink-0">
                <BedDouble className="w-5 h-5 text-amber-600" />
              </div>
              <div>
                <div className="text-2xl font-bold text-slate-900" style={{
                fontFamily: 'Manrope'
              }}>{summary?.dirty_rooms || 0}</div>
                <div className="text-xs text-muted-foreground">{t('commandCenter.dirtyRooms')}</div>
              </div>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Alerts Section */}
      {alerts.length > 0 ? <Card className="border border-slate-200 shadow-sm overflow-hidden" data-testid="cc-alerts">
          <div className="px-5 py-3 bg-slate-50 border-b border-slate-100 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-800" style={{
          fontFamily: 'Manrope'
        }}>
              <AlertTriangle className="w-4 h-4 inline mr-1.5 text-amber-500" />
              {t('commandCenter.attentionNeeded')} ({alerts.length})
            </h3>
            <Button variant="ghost" size="sm" onClick={load} className="h-7 text-xs text-muted-foreground" data-testid="cc-refresh">
              <RefreshCw className="w-3.5 h-3.5 mr-1" /> {t('commandCenter.refresh')}
            </Button>
          </div>
          <CardContent className="p-0">
            <div className="divide-y divide-slate-100">
              {alerts.map((alert, i) => {
            const style = SEVERITY_STYLES[alert.severity] || SEVERITY_STYLES.info;
            const Icon = ALERT_ICONS[alert.type] || AlertTriangle;
            const destination = getAlertDestination(alert);
            return <div key={alert.id || i} className={`px-5 py-3.5 ${style.bg} hover:brightness-95 transition-all`} data-testid={`cc-alert-${alert.type}`}>
                    <div className="flex items-start justify-between gap-3">
                      <div className="flex items-start gap-3 flex-1 min-w-0">
                        <div className={`w-9 h-9 rounded-lg flex items-center justify-center flex-shrink-0 ${style.bg} border ${style.border}`}>
                          <Icon className={`w-4.5 h-4.5 ${style.icon}`} />
                        </div>
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-semibold text-slate-800">{getAlertTitle(alert)}</span>
                            <Badge className={`text-[10px] px-1.5 py-0 ${style.badge}`}>{alert.severity === 'high' ? t('commandCenter.urgent') : alert.severity === 'medium' ? t('commandCenter.medium') : t('commandCenter.info')}</Badge>
                          </div>
                          <p className="text-xs text-muted-foreground mt-0.5">{getAlertDescription(alert)}</p>
                          {alert.items && alert.items.length > 0 && <div className="flex flex-wrap gap-1.5 mt-2">
                              {alert.items.slice(0, 3).map((item, j) => <span key={j} className="inline-flex items-center text-[11px] bg-white/70 border border-slate-200 rounded-md px-2 py-0.5 text-slate-600">
                                  {item.room_number && <span className="font-semibold mr-1">{t('commandCenter.room')} {item.room_number}</span>}
                                  {canUseFrontDesk && item.guest_name}
                                  {item.balance > 0 && <span className="ml-1 font-semibold text-red-600">{item.currency ? formatCurrency(item.balance, item.currency, { decimals: 2 }) : t('commandCenter.currencyUnknown', { defaultValue: 'Para birimi doğrulanamadı' })}</span>}
                                </span>)}
                              {alert.items.length > 3 && <span className="text-[11px] text-muted-foreground">+{alert.items.length - 3} {t('commandCenter.more')}</span>}
                            </div>}
                        </div>
                      </div>
                      {destination && <Button size="sm" variant="outline" className="h-8 text-xs flex-shrink-0 border-slate-300 hover:bg-white" onClick={() => navigate(destination)} data-testid={`cc-action-${alert.type}`}>
                        {getAlertActionLabel(alert)} <ArrowRight className="w-3.5 h-3.5 ml-1" />
                      </Button>}
                    </div>
                  </div>;
          })}
            </div>
          </CardContent>
        </Card> : <Card className="border border-emerald-100 bg-emerald-50/50" data-testid="cc-no-alerts">
          <CardContent className="py-6 text-center">
            <div className="w-10 h-10 rounded-full bg-emerald-100 flex items-center justify-center mx-auto mb-2">
              <span className="text-emerald-600 text-lg font-bold">&#10003;</span>
            </div>
            <p className="text-sm font-medium text-emerald-700">{t('commandCenter.allClear')}</p>
            <p className="text-xs text-emerald-500 mt-0.5">{t('commandCenter.noUrgent')}</p>
          </CardContent>
        </Card>}
    </div>;
};
export default CommandCenter;
