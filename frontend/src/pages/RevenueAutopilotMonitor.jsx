import { useState, useEffect, useCallback } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { Activity, RefreshCw, Clock, Send, Building2, BarChart3, TrendingUp, Loader2 } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { KpiCard } from '@/components/ui/kpi-card';
import { PageHeader } from '@/components/ui/page-header';
import { StatusBadge } from '@/components/ui/status-badge';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';

const MODE_INTENT = {
  full_auto: 'success',
  supervised: 'info',
  advisory: 'neutral',
};
const STATUS_INTENT = {
  completed: 'success',
  dispatched: 'info',
  failed: 'danger',
};

// Published runs already contain a text snapshot of the pricing calculation.
const PRICE_RULE = /^Oda tipi '.*' ((?:rakip ort\.|\(tipe ozel rakip yok\) genel rakip ort\.|rakip verisi yok -> taban)) (\d+(?:\.\d+)?) x talep carpani (\d+(?:\.\d+)?) \(doluluk %(\d+(?:\.\d+)?)\)$/;
const PRICE_BASIS = {
  'rakip ort.': 'basis_room_type',
  '(tipe ozel rakip yok) genel rakip ort.': 'basis_all_competitors',
  'rakip verisi yok -> taban': 'basis_room_rate',
};

function formatNumber(value, locale, options) {
  if (value == null || !Number.isFinite(Number(value))) return '—';
  return Number(value).toLocaleString(locale, options);
}

function formatDate(value, locale) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleString(locale, { dateStyle: 'short', timeStyle: 'short' });
}

function formatPercent(value, locale, signDisplay = 'auto') {
  if (value == null) return '—';
  return formatNumber(Number(value) / 100, locale, { style: 'percent', maximumFractionDigits: 1, signDisplay });
}

function formatRate(value, locale) {
  return formatNumber(value, locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function describeRule(rule, t, locale) {
  if (!rule) return '—';
  const match = PRICE_RULE.exec(rule);
  if (!match) return rule;
  const [, basis, reference, factor, occupancy] = match;
  return t('pricing_explanation', {
    basis: t(PRICE_BASIS[basis]),
    price: formatRate(reference, locale),
    factor: formatNumber(factor, locale, { minimumFractionDigits: 1 }),
    occupancy: formatPercent(occupancy, locale),
  });
}

export default function RevenueAutopilotMonitor() {
  const { t, i18n } = useTranslation(undefined, { keyPrefix: 'cm.pages_RevenueAutopilotMonitor' });
  const locale = i18n.resolvedLanguage || i18n.language;
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(false);
    try {
      const response = await axios.get('/autopilot/last-run');
      setData(response.data);
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const mode = data?.effective_mode || data?.mode;
  const status = data?.last_auto_run_status;
  const prices = data?.optimal_prices || [];
  const dispatch = data?.dispatch;

  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
      <PageHeader
        icon={Activity}
        title={t('title')}
        subtitle={t('subtitle')}
        className="mb-0"
        actions={(
          <Button variant="outline" size="sm" onClick={load} disabled={loading}>
            <RefreshCw className={`mr-2 size-4 ${loading ? 'animate-spin' : ''}`} />{t('refresh')}
          </Button>
        )}
      />

      {loading && (
        <div role="status" className="flex h-48 items-center justify-center gap-2 text-muted-foreground">
          <Loader2 aria-hidden="true" className="size-5 animate-spin" />{t('loading')}
        </div>
      )}

      {!loading && (error || !data?.has_run) && (
        <Card>
          <CardContent className="py-10 text-center text-muted-foreground" role={error ? 'alert' : undefined}>
            {t(error ? 'load_error' : 'no_run')}
          </CardContent>
        </Card>
      )}

      {!loading && !error && data?.has_run && (
        <div className="space-y-6">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-5">
            <KpiCard
              icon={Clock}
              label={t('last_run')}
              value={formatDate(data.last_auto_run_completed_at || data.last_auto_run, locale)}
              sub={status && (
                <StatusBadge intent={STATUS_INTENT[status] || 'neutral'}>
                  {t(`status_${status}`, { defaultValue: t('unknown_status') })}
                </StatusBadge>
              )}
              intent="info"
            />
            <KpiCard
              icon={Activity}
              label={t('mode')}
              value={mode ? t(`mode_${mode}`, { defaultValue: t('unknown_mode') }) : '—'}
              sub={data.emission_gated ? t('automatic_updates_disabled') : undefined}
              intent={MODE_INTENT[mode]}
            />
            <KpiCard
              icon={BarChart3}
              label={t('room_types_priced')}
              value={formatNumber(data.room_types_priced ?? prices.length, locale)}
              sub={t('competitors_checked', { count: data.competitors_checked ?? 0 })}
            />
            <KpiCard
              icon={Send}
              label={t('price_update_events')}
              value={formatNumber(data.rate_events_emitted, locale)}
              sub={t(mode === 'full_auto' ? 'updates_queued' : 'updates_auto_only')}
              intent={mode === 'full_auto' ? 'info' : 'neutral'}
            />
            <KpiCard
              icon={TrendingUp}
              label={t('average_occupancy')}
              value={formatPercent(data.avg_occupancy, locale)}
              sub={data.demand_trend && t(`demand_${data.demand_trend}`, { defaultValue: t('demand_unknown') })}
            />
          </div>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <BarChart3 className="size-4 text-muted-foreground" />{t('suggested_rates')}
              </CardTitle>
            </CardHeader>
            <CardContent>
              {prices.length === 0 ? (
                <p className="py-4 text-sm text-muted-foreground">{t('no_rates')}</p>
              ) : (
                <Table className="min-w-[640px]">
                  <TableHeader>
                    <TableRow>
                      <TableHead>{t('room_type')}</TableHead>
                      <TableHead className="text-right">{t('current_rate')}</TableHead>
                      <TableHead className="text-right">{t('suggested_rate')}</TableHead>
                      <TableHead className="text-right">{t('change')}</TableHead>
                      <TableHead>{t('applied_rule')}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {prices.map((price) => {
                      const change = price.change_pct;
                      const intent = change > 0 ? 'success' : change < 0 ? 'danger' : 'neutral';
                      return (
                        <TableRow key={price.room_type}>
                          <TableCell className="font-medium">{price.room_type}</TableCell>
                          <TableCell className="text-right tabular-nums">{formatRate(price.current_price, locale)}</TableCell>
                          <TableCell className="text-right font-semibold tabular-nums">{formatRate(price.optimal_price, locale)}</TableCell>
                          <TableCell className="text-right">
                            {change == null ? '—' : <StatusBadge intent={intent}>{formatPercent(change, locale, 'exceptZero')}</StatusBadge>}
                          </TableCell>
                          <TableCell className="max-w-md text-xs text-muted-foreground">
                            {describeRule(price.applied_rule, t, locale)}
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              )}
            </CardContent>
          </Card>

          <section aria-labelledby="autopilot-dispatch-heading" className="space-y-3">
            <h2 id="autopilot-dispatch-heading" className="text-base font-semibold">{t('platform_dispatch')}</h2>
            {dispatch ? (
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <KpiCard
                  icon={Building2}
                  label={t('properties_scanned')}
                  value={formatNumber(dispatch.scanned_tenants, locale)}
                  sub={t('last_dispatch', { date: formatDate(dispatch.last_dispatch_at, locale) })}
                />
                <KpiCard icon={Building2} label={t('properties_queued')} value={formatNumber(dispatch.queued_tenants, locale)} />
              </div>
            ) : (
              <p className="text-sm text-muted-foreground">{t('no_dispatch')}</p>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
