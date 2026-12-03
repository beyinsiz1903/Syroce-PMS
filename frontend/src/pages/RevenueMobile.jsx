import { useState } from 'react';
import { useQueries } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { AlertCircle, ArrowLeft, BarChart3, RefreshCw } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader } from '@/components/ui/card';
import { PageHeader } from '@/components/ui/page-header';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { useCurrency } from '@/context/CurrencyContext';
import { cn } from '@/lib/utils';
import { bookingSourceLabel } from '@/utils/bookingSource';

const periods = [7, 30, 60, 90];
const forecastDays = 30;
const views = {
  overview: { label: 'finance.overview', endpoints: ['adr', 'revpar', 'total-revenue'], historical: true },
  segment: { label: 'mobileRevenue.segment', endpoints: ['segment-distribution'], historical: true },
  channel: { label: 'mobileRevenue.channel', endpoints: ['channel-distribution'], historical: true },
  pickup: { label: 'mobileRevenue.pickup', endpoints: ['pickup-graph'] },
  forecast: { label: 'mobileRevenue.forecast', endpoints: ['forecast'], params: { days_ahead: forecastDays } },
  cancellation: { label: 'reports.cancelled', endpoints: ['cancellation-report'], historical: true },
};

function reportDates(days) {
  const end = new Date();
  const start = new Date(end);
  start.setUTCDate(start.getUTCDate() - days);
  return {
    start_date: start.toISOString().slice(0, 10),
    end_date: end.toISOString().slice(0, 10),
  };
}

const percent = (value) => value == null ? '—' : `${value}%`;

function relativeChange(comparison, key, t) {
  const change = comparison?.[key];
  if (change == null) return null;
  return t('mobileRevenue.relativeChange', { change: percent(change > 0 ? `+${change}` : change) });
}

function ReportCard({ title, description, badge, children }) {
  return (
    <Card className="min-w-0">
      <CardHeader className="flex-row items-start justify-between gap-3 space-y-0 p-4 pb-3">
        <div className="min-w-0 space-y-1">
          <h2 className="break-words text-base font-semibold leading-snug">{title}</h2>
          {description && <p className="break-words text-sm text-muted-foreground">{description}</p>}
        </div>
        {badge != null && <Badge variant="secondary" className="shrink-0 tabular-nums">{badge}</Badge>}
      </CardHeader>
      <CardContent className="min-w-0 px-4 pb-4">{children}</CardContent>
    </Card>
  );
}

function MetricGrid({ items, className }) {
  return (
    <dl className={cn('grid min-w-0 grid-cols-2 gap-2', className)}>
      {items.map(([label, value, detail]) => (
        <div key={label} className="min-w-0 rounded-lg bg-muted/50 p-3">
          <dt className="break-words text-xs font-medium text-muted-foreground">{label}</dt>
          <dd className="mt-1 break-words text-base font-semibold tabular-nums min-[380px]:text-lg">{value ?? '—'}</dd>
          {detail != null && <dd className="mt-1 break-words text-xs text-muted-foreground">{detail}</dd>}
        </div>
      ))}
    </dl>
  );
}

function ReportRows({ items }) {
  const { t } = useTranslation();
  if (!items.length) return <p className="text-sm text-muted-foreground">{t('common.noData')}</p>;
  return (
    <dl className="divide-y divide-border">
      {items.map(([label, value, detail]) => (
        <div key={label} className="flex min-w-0 items-baseline justify-between gap-3 py-2.5 first:pt-0 last:pb-0">
          <dt className="min-w-0 break-words text-sm text-muted-foreground">
            {label}
            {detail && <span className="block text-xs">{detail}</span>}
          </dt>
          <dd className="min-w-0 break-words text-right text-sm font-semibold tabular-nums">{value ?? '—'}</dd>
        </div>
      ))}
    </dl>
  );
}

function OverviewReport({ adr, revpar, revenue, money }) {
  const { t } = useTranslation();
  const categories = Object.entries(revenue?.revenue_by_category ?? {});
  return (
    <>
      <ReportCard title={t('finance.overview')}>
        <MetricGrid
          className="md:grid-cols-4"
          items={[
            ['ADR', money(adr?.adr), relativeChange(adr?.comparison, 'change_pct', t)],
            ['RevPAR', money(revpar?.revpar), relativeChange(revpar?.comparison, 'change_pct', t)],
            [
              t('reports.occupancyRate'),
              percent(revpar?.occupancy_pct),
              revpar?.occupied_room_nights != null && revpar?.available_room_nights != null
                ? t('mobileRevenue.occupiedNights', { used: revpar.occupied_room_nights, total: revpar.available_room_nights })
                : null,
            ],
            [t('reports.totalRevenue'), money(revenue?.total_revenue), relativeChange(revenue?.comparison, 'change_pct', t)],
          ]}
        />
      </ReportCard>
      {revenue && (
        <ReportCard title={t('mobileRevenue.revenueBreakdown')}>
          <ReportRows items={categories.map(([category, amount]) => [
            t(`mobileRevenue.categories.${category}`, { defaultValue: category }),
            money(amount),
          ])} />
        </ReportCard>
      )}
    </>
  );
}

function SegmentReport({ data, money }) {
  const { t } = useTranslation();
  return (
    <>
      <ReportCard title={t('reports.marketSegmentAnalysis')}>
        <ReportRows items={[[t('reports.totalRevenue'), money(data?.total_revenue)]]} />
        {!data?.segments?.length && <p className="mt-3 text-sm text-muted-foreground">{t('mobileRevenue.emptyPeriod')}</p>}
      </ReportCard>
      {data?.segments?.map((row) => (
        <ReportCard
          key={row.segment}
          title={row.segment || t('mobileRevenue.unknown')}
          description={t('mobileRevenue.bookingNights', { bookings: row.bookings_count, nights: row.room_nights })}
          badge={percent(row.percentage)}
        >
          <MetricGrid items={[
            [t('finance.revenue'), money(row.revenue)],
            [t('mobileRevenue.averageBooking'), money(row.avg_booking_value)],
          ]} />
        </ReportCard>
      ))}
    </>
  );
}

function ChannelReport({ data, money }) {
  const { t } = useTranslation();
  const summary = data?.summary;
  const gross = t('mobileRevenue.grossRevenue');
  const net = t('mobileRevenue.netRevenue');
  const commission = t('mobileRevenue.commission');
  const unverified = t('mobileRevenue.unverified');
  return (
    <>
      <ReportCard title={t('mobileRevenue.channelSummary')}>
        <MetricGrid className="md:grid-cols-4" items={[
          [gross, money(summary?.total_gross_revenue)],
          [net, summary?.missing_rate_count ? unverified : money(summary?.total_net_revenue)],
          [commission, summary?.missing_rate_count ? unverified : money(summary?.total_commission)],
          [t('mobileRevenue.effectiveCommission'), summary?.missing_rate_count ? unverified : percent(summary?.effective_commission_pct)],
        ]} />
        {summary?.missing_rate_count > 0 && <p className="mt-3 text-sm text-muted-foreground">{t('mobileRevenue.missingRates', { count: summary.missing_rate_count })}</p>}
        {!data?.channels?.length && <p className="mt-3 text-sm text-muted-foreground">{t('mobileRevenue.emptyPeriod')}</p>}
      </ReportCard>
      {data?.channels?.map((row) => (
        <ReportCard
          key={row.channel}
          title={bookingSourceLabel({ channel: row.channel })}
          description={t('mobileRevenue.bookingNights', { bookings: row.bookings_count, nights: row.room_nights })}
          badge={percent(row.percentage)}
        >
          <MetricGrid className="sm:grid-cols-3" items={[
            [gross, money(row.gross_revenue)],
            [net, row.missing_rate_count ? unverified : money(row.net_revenue)],
            [commission, row.missing_rate_count ? unverified : money(row.commission), row.missing_rate_count ? null : percent(row.commission_pct)],
          ]} />
        </ReportCard>
      ))}
    </>
  );
}

function PickupReport({ data }) {
  const { t } = useTranslation();
  return (
    <>
      <ReportCard
        title={t('mobileRevenue.pickupAnalysis')}
        description={data?.target_date ? t('mobileRevenue.targetDate', { date: data.target_date }) : null}
      >
        <MetricGrid items={[
          [
            t('reports.occupancyRate'),
            percent(data?.current_occupancy),
            data?.current_bookings != null && data?.total_rooms != null
              ? t('mobileRevenue.bookedRooms', { used: data.current_bookings, total: data.total_rooms })
              : null,
          ],
          [
            t('mobileRevenue.pickupVelocity'),
            data?.pickup_velocity?.last_7_days,
            data?.pickup_velocity?.daily_average == null
              ? null
              : t('mobileRevenue.dailyAverage', { count: data.pickup_velocity.daily_average }),
          ],
        ]} />
      </ReportCard>
      <ReportCard title={t('mobileRevenue.pickupHistory')}>
        <ReportRows items={(data?.pickup_data ?? []).map((row) => [
          t('mobileRevenue.pickupDay', { days: row.days_out, date: row.date }),
          t('mobileRevenue.pickupOccupancy', { rooms: row.rooms_booked, percent: percent(row.occupancy_pct) }),
        ])} />
      </ReportCard>
      {data?.year_over_year && (
        <ReportCard title={t('mobileRevenue.yearOverYear')}>
          <ReportRows items={[[t('mobileRevenue.change'), percent(data.year_over_year.change_pct)]]} />
        </ReportCard>
      )}
    </>
  );
}

function ForecastReport({ data, money }) {
  const { t } = useTranslation();
  const summary = data?.summary;
  const period = data?.forecast_period;
  return (
    <>
      <ReportCard
        title={t('mobileRevenue.forecastSummary', { days: period?.days ?? forecastDays })}
        description={period?.start_date && period?.end_date ? `${period.start_date} – ${period.end_date}` : null}
      >
        <MetricGrid className="md:grid-cols-4" items={[
          [t('mobileRevenue.forecastRevenue'), money(summary?.total_forecast_revenue)],
          [t('mobileRevenue.averageOccupancy'), percent(summary?.avg_occupancy_pct)],
          [t('reports.roomRevenue'), money(summary?.total_room_revenue)],
          [t('reports.totalBookings'), summary?.total_bookings],
        ]} />
        {data?.comparison && (
          <div className="mt-4">
            <ReportRows items={[[t('mobileRevenue.yearOverYear'), percent(data.comparison.variance_pct)]]} />
          </div>
        )}
      </ReportCard>
      <ReportCard title={t('mobileRevenue.dailyForecast')}>
        <ReportRows items={(data?.daily_forecast ?? []).slice(0, 14).map((row) => [
          row.date,
          money(row.estimated_total_revenue),
          t('mobileRevenue.forecastDayDetail', { weekday: row.day_of_week, percent: percent(row.occupancy_pct) }),
        ])} />
      </ReportCard>
    </>
  );
}

function CancellationReport({ data, money }) {
  const { t } = useTranslation();
  const summary = data?.summary;
  return (
    <>
      <ReportCard title={t('mobileRevenue.cancellationSummary')}>
        <MetricGrid items={[
          [t('mobileRevenue.cancellationRate'), percent(summary?.cancellation_rate), summary?.cancellations == null
            ? null : t('mobileRevenue.cancellationCount', { count: summary.cancellations })],
          [t('mobileRevenue.noShowRate'), percent(summary?.no_show_rate), summary?.no_shows == null
            ? null : t('mobileRevenue.noShowCount', { count: summary.no_shows })],
        ]} />
        <div className="mt-4">
          <ReportRows items={[
            [t('mobileRevenue.lostRevenue'), money(summary?.total_lost_revenue)],
            [t('mobileRevenue.cancellationFees'), money(summary?.cancellation_fees_collected)],
            [t('mobileRevenue.netLoss'), money(summary?.net_lost_revenue)],
          ]} />
        </div>
      </ReportCard>
      {!data?.by_channel?.length && (
        <ReportCard title={t('mobileRevenue.cancellationsByChannel')}>
          <p className="text-sm text-muted-foreground">{t('mobileRevenue.emptyPeriod')}</p>
        </ReportCard>
      )}
      {data?.by_channel?.map((row) => (
        <ReportCard key={row.channel} title={bookingSourceLabel({ channel: row.channel })} badge={percent(row.rate)}>
          <MetricGrid className="grid-cols-3" items={[
            [t('reports.cancelled'), row.cancellations],
            [t('mobileRevenue.noShow'), row.no_shows],
            [t('mobileRevenue.lostRevenue'), money(row.lost_revenue)],
          ]} />
        </ReportCard>
      ))}
      <ReportCard title={t('mobileRevenue.cancellationTiming')}>
        <ReportRows items={Object.entries(data?.cancellation_lead_time ?? {}).map(([timing, count]) => [
          t(`mobileRevenue.timing.${timing}`, { defaultValue: timing.replaceAll('_', ' ') }),
          count,
        ])} />
      </ReportCard>
    </>
  );
}

export default function RevenueMobile({ user }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { format } = useCurrency();
  const [activeView, setActiveView] = useState('overview');
  const [days, setDays] = useState(30);
  const view = views[activeView];
  const dates = reportDates(days);
  const params = view.historical ? dates : view.params;
  const reports = useQueries({
    queries: view.endpoints.map((endpoint) => ({
      queryKey: ['mobile-revenue', user?.tenant_id, user?.id, endpoint, dates.end_date, params],
      queryFn: async ({ signal }) => {
        const response = await axios.get(`/revenue-mobile/${endpoint}`, { params, signal });
        return response.data;
      },
      staleTime: 0,
      retry: false,
    })),
  });
  const availableReports = reports.map((report) => report.isSuccess ? report.data : null);
  const [data, revpar, revenue] = availableReports;
  const reportPeriod = view.historical
    ? availableReports.find((result) => result?.period)?.period
    : null;
  const hasData = reports.some((report) => report.isSuccess);
  const loading = reports.some((report) => report.isPending);
  const fetching = reports.some((report) => report.isFetching);
  const labels = activeView === 'overview'
    ? ['ADR', t('mobileRevenue.revparOccupancy'), t('reports.totalRevenue')]
    : [t(view.label)];
  const failedLabels = labels.filter((_, index) => reports[index].isError);
  const money = (amount) => amount == null ? '—' : format(amount, { compactDecimals: false });

  return (
    <div className="min-h-screen bg-background text-foreground">
      <main className="mx-auto max-w-6xl space-y-4 px-3 pb-24 pt-4 sm:px-6">
        <PageHeader
          className="mb-0"
          icon={BarChart3}
          title={t('mobileDashboard.revenueManagement')}
          actions={<>
            <Button type="button" variant="outline" className="h-11" onClick={() => navigate(-1)}>
              <ArrowLeft aria-hidden="true" />{t('common.back')}
            </Button>
            <Button
              type="button"
              variant="outline"
              className="h-11"
              disabled={fetching}
              onClick={() => reports.forEach((report) => report.refetch())}
            >
              <RefreshCw aria-hidden="true" className={cn(fetching && 'animate-spin')} />
              {t('common.refresh')}
            </Button>
          </>}
        />

        <Card className="min-w-0">
          <CardContent className="space-y-2 p-3 sm:p-4">
            <div className="flex flex-wrap items-baseline justify-between gap-1 text-sm">
              <span className="font-medium">{t(view.historical ? 'reports.dateRange' : 'mobileRevenue.historicalPeriod')}</span>
              {reportPeriod?.start_date && reportPeriod?.end_date && (
                <span className="text-xs tabular-nums text-muted-foreground">
                  {reportPeriod.start_date} – {reportPeriod.end_date}
                </span>
              )}
            </div>
            <div role="group" aria-label={t('reports.dateRange')} className="grid grid-cols-2 gap-2 min-[360px]:grid-cols-4 sm:max-w-md">
              {periods.map((period) => (
                <Button
                  key={period}
                  type="button"
                  variant={days === period ? 'default' : 'outline'}
                  aria-pressed={days === period}
                  className="h-11 whitespace-normal px-1.5 text-xs leading-tight min-[420px]:text-sm"
                  onClick={() => setDays(period)}
                >
                  {t('mobileRevenue.periodDays', { days: period })}
                </Button>
              ))}
            </div>
          </CardContent>
        </Card>

        <Tabs value={activeView} onValueChange={setActiveView} activationMode="manual">
          <TabsList aria-label={t('mobileDashboard.revenueManagement')} className="grid h-auto w-full grid-cols-3 gap-1 sm:grid-cols-6">
            {Object.entries(views).map(([value, { label }]) => (
              <TabsTrigger
                key={value}
                value={value}
                className="min-h-11 min-w-0 whitespace-normal px-1.5 text-center leading-tight data-[state=active]:bg-primary data-[state=active]:font-semibold data-[state=active]:text-primary-foreground data-[state=active]:shadow-none"
              >
                {t(label)}
              </TabsTrigger>
            ))}
          </TabsList>
          <TabsContent key={activeView} value={activeView} className="mt-4 min-w-0 space-y-3">
            {loading && (
              <Card>
                <CardContent role="status" className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
                  <RefreshCw aria-hidden="true" className="size-4 shrink-0 animate-spin" />
                  {t('common.loading')}
                </CardContent>
              </Card>
            )}
            {failedLabels.length > 0 && (
              <Card>
                <CardContent className="flex flex-wrap items-center justify-between gap-3 p-4">
                  <p role="alert" className="flex items-center gap-2 text-sm">
                    <AlertCircle aria-hidden="true" className="size-4 shrink-0 text-destructive" />
                    {t('mobileRevenue.reportsUnavailable', { reports: failedLabels.join(', ') })}
                  </p>
                  <Button
                    type="button"
                    variant="outline"
                    className="h-11"
                    disabled={fetching}
                    onClick={() => reports.filter((report) => report.isError).forEach((report) => report.refetch())}
                  >
                    {t('mobileRevenue.retry')}
                  </Button>
                </CardContent>
              </Card>
            )}
            {hasData && <>
              {activeView === 'overview' && <OverviewReport adr={data} revpar={revpar} revenue={revenue} money={money} />}
              {activeView === 'segment' && <SegmentReport data={data} money={money} />}
              {activeView === 'channel' && <ChannelReport data={data} money={money} />}
              {activeView === 'pickup' && <PickupReport data={data} />}
              {activeView === 'forecast' && <ForecastReport data={data} money={money} />}
              {activeView === 'cancellation' && <CancellationReport data={data} money={money} />}
            </>}
          </TabsContent>
        </Tabs>
      </main>
    </div>
  );
}
